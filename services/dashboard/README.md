# oculus-dashboard

Memory timeline (SQLite) + local web dashboard on port **8400**. Spec: `docs/specs/05-nudge-memory-dashboard.md` (parts B and C).

## Run
```bash
cp .env.example .env     # adjust upstream URLs if needed
uv run oculus-dashboard  # http://localhost:8400
uv run pytest -q
```
Data lives in `MEMORY_DB_PATH` (SQLite, WAL; created on first start). Only per-minute aggregates, nudges and conversation
*summaries* are stored; never frames, audio or transcripts.

## What it does
- **Ingest**: subscribes to vision `/events` (SSE), reconnects with backoff, polls `/state` while disconnected, and writes one
  `minute_agg` row per closed minute. Outages of 2+ minutes are recorded as `gap` events.
- **Retention** (at startup and nightly at `MEMORY_DAY_START`+5min): minutes older than 30 days roll up to `hour_agg`;
  everything older than 365 days is deleted; weekly `VACUUM`.
- **Page** (`/`): live preview (proxied `/snapshot.jpg`, ~1/s), state cards, today's stress chart, nudge log, controls
  (mode, servo, snooze, test announcement). Every upstream failure shows an "offline" badge; the page never 500s.
- **Access control**: only loopback / RFC1918 / Tailscale (`DASHBOARD_ALLOWED_CIDRS`) clients; others get 403. Optional
  `DASHBOARD_TOKEN`. Control POSTs must be same-origin (HTMX) requests. `X-Forwarded-For` is ignored; don't put it behind a
  public reverse proxy.
- Assets (htmx, uPlot) are vendored in `static/` (see `static/VENDOR.md`); no external requests.

## Memory API (Contract 5, `/api/memory`)
| Route | Notes |
|---|---|
| `GET /stress?day=` | `{avg, max, minutes_by_level, coverage_min, expected_min}` |
| `GET /peaks?day=&n=&min_score=` | top stress runs with start/end/peak/drivers_mode |
| `GET /timeline?day=&res=minute\|hour` | columnar `{ts, stress, hr, present, nudges}` |
| `GET /summary?since=<iso>` | one sentence for `welcome_back` |
| `GET /debrief?day=` | `{facts, text}` ("how was my day") |
| `GET /nudges?since=&limit=`, `POST /nudges` | upsert by `id` |
| `GET /conversations?day=`, `POST /conversations` | `{started_ts, ended_ts, source: friday\|alexa, summary, topics}` |

`day` is `YYYY-MM-DD` (local; a day starts at `MEMORY_DAY_START`), default today. Timestamps are UTC ISO-8601.

## Config
See `.env.example`.
