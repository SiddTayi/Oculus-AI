"""rPPG heart rate with the POS algorithm (Wang et al., 2017).

NOT MEDICAL: heart rate here is a webcam estimate sensitive to light, motion, skin tone and exposure.

Pipeline: stable RGB means -> uniform 30 Hz resample -> POS (1.6 s windows, overlap-add) -> detrend + 3rd-order
Butterworth 0.7-3.5 Hz (filtfilt) -> Welch PSD (zero-padded) -> peak + parabolic interpolation ->
SNR (peak + first harmonic vs rest of band) -> confidence -> EMA smoothing with jump rejection.
"""
from __future__ import annotations

from collections import deque

import numpy as np
from scipy import signal

FS = 30.0
BAND = (0.7, 3.5)
WINDOW_S = 15.0
MIN_DATA_S = 10.0
POS_WIN_S = 1.6
MIN_CONF = 0.3
MAX_GAP_S = 0.5  # a bigger hole between samples breaks contiguity
EMA_ALPHA = 0.3
MAX_JUMP_BPM = 15.0
JUMP_CONF = 0.6
HOLD_S = 10.0  # never report a stale value longer than this
_NFFT = 8192
_BA = signal.butter(3, BAND, btype="bandpass", fs=FS)


def pos_signal(rgb: np.ndarray, fs: float = FS) -> np.ndarray:
    """POS pulse signal from a uniformly sampled (N, 3) RGB trace."""
    n = len(rgb)
    win = max(8, int(round(POS_WIN_S * fs)))
    out = np.zeros(n)
    if n < win:
        return out
    wins = np.lib.stride_tricks.sliding_window_view(rgb, win, axis=0)  # (M, 3, win)
    cn = wins / np.maximum(wins.mean(axis=2, keepdims=True), 1e-9)
    s1 = cn[:, 1, :] - cn[:, 2, :]
    s2 = -2 * cn[:, 0, :] + cn[:, 1, :] + cn[:, 2, :]
    h = s1 + (s1.std(axis=1, keepdims=True) / np.maximum(s2.std(axis=1, keepdims=True), 1e-12)) * s2
    h -= h.mean(axis=1, keepdims=True)
    for i in range(len(h)):
        out[i : i + win] += h[i]
    return out


def spectrum_hr(pulse: np.ndarray, fs: float = FS) -> tuple[float, float]:
    """(bpm, confidence 0..1) from a bandpassed pulse signal."""
    nper = min(len(pulse), int(12 * fs))
    f, p = signal.welch(pulse, fs=fs, window="hann", nperseg=nper, noverlap=nper * 3 // 4, nfft=_NFFT)
    band = (f >= BAND[0]) & (f <= BAND[1])
    fb, pb = f[band], p[band]
    k = int(np.argmax(pb))
    f0 = fb[k]
    if 0 < k < len(pb) - 1:  # parabolic interpolation on log power
        a, b, c = np.log(pb[k - 1] + 1e-30), np.log(pb[k] + 1e-30), np.log(pb[k + 1] + 1e-30)
        denom = a - 2 * b + c
        if denom < 0:
            f0 = fb[k] + 0.5 * (a - c) / denom * (fb[1] - fb[0])
    sig = np.abs(fb - f0) <= 0.1
    if 2 * f0 <= BAND[1]:
        sig |= np.abs(fb - 2 * f0) <= 0.1
    p_sig, p_rest = pb[sig].sum(), pb[~sig].sum()
    snr_db = 10 * np.log10((p_sig + 1e-30) / (p_rest + 1e-30))
    return float(60.0 * f0), float(np.clip((snr_db + 3.0) / 9.0, 0.0, 1.0))


class RppgEstimator:
    def __init__(self, fps_hint: float = 30.0, window_s: float = WINDOW_S) -> None:
        self.fps_hint = fps_hint
        self.window_s = window_s
        self._t: deque[float] = deque()
        self._rgb: deque[tuple[float, float, float]] = deque()
        self._cache_key: float | None = None
        self._cache: tuple[float | None, float] = (None, 0.0)
        self._smooth: float | None = None
        self._smooth_t = 0.0
        self.resets = 0

    def reset(self) -> None:
        if self._t:
            self.resets += 1
        self._t.clear()
        self._rgb.clear()
        self._cache_key = None
        self._cache = (None, 0.0)
        self._smooth = None

    def push(self, t: float, rgb_mean: tuple[float, float, float], stable: bool) -> None:
        if not stable:
            self.reset()
            return
        if self._t:
            if t <= self._t[-1]:
                return
            if t - self._t[-1] > MAX_GAP_S:
                self.reset()
        self._t.append(t)
        self._rgb.append(rgb_mean)
        while self._t[-1] - self._t[0] > self.window_s:
            self._t.popleft()
            self._rgb.popleft()

    def duration(self) -> float:
        return self._t[-1] - self._t[0] if len(self._t) > 1 else 0.0

    def estimate(self) -> tuple[float | None, float]:
        """(bpm or None, confidence). None until MIN_DATA_S of clean data or when conf < MIN_CONF."""
        if self.duration() < MIN_DATA_S:
            return None, 0.0
        now = self._t[-1]
        if self._cache_key is not None and now - self._cache_key < 0.5:  # recompute at ~2 Hz max
            return self._cache
        self._cache_key = now
        self._cache = self._compute(now)
        return self._cache

    def _compute(self, now: float) -> tuple[float | None, float]:
        t = np.asarray(self._t)
        x = np.asarray(self._rgb, dtype=np.float64)
        grid = np.arange(t[0], t[-1], 1.0 / FS)
        rgb = np.stack([np.interp(grid, t, x[:, c]) for c in range(3)], axis=1)
        h = signal.detrend(pos_signal(rgb))
        pulse = signal.filtfilt(*_BA, h)
        bpm, conf = spectrum_hr(pulse)
        if conf < MIN_CONF:
            if self._smooth is not None and now - self._smooth_t > HOLD_S:
                self._smooth = None
            return None, conf
        if self._smooth is None or now - self._smooth_t > HOLD_S:
            self._smooth = bpm
        elif abs(bpm - self._smooth) > MAX_JUMP_BPM and conf < JUMP_CONF:
            return None, conf  # implausible jump on mediocre evidence
        else:
            self._smooth += EMA_ALPHA * (bpm - self._smooth)
        self._smooth_t = now
        return float(self._smooth), conf
