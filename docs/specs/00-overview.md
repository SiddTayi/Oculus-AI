# Oculus-AI: System Overview & Shared Contracts

Develop on macOS and deploy later to the Lenovo Legion (clone the repo and run it there). Every service must:
- run with `uv run ...` on macOS and Linux, with no OS-specific paths (serial port, camera index and so on come from env)
- read config from environment variables / a `.env` file (see `.env.example` in each service)
- keep working when another service is down (degrade, don't crash)

## Services

| # | Service | Dir | Port | Spec |
|---|---|---|---|---|
| 1 | vision: camera, face tracking, expressions, vitals, stress | `services/vision` | 8100 | 01-vision.md |
| 2 | servo firmware: Arduino Uno pan servo | `firmware/servo_uno` | serial | 02-servo-firmware.md |
| 3 | friday: LiveKit voice agent (existing repo, extended) | `services/friday` | n/a (LiveKit worker) | 03-friday.md |
| 4 | alexa-bridge: Alexa skill endpoint + Echo announcements | `services/alexa-bridge` | 8200 | 04-alexa-bridge.md |
| 5 | nudge: proactive rules engine | `services/nudge` | 8300 | 05-nudge-memory-dashboard.md |
| 6 | dashboard + memory | `services/dashboard` | 8400 | 05-nudge-memory-dashboard.md |

## Contract 1: Vision HTTP API (owned by vision; consumed by everyone)

`GET http://VISION_URL/state` returns `UserState` JSON:

```json
{
  "ts": "2026-12-01T20:15:03.120Z",
  "present": true,
  "faces": 1,
  "tracking": {"locked": true, "servo_angle": 97.0},
  "mode": "normal",
  "expression": {"dominant": "frown", "scores": {"neutral": 0.41, "happy": 0.05, "frown": 0.32, "surprised": 0.01, "tired": 0.21}},
  "vitals": {"heart_rate_bpm": 84.0, "hr_confidence": 0.7, "blink_rate_per_min": 11.0, "perclos": 0.08},
  "stress": {"score": 62, "level": "elevated", "calibrated": true, "drivers": ["brow furrow", "elevated heart rate"], "minutes_elevated": 18},
  "session": {"present_minutes": 74, "minutes_since_break": 74}
}
```
- `level` is one of `low` (<35), `moderate` (35-59), `elevated` (60-79), `high` (>=80).
- Any field can be `null` when it is unknown (no face, low confidence).

`GET /snapshot.jpg` returns the latest frame as JPEG (max 1024px on the long edge), or 503 if there is no camera.
`POST /servo` with `{"cmd": "center"|"nod"|"shake"|"look_away"|"track", "angle": optional float}` returns 204.
`GET /health` returns `{"ok": true, "camera": bool, "serial": bool}`.

## Contract 2: Event stream

`GET /events` (Server-Sent Events) on the vision service. Event types:
- `state` (1 Hz, the UserState payload)
- `presence` `{present: bool}` when presence changes
- `stress_level` `{from, to, score}` when the level changes
- `person_entered` `{faces: int}` when the face count goes up

Consumers: nudge, dashboard, friday.

## Contract 3: Announce

Anything that needs the Echo to speak calls alexa-bridge:
`POST http://ALEXA_BRIDGE_URL/announce` with `{"text": "...", "priority": "low"|"normal"|"high"}` returns 202.
alexa-bridge owns rate limiting, quiet hours, and the Voice Monkey integration.

## Contract 4: Brain

`POST http://ALEXA_BRIDGE_URL/ask` with `{"text": "...", "with_image": bool}` returns `{"answer": "..."}`.
alexa-bridge hosts the shared "brain" for now (an LLM with vision state and an optional snapshot). Friday can call it, or embed the same `brain` module.

## Contract changes accepted (v1, from spec reviews)

Vision (01, 03):
- `expression.dominant` is limited to {neutral, happy, frown, surprised, tired}. "focused" may come back later as a separate `attention` field.
- `stress.calibrated` (bool), plus `POST /calibrate` to restart the baseline.
- `mode`: `POST /mode {"mode": "normal"|"focus"|"privacy"}`. `state.mode` and a `mode` SSE event carry it. Privacy pauses the LiveKit video, and `/snapshot.jpg` returns 503.
- `POST /servo`: 422 on a bad body, 503 if serial is down. Optional `"goto"` cmd and `tilt`.
- `GET /stress/history?minutes=N` returns one point per minute, kept for at least 4 h.
- Vision optionally publishes its camera to LiveKit as participant `vision-cam`, track `camera`, and stays the only owner of the camera.
- Optional: `GET /stream.mjpg` for the dashboard.

alexa-bridge (03, 05):
- `/announce` body adds optional `source` (e.g. "nudge", "friday") and `dedupe_key`. Responses: 202 `{sent: true}`, 429 `{sent: false, reason}` (rate-limited, quiet hours, duplicate), 503 (not configured or upstream failure).
- Quiet hours are enforced in the bridge, and high priority bypasses them. Nudge reads `GET /quota` for the bridge's quiet-hours window and Voice Monkey usage.
- `POST /friday/start`, `POST /friday/stop` (Friday session dispatch; target for Alexa triggers and the dashboard). Not built yet.
- **Proposed in WI-16 (additive):** Contract 4 `/ask` accepts an optional `session_id` and returns `{"answer", "source": "friday"|"brain", "session_id"}`. Old clients that only read `answer` are unaffected.

Contract 5, memory API, and Contract 6, nudge control API, are defined in `05-nudge-memory-dashboard.md`.

## Build order
1. alexa-bridge (the riskiest integration). Prove the Echo round trip first, with mocked vision.
2. vision v1 (tracking + state API), then the servo firmware protocol
3. vitals + stress
4. Friday integration (needs the user's repo)
5. nudge, then memory/dashboard
