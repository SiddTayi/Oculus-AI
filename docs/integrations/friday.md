# Friday integration (Alexa skill speaks as Friday)

Friday is Sid's self-hosted voice assistant platform (private repo `sid-tayi-rp/Friday-Voice`, local checkout
`CallAssistant`). Per decision D-1 (option B), no Friday code is copied into this public repo. Oculus talks to Friday
only over Friday's documented HTTP API.

## What's wired today (WI-16)

```
"Alexa, ask Friday <anything>"
  Echo -> Alexa cloud -> alexa-bridge /alexa (:8200)
     StatusIntent ............................ local template from vision /state (instant, no LLM)
     visual question + camera frame .......... local LLM brain with the snapshot (Friday chat is text-only)
     everything else ......................... Friday  POST /v1/chat  (persona, tools, call log, summary)
                                               falls back to the local LLM brain if Friday is down/slow/errors
```

- **One Friday chat session per Alexa session.** The Friday `session_id` rides in Alexa `sessionAttributes.friday_session`,
  so follow-ups ("should I bring a jacket then?") keep context.
- **Vision context.** Each message carries a one-line, non-spoken summary of `/state` (presence, expression, stress,
  HR when confidence >= 0.5, minutes since break). With more than one face, stress and vitals are left out (privacy, FRI-29).
- **Session end.** "goodbye", Stop/Cancel and Alexa's `SessionEndedRequest` close Friday's session (`{"end": true}`),
  so Friday logs the call (transport `chat`) and writes its post-call summary. If Friday itself ends the chat
  (its `end_call` tool), the Echo session ends too.
- **Wake-word filter.** Friday's replies have alexa/echo/amazon/computer replaced with "the speaker" (FRI-15).
- **Budget.** `FRIDAY_TIMEOUT_S` (default 4 s) is a hard wall-clock deadline. After it, the local brain answers,
  still inside the 6.5 s `ANSWER_BUDGET_S` (the progressive "Let me think." plays at 1.2 s).
- `POST /ask` (Contract 4) uses the same routing and now also returns `source` ("friday" | "brain") and `session_id`.
  It accepts an optional `session_id` to continue a Friday chat. This is additive and backwards compatible.

## Friday's Oculus tools (WI-6, in Friday-Voice `vp/oculus.py`)

Friday can now see and move through Oculus itself, on every channel (Alexa via the bridge, its web/phone/LiveKit voice, `/v1/chat`):

| Friday tool | Oculus call | Example |
|---|---|---|
| `get_user_state` | vision `GET /state` (trimmed; no stress or vitals with others in view) | "how stressed do I look?" |
| `get_stress_history` | vision `GET /stress/history?minutes=N` | "how was my stress this hour?" |
| `describe_scene` | vision `GET /snapshot.jpg`, then bridge `POST /ask {with_image:true}` | "what am I holding?" |
| `nod` / `shake` / `look_away` / `move_camera` | vision `POST /servo` (gestures 1 per 4 s) | "nod if you agree", "look left", "look at me" |
| `set_mode` | vision `POST /mode` | "privacy mode", "focus mode" |
| `announce_on_echo` | bridge `POST /announce {source:"friday"}` | "remind me on the Echo in..." |

Friday config: `OCULUS_VISION_URL` (default `http://127.0.0.1:8100`), `OCULUS_BRIDGE_URL` (default `http://127.0.0.1:8200`).
Bridge routing: questions that come with a camera frame use the bridge's own LLM when `LLM_*` is set (one fast call).
With no local LLM key, they also go to Friday, which looks with `describe_scene`.

## Run both

```bash
# 1. Friday (in its own repo). Its API defaults to :8110 (Oculus vision owns :8100).
cd ~/Desktop/side-projs/CallAssistant
scripts/run_all.sh

# 2. Oculus
cd ~/Desktop/side-projs/oculus/Oculus-AI
# services/alexa-bridge/.env:
#   FRIDAY_URL=http://127.0.0.1:8110
#   FRIDAY_API_KEY=<the key part of one of Friday's VP_API_KEYS entries; Friday's dev default is dev-local-key>
#   FRIDAY_ASSISTANT_ID=asst_friday
python3 scripts/dev.py
curl -s localhost:8200/health        # ... "friday": true
```

Quick check without the Echo (set `ALEXA_VERIFY_SIGNATURE=false` only while no tunnel is up):

```bash
cd services/alexa-bridge
uv run python scripts/simulate.py "what's a good 5 minute break idea"
```

## Ports
Oculus: vision 8100, alexa-bridge 8200, nudge 8300, dashboard 8400. Friday: API 8110 (moved off 8100 in
Friday-Voice PR #1), speech 8101, LiveKit 7980-7982, worker health 8181. No overlaps.
If an older Friday `.env` still has `PORT=8100` (plus `PUBLIC_BASE_URL`/`VP_CONTROL_PLANE_URL` on 8100), change those
three lines to 8110: `.env` beats the code default.

## Not done yet (next work items)
- **WI-12**: `POST /friday/start|stop` for long LiveKit sessions through the Echo as a Bluetooth speaker.
- Visual questions could go to Friday once its chat API accepts images.
