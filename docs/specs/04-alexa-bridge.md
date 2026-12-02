# 04: alexa-bridge (Alexa skill endpoint, Echo announcements, shared brain)

Status: v0 built (`services/alexa-bridge`), 31 tests passing, public round trip through a Cloudflare tunnel verified.
Not done yet: a real-Echo test (needs the user's Amazon developer account).

## Why this is the hardest part
The Echo 2 is closed. We can't change the wake word, read the mic, or stream audio into it. Amazon only allows:

| Path | Direction | Mechanism | Used for |
|---|---|---|---|
| Custom skill | Echo -> us | Alexa sends a signed HTTPS POST of the already-transcribed text; we return SSML | Q&A: "Alexa, ask Friday ..." |
| Announcements | us -> Echo | Voice Monkey `/announce` API (third-party Alexa skill) | Proactive nudges, late answers |
| Bluetooth | Legion/Mac -> Echo | Echo paired as a BT speaker | Real-time Friday voice sessions (spec 03) |
| Smart-home triggers | Echo -> us | Voice Monkey routine triggers / virtual switches | "Alexa, turn on Friday / focus mode" (later) |

## Requirements

ALX-1 Endpoint `POST /alexa`, served by FastAPI on :8200 and exposed over HTTPS:443 with a CA-trusted cert.
  - Dev: `cloudflared tunnel --url http://localhost:8200` (random `*.trycloudflare.com`; in the console choose "sub-domain of a domain that has a wildcard certificate").
  - Deployed (Legion): a named Cloudflare tunnel on your own domain, so the URL never changes and you don't have to re-paste it in the console.

ALX-2 Request verification (Amazon requires it for self-hosted endpoints):
  - signature: SignatureCertChainUrl + Signature-256 via Amazon's `ask-sdk-webservice-support` RequestVerifier
  - timestamp within 150 s
  - `applicationId == ALEXA_SKILL_ID`
  - failures return 400. `ALEXA_VERIFY_SIGNATURE=false` is only for local curl tests.

ALX-3 Interaction model (`skill-package/interactionModels/custom/en-US.json`). Invocation name is `friday`. One-word names are allowed for skills in development and only rejected at certification, which we never need.
  - `StatusIntent`: "how stressed am I", "what's my heart rate"... Answered from vision state with a template and **no LLM**, so it is instant.
  - `LookIntent`: "what do you see", "look around". Forces a camera snapshot to the LLM.
  - `AskIntent`: catch-all `{utterance}` with a custom slot type `CATCH_ALL`. This passes free-form text through to the brain (the standard trick, because `AMAZON.SearchQuery` needs a carrier phrase).
  - Built-ins: Help, Stop, Cancel, NavigateHome, Fallback.

ALX-4 Response budget. Alexa allows about 8 s in total.
  - Start the brain task. If it hasn't finished after `PROGRESSIVE_AFTER_S` (1.2 s), send a Progressive Response ("Let me take a look").
  - Hard budget `ANSWER_BUDGET_S` (6.5 s). If it is exceeded and announcements are configured, reply "I'll announce it shortly", let the task finish, then speak the answer through Voice Monkey. Otherwise apologise and cancel the task.

ALX-5 Conversation mode: `shouldEndSession=false` plus the reprompt "Anything else?", so the Echo keeps listening. The last 3 turns are carried in `sessionAttributes.history`. "goodbye", "no" or "stop" end the session.

ALX-6 Brain (`POST /ask`, Contract 4): any OpenAI-compatible chat endpoint, configured via env.
  - The system prompt carries the spoken-style rules plus the vision state JSON.
  - A JPEG snapshot is attached only when the question is visual (regex `needs_image`) or for `LookIntent`.
  - Output is stripped of markdown for TTS.

ALX-7 Announcements (`POST /announce`, Contract 3): Voice Monkey v3, rate limit `ANNOUNCE_MAX_PER_HOUR`, `QUIET_HOURS` (high priority bypasses both). The free plan allows 200 per month, so nudge (spec 05) must budget them.

ALX-8 Degrade gracefully: if vision is down, say so; if the LLM is not configured, echo the question; if Voice Monkey is not configured, skip late answers.

## Known limits / risks
- Speech goes through Amazon's ASR before it reaches us. The catch-all slot is decent but not perfect on long or odd sentences. Check what Alexa heard in Alexa app > Activity > Voice History.
- Every turn is one-shot, with the Echo's own voice and no streaming. Long conversations go through the Bluetooth + LiveKit path (spec 03).
- "Alexa, ask Friday ..." phrasing is mandatory. We can't take over the plain "Alexa, ..." namespace. Alexa+ may change routing behaviour; keep an eye on it.
- The Alexa-hosted/Lambda option exists, but our backend has to reach the local camera anyway, so self-hosting is the right call.

## Test plan
- Unit (done): routing, status template, progressive/late-answer timing (respx + fake latencies), verification (skill id, stale timestamp, missing signature), rate limits, quiet hours.
- Integration (done): `scripts/simulate.py` through a public trycloudflare URL.
- Device (next): the console Test tab, then a real Echo; record latency per intent from the logs (`answered in X s`).
