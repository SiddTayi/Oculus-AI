# vitals (frame-free signal processing)

**These are estimates, not medical-grade measurements.** Webcam heart rate, blink metrics and stress are sensitive to
lighting, motion, skin tone and camera auto-exposure. Present them as "tension signals", never a diagnosis.

| Module | API |
|---|---|
| `roi.py` | `roi_means(frame_bgr, landmarks_px) -> (R,G,B) \| None` (landmark indices documented in the module) |
| `rppg.py` | `RppgEstimator(fps_hint).push(t, rgb, stable)`, `.estimate() -> (bpm \| None, conf)` |
| `blink.py` | `BlinkTracker().push(t, left, right)`, `.blink_rate_per_min()`, `.perclos()` |
| `stress.py` | `StressModel(baseline_minutes=10).update(t, StressFeatures) -> models.Stress` |

Behaviour: rPPG clears on any `stable=False` sample or >0.5 s gap and needs 10 s of contiguous data; blink/PERCLOS
return `None` until 30 s of face time; stress uses population priors (`calibrated=False`) until `baseline_minutes` of
present time (gaps >10 s are not counted), then median/MAD per-user baseline.

Benchmark (M-series, `pytest -s tests/vitals/test_rppg.py::test_benchmark_cheap_enough_for_30fps`):
`push` ~0.0003 ms, `estimate` ~1 ms (15 s window), vs a 33 ms frame budget. `estimate` caches for 0.5 s of data time.
