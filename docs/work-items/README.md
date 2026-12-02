# Work items (wave 1)

Scope and review: architect (Opus). Implementation: dev agents (Sonnet), one branch each.

| WI | Branch | Owns | Depends on | Spec |
|---|---|---|---|---|
| WI-1 | feat/vision-core | services/vision (everything except vitals/, servo_link.py, models.py, servo.py) | contracts on main | 01 (v1: VIS tracking, expressions, presence, API) |
| WI-2 | feat/servo-firmware | firmware/servo_uno/**, services/vision/src/oculus_vision/servo_link.py, services/vision/tests/test_servo_link.py, services/vision/tools/fake_uno.py | servo.py Protocol | 02 |
| WI-3 | feat/vitals | services/vision/src/oculus_vision/vitals/**, services/vision/tests/vitals/** | models.py | 01 (v2: rPPG, blink/PERCLOS, stress) |
| WI-4 | feat/nudge | services/nudge/** | Contracts 1-3 | 05 (NDG) |
| WI-5 | feat/dashboard-memory | services/dashboard/** | Contracts 1, 3, 5 | 05 (MEM, DSH) |

Blocked until inputs arrive: WI-6 Friday integration (needs the user's repo), WI-7 reconcile firmware with the user's existing sketch.

Merge order: WI-2 -> WI-1 -> WI-3 -> integration (wire ServoLink + vitals into the pipeline) -> WI-4 -> WI-5.

## Interfaces fixed up front (so the branches don't collide)
- `oculus_vision.models` (UserState etc.) and `oculus_vision.servo.Servo` Protocol already exist on main.
- WI-3 exposes pure, frame-free classes that WI-1's pipeline will call after the merge:
    - `vitals.rppg.RppgEstimator(fps_hint: float)`
        - `.push(t: float, rgb_mean: tuple[float, float, float], stable: bool) -> None`
        - `.estimate() -> tuple[float | None, float]` (bpm, confidence 0..1)
    - `vitals.blink.BlinkTracker()`
        - `.push(t: float, blink_left: float, blink_right: float) -> None`
        - `.blink_rate_per_min() -> float | None`
        - `.perclos() -> float | None`
    - `vitals.stress.StressModel(baseline_minutes: float = 10)`
        - `.update(t: float, features: StressFeatures) -> Stress` (Stress from models.py)
    - `vitals.roi.roi_means(frame_bgr: np.ndarray, landmarks_px: np.ndarray) -> tuple[float, float, float] | None` (forehead + cheeks)
- WI-1's pipeline must leave clear hook points (e.g. a `VitalsHook` Protocol / no-op) where those get plugged in.
