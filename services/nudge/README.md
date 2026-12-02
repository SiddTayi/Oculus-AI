# oculus-nudge

Decides when Echo should speak proactively. Consumes vision state/events over SSE
(`VISION_URL/events`), evaluates YAML rules (`rules.yaml`), applies a governor (quiet hours,
focus/off modes, snooze, hourly cap, daily/monthly budget with a reserve for `high` priority),
and sends approved nudges to alexa-bridge `POST /announce`. Degrades instead of crashing when
vision or the bridge is down.

## Run

    cd services/nudge
    cp .env.example .env
    uv run oculus-nudge          # serves on NUDGE_HOST:NUDGE_PORT (default 127.0.0.1:8300)

## Test

    uv run pytest -q             # no network, camera or API keys needed

## Config

See `.env.example` (pydantic-settings, env or `.env`). Rules live in `rules.yaml`
(`NUDGE_RULES_PATH`): default rules `stress_break`, `stand_up`, `sleep`, `welcome_back`,
`second_person` (disabled). Invalid rule files on reload are rejected and the old rules kept.
State (mode, snooze, counters) persists in SQLite at `NUDGE_STATE_DB` (git-ignored).

## HTTP API

| Route | Purpose |
|---|---|
| `GET /health` | liveness; reports vision/bridge connectivity |
| `GET /status` | mode, snooze, budget, recent decisions |
| `POST /mode` | set mode (normal / focus / off) |
| `POST /snooze`, `DELETE /snooze` | snooze or clear |
| `POST /ack` | acknowledge a nudge (by id or latest) |
| `GET /rules`, `POST /rules/reload` | list / hot-reload rules |
| `POST /rules/{id}/test` | dry-run (or live) a rule |
| `GET /events` | SSE stream of nudge decisions |
