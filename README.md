# Oculus-AI

> **Start here:** [docs/STATUS.md](docs/STATUS.md) (status, blockers, work items) · [docs/SETUP.md](docs/SETUP.md) (multi-machine setup) · [AGENTS.md](AGENTS.md) (rules for humans + AI assistants)

Oculus-AI gives an Amazon Echo AI and eyes. A webcam on a small pan servo follows you around the desk. Local vision
reads your face to estimate expression, heart rate, blinking and a stress score. An Alexa skill lets you ask the Echo
"how stressed am I?" or "what am I holding?", and a nudge engine makes the Echo speak up when you've been tense or
at the desk too long. A dashboard shows it all. Everything runs on your own machine; one service owns the camera, and
privacy mode stops analysis and snapshots.

> Not medical. Heart rate and stress are webcam *estimates* that depend on light, motion and skin tone.

## Architecture

```
                 Amazon Echo <── "Alexa, ask Oculus ..." ──> Alexa cloud
                     ^                                          | HTTPS (cloudflared tunnel)
        Voice Monkey |  announce                                v
                     |                              +------------------------+
              +------+----------+  /state, /snapshot |  alexa-bridge  :8200   |
              |  nudge   :8300  |<------------------>|  /alexa /announce /ask |
              |  rules + budget |   /announce        +-----------^------------+
              +-------^---------+                                | /state /snapshot.jpg
                      | /state, /events (SSE)                    |
                      |                    +---------------------+-----------+        +---------------+
 +----------------+   +------------------->|            vision :8100          |  USB   |  Arduino Uno  |
 | dashboard :8400|  /state /events /mode  | camera > MediaPipe face > state  |<------>| servo_uno     |
 | HTMX + memory  |<---------------------->| tracking, rPPG, blink, stress    | serial | pan servo     |
 +----------------+  /servo /calibrate     +------------------^---------------+        +---------------+
                                                              |
                                                           webcam
```

## Services

| Service | Port | Path | Role |
|---|---|---|---|
| vision | 8100 | `services/vision` | Camera, face landmarks, expression, tracking, presence, vitals, stress, servo driver. Owns the camera. |
| alexa-bridge | 8200 | `services/alexa-bridge` | Alexa skill endpoint (`/alexa`), `/announce` (Voice Monkey), `/ask` (LLM with vision). |
| nudge | 8300 | `services/nudge` | Rules engine: reads vision state, decides when to speak, goes through alexa-bridge. |
| dashboard | 8400 | `services/dashboard` | Live state, controls, nudge log and memory timeline. |
| servo firmware | n/a | `firmware/servo_uno` | Arduino sketch: easing, limits, watchdog, serial protocol. |

Each service is its own `uv` project with its own README, `.env.example` and tests.

## Quickstart

Requirements: Python 3.12 and [uv](https://docs.astral.sh/uv/). A webcam is optional (a mock camera is the default).

```bash
for s in vision alexa-bridge nudge dashboard; do (cd services/$s && uv sync); done
python3 scripts/dev.py            # mock camera, no servo; starts all four and waits for /health
# open http://localhost:8400
```

`scripts/dev.py` (stdlib only):
- `--camera 0` uses a real webcam (the first run downloads the MediaPipe model); `--servo serial` enables the servo.
- `--tunnel` also runs `cloudflared tunnel --url http://localhost:8200` and prints the public `/alexa` URL.
- Each service's own `.env` is respected. The runner only fills in what isn't set (service URLs, `CAMERA_SOURCE`,
  `VISION_MOCK=false`) and says so when your `.env` disagrees. `--override-env` makes the runner win.
- Ctrl-C stops all children.

End-to-end check (mock camera; proves alexa-bridge reads real vision state, then stops everything):
`python3 scripts/smoke_test.py`.

Vitals and stress run by default in vision (`VITALS=on|off`). Heart rate needs about 10 s of a still, well-lit, locked
face at least 120 px wide. The stress baseline learns for 10 minutes; `POST /calibrate` restarts it and
`GET /stress/history?minutes=N` returns per-minute points.

## Connect the Echo

You need an Alexa developer skill, an LLM key, Voice Monkey for announcements, and a public HTTPS tunnel
(`python3 scripts/dev.py --tunnel`). Step by step: [services/alexa-bridge/README.md](services/alexa-bridge/README.md).

## Hardware

A camera on an Arduino Uno driving a pan servo over USB serial. Wiring, flashing and the protocol:
[firmware/servo_uno/README.md](firmware/servo_uno/README.md). Set `SERVO=serial` in `services/vision/.env`
(`SERIAL_PORT` is auto-detected when empty). Vision reconnects in the background if the board is unplugged.

## Repo layout

```
services/vision        :8100  camera, face, tracking, vitals/, vitals_hook.py, servo_link.py
services/alexa-bridge  :8200  Alexa skill, announce, LLM brain
services/nudge         :8300  rules engine and governor
services/dashboard     :8400  HTMX UI and memory store
firmware/servo_uno            Arduino sketch + host C++ tests (make -C firmware/servo_uno/test test)
scripts/                      dev.py (run everything), smoke_test.py (end-to-end check)
docs/specs                    contracts and specs (start with 00-overview.md)
docs/work-items               work-item table and branch plan
```

## Branch workflow

`main` holds merged, reviewed code only. Each work item has its own branch and git worktree under
`../Oculus-AI-wt/<branch>`; commit there with conventional messages and never commit to `main` directly.
Rules for contributors and agents: [AGENTS.md](AGENTS.md). Contracts (`UserState`, the servo protocol) change
only through the architect (`docs/specs/00-overview.md`).

## Status and roadmap

- Merged: vision (tracking, expressions, presence), servo firmware and driver, vitals and stress, alexa-bridge,
  nudge, dashboard. The integration branch wires them together: real vitals hook, ServoLink, `/calibrate`,
  `/stress/history`, dev runner, smoke test.
- Pending: Friday integration (needs the user's repo), reconciling the firmware with the user's existing sketch,
  optional LiveKit camera publish and `/stream.mjpg`.
- Not yet verified on hardware: webcam heart-rate accuracy and the physical servo loop (tests use fakes).
