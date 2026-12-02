# 01: Vision Service (`services/vision`, port 8100)

Owns the camera, face tracking (it drives the servo over serial), expressions, vitals and stress. It is the only writer of
`UserState` and the only process that opens the camera and the serial port. Conforms to Contracts 1 & 2 in
`00-overview.md`. Requirement IDs: **VIS-n**.

> **Not medical.** Heart rate, blink metrics and stress are *estimates* from a consumer webcam. They are sensitive to
> lighting, motion, skin tone and camera auto-exposure. Present them as "tension signals" and never as a diagnosis.

## 1. Goals / non-goals

Goals
- VIS-1 Keep the primary user's face horizontally centred with a pan servo. Motion must be smooth: no hunting or jitter.
- VIS-2 Publish `UserState` (Contract 1) via `GET /state`, and push events over SSE (Contract 2).
- VIS-3 Run in real time on CPU on a MacBook (20-30 fps), and run unchanged on Ubuntu (Legion) with `uv run`.
- VIS-4 Degrade gracefully. If there is no camera, the API stays up, `/health.camera=false`, and state fields are `null`. If there is no serial port, tracking runs "virtually" and `/health.serial=false`.

Non-goals (v1/v2)
- Face *recognition* (identity), gesture recognition, or a LiveKit video track (that is Phase 4, a separate spec).
- Medical-grade vitals, HRV, or any diagnosis.
- Storing video or images. Persisting history is the job of dashboard/memory, which consume SSE.

## 2. Architecture & modules

```
capture thread ──latest frame slot──▶ processing thread (FaceLandmarker → features → tracker → state)
                                         │            │
                                         ▼            ▼
                               ServoLink writer   StateStore (lock, immutable snapshot) ──▶ FastAPI (/state, /events, ...)
```

Package `oculus_vision/`:

| Module | Responsibility |
|---|---|
| `config.py` | pydantic-settings that read env / `.env` (§9) |
| `camera.py` | `CameraSource` protocol with `OpenCVCamera`, `VideoFileCamera`, `SyntheticCamera`. Each yields `(frame_bgr, t_monotonic_s)` |
| `landmarker.py` | Wraps the MediaPipe Tasks `FaceLandmarker` |
| `faces.py` | Primary-face selection, presence, multi-face events |
| `tracking.py` | PID controller plus the tracking state machine (§4) |
| `servo_link.py` | `ServoLink` serial driver, specified in 02-servo-firmware.md §7 |
| `expression.py` | Blendshapes to expression scores (§5) |
| `eyes.py` | EAR, blink rate, PERCLOS (§6) |
| `rppg.py` | POS heart rate (§7) |
| `stress.py` | Stress composite, baseline, EMA, minutes_elevated (§8) |
| `state.py` | Pydantic `UserState` model (must match Contract 1 byte for byte in shape), `StateStore` |
| `api.py`, `events.py` | FastAPI app, SSE broadcaster |
| `main.py` | Wiring. `uv run oculus-vision` |

- VIS-5 **Capture thread.** It reads frames continuously into a single-slot "latest frame" buffer, overwriting any frame not yet consumed, so stale frames are dropped and never queued. Timestamps come from `time.monotonic()` taken at read time. If reads fail, it reopens the camera with backoff (1 s, 2 s, 4 s, then a 10 s cap).
- VIS-6 **Processing thread.** It runs `FaceLandmarker` in `RunningMode.VIDEO` (`detect_for_video`, with strictly increasing ms timestamps) and these options: `num_faces=MAX_FACES`, `output_face_blendshapes=True`, `output_facial_transformation_matrixes=True` (gives head yaw/pitch). Images are converted BGR→RGB `mp.Image`. The model file `face_landmarker.task` downloads on first run to `MODEL_PATH` and is SHA-256-checked. It is not committed.
- VIS-7 **Primary face.** On each frame, the face with the highest `area × centre_weight` is chosen, with stickiness: the previous primary is kept if its bbox IoU with a candidate is >0.3. All per-user features (expression, eyes, rPPG, stress) use only the primary face.
- VIS-8 The state snapshot is rebuilt at ≥5 Hz and read by the API without blocking the processing thread (copy-on-write under a lock).

## 3. Presence & multi-face

- VIS-9 `present` becomes true when a face is detected in ≥50% of frames over the last 1 s. It becomes false after `PRESENCE_TIMEOUT_S` (default 5 s) with no face. The servo search (§4) runs inside this window.
- VIS-10 `faces` = the face count, median-filtered over 1 s.
- VIS-11 Events: `presence {present}` fires on every debounced change. `person_entered {faces}` fires when the debounced count increases and holds for ≥1 s. Policy (v1): the tracker stays on the primary face. Turning toward newcomers is a later feature.
- VIS-12 Session: `present_minutes` = minutes present in the current session. A session ends after `SESSION_GAP_MIN` (default 30) of absence. `minutes_since_break` resets after one continuous absence of ≥`BREAK_MIN_S` (default 120 s). Both are integers, and `null` when no session has occurred.

## 4. Tracking controller

Error signal: the horizontal angular offset of the primary face centre, `e = atan((cx − W/2) / f)` in degrees, where
`f = (W/2) / tan(HFOV/2)` and `HFOV = CAMERA_HFOV_DEG`. Sign is flipped by `SERVO_INVERT`.

- VIS-13 **PID (incremental).** `Δ = Kp·e + Ki·∫e·dt + Kd·de/dt`, and `target = clamp(angle + Δ, SERVO_MIN_DEG, SERVO_MAX_DEG)`. Defaults are `Kp=0.35, Ki=0.0, Kd=0.05`. The D term uses an EMA-filtered `e` (α=0.5). Anti-windup: clamp the integral, and freeze it while saturated or inside the deadband.
- VIS-14 **Deadband.** If `|e| < TRACK_DEADBAND_DEG` (default 3°), Δ=0 and the integral decays ×0.9 per frame.
- VIS-15 **Rate limit.** `|Δ| ≤ TRACK_MAX_DEG_PER_S · dt` (default 90°/s). The firmware applies its own easing on top (02 §4).
- VIS-16 **Serial thresholding.** An `A<angle>` is sent only when `|target − last_sent| ≥ SERIAL_MIN_DELTA_DEG` (default 1.0°), and at most `SERIAL_MAX_HZ` (default 20) times per second. A heartbeat `P` is sent at 1 Hz when nothing else has been sent (it keeps the firmware watchdog satisfied).
- VIS-17 **State machine.**

| Mode | Entry | Behaviour | Exit |
|---|---|---|---|
| `TRACK` | face seen | PID | face lost → `HOLD` |
| `HOLD` | face lost | keep the last angle for `LOST_HOLD_S` (1.5 s) | face → `TRACK`; timeout → `SEARCH` |
| `SEARCH` | hold timeout | sweep at `SEARCH_DEG_PER_S` (20°/s): first ±30° around the last-seen angle, then the full range | face → `TRACK`; `SEARCH_TIMEOUT_S` (20 s) → `IDLE` |
| `IDLE` | search timeout | recentre once (`C`), then stay still; keep detecting | face → `TRACK` |
| `MANUAL` | `/servo` center/look_away | no tracking | `/servo track` → `TRACK`/`HOLD` |
| `GESTURE` | `/servo` nod/shake | wait for the duration the firmware reports | done → previous mode |

- VIS-18 `tracking.locked` = mode is `TRACK` and `|e| < 2·deadband` for ≥0.5 s. `tracking.servo_angle` = the last angle commanded (or queried), or `null` if serial has never connected.
- VIS-19 **Stability flag** (used by rPPG): `stable` = locked, with no `A` sent in the last `RPPG_SETTLE_S` (2 s), primary bbox centre velocity < 2% of frame width per second, and bbox width ≥ 120 px.
- VIS-20 `POST /servo` mapping: `center` → `C` (or `A<angle>` if `angle` is given), then `MANUAL`. `look_away` → `L` (or `L<angle>`), then `MANUAL`, and rPPG/expression are paused. `nod` → `N`, `shake` → `H`, then `GESTURE`. `track` → leave `MANUAL`. Returns 204. Returns 422 on a bad body, and 503 if serial is down (see Proposed contract changes).

## 5. Expression mapping (blendshapes → scores)

Let `b[name]` be the MediaPipe blendshape scores (0..1). `avg(x)` averages Left/Right. Each user's resting values
`r[name]` come from calibration (§8). Before calibration, `r = 0`. Use `d(x) = max(0, b[x] − r[x])`, and clip every raw value to [0,1].

```
happy_raw     = 1.4·avg(d(mouthSmile)) + 0.3·avg(d(cheekSquint))
frown_raw     = 1.2·(0.6·avg(d(browDown)) + 0.25·avg(d(mouthFrown)) + 0.15·avg(d(mouthPress)))
surprised_raw = 0.35·d(browInnerUp) + 0.25·avg(d(browOuterUp)) + 0.25·avg(d(eyeWide)) + 0.15·d(jawOpen)
tired_raw     = 0.5·clip(perclos/0.15) + 0.3·avg(d(eyeSquint)) + 0.2·yawn      # yawn = jawOpen>0.6 sustained ≥1.5 s (decays over 10 s)
neutral_raw   = max(0, 1 − max(happy_raw, frown_raw, surprised_raw, tired_raw))
scores        = raw / Σ raw      (EMA, τ = 0.5 s, then renormalised)
```

- VIS-21 `expression.scores` holds exactly these five keys, rounded to 2 dp, summing to 1.0 ± 0.01.
- VIS-22 `dominant` = argmax of the scores, with hysteresis: a new label must win by ≥0.05 for ≥0.7 s.
- VIS-23 The weights live in one table in `expression.py` and are tuned against labelled fixture clips. Formulas are allowed to change, but keys are not.

## 6. Blink rate & PERCLOS

- VIS-24 Eye openness: EAR from the 6-point eye landmarks (left `33,160,158,133,153,144`; right `362,385,387,263,373,380`), `EAR = (|p2−p6| + |p3−p5|) / (2·|p1−p4|)`, averaged over both eyes. `EAR_open` = the 90th percentile of EAR over the last 60 s of present frames. Closure is `c = clip(1 − EAR/EAR_open)`, fused as `c' = 0.5·c + 0.5·avg(eyeBlink)`.
- VIS-25 Blink detector: hysteresis close at `c' > 0.55`, open at `c' < 0.35`. A closure lasting 50-500 ms counts as a blink. Longer closures count toward PERCLOS but not toward blinks.
- VIS-26 `blink_rate_per_min` = blinks in the trailing 60 s, scaled by `60/present_seconds_in_window`. It is `null` until ≥30 s of face time has accumulated. Frames with |head yaw| > 30° are excluded.
- VIS-27 `perclos` (P80) = the fraction of present frames in the trailing 60 s where `c' ≥ 0.8`, as a value in [0,1].

## 7. rPPG heart rate (POS)

- VIS-28 **ROIs** come from landmark polygons: forehead (between the brows and 60% of the way up to the hairline estimate) plus both cheeks (below the eyes, beside the nose). Each ROI is masked to skin pixels (YCrCb thresholds), and the mean R,G,B across all ROI pixels gives one RGB sample per frame.
- VIS-29 **Resampling.** Samples are timestamped and linearly resampled to a uniform 30 Hz grid, because webcam fps jitters.
- VIS-30 **POS** (Wang et al., 2017). Over sliding windows of `l = 1.6 s`: `Cn = C / mean(C)` (per channel), `S = [[0,1,−1],[−2,1,1]]·Cn`, `h = S1 + (σ(S1)/σ(S2))·S2`, then zero-mean `h` and overlap-add it into the pulse signal `H`.
- VIS-31 **Filtering.** Detrend, then a 3rd-order Butterworth bandpass at **0.7-3.5 Hz** (42-210 bpm), applied zero-phase (`filtfilt`).
- VIS-32 **Estimate.** Over the trailing `RPPG_WINDOW_S` (default 15 s, allowed 10-20 s), take a Welch PSD with zero-padding to ≤0.5 bpm resolution. HR = 60 × peak frequency. Recomputed at 1 Hz.
- VIS-33 **Confidence.** `SNR_dB = 10·log10(P_signal / P_rest)`, where `P_signal` = power within ±0.1 Hz of the peak and of its first harmonic, and `P_rest` = all other in-band power (de Haan & Jeanne, 2013). `hr_confidence = clip((SNR_dB + 3) / 9)`.
- VIS-34 **Gating.** Samples are only appended while `stable` (VIS-19). Any instability, look-away or face loss clears the buffer. An estimate needs ≥10 s of contiguous stable data. Servo motion causes large artifacts, so this rule must not be relaxed.
- VIS-35 **Output.** `heart_rate_bpm` is the median of the last 5 estimates whose confidence is ≥`RPPG_MIN_CONF` (0.3). Jumps >15 bpm between consecutive reported values are only accepted when confidence is ≥0.6. Otherwise both fields are `null` (the last value is never held for more than 10 s).
- VIS-36 Best effort: try to lock auto-exposure and white balance (`CAMERA_LOCK_EXPOSURE`). Many macOS/UVC drivers ignore this, so report the result in logs.

## 8. Stress score

Features are computed on the primary face at ≥5 Hz and averaged over 10 s:

| key | feature x | driver label | weight |
|---|---|---|---|
| brow | avg(browDown) + 0.5·browInnerUp | "brow furrow" | 0.30 |
| hr | heart_rate_bpm (only when hr_confidence ≥ 0.5) | "elevated heart rate" | 0.25 |
| lips | avg(mouthPress) + 0.5·avg(mouthRollLower) | "lip tension" | 0.15 |
| blink | blink_rate_per_min | "rapid blinking" | 0.10 |
| motion | std of head yaw/pitch over 30 s | "restlessness" | 0.10 |
| frown | expression.scores.frown | "frowning" | 0.10 |

- VIS-37 **Baseline.** During the first `STRESS_CALIB_MIN` (default 10) minutes of present time, record mean μᵢ and std σᵢ per feature, plus the resting blendshapes `r` (§5). Floor each σ (`σᵢ ≥ 0.1·|μᵢ|` and a per-feature absolute floor). Save to `BASELINE_PATH` as numbers only. Until calibration finishes, use the population priors in `stress.py`.
- VIS-38 **Composite.** `zᵢ = (xᵢ − μᵢ)/σᵢ` and `fᵢ = clip(zᵢ/3, 0, 1)` (one-sided). `raw = Σ wᵢfᵢ / Σ wᵢ` over the features available now, so missing features renormalise the weights. `score = round(100 · EMA(raw, τ = STRESS_EMA_S = 60 s))`, giving an integer 0-100.
- VIS-39 `level` follows Contract 1 exactly: low <35, moderate 35-59, elevated 60-79, high ≥80. The `stress_level {from,to,score}` event fires only after the new level has held for ≥10 s.
- VIS-40 `drivers` = labels of the features with `fᵢ ≥ 0.4`, sorted by `wᵢfᵢ` descending, at most 3.
- VIS-41 `minutes_elevated` = minutes in the current elevated run (score ≥60). The run ends after the score stays <50 for ≥2 min. Absences shorter than 5 min pause the count rather than resetting it.
- VIS-42 With no face, `stress` stays at its last value for 10 s and then becomes `null` (fields `null`, `drivers: []`). The baseline adapts slowly: μ uses an EMA with a 7-day half-life, updated only while `level == low`.

## 9. Config (env / `.env`, committed as `.env.example`)

| Var | Default | Notes |
|---|---|---|
| `VISION_HOST` / `VISION_PORT` | `127.0.0.1` / `8100` | `0.0.0.0` in deploy |
| `CAMERA_SOURCE` | `device` | `device`, `file:<path>` (loops), `synthetic` |
| `CAMERA_INDEX` | `0` | |
| `CAMERA_WIDTH`/`HEIGHT`/`FPS` | `640`/`480`/`30` | |
| `CAMERA_HFOV_DEG` | `60` | used for pixel→degree conversion |
| `CAMERA_LOCK_EXPOSURE` | `true` | best effort |
| `SERIAL_PORT` | empty | empty = no servo. e.g. `/dev/cu.usbmodem1101`, `/dev/ttyACM0` |
| `SERIAL_BAUD` | `115200` | |
| `SERVO_MIN_DEG`/`MAX`/`CENTER` | `10`/`170`/`90` | must agree with the firmware clamps |
| `SERVO_INVERT` | `false` | |
| `PID_KP`/`KI`/`KD` | `0.35`/`0`/`0.05` | |
| `TRACK_DEADBAND_DEG`, `TRACK_MAX_DEG_PER_S` | `3`, `90` | |
| `SERIAL_MIN_DELTA_DEG`, `SERIAL_MAX_HZ` | `1.0`, `20` | |
| `LOST_HOLD_S`, `SEARCH_TIMEOUT_S`, `PRESENCE_TIMEOUT_S` | `1.5`, `20`, `5` | |
| `MAX_FACES` | `3` | |
| `MODEL_PATH` | `~/.cache/oculus/face_landmarker.task` | |
| `RPPG_WINDOW_S`, `RPPG_MIN_CONF`, `RPPG_SETTLE_S` | `15`, `0.3`, `2` | |
| `STRESS_CALIB_MIN`, `STRESS_EMA_S` | `10`, `60` | |
| `BASELINE_PATH` | `~/.oculus/baseline.json` | |
| `SAVE_FRAMES` | `false` | debug only. Writes to `DEBUG_DIR` |
| `SNAPSHOT_ENABLED` | `true` | |
| `LOG_LEVEL` | `INFO` | |

- VIS-43 No OS-specific defaults. The service logs the list of available serial ports when `SERIAL_PORT` is missing or invalid.

## 10. HTTP API & SSE (Contract 1/2)

- VIS-44 `GET /state` returns `UserState` exactly as in Contract 1. `ts` is UTC ISO-8601 with ms and a `Z` suffix. Unknown fields are `null`, never omitted.
- VIS-45 `GET /snapshot.jpg` returns the latest in-memory frame, JPEG quality 80, long edge ≤1024 px. It returns 503 when there is no camera, when `SNAPSHOT_ENABLED=false`, or in look-away/privacy mode. Sends `Cache-Control: no-store`.
- VIS-46 `POST /servo` follows VIS-20. `GET /health` returns `{"ok": true, "camera": bool, "serial": bool}`, where `camera` = a frame arrived within the last 2 s and `serial` = the port is open and the last ping was answered within 5 s.
- VIS-47 `GET /events` uses SSE (`text/event-stream`). `event:` is one of `state` (1 Hz), `presence`, `stress_level`, `person_entered`, and `data:` is JSON. On connect it sends the current `state` immediately. A `: keepalive` comment goes out every 15 s. Each client gets a bounded queue (100 messages) that drops the oldest when full, so a slow consumer never blocks the pipeline.
- VIS-48 Binding to a non-loopback interface requires nothing extra in v1 (access is protected by Tailscale/LAN). Auth is out of scope.

## 11. Performance budget

- VIS-49 On an M-series MacBook (CPU only), at 640×480: end-to-end ≥20 fps (target 30). Landmarker ≤25 ms/frame p95. Capture→serial-write latency ≤80 ms p95. Total CPU ≤150% of one core. rPPG and stress run at 1 Hz, ≤5 ms each.
- VIS-50 A `/metrics`-style log line every 30 s reports fps, inference ms p50/p95, dropped frames, and serial messages/s.
- VIS-51 Legion: CPU is enough. MediaPipe's Python GPU delegate is not reliably supported on Linux, so the GPU is kept for the LLM/VLM work.

## 12. Privacy

- VIS-52 No frames or landmarks are written to disk by default. Frames exist only in memory (the latest-frame slot, plus a snapshot buffer). `SAVE_FRAMES=true` is an explicit debug opt-in and logs a WARNING at startup.
- VIS-53 Persisted data is limited to the numeric baseline (`BASELINE_PATH`). The SSE/state payloads contain no images.
- VIS-54 Look-away mode turns the servo away and disables snapshots, rPPG and expressions until `track` is sent.

## 13. Testing strategy (pytest, `uv run pytest`)

- VIS-55 **Mocks.** `SyntheticCamera` (generated frames plus an injectable clock), `VideoFileCamera` (fixture clips, with deterministic timestamps from the frame index), `FakeServoDevice` (02 §8). The landmarker sits behind an interface, so feature tests can feed recorded landmark and blendshape JSON without running MediaPipe.
- VIS-56 **rPPG synthetic.** (a) An RGB trace with a 1.2 Hz pulse (amplitude 0.3% on G, 0.1% on R/B), Gaussian noise and a slow illumination drift, sampled with ±5 ms jitter, must give 72 ± 2 bpm with confidence ≥0.6. (b) Pure noise must give `null`, or confidence <0.3. (c) A 0.9 Hz and a 2.5 Hz pulse must give 54 ± 2 and 150 ± 3 bpm. (d) Frames rendered with a pulsing skin patch, run through the full ROI pipeline, must give 72 ± 3 bpm.
- VIS-57 **Tracking simulation.** A plant model (face at world angle θ_f, camera = servo angle, 1-frame latency, firmware easing) must, after a step of 25°, settle within the deadband in ≤1.5 s, overshoot by ≤5°, show no sustained oscillation, and send ≤30 serial messages. A stationary face must produce zero `A` messages after settling, with only heartbeats.
- VIS-58 **Unit tests.** Expression formulas on hand-made blendshape dicts (each class wins on its prototype). Blink and PERCLOS on synthetic `c'` series (15 blinks/min gives 15 ± 1). Stress baseline, EMA, level boundaries (34/35/59/60/79/80), drivers, and `minutes_elevated` with a fake clock. Presence debouncing and the event sequence.
- VIS-59 **API.** FastAPI `TestClient` with a stub pipeline. The `/state` schema is validated against the shared JSON schema. SSE delivers `state` within 1.5 s and a `presence` event on a toggle. `/servo` maps to the expected serial lines. No camera means `/snapshot.jpg` returns 503 and `/health.camera=false`.
- VIS-60 **Recorded fixtures** (opt-in, `@pytest.mark.video`, stored outside git or in LFS, recorded with consent): clips with golden JSON ranges for expression/presence, and HR clips with a smartwatch CSV ground truth.

## 14. Acceptance criteria

- AC-1 (v1) `uv run oculus-vision` starts on macOS and Ubuntu. `/health` responds within 3 s of start, even with no camera or serial.
- AC-2 (v1) The servo follows a user walking across the frame without visible jitter. When the user sits still, ≤1 serial `A` message per 5 s.
- AC-3 (v1) After the user leaves: hold, then search, then recentre within `LOST_HOLD_S + SEARCH_TIMEOUT_S + 2 s`. Presence events fire once per transition.
- AC-4 (v1) `/state` validates against Contract 1, and SSE `state` arrives at 1 Hz ± 0.2. 20+ fps on the dev MacBook.
- AC-5 (v2) In good frontal light, sitting still, HR is within ±5 bpm of a smartwatch for ≥80% of reported samples over 10 minutes. When not stable, HR is `null`.
- AC-6 (v2) Blink rate is within ±3/min of a manual count over 2 min. The stress score rises ≥15 points during a deliberate brow-furrow/lip-press task versus rest, after calibration.
- AC-7 No image file appears on disk after a 1 h run with default config.

## 15. Milestones

- **v1: tracking + state.** VIS-1…27, 43-55, 57-59. Covers capture, landmarker, presence, PID/state machine, ServoLink, expressions, blink/PERCLOS, API/SSE. Vitals and stress fields are `null`.
- **v2: vitals + stress.** VIS-28…42, 56, 60. Covers POS rPPG with gating, calibration/baseline, the stress composite and events, and smartwatch validation.

## 16. Proposed contract changes (for 00-overview.md)

1. **`expression.dominant` value set.** The Contract 1 example uses `"focused"`, which is not one of the five score keys. Proposal: `dominant ∈ {neutral, happy, frown, surprised, tired}`, and fix the example. If "focused" is wanted, add a separate `attention` field later.
2. **`POST /servo` errors.** Add `422` for an invalid body and `503` when serial is unavailable. Today the contract says only 204. Also clarify `angle` semantics: used with `center` (go to that absolute angle) and `look_away` (direction). Optionally add an explicit `"goto"` cmd and a `"tilt"` field for the tilt extension (02 §6).
3. **Calibration status (optional).** Add `stress.calibrated: bool`, plus `POST /calibrate` to restart the baseline. Without them, consumers cannot tell population-prior scores from personal ones.
4. **`/snapshot.jpg` 503** should also cover privacy/look-away mode and `SNAPSHOT_ENABLED=false`, not only "no camera".
