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

## Run both

```bash
# 1. Friday (in its own repo). Port 8110, because Oculus vision owns 8100.
cd ~/Desktop/side-projs/CallAssistant
PORT=8110 scripts/run_all.sh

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

## Port clash to know about
Friday's control plane defaults to `:8100`, the same as Oculus vision. Pick one:
run Friday with `PORT=8110` (recommended; also set Friday's `PUBLIC_BASE_URL=http://127.0.0.1:8110`, which
`run_all.sh` derives from `PORT`), or move vision. Friday's speech server (8101), LiveKit (7980-7982) and worker
health (8181) don't clash with Oculus.

## Not done yet (next work items)
- **WI-6**: an `oculus` tools module inside Friday-Voice (`get_user_state`, `describe_scene`, `nod`/`shake`,
  `announce_on_echo`, `set_mode`) so Friday can call vision itself, including in LiveKit voice sessions.
  Until then Friday sees only the one-line context the bridge sends.
- **WI-12**: `POST /friday/start|stop` for long LiveKit sessions through the Echo as a Bluetooth speaker.
- Visual questions could go to Friday once its chat API accepts images.
