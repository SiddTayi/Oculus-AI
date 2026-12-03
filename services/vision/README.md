# oculus-vision (port 8100)

Camera, face tracking (pan servo), expressions, presence/session, and the `UserState` API
(Contracts 1 and 2 in `docs/specs/00-overview.md`). v1: vitals and stress fields are `null`
until the vitals work item is merged (plug-in point: `pipeline.VitalsHook`).

## Run

```bash
uv sync
CAMERA_SOURCE=mock uv run oculus-vision                 # synthetic frames + synthetic face, no hardware
CAMERA_SOURCE=0 uv run oculus-vision                    # webcam index 0
CAMERA_SOURCE=/path/to/clip.mp4 uv run oculus-vision    # video file or URL, loops
uv run oculus-vision --preview                          # + debug window (cv2.imshow, q/Esc closes)
```

- macOS asks for camera permission for the terminal app (System Settings > Privacy & Security > Camera).
  If denied, the service still starts: `/health` shows `camera:false` and `/snapshot.jpg` is 503.
- The MediaPipe model (`face_landmarker.task`) downloads on first use into `services/vision/models/` (gitignored).
  Offline, detection stays off and retries every 30 s; the API stays up.
- With `CAMERA_SOURCE=mock` a fake face sweeps the frame, so tracking/presence/SSE can be demoed. The servo is
  open-loop there (the camera doesn't move), so the angle will drift to its limit.

```bash
curl localhost:8100/health
curl localhost:8100/state
curl -o snap.jpg localhost:8100/snapshot.jpg
curl -N localhost:8100/events
curl -X POST localhost:8100/servo -H 'content-type: application/json' -d '{"cmd":"goto","angle":100}'
curl -X POST localhost:8100/mode  -H 'content-type: application/json' -d '{"mode":"privacy"}'
```

## API
`GET /state`, `GET /snapshot.jpg` (JPEG q80, long edge <= 1024; 503 with no frame, privacy, look-away or
`SNAPSHOT_ENABLED=false`), `POST /servo` (204; 422 bad body or `goto` without angle; 503 only when `SERVO=serial` and
the servo is down), `POST /mode`, `GET /events` (SSE: `state` 1 Hz, `presence`, `person_entered`, `stress_level`,
`mode`), `GET /health`.

## Config (env or `.env`, see `.env.example`)

| Var | Default | Notes |
|---|---|---|
| `HOST` / `PORT` | `0.0.0.0` / `8100` | |
| `CAMERA_SOURCE` | `0` | index, video path/URL (loops), or `mock` |
| `FRAME_WIDTH` / `FRAME_HEIGHT` / `CAMERA_FPS` | `640` / `480` / `30` | |
| `CAMERA_HFOV_DEG` | `60` | pixel to degree conversion |
| `SERVO` | `none` | `none` or `serial`. `serial` loads `oculus_vision.servo_link.ServoLink(SERIAL_PORT, SERIAL_BAUD)`; falls back to NullServo with a warning if missing or it fails to open |
| `SERIAL_PORT` / `SERIAL_BAUD` | empty / `115200` | |
| `SERVO_MIN_DEG` / `SERVO_MAX_DEG` / `SERVO_CENTER_DEG` | `45` / `135` / `90` | |
| `SERVO_INVERT` | `false` | flips the tracking direction |
| `TRACK_KP` | `0.35` | degrees of correction per degree of error, per frame |
| `TRACK_DEADBAND_DEG` | `3` | no movement inside it |
| `TRACK_MAX_DEG_PER_S` | `90` | rate limit |
| `SERIAL_MIN_DELTA_DEG` | `1.0` | min change before `set_target` |
| `DASHBOARD_URL` | empty | dashboard memory API used to backfill `GET /stress/history` after a restart; empty or down = in-memory only (`dev.py` sets it) |
| `RECENTER_AFTER_S` | `20` | face lost this long: recenter once. `0` disables |
| `MAX_FACES` | `3` | |
| `MODEL_PATH` | `models/face_landmarker.task` | |
| `ABSENT_GRACE_S` / `BREAK_MIN_S` / `SESSION_GAP_MIN` | `2` / `300` / `30` | presence debounce, break length, session gap |
| `SNAPSHOT_ENABLED` | `true` | |
| `SAVE_FRAMES` / `DEBUG_DIR` | `false` / `debug_frames` | debug only: writes <= 1 jpg/s; logs a WARNING |
| `LOG_LEVEL` | `INFO` | |

## Test
`uv run pytest -q` runs with no camera, network or Arduino. `-m network` runs the real MediaPipe download test.

## Layout
`config` / `capture` (FrameSource: OpenCV, file loop, Mock) / `face` (FaceDetector Protocol, MediaPipe, Mock) /
`expression` (formulas documented in the docstring) / `tracking` (controller + modes) / `presence` /
`pipeline` (loop, VitalsHook, EventBus) / `api` / `main`.
