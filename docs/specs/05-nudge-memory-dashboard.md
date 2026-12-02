# 05: Nudge Service, Memory/Timeline, Dashboard

Status: draft spec, not yet implemented. Conforms to `00-overview.md` (Contracts 1 to 4). Where this spec needs something those contracts don't provide, the change is listed under **Proposed contract changes**. It is not assumed.

| Component | Dir | Port | Runs as |
|---|---|---|---|
| A. nudge | `services/nudge` | 8300 | FastAPI + an asyncio SSE consumer |
| B. memory | `services/dashboard/memory/` (Python package) | n/a (served by dashboard) | library + HTTP API in the dashboard process |
| C. dashboard | `services/dashboard` | 8400 | FastAPI + Jinja2 + HTMX |

Design principles:
- The rule engine is **pure**: `(state, event, now) -> decisions`. All I/O (SSE, HTTP, the clock, the DB) is injected.
- Each service keeps working when the others are down (00-overview). nudge never needs the dashboard to decide anything. The dashboard shows "unavailable" panels instead of erroring.
- Announcements are scarce. Voice Monkey's free plan allows 200 per month (about 6 per day), shared with every other speaker. Speaking is a spend decision.

---

## A. Nudge service (`services/nudge`)

### A.1 Architecture
```
vision /events (SSE) --> EventSource (reconnecting) --> RuleEngine.feed(event, now) --> [Decision]
                                                             |
                     Clock (real | fake) ------------------->|
                                                             v
                     Governor (budget, quiet hours, mode, snooze, global rate) --> Phraser (/ask | template)
                                                             v
                     Dispatcher --> alexa-bridge POST /announce;  NudgeStore (local SQLite);  memory API (best effort)
```
- `RuleEngine`, `Governor` and `Phraser` take a `Clock` protocol (`now() -> datetime`, tz-aware). `FakeClock` supports `advance(timedelta)`.
- Local state lives in `NUDGE_STATE_DB` (SQLite): cooldowns, budget ledger, snooze, mode, and an outbox for memory writes. nudge is authoritative for its own budget. The memory DB is a log only.

### A.2 Rules file (`NUDGE_RULES_PATH`, default `services/nudge/rules.yaml`)
```yaml
version: 1
global:
  timezone: America/Chicago
  quiet_hours: ["23:30", "07:30"]      # local time; the range may wrap midnight
  max_per_hour: 2
  daily_budget: 4                      # see A.4; leaves headroom for non-nudge announcements
  high_reserve: 1                      # slots only high priority may use
  focus_mode_suppresses: [low]         # in focus mode, `normal` is also deferred unless the rule sets focus_ok: true
rules:
  - id: stress_break
    priority: normal                   # low | normal | high (maps 1:1 to /announce priority)
    when: {all: [{field: stress.level, in: [elevated, high]}, {field: present, eq: true}]}
    for: 20m                           # condition must hold continuously (see A.3 gap tolerance)
    cooldown: 60m
    rearm: on_clear                    # on_clear | on_cooldown
    template: "You've been stressed for about {stress_minutes} minutes. Maybe take a five minute break?"
    llm_phrase: true
  - id: stand_up
    priority: low
    when: {field: session.minutes_since_break, gte: 90}
    cooldown: 45m
    rearm: on_cooldown
    template: "You've been sitting for {session.minutes_since_break} minutes. Time to stand up and stretch."
  - id: sleep
    priority: normal
    between: ["22:00", "04:00"]
    when: {field: vitals.perclos, gte: 0.15}
    for: 5m
    cooldown: 90m
    respect_global_quiet_hours: false  # this rule exists to speak late at night
    template: "Your eyes look tired. It might be time to call it a night."
  - id: welcome_back
    priority: low
    on: presence                       # event-triggered rule
    when: {all: [{field: event.present, eq: true}, {field: away_minutes, gte: 30}]}
    cooldown: 30m
    template: "Welcome back. You were away {away_minutes} minutes. {summary}"
    llm_phrase: true
  - id: second_person
    enabled: false                     # optional and off by default (privacy)
    priority: low
    on: person_entered
    when: {field: event.faces, gte: 2}
    cooldown: 20m
    template: "Heads up, someone else is here."
```
Condition DSL (no `eval`, ever):
- Leaves: `{field: <dotted path>, op: value}`, where op is one of `eq, ne, lt, lte, gt, gte, in, not_in, is_null`.
- Combinators: `all`, `any`, `not`.
- Fields resolve against the latest UserState (`state.*` is implicit), the triggering event payload (`event.*`), and derived values (`away_minutes`, `stress_minutes`, `local_hour`).
- A `null` field makes a leaf evaluate to **false**, except under `is_null`.

Templates use `str.format_map` over a whitelisted dict. A missing key renders as an empty string, and the result is whitespace-collapsed. Durations accept `s/m/h`. Rule `between` and `quiet_hours` take local `HH:MM` pairs.

### A.3 Rule semantics
- **NDG-1** The engine consumes the `state`, `presence`, `stress_level` and `person_entered` SSE events. `state` updates the snapshot. State rules are evaluated on every `state` event. Event rules (`on:`) are evaluated only on their event type.
- **NDG-2** `for: D` fires when the condition has been continuously true for at least D. Gaps up to `NUDGE_GAP_TOLERANCE` (default 60s; covers SSE reconnects and null blips) don't reset the timer. Longer gaps reset it.
- **NDG-3** `rearm: on_clear` means the rule can't fire again until its condition goes false and the cooldown has elapsed. `on_cooldown` means only the cooldown applies.
- **NDG-4** `away_minutes` is computed by the engine from the `presence` transitions it observed. If the engine started while the user was away, it is unknown (null), so `welcome_back` does not fire.
- **NDG-5** `{summary}` for `welcome_back` comes from memory `GET /api/memory/summary?since=<left_at>`. It is fetched with a 1.5s timeout. On failure it is an empty string, and the nudge still goes out.
- **NDG-6** Invalid YAML or an unknown field, op or priority fails at load with a precise error. `POST /rules/reload` keeps the old ruleset if the new one is invalid.
- **NDG-7** Every rule evaluation that would fire produces a `Decision{rule_id, priority, text_fallback, ctx}`. The Governor then marks it `sent`, `suppressed(reason)` or `deferred`. Reasons: `quiet_hours`, `snoozed`, `focus_mode`, `mode_off`, `hourly_cap`, `budget`, `cooldown`, `bridge_rejected`, `bridge_down`.
- **NDG-8** A deferred decision (focus or quiet hours, for normal or high priority) is retried once, when the blocking window ends, if its condition still holds. Otherwise it is dropped. Low priority is never deferred.

### A.4 Global governance and the announcement budget
- **NDG-9** Modes: `normal`, `focus` (suppresses `low`, defers `normal` unless the rule sets `focus_ok`), `off` (suppresses all except `high`).
- **NDG-10** Snooze: `POST /snooze {minutes}` suppresses everything below `high` until it expires. `DELETE /snooze` clears it. Snooze and mode survive restarts.
- **NDG-11** Quiet hours: the global window, optionally overridden per rule (`respect_global_quiet_hours: false`, or a rule-level `quiet_hours`).
- **NDG-12** Hourly cap: `max_per_hour` over a sliding 60-minute window, all priorities.
- **NDG-13** **Daily budget**, where "day" runs local `NUDGE_DAY_START` (default 04:00) to 04:00:
  - `allowance_today = min(daily_budget, floor(month_remaining / days_left_in_month))`
  - `month_remaining = NUDGE_MONTHLY_BUDGET (default 120 of the 200) - nudges sent this calendar month`. The other 80 are left for Friday, user-requested announcements and alexa-bridge. If alexa-bridge exposes `GET /quota` (proposed below), `month_remaining` also has an upper bound of `bridge_remaining - NUDGE_BRIDGE_HEADROOM` (default 30).
  - Spending by priority:
    - `high` may use any remaining slot.
    - `normal` may use slots while `remaining > high_reserve`.
    - `low` may only use slots while `remaining > high_reserve + 1` and before `NUDGE_LOW_CUTOFF` (default 18:00). This keeps evening slots for sleep and stress nudges.
  - Only announcements that alexa-bridge accepted (202) count. Rejected or failed ones do not.
- **NDG-14** A suppressed nudge is never lost. It is recorded in memory and pushed to the dashboard as a "silent nudge" (a visual toast), which costs zero budget.
- **NDG-15** An identical rendered text is not announced twice within 6h, even across different rules.

### A.5 Phrasing
- **NDG-16** If `llm_phrase: true` and `NUDGE_LLM_PHRASING=1`, call `POST {ALEXA_BRIDGE_URL}/ask` with `{"text": <instruction + fallback + ctx>, "with_image": false}` and a timeout of `NUDGE_LLM_TIMEOUT_S` (default 4).
- **NDG-17** The LLM output is accepted only if it is non-empty, 200 characters or fewer, contains no URLs, markdown, emoji or quotes-wrapping, and contains no digits that aren't in ctx (to avoid hallucinated numbers). Otherwise the **fallback template** is used. The phrase is generated only *after* the Governor approves, so suppressed nudges never cost LLM calls.

### A.6 HTTP API (port 8300)
| Method / path | Body / response |
|---|---|
| `GET /health` | `{ok, vision_connected, bridge_ok, rules_loaded, rules_count}` |
| `GET /status` | `{mode, snooze_until, budget: {allowance_today, sent_today, month_sent, month_remaining}, last: [Nudge]}` |
| `POST /mode` | `{mode: normal\|focus\|off}` returns 204 |
| `POST /snooze` / `DELETE /snooze` | `{minutes: 1..480}` returns `{snooze_until}` |
| `POST /ack` | `{nudge_id?: str, response: accepted\|dismissed\|snoozed\|helpful\|not_helpful}` returns 204. If no id is given, it applies to the latest nudge from the last 15 minutes |
| `GET /rules`, `POST /rules/reload` | ruleset JSON; reload returns 200 or 422 with errors |
| `POST /rules/{id}/test?dry_run=true` | renders and governs against current state without sending; returns the Decision |
| `GET /events` (SSE) | `nudge` `{id, rule_id, priority, text, status, reason?, ts}` for every decision |

`Nudge` = `{id (ULID), ts, rule_id, priority, text, phrased_by: llm|template, status, reason, response, response_ts}`.

- **NDG-18** Implicit response: if a `stress_break` or `stand_up` nudge is followed by `present=false` for 2 minutes or more within 10 minutes, record `response=complied`.

---

## B. Memory / timeline (`services/dashboard/memory`)

The dashboard process is the **single writer** of `MEMORY_DB_PATH`, using SQLite in WAL mode. Tables are defined with SQLModel. Other services write only through the HTTP API. The library is importable for read-only tests and offline scripts.

### B.1 Schema (all timestamps UTC ISO-8601; "day" is local time with `MEMORY_DAY_START`)
- `minute_agg`:
  - `minute_ts` (PK, truncated to the minute)
  - `samples`, `present_s`, `faces_max`
  - `stress_avg`, `stress_max`, `stress_level_mode`
  - `hr_avg`, `hr_n` (only samples with `hr_confidence >= 0.5`)
  - `blink_avg`, `perclos_avg`
  - `expr_dominant_mode`, `expr_scores_avg` (JSON)
  - `minutes_since_break` (last value)
- `hour_agg`: the same columns rolled up per hour. Used for retention beyond the minute window.
- `events`: `id, ts, type (presence|stress_level|person_entered|break|gap), payload JSON`. A `break` is derived: absent for at least `MEMORY_BREAK_MIN` (default 5) minutes.
- `nudges`: the `Nudge` shape from A.6, plus `delivered` (bool).
- `conversations`: `id, started_ts, ended_ts, source (friday|alexa), summary, topics JSON, mood?`
- `debriefs`: `day (PK), generated_ts, facts JSON, text`

### B.2 Requirements
- **MEM-1** The dashboard subscribes to vision `/events` and aggregates `state` events in memory. It flushes one `minute_agg` row when the minute closes. A raw frame or per-second state is **never** persisted.
- **MEM-2** Minutes with no samples (vision down) are not written. A `gap` event marks outages of 2 minutes or more. Queries report coverage (minutes observed vs. expected).
- **MEM-3** Retention runs nightly at `MEMORY_DAY_START` plus 5 minutes, and once at startup:
  - `minute_agg` older than `MEMORY_MINUTE_RETENTION_DAYS` (30) is rolled into `hour_agg`, then deleted.
  - `hour_agg`, `events`, `nudges` and `conversations` older than `MEMORY_RETENTION_DAYS` (365) are deleted.
  - `debriefs` are kept for the same 365 days.
  - Weekly `VACUUM`.
- **MEM-4** Query functions are pure functions of `(session, day/tz)` and are covered by tests:
  - `stress_summary(day) -> {avg, max, minutes_by_level{low,moderate,elevated,high}, coverage_min}`
  - `stress_peaks(day, n=3, min_score=60) -> [{start, end, peak, drivers_mode}]`. Contiguous runs of elevated-or-high minutes, merged if separated by 3 minutes or less.
  - `presence_timeline(day) -> [{start, end, present}]`, `breaks(day) -> [{start, minutes}]`, `longest_sitting(day)`
  - `summary(since) -> str`. A short deterministic sentence used by `welcome_back`.
  - `nudge_log(since, limit)`, `nudge_stats(day) -> {sent, suppressed_by_reason, responses}`
  - `conversation_summaries(day)`
  - `daily_debrief(day) -> {facts, text}`. "How was my day": present hours, stress avg and peaks with times, breaks, longest sitting stretch, nudges sent and followed, and conversation topics. `text` comes from a **deterministic template**. If `MEMORY_LLM_DEBRIEF=1`, an LLM phrasing is attempted via `/ask` under the same validation as NDG-17, and the result is cached in `debriefs`. Today's debrief is never cached.
- **MEM-5** HTTP API (on 8400, prefix `/api/memory`):
  - `GET /stress?day=`, `/peaks?day=`, `/timeline?day=&res=minute|hour`, `/summary?since=`, `/debrief?day=` (default today), `/nudges?since=`
  - `POST /nudges` (upsert by id, used by nudge)
  - `POST /conversations` `{started_ts, ended_ts, source, summary, topics}` (used by Friday and alexa-bridge)
  - `day` defaults to today local. All responses are JSON.
- **MEM-6** nudge writes to memory through a local outbox that retries with backoff, so it tolerates the dashboard being down. Writes are idempotent by ULID.
- **MEM-7** No images, audio or transcripts are stored. Conversations are stored as summaries only.

---

## C. Dashboard (`services/dashboard`, port 8400)

### C.1 Stack choice
**FastAPI + Jinja2 server-rendered HTML + HTMX (+ the htmx SSE extension) + uPlot.** All static assets are vendored under `static/`, with no CDN and no Node build. Why:
- It runs in the same Python process that already hosts memory, so there is one `uv run` and nothing else to deploy on the Linux laptop.
- The UI is a handful of panels and buttons. HTMX partial swaps and an SSE stream cover live updates without a React state layer.
- uPlot (~45 KB) handles a 24h, 1-minute-resolution chart (1440 points) easily.

React/Vite would only be worth it if the UI grows into a multi-page app.

### C.2 Pages and panels (single page `/`)
1. **Live preview.** `<img src="/preview.mjpg">`. The dashboard re-streams vision `GET /snapshot.jpg` as `multipart/x-mixed-replace` at `DASHBOARD_PREVIEW_FPS` (default 4). It shows a placeholder when vision returns 503 or is down. Polling stops when no client is connected.
2. **Current state.** Presence, faces, expression, HR (greyed when confidence is below 0.5), blink, PERCLOS, a stress gauge with level and drivers, minutes since break, and tracking lock and servo angle. Updated from the dashboard's own `/events` relay at 1 Hz.
3. **Stress timeline.** Today, with a selectable day. Shows stress score, colored level bands, presence shading, nudge markers and gaps, from `/api/memory/timeline`. Refreshes every 60s.
4. **Nudge log.** The last 50 nudges with status and reason (sent, silent, suppressed, deferred), phrasing source and response. Live-prepends from the nudge SSE. Silent nudges also appear as toasts.
5. **Controls.**
   - Mode (normal / focus / off) and snooze (15/30/60/120 min, or clear), sent to nudge.
   - Servo center / look-away / track, sent to vision `POST /servo`.
   - Start Friday session (see proposed contract changes).
   - Budget meter: today's allowance and used, month used out of 200.
6. **Health strip.** vision, servo serial, nudge, alexa-bridge, and Friday when available.

### C.3 Requirements
- **DSH-1** All browser calls go to the dashboard origin. The dashboard proxies to vision, nudge and alexa-bridge with a 2s timeout. Upstream failure returns 502 plus an HTMX error fragment and never crashes the page.
- **DSH-2** `GET /events` (SSE) relays vision `state` (throttled to 1 Hz), presence and stress events, plus nudge `nudge` events, as server-rendered HTML fragments (`hx-swap-oob`).
- **DSH-3** Access control: bind `DASHBOARD_HOST` (default `0.0.0.0`) and allow only `DASHBOARD_ALLOWED_CIDRS` (default `127.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10` (Tailscale)). Anything else gets 403. If `DASHBOARD_TOKEN` is set, a login cookie is required. Mutating POSTs require a same-origin `Origin`/`HX-Request` check.
- **DSH-4** The page is usable at 360px width (phone over Tailscale) and loads in under 1s on the LAN. There are no external network requests.
- **DSH-5** The dashboard stays functional (timeline and log from the DB) when vision and nudge are down. Live panels show "offline since HH:MM".

---

## Configuration (env / `.env`, with `.env.example` per service)
| Var | Svc | Default |
|---|---|---|
| `VISION_URL` | nudge, dash | `http://localhost:8100` |
| `ALEXA_BRIDGE_URL` | nudge, dash | `http://localhost:8200` |
| `NUDGE_URL` | dash | `http://localhost:8300` |
| `DASHBOARD_URL` (memory API) | nudge | `http://localhost:8400` |
| `NUDGE_PORT` / `DASHBOARD_PORT` | | `8300` / `8400` |
| `NUDGE_RULES_PATH`, `NUDGE_STATE_DB` | nudge | `./rules.yaml`, `./data/nudge_state.db` |
| `NUDGE_MONTHLY_BUDGET`, `NUDGE_BRIDGE_HEADROOM` | nudge | `120`, `30` |
| `NUDGE_DAY_START`, `NUDGE_LOW_CUTOFF`, `NUDGE_GAP_TOLERANCE` | nudge | `04:00`, `18:00`, `60s` |
| `NUDGE_LLM_PHRASING`, `NUDGE_LLM_TIMEOUT_S` | nudge | `1`, `4` |
| `NUDGE_DRY_RUN` | nudge | `0` (`1` = never call /announce; log only) |
| `TZ_NAME` | all | `America/Chicago` (overrides the rules file's timezone) |
| `MEMORY_DB_PATH`, `MEMORY_DAY_START`, `MEMORY_BREAK_MIN` | dash | `./data/memory.db`, `04:00`, `5` |
| `MEMORY_MINUTE_RETENTION_DAYS`, `MEMORY_RETENTION_DAYS`, `MEMORY_LLM_DEBRIEF` | dash | `30`, `365`, `0` |
| `DASHBOARD_HOST`, `DASHBOARD_ALLOWED_CIDRS`, `DASHBOARD_TOKEN`, `DASHBOARD_PREVIEW_FPS` | dash | see DSH-3, `4` |

Paths are relative to the service dir and are created on startup. No OS-specific paths.

## Testing strategy
- **Rule engine (unit, pytest):**
  - `FakeClock` plus synthetic streams built by a small DSL, e.g. `stream().state(stress=65, level="elevated").repeat(25*60, every="1s")`.
  - Recorded JSONL fixtures under `tests/fixtures/streams/*.jsonl` (`{"t": offset_s, "event": type, "data": {...}}`), replayed at virtual time. A 24h day replays in under 2s.
  - Table tests per rule: fires at exactly `for`, not before; gap tolerance; rearm; cooldown; null fields; `between` wrapping midnight; DST transition day.
- **Governor (unit):**
  - Budget math across month end and days left; priority spending order; the high reserve; low cutoff.
  - Hourly cap; snooze and mode persistence across a restarted engine on the same state DB.
  - Bridge 429/5xx doesn't consume budget.
- **Phraser:** a fake `/ask` returning valid, too-long, URL, new-digit and timeout responses. Asserts fallback selection.
- **Integration:** `respx`/`httpx.MockTransport` for vision SSE, bridge and memory, plus a stub SSE server for reconnect tests. nudge runs with `NUDGE_DRY_RUN=1` against a scripted fake vision (`scripts/fake_vision.py`, shared with other specs).
- **Memory:**
  - In-memory SQLite, with minute aggregation from synthetic 1 Hz streams (including nulls and partial minutes).
  - Golden-file tests for `stress_peaks`, `breaks` and `daily_debrief` text.
  - Retention rollup equivalence: hourly averages match the minute-derived averages.
- **Dashboard:** FastAPI `TestClient` for every route and fragment, the CIDR allow/deny matrix, and proxy behavior with upstreams down. One Playwright smoke test (page loads, SSE updates the state panel, snooze button round-trip) is optional in CI.

## Acceptance criteria
1. Replaying `fixtures/streams/stressful_afternoon.jsonl` (25 min elevated) with a fake clock produces exactly one `stress_break` at t=20:00. Replaying it twice within cooldown yields one sent and one `suppressed(cooldown)`.
2. A synthetic 30-day replay with aggressive rules never exceeds `daily_budget` on any day, `max_per_hour` in any hour, or `NUDGE_MONTHLY_BUDGET` in the month. High-priority nudges are never blocked while reserve remains.
3. With alexa-bridge down, nudge keeps evaluating and logs `bridge_down`, with no crash and no budget consumed. With the dashboard down, nudge's outbox drains after recovery and no nudge records are lost.
4. With LLM phrasing on and `/ask` timing out, the fallback template is announced within 5s of the decision.
5. After 8h of a 1 Hz fake vision stream, `memory.db` has at most 480 `minute_agg` rows. `stress_summary` and `daily_debrief` return within 200ms, and the debrief mentions the top peak with its local time.
6. The dashboard on a phone over the LAN shows the live preview, a state that updates every second, today's chart and the nudge log. Snooze, mode, and servo center/look-away take effect within 1s. A request from a non-allowed IP gets 403.
7. `uv run` starts nudge and the dashboard on macOS and Linux with only `.env` changes.

## Milestones
1. **M1: Engine core.** DSL, YAML loader and validation, `FakeClock`, the stream test harness, the 5 default rules. No network.
2. **M2: Governor + dispatch.** Budget ledger, modes, snooze, quiet hours, bridge client, dry-run mode, HTTP API, SSE consumer with reconnect.
3. **M3: Memory.** Schema, minute aggregator, queries, retention, HTTP API, nudge outbox writes.
4. **M4: Dashboard.** Layout, state relay, preview, timeline chart, nudge log, controls, access control.
5. **M5: Polish.** LLM phrasing and debrief, implicit responses (NDG-18), `/quota` integration, 30-day soak replay, Linux/Tailscale deployment notes.

## Proposed contract changes
1. **Announce response (Contract 3).** Return `202 {id, queued: true}` on acceptance. Return `429 {reason: "rate_limited"|"quiet_hours"|"quota_exhausted"}` or `503` when not sent, so nudge only counts real spends. Accept optional request fields `source` (`"nudge"|"friday"|...`) and `dedupe_key`.
2. **New `GET {ALEXA_BRIDGE_URL}/quota`** returning `{month: "2026-12", limit: 200, used: int, remaining: int}`. This is the authoritative Voice Monkey usage, used for the NDG-13 bound and the dashboard budget meter.
3. **Quiet-hours overlap.** alexa-bridge stays the final gate, but it should honor `priority: "high"` during its quiet hours (or expose its window via `/quota`) so the two layers don't disagree silently.
4. **New Contract 5: Memory API** (`/api/memory/*` on dashboard 8400, MEM-5). This includes `POST /api/memory/conversations` for Friday and alexa-bridge, and `GET /api/memory/debrief` for "how was my day".
5. **New Contract 6: Nudge control API** (`/mode`, `/snooze`, `/ack`, `/status`, `/events` on 8300, A.6). alexa-bridge should map voice intents ("snooze for an hour", "that helped") to `/snooze` and `/ack`.
6. **Vision (Contract 1/2), optional.** `GET /stream.mjpg` would let the dashboard skip snapshot re-streaming. Also add `stress.minutes_elevated` semantics to the docs (nudge uses its own `for:` timer and doesn't depend on it).
7. **Friday session start.** There is no contract yet. Propose `POST {FRIDAY_CONTROL_URL}/session` returning `{room, join_url}` (a small control endpoint in the Friday worker, or token minting in alexa-bridge) for the dashboard button. Until it exists, the button is hidden.
