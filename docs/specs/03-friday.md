# 03 — Friday: LiveKit Voice Agent (vision-aware conversational brain)

Status: draft spec. Friday's code is the private repo https://github.com/sid-tayi-rp/Friday-Voice. Where the integration code lives depends on decision D-1 in `docs/STATUS.md`: the recommendation is an `oculus` tools module inside Friday-Voice, not `services/friday` in this public repo.
Read `00-overview.md` first. This spec uses those contracts exactly as written. Any change to them is listed under "Proposed contract changes" (§14).

> **To reconcile with existing Friday repo.** Friday already exists as a LiveKit Agents project: https://github.com/sid-tayi-rp/Friday-Voice (private; cloned on machine M2). This spec is written against the general **LiveKit Agents 1.x** API (`AgentServer`, `@server.rtc_session`, `Agent`, `AgentSession`, `@function_tool`, `room_io.RoomOptions`). Sections marked **[RECONCILE]** must be checked against the real repo before implementation starts. Where the two disagree, the repo's existing structure wins unless it blocks a requirement below.

---

## 1. Role

- **FRI-1** Friday is the **conversational brain for long-form, real-time talks** such as "talk me through this bug", "I'm stressed, let's chat", or a study session. It can see the user and the room through the vision service.
- **FRI-2** The Alexa skill (alexa-bridge, `/ask`) keeps handling **quick, one-shot Q&A** ("Alexa, ask Oculus how stressed I am"). Friday does not replace that skill. Both use the same vision contracts, and both may share the `brain` module (Contract 4).
- **FRI-3** Friday is a LiveKit **agent worker**. It listens on no HTTP port. It joins rooms when dispatched (§7).

## 2. System picture

```
 Mac/Legion                                              LiveKit server (local --dev or Cloud)
 ┌───────────────────────────────┐                      ┌──────────────────────────────┐
 │ room-client (local process)   │  mic audio  ───────▶ │ room "oculus"                │
 │  - captures default mic       │ ◀─────── agent audio │                              │
 │  - plays to default output ───┼──▶ Echo (BT A2DP)    │   participant: friday agent  │
 │ vision service (:8100)        │  camera video ─────▶ │   participant: vision-cam    │
 │  - owns camera, publishes     │                      │   participant: user (client) │
 │    track as "vision-cam"      │                      └──────────────────────────────┘
 └───────────────────────────────┘
 friday worker ── HTTP ─▶ vision /state /snapshot.jpg /servo /events
               ── HTTP ─▶ alexa-bridge /announce (/ask optional)
```

## 3. Getting the camera into the room

There are two options:

| | A. Vision publishes a video track (recommended) | B. Friday polls `/snapshot.jpg` |
|---|---|---|
| Camera owner | vision only (single owner) | vision only |
| Realtime-model live video | Yes. Works natively with `RoomOptions(video_input=True)` and the video sampler | No. Friday has to fake it by injecting images |
| Latency | Low (WebRTC) | Polling interval + JPEG encode |
| Extra work | vision needs the `livekit` rtc SDK and a token | none in vision |
| Works when vision is down | no video, voice-only | no video, voice-only |

- **FRI-4** **Recommendation: Option A.** The vision service already holds the camera, so it also publishes the frames it processes as a LiveKit video track. It joins as participant identity `vision-cam` with track name `camera`, at ≤ 1024px and ≤ 15 fps. This keeps one camera owner, which matters on macOS where two processes cannot reliably open the same camera. This needs a vision-side change (see §14).
- **FRI-5** Friday must also support **Option B as a fallback**. If no `vision-cam` video track is present in the room within 5 s, Friday's `describe_scene` tool and STT-LLM-TTS image injection use `GET /snapshot.jpg` instead. A 503 means "no camera", and Friday says so honestly.
- **FRI-6** Friday must subscribe only to the `vision-cam` video track. It must ignore any other video, such as a laptop webcam a desktop client might publish by accident. **[RECONCILE]** How the existing repo selects the participant it is linked to.

## 4. Model pipeline

- **FRI-7** Default: a **realtime model with live video**, either Gemini Live (`google.beta.realtime.RealtimeModel` or the current equivalent) or OpenAI Realtime. It is selected by `FRIDAY_MODEL_PROVIDER`. Video input requires the **provider plugin**, because LiveKit Inference does not support image or video for realtime models.
- **FRI-8** Enable video with `room_io.RoomOptions(video_input=True)`. Use `VoiceActivityVideoSampler(speaking_fps=FRIDAY_VIDEO_FPS_SPEAKING, silent_fps=FRIDAY_VIDEO_FPS_SILENT)`. The defaults are 1.0 and 0.3, matching the library defaults, so cost stays bounded.
- **FRI-9** Gemini-only options are exposed through env: `FRIDAY_GEMINI_PROACTIVITY` and `FRIDAY_GEMINI_AFFECTIVE_DIALOG`, both default `true`.
- **FRI-10** Alternative: an **STT-LLM-TTS pipeline**, kept if that is what the existing repo uses **[RECONCILE]**. On each completed user turn (`on_user_turn_completed`), append the latest frame to the chat context as `ImageContent`. The frame comes from the video track, or from `/snapshot.jpg` per FRI-5. Only the most recent frame is kept in context, and older injected images are dropped.
- **FRI-11** In both modes, a compact **state line** is added to the turn context, derived from `/state`. Example: `present, stress 62 elevated (brow furrow, HR), 74 min since break`. Tools do not need to be called for basic awareness. Fetch timeout is 500 ms. On failure the line is omitted.

## 5. Audio I/O and the local room client

- **FRI-12** A small **`room-client`** process (`services/friday/room_client/`, run with `uv run room-client`) runs on the Mac/Legion. It:
  1. joins the room as identity `user` with a token minted from `LIVEKIT_API_KEY/SECRET`
  2. captures the default (or `ROOM_CLIENT_INPUT_DEVICE`) microphone and publishes it with WebRTC AEC/NS/AGC enabled
  3. plays all remote agent audio to the default (or `ROOM_CLIENT_OUTPUT_DEVICE`) output device. In normal use that device is the **Echo paired over Bluetooth A2DP**
  4. publishes **no** camera. The camera belongs to vision (FRI-4). Only under the fallback flag `ROOM_CLIENT_PUBLISH_CAMERA=true` with vision disabled may the client open a camera.
- **FRI-13** The LiveKit Agents `console` mode (`python agent.py console`) may be used for quick development. It has no video and no room, so `room-client` is the supported path for the full feature set.
- **FRI-14** **Echo cancellation.** The Echo speaker is acoustically far from the Mac mic, and BT adds roughly 150–300 ms of latency. Software AEC may therefore not fully cancel Friday's voice. Requirements:
  - turn on the agent's built-in noise cancellation / BVC if available **[RECONCILE]**
  - give the client a `ROOM_CLIENT_HALF_DUPLEX=true` option. While agent audio is playing (plus 300 ms tail), it mutes the mic upstream. This trades away barge-in for zero self-hearing.
  - document the recommended placement: mic at the desk, Echo ≥ 1 m away and facing away from the mic.
- **FRI-15** **Wake-word risk.** The Echo's own far-field mics will hear Friday speak through its speaker. If Friday says "Alexa" (or the configured wake word), the Echo can trigger itself. Requirements:
  - the persona forbids saying the wake word, and a TTS output filter replaces `Alexa`/`Echo`/`Amazon`/`Computer` with "the speaker"
  - the docs recommend the Echo mic-mute button during long Friday sessions. The BT speaker still works with the mics muted.
  - when Friday needs the Echo to announce, it goes through alexa-bridge `/announce` (FRI-20). It never speaks the wake word itself.

## 6. Tools

All tools are `@function_tool` methods on the `Friday` Agent class. All HTTP calls use a shared `httpx.AsyncClient` with a 2 s timeout. **Tools never raise to the model.** On failure they return a short string such as `"vision service unavailable"`, and Friday tells the user.

- **FRI-16** `get_user_state()` → `GET /state`. Returns a trimmed summary: present, faces, expression.dominant, stress {score, level, drivers, minutes_elevated}, vitals (HR only if `hr_confidence ≥ 0.5`), session minutes. Null fields are omitted.
- **FRI-17** `get_stress_history(minutes: int = 60)` → `GET /stress/history?minutes=N`, a **new endpoint, see §14**. Until that exists, Friday keeps its own ring buffer of `state` events from `/events` (1 Hz, downsampled to one per minute, last 4 h) and answers from that buffer. Returns min/avg/max score, time in each level, and the last level change.
- **FRI-18** `describe_scene(question: str = "")` → gets the latest frame (track or `/snapshot.jpg`) and asks the model for a description focused on `question`. With a realtime video model it may answer from live video directly, but it must still use a fresh frame when the user asks "what am I holding?" and similar.
- **FRI-19** Body language via `POST /servo`:
  - `move_camera(angle: float)` → `{"cmd":"track"}` when re-centering on the user; `{"cmd":"center"}`; or a manual `angle` (clamped 0–180) for look-at requests
  - `nod()` → `{"cmd":"nod"}`, `shake()` → `{"cmd":"shake"}`, `look_away()` → `{"cmd":"look_away"}`
  - The persona encourages nodding on agreement or acknowledgement, and shaking on "no". Gestures are rate-limited to 1 per 4 s. After any gesture, Friday sends `{"cmd":"track"}` again.
- **FRI-20** `announce_on_echo(text: str, priority: "low"|"normal"|"high" = "normal")` → `POST /announce`. Use it for things meant to outlive the session, such as reminders or timers firing. Do not use it for normal conversation, which already plays on the Echo over BT.
- **FRI-21** `set_mode(mode: "focus"|"normal"|"privacy")`:
  - `focus`: Friday gets terse, proactive greetings and chit-chat are suppressed, and the sampler drops to `silent_fps=0.1`. Notifies nudge/dashboard (see §14).
  - `normal`: the defaults.
  - `privacy`: Friday unsubscribes from video, stops injecting frames and state lines, and refuses `describe_scene`. It asks vision to pause the published track and snapshots (see §14). Voice continues.
  - The mode is stored in the room metadata so the room client and dashboard can show it.
- **FRI-22** Optional `ask_brain(text, with_image)` → Contract 4 `/ask`, for parity with Alexa answers. **[RECONCILE]** Skip it if Friday's own LLM is the brain.

## 7. Session lifecycle

- **FRI-23** The worker registers with **explicit dispatch** under the agent name `FRIDAY_AGENT_NAME` (default `friday`). This stops it from auto-joining every room.
- **FRI-24** Start triggers. All of them create or ensure room `FRIDAY_ROOM` (default `oculus`) and call the LiveKit API `CreateDispatch(room, agent_name, metadata)`:
  1. **CLI**: `uv run friday-start [--reason cli]` (also `lk dispatch create`).
  2. **Dashboard button**: dashboard `POST /friday/start` → the same dispatch helper.
  3. **Alexa**: "Alexa, turn on Friday". alexa-bridge exposes Friday as a smart-home switch (or a Routine + Voice Monkey trigger) that calls a webhook → dispatch (see §14). Metadata `{"reason":"alexa"}`.
  4. Proactive start by nudge (later milestone): the same webhook, with `{"reason":"nudge","opener":"..."}`.
- **FRI-25** The dispatch helper is idempotent. If a Friday participant is already in the room, it returns `already_running` and creates no second agent. The helper also prints a hint if `room-client` is not connected, and may auto-launch it locally if `FRIDAY_AUTOSTART_CLIENT=true`.
- **FRI-26** On join, Friday greets according to the metadata reason, e.g. "Hey, I'm here." With `opener`, it uses the opener.
- **FRI-27** End conditions:
  - the user says goodbye ("bye Friday", "that's all", "goodbye"). Friday says a short farewell, sends `{"cmd":"center"}`, and calls `session.shutdown()` / deletes the room participant **[RECONCILE]**
  - **idle timeout**: no user speech for `FRIDAY_IDLE_TIMEOUT_S` (default 300). Friday asks once "Still there?", waits 30 s, then ends.
  - the user is absent (`presence:false`) for `FRIDAY_ABSENT_TIMEOUT_S` (default 600)
  - "Alexa, turn off Friday" / the dashboard stop button → `POST /friday/stop` → remove the agent participant
  - `room-client` disconnects
- **FRI-28** On end, Friday writes a session summary to the logs (start, end, reason, turns, tools used). Persisting it to dashboard/memory comes in a later milestone.

## 8. Proactive behaviour

- **FRI-29** While in a session, Friday subscribes to vision `GET /events` (SSE, with auto-reconnect and 1→30 s backoff) and reacts. A reaction calls `session.generate_reply(instructions=...)` only if the user is not speaking and the agent is not mid-utterance:
  - `presence` false→true after ≥ 2 min away → a short greeting ("Welcome back").
  - `stress_level` rising to `elevated`/`high` → one gentle check-in, at most once per 20 min, never in `focus` mode.
  - `person_entered` (faces increases) → lower the voice and avoid sensitive topics. Never mention stress or vitals while faces > 1.
  - `presence` true→false → stop talking mid-thought, then wait.
- **FRI-30** Proactive utterances are capped at 1 per 3 min overall. Gemini `proactivity` (FRI-9) may also start speech on its own, and the same cap is applied through instructions.
- **FRI-31** Outside a session, proactivity belongs to the nudge service (it uses `/announce`). Friday does not run when not dispatched.

## 9. Persona and instructions

- **FRI-32** The instructions live in `services/friday/prompts/friday.md` **[RECONCILE with existing persona]**. Guidelines:
  - warm, concise, spoken style. 1–3 sentences unless asked for more. No markdown or lists read aloud.
  - uses vision as **context, not surveillance**. Do not narrate the user's face or vitals unprompted. Mention stress only when it is relevant or asked for, and phrase it tentatively ("you seem a bit tense").
  - **not a medical device**. HR/stress are estimates. Never diagnose.
  - body language: nod to agree or acknowledge, shake for no. Don't overuse it.
  - never say "Alexa" or other wake words (FRI-15).
  - honesty when blind: "I can't see right now" when there is no video or privacy mode is on.
  - when other people are present, keep things private (FRI-29).

## 10. Configuration (env / `.env`, see `services/friday/.env.example`)

| Var | Default | Notes |
|---|---|---|
| `LIVEKIT_URL` | `ws://localhost:7880` | Cloud: `wss://<proj>.livekit.cloud` |
| `LIVEKIT_API_KEY` / `LIVEKIT_API_SECRET` | `devkey` / `secret` | dev-server defaults |
| `FRIDAY_AGENT_NAME` | `friday` | explicit dispatch name |
| `FRIDAY_ROOM` | `oculus` | |
| `FRIDAY_MODEL_PROVIDER` | `gemini` | `gemini` \| `openai` \| `pipeline` |
| `GOOGLE_API_KEY` / `OPENAI_API_KEY` | – | provider plugin keys |
| `FRIDAY_VIDEO_FPS_SPEAKING` / `_SILENT` | `1.0` / `0.3` | |
| `FRIDAY_GEMINI_PROACTIVITY` / `_AFFECTIVE_DIALOG` | `true` / `true` | |
| `VISION_URL` | `http://localhost:8100` | |
| `ALEXA_BRIDGE_URL` | `http://localhost:8200` | |
| `FRIDAY_VIDEO_IDENTITY` | `vision-cam` | participant to take video from |
| `FRIDAY_IDLE_TIMEOUT_S` / `FRIDAY_ABSENT_TIMEOUT_S` | `300` / `600` | |
| `FRIDAY_WAKE_WORDS` | `alexa,echo,amazon,computer` | TTS filter list |
| `ROOM_CLIENT_INPUT_DEVICE` / `_OUTPUT_DEVICE` | system default | name substring |
| `ROOM_CLIENT_HALF_DUPLEX` | `false` | |
| `ROOM_CLIENT_PUBLISH_CAMERA` | `false` | fallback only |
| `FRIDAY_AUTOSTART_CLIENT` | `false` | |

- **FRI-33** Device names and URLs come only from env. No OS-specific paths (00-overview rule).

## 11. LiveKit server: local vs Cloud

- **FRI-34** For development, use **`livekit-server --dev`** locally (keys `devkey/secret`, `ws://localhost:7880`). It has no external dependency and works offline apart from the model API.
- **FRI-35** LiveKit Cloud works by changing only `LIVEKIT_URL/KEY/SECRET`. No code differences are allowed. Cloud is optional, useful for remote access or the hosted agent dashboard.
- **FRI-36** When vision, Friday, or room-client cannot reach LiveKit, they log, retry with backoff, and keep their non-LiveKit duties running (00-overview "degrade, don't crash").

## 12. Testing

- **FRI-37** **Unit tests** (`pytest`, `respx` to mock `httpx`) for every tool: success, timeout, 5xx, 503 `/snapshot.jpg`, null fields in `/state`, servo angle clamping, gesture rate limit, privacy-mode refusal, and wake-word filtering.
- **FRI-38** **Behaviour tests** use the LiveKit Agents testing helpers (`AgentSession` run in text mode with `session.run(user_input=...)`, plus result assertions such as `expect.next_event().is_function_call(name=...)` and `judge(llm, intent=...)`) **[RECONCILE with the helper names in the pinned agents version]**:
  - "do I look stressed?" → calls `get_user_state` and the answer is tentative and non-medical
  - "what's on my desk?" → calls `describe_scene`
  - "yes exactly" from the user → may call `nod`
  - "goodbye" → farewell, then the session ends
  - "go into privacy mode" → `set_mode("privacy")`, and a later scene question is refused
  - the agent never outputs "Alexa"
- **FRI-39** The SSE reaction logic (§8) is unit-tested with a fake event stream and a fake clock (caps, cooldowns, faces>1 rule).
- **FRI-40** **Manual end-to-end checklist**: `livekit-server --dev`, vision publishing, room-client with the Echo over BT, a 5-minute talk, self-trigger check (Echo mics unmuted, 20 Friday utterances, 0 Echo wake-ups), and the idle timeout.

## 13. Acceptance criteria

1. "Alexa, turn on Friday", the dashboard button, and the CLI each start exactly one Friday session within 5 s. A repeated trigger does not create a second agent.
2. The user hears Friday through the Echo over BT. Round-trip voice latency stays < 1.5 s p50 with a realtime model.
3. With vision publishing, Friday correctly answers "what am I holding?" for 4/5 common objects. With vision down, it says it can't see, and voice keeps working.
4. Friday nods on agreement in a scripted test and re-centers on the user afterwards.
5. Walking away for 3 min and back produces a single "welcome back".
6. Privacy mode stops all frames from reaching the model (verified in logs/metrics).
7. "Goodbye" and the 5-min idle timeout both end the session cleanly, and the servo centers.
8. In a 20-utterance test, the Echo never wakes from Friday's output.
9. All FRI-37/38/39 tests pass in CI without network access (models mocked or recorded where needed).

## 14. Proposed contract changes

1. **Vision publishes a LiveKit video track** (new, vision-owned). Vision gets optional env `LIVEKIT_URL/KEY/SECRET`, `VISION_LK_ROOM=oculus`, and `VISION_LK_PUBLISH=true`, and joins as `vision-cam` / track `camera`. If LiveKit is unreachable, vision continues as before. Optionally, vision publishes only while an agent participant is in the room.
2. **`GET /stress/history?minutes=N`** on vision → `{"points":[{"ts","score","level"}...]}` at a 1/min resolution, keeping ≥ 4 h. It backs `get_stress_history` and the dashboard.
3. **`POST /mode`** on vision with `{"mode":"focus"|"normal"|"privacy"}` → 204, plus a `mode` field in `UserState` and a `mode` SSE event. In `privacy`, vision pauses the LiveKit track and returns 503 for `/snapshot.jpg`. Tracking/stress may continue locally. This makes privacy system-wide (nudge, dashboard, and the Alexa `/ask with_image` all respect it).
4. **Friday control webhook.** `POST /friday/start` and `POST /friday/stop` (with `{"reason": "...", "opener": optional}`), hosted by alexa-bridge, which already handles Alexa smart-home and Voice Monkey. The dashboard and nudge reuse them. The shared dispatch helper lives in `services/friday` as an importable module.
5. **`/announce` source tag.** Add an optional `"source": "friday"|"nudge"|...` field so alexa-bridge can rate-limit per source and suppress nudge announcements while a Friday session is active.

## 15. Milestones

- **M1: Voice baseline.** Reconcile with the existing repo, add explicit dispatch and the CLI start, set up `livekit-server --dev`, and get room-client audio out through the Echo over BT. Add the wake-word filter and the half-duplex option.
- **M2: State-aware tools.** Build `get_user_state`, `announce_on_echo`, the servo gestures, and the state-line injection, along with unit tests.
- **M3: Vision in the room.** Vision publishes its track. Add `video_input=True` with the sampler, `describe_scene`, the snapshot fallback, and the pipeline-mode image injection.
- **M4: Lifecycle and proactivity.** Add the idle/goodbye/absent session endings, the SSE reactions, and the dashboard and Alexa start/stop webhooks.
- **M5: Modes and history.** Add `set_mode` and vision `/mode`, plus `/stress/history`, behaviour tests, and the acceptance run.
