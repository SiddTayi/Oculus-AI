# Oculus-AI: Project Status & Task Board

> This is the single source of truth for what's done, what's broken, what's blocked, and what to do next.
> AI assistants (Claude Code, Codex, Hermes): read AGENTS.md first, then this file, then pick a work item.
> Update this file in the same PR as your work: move items, add issues you find.

Last updated: 2026-12-02 (WI-16 merged; wave 5 planned: phone control, n8n, lights, tailscale blocked on M1)

## 1. Snapshot: what works today (verified)

| Area | State | Verified by |
|---|---|---|
| vision (8100) | Capture (webcam/file/mock), MediaPipe face + 52 blendshapes, expressions, pan tracking controller, presence/breaks, rPPG heart rate, blink/PERCLOS, stress score, `/state` `/snapshot.jpg` `/servo` `/mode` `/events` `/calibrate` `/stress/history` `/health` | 174 tests, mock-camera run |
| servo firmware | Uno sketch, line protocol (A/T/S/C/N/H/L/X/P/Q/V), easing, watchdog, gestures, optional tilt; host driver `ServoLink` + `fake_uno.py` | 23 doctest cases (3038 asserts); compiles for Uno: 33% flash, 30% RAM; pty end-to-end with fake |
| alexa-bridge (8200) | Alexa custom skill endpoint with signature/timestamp/skill-id verification, intents (Status/Look/catch-all Ask), 8 s budget + progressive response + late-answer announce, OpenAI-compatible LLM brain with snapshot for visual questions, Voice Monkey `/announce` with rate limit/quiet hours/dedupe, `/ask`, `/quota`; **answers as Friday** (Friday `/v1/chat`, one session per Alexa session, local brain fallback) | 47 tests; public round trip through a trycloudflare tunnel with simulated requests; multi-turn simulated Alexa session against the live local Friday (0.7-2.7 s per turn) |
| nudge (8300) | YAML rules (stress break, stand up, sleep, welcome back, second person [off]), governor (cooldown, rearm, quiet hours, focus, snooze, hourly cap, monthly Voice Monkey budget), SSE client, control API | 143 tests; starts with vision down |
| dashboard (8400) | SQLite per-minute memory + retention, debrief, Contract 5 API, HTMX/uPlot UI (state cards, stress chart, nudge log, controls), LAN-only middleware | 65 tests; renders with every upstream offline |
| end-to-end | `python3 scripts/dev.py` starts everything; `python3 scripts/smoke_test.py` passes 6/6 (bridge reads live vision state) | run on macOS |

**Not verified on real hardware yet:** webcam tracking, servo motion, heart-rate accuracy, the real Echo, real LLM answers, real Voice Monkey announcements.

## 2. Blockers (need a human / external input)

| ID | Blocker | Unblocks | Who / where |
|---|---|---|---|
| B-1 | ~~Friday repo unknown~~ **Resolved: it's https://github.com/sid-tayi-rp/Friday-Voice** (PRIVATE, on M2's account). Still open: decision D-1 below | WI-6, WI-12, WI-15 | M2 |
| B-2 | ~~Existing sketch unknown~~ **Resolved: it's https://github.com/sid-tayi-rp/Follow-Cam** (PRIVATE, on M2's account). Still open: decision D-2 below | WI-7 | M2 |
| B-3 | ~~Alexa skill not created~~ **Done**: skill "Friday" (invocation `friday`) exists; the Skill ID is in M1's local `services/alexa-bridge/.env`. First real console request found and fixed the cert-fetch bug (I-13). Still to do: a passing console Test tab + real Echo run (WI-10) | WI-10 | M1 |
| B-4 | No LLM provider/key chosen (`LLM_BASE_URL`/`LLM_API_KEY`/`LLM_MODEL`) | real answers in WI-10, LLM phrasing in nudge | Sid: pick a provider; keys go in each machine's `.env` only |
| B-5 | No Voice Monkey account/device id | WI-11 (proactive Echo speech) | Sid: voicemonkey.io (free: 200 announcements a month) |
| B-6 | Webcam + servo + Uno live on the Arduino laptop (M2), so hardware work must happen there | WI-7, WI-9 | M2 |
| B-7 | Legion Y7000P specs unknown (year, GPU, OS) | WI-13 | Sid |
| B-8 | **Tailscale cannot be installed or reached on M1** (`tailscale.com`, `login.tailscale.com`, `pkgs.tailscale.com` all reset the connection; GitHub, Homebrew, Cloudflare, ngrok, Telegram and Docker Hub are fine). Looks like the corporate network filter. Do not work around it. Install Tailscale on the other Mac (M2) and the Legion (M3) instead | WI-17, WI-18 | Sid (installs on M2/M3) |
| B-9 | Smart-light brand/model unknown (Hue, Wiz, Tuya, Kasa, ...). Decides whether n8n calls a local light API or goes through a Voice Monkey / Alexa routine | WI-19, WI-20 | Sid |
| B-10 | Does the fan have an IR remote? (the Uno can learn it, see WI-23). If not, a smart plug is the safe route (no DIY mains wiring) | WI-23 | Sid |
| B-11 | Phone is iPhone or Android? (affects Tailscale and voice options) | WI-18 | Sid |
| B-12 | Spotify Premium? (playback control through the API needs it) | WI-28 | Sid |

### Open decisions (owner: Sid)
| ID | Decision | Recommendation |
|---|---|---|
| D-1 | **Oculus-AI is a PUBLIC repo; Friday-Voice is private.** Copying Friday into `services/friday/` would publish its code. | **Option B (recommended):** keep Friday-Voice as its own repo, and add an `oculus` tools module inside it that calls the Oculus HTTP contracts (vision `/state` `/snapshot.jpg` `/servo` `/mode` `/events`, bridge `/announce`). Oculus-AI only documents the integration. Option A: `git subtree add` Friday into `services/friday/` after a secrets audit, accepting that it becomes public (or make Oculus-AI private). |
| D-2 | Follow-Cam is private too. | Don't copy it. The M2 agent reads it locally and ports only the hardware facts (pins, servo range and direction, mechanical offsets, any smoothing constants) into `firmware/servo_uno/config.h`, citing the source file in the PR. |
| D-3 | The Alexa invocation name is `friday`, the same name as the LiveKit agent. | Keep it if the skill becomes a front door to the real Friday (WI-6 routes `/ask` through Friday's persona). Otherwise rename it to `oculus`. |
| D-4 | **Public address for Telegram and Alexa.** | Funnel first: Tailscale Funnel on M3/M2 (`https://<host>.<tailnet>.ts.net`, free, stable, serves `/alexa` and `/webhook/...` on :443). Fallback if Tailscale is unavailable: ngrok free static domain (`*.ngrok-free.app`). Later, if you want your own name: a cheap domain plus a named Cloudflare tunnel. Skip DuckDNS/FreeDNS/No-IP (they need router port forwarding and break behind CGNAT) and free TLD sites. Only the config value `WEBHOOK_URL` / the Alexa endpoint changes between options. |
| D-5 | **Where n8n runs.** | On the Legion (M3) in Docker, next to the other services, talking over localhost. Build and test on M2 first. Editor UI reachable over Tailscale only. Only `/webhook/*` and `/alexa` are public. |
| D-6 | Telegram front door: n8n webhook vs a small polling bot. | n8n Telegram Trigger plus Telegram's webhook secret token plus a chat-ID allowlist as the first node. A polling bot (no inbound exposure) is the fallback if we want zero public surface for Telegram. |

## 3. Known issues / tech debt

| ID | Sev | Issue | Where |
|---|---|---|---|
| ~~I-1~~ | fixed (WI-14) | Right after a face appears, `/state` can show `present=true, faces=0`, because the face count is debounced (0.5 s hold) and presence isn't. Cosmetic. | vision/presence.py |
| I-2 | med | rPPG skin ROI landmark indices were never checked against a real face. Check them first in WI-9. | vision/vitals/roi.py |
| I-3 | med | Yaw is estimated from the nose position between landmarks 234 and 454, and the pitch part of head_motion is approximated from face-centre height. Rough; tune on a real face. | vision/vitals_hook.py |
| ~~I-4~~ | fixed (WI-14): backfilled from the dashboard memory API (`DASHBOARD_URL`) | `/stress/history` is in memory only and lost on restart. Should read from the dashboard memory DB. | vision |
| ~~I-5~~ | fixed (WI-14): `StressModel.reset_baseline()` | `/calibrate` replaces the StressModel object (there's no reset method), so samples are lost. | vision/vitals |
| ~~I-6~~ | fixed (WI-14): Protocol now `float \| None` (contract note in PR) | `ServoLink.nod()/shake()` return a duration (float), but the `Servo` Protocol says `None`. Harmless; align the Protocol. | vision/servo.py |
| I-7 | low | `dev.py --tunnel` is untested (the agent shell didn't see cloudflared on PATH; it's installed via Homebrew on M1). | scripts/dev.py |
| I-8 | med | trycloudflare URLs change on every run, so the Alexa console endpoint must be re-pasted. Fix: a named Cloudflare tunnel on your own domain (WI-13). | deploy |
| ~~I-9~~ | fixed (WI-14): `httpx2` dev dependency | Starlette TestClient deprecation warning (httpx); suggests httpx2. | all services' tests |
| I-10 | med | The catch-all Alexa intent depends on Amazon's speech recognition; long or odd sentences can be misheard. Check Alexa app > Activity > Voice History. | alexa-bridge |
| I-11 | low | The vision mock source's face sweeps the frame open-loop, so in mock mode the servo angle drifts to a limit. Documented. | vision/capture.py |
| ~~I-13~~ | fixed | ~~Friday's control plane defaulted to port 8100, the same as Oculus vision.~~ Friday's API now defaults to 8110 (Friday-Voice PR #1). Old local Friday `.env` files with `PORT=8100` need those lines changed to 8110. | Friday-Voice |
| I-14 | low | Friday's chat API is text-only, so visual Alexa questions bypass Friday's persona (local brain + snapshot). | alexa-bridge / Friday-Voice |
| I-15 | low | On M1, Friday's `get_weather` tool fails with an SSL "self-signed certificate in chain" error (corporate proxy). Not an Oculus bug; Friday answers honestly that it can't check. | Friday-Voice env |
| I-16 | med | Camera + servo + a public tunnel are not to run on a company-managed laptop. M1 is behind a corporate network filter (B-8), so run the tunnel and camera on M2/M3 only. M1 is for writing code and tests. | policy / deploy |
| I-17 | med | Apple Silicon Macs on macOS 27: Arduino IDE's bundled avr-gcc 7.3.0 and avrdude 8.0.0 are x86_64-only, and the macOS 27 upgrade left M1 without Rosetta, so compile/upload failed with "bad CPU type in executable". Fix: `softwareupdate --install-rosetta --agree-to-license`. Also: the standalone `arduino-cli` needs `--libraries ~/Library/Arduino15/libraries` to find `Servo.h` (the IDE adds it automatically). | M1 env / docs/SETUP.md |
| I-18 | med | On M1 the terminal app (Ghostty) has no macOS camera permission, so OpenCV can't open any camera (`not authorized to capture video`). Grant it in System Settings > Privacy & Security > Camera (then restart the terminal), or run vision from a terminal that has it. Also see I-16 (company laptop). | M1 env |
| I-12 | info | M1's shell prints a conda "ERROR REPORT" on every command (broken conda init in the shell rc). Harmless; fix `~/.zshrc` conda block. | M1 env only |

## 4. Work items (next waves)

Status: `todo` / `blocked` / `in-progress (who, branch)` / `review` / `done`.
Machines: **M1** = MacBook (SiddTayi, architect/dev), **M2** = Arduino laptop (second GitHub account; webcam + servo + Uno attached), **M3** = Lenovo Legion (deploy target).

### Wave 2: get it working on the real hardware and the Echo
- **WI-7 Reconcile firmware with Follow-Cam + flash** [review (M1, `wi-7-firmware-followcam`); flashed + serial checklist passed on the real Uno 2026-12-02; camera-driven run pending (I-18)]
  Ported from Follow-Cam `firmware/FollowCam/FollowCam.ino` (facts only, no code copied): pin D9, pan clamps **45-135** (was 10-170), home 90, pulses 544-2400 us, 115200 baud, direction not inverted. Host side matched: vision `SERVO_MIN_DEG=45` / `SERVO_MAX_DEG=135`, `ServoLink`/`TrackingConfig` defaults, `fake_uno.py`, test vectors. Look-away now goes to 45 (PAN_MIN); flip `LOOK_AWAY_PAN` if that faces the wrong way on the mount.
  Follow-Cam tracking notes for WI-9: soft deadband 0.04 of half-frame (~1.2 deg at 60 deg FOV), speed = error x 100 deg/s capped at 120, accel cap 250 deg/s^2, face smoothing EMA 0.6, 0.4 s dropout grace (keep velocity), return home after 3 s at 25 deg/s. YuNet face detection at 0.5 scale.
  Backup of the Follow-Cam flash: `~/Desktop/side-projs/oculus/firmware-backups/followcam-uno-20261202.hex` on M1 (restore: `avrdude -p atmega328p -c arduino -P <port> -b 115200 -U flash:w:<file>:i`).
  Clone `sid-tayi-rp/Follow-Cam` next to Oculus-AI (`../Follow-Cam`). Read its sketch and any host-side tracking code. Keep the Oculus protocol (spec 02), and port over the pin numbers, servo min/max/center, direction (inverted or not) and mechanical quirks into `firmware/servo_uno/config.h` (see D-2; don't copy files over). Also note anything good in Follow-Cam's tracking logic (gains, smoothing) for WI-9. Flash it, then run the hardware checklist (spec 02, SRV-38 and AC-5).
  Done when: `ServoLink` drives the real servo through `python3 scripts/dev.py --camera 0 --servo serial`, the watchdog holds position, and nod/shake/look_away work.
- **WI-9 Real-camera tuning** [todo] [M2]
  Tune `TRACK_KP`, deadband, rate limit and FOV until tracking is smooth with no oscillation. Verify the ROI indices (I-2) with a debug overlay (`--preview`). Compare rPPG against a smartwatch: target ±5 bpm in good light. Sanity-check the expression and stress drivers. Record the numbers in `docs/tuning.md`.
  Done when: tracking is smooth at 20+ fps, and HR is within ±5 bpm over 3 sessions.
- **WI-10 Alexa live** [blocked: B-3, B-4] [M1 or any]
  Create the skill. Run `dev.py --tunnel` and point the endpoint at it. Test in the console Test tab, then on the Echo: "Alexa, ask Friday how stressed am I" / "what am I holding".
  Measure latency per intent from the logs. Pick the default fast vision model for the chosen provider and document it in `.env.example`.
  Done when: all 4 Tier-1 questions work on the Echo in under 8 s.
- **WI-11 Proactive announcements live** [blocked: B-5]
  Connect Voice Monkey and confirm nudge → bridge → Echo end to end. Tune the rule thresholds after a day of real data.

### Wave 3: Friday + presence
- **WI-6 Friday integration** [review: Friday-Voice PR #1 (`wi-6-oculus-tools`) + Oculus `wi-6-friday-oculus-tools`; D-1 = option B as recommended]
  Built on M1: Friday-Voice `vp/oculus.py` (9 tools, 29 hermetic tests) + friday.json persona/tools. Live run with the real servo through simulated Alexa requests: nod, look right, stress history and privacy on/off all worked (1.1-1.7 s per turn). Left: the LiveKit-session check and `describe_scene` with a real frame (needs camera permission, I-18). The `[RECONCILE]` spec markers are still open.
  Clone `sid-tayi-rp/Friday-Voice` next to Oculus-AI (`../Friday-Voice`). Read it and resolve every `[RECONCILE]` marker in `docs/specs/03-friday.md` against the real code: LiveKit Agents version, pipeline vs realtime model, persona/instructions, how sessions start and end, noise cancellation. Commit the updated spec to Oculus-AI.
  Then, assuming option B for D-1:
  - **In Friday-Voice:** add an `oculus` tools module: `get_user_state`, `get_stress_history`, `describe_scene`, `move_camera` / `nod` / `shake`, `announce_on_echo`, `set_mode`. Config `OCULUS_VISION_URL` / `OCULUS_BRIDGE_URL`. Add tests with mocked HTTP.
  - **In Oculus-AI:** add `docs/integrations/friday.md` (how to run both) and make any contract additions.
  - Done when: in a LiveKit session, Friday correctly answers "how stressed do I look?" from live vision, and nods the servo on request.
- **WI-15 Vision publishes its camera to LiveKit** [blocked: B-1 decision]
  Participant `vision-cam`, track `camera` (spec 03 contract). Privacy mode pauses it.
- **WI-16 Alexa skill speaks as Friday** [done, merged in PR #1]
  Done without waiting for WI-6: Friday-Voice already exposes `POST /v1/chat` (same persona, tools and call log), so no Friday change was needed.
  The bridge routes AskIntent/`/ask` to Friday (`FRIDAY_URL`/`FRIDAY_API_KEY`/`FRIDAY_ASSISTANT_ID`/`FRIDAY_TIMEOUT_S`) with a one-line vision context, one Friday session per Alexa session (closed on goodbye or session end), and a wake-word filter. StatusIntent stays local; visual questions with a frame use the local brain; any Friday failure falls back to the local brain inside the 8 s budget. See `docs/integrations/friday.md`.
  Still to do on the real Echo (with WI-10): "Alexa, ask Friday ..." through the tunnel with Friday on :8110.
- **WI-12 Friday session control** [after WI-6]
  `POST /friday/start|stop` on alexa-bridge, an Alexa trigger ("Alexa, turn on Friday" via Voice Monkey routine trigger), and the dashboard button. Local room client: mic in, Echo as Bluetooth speaker out.

### Wave 4: deploy to the Legion
- **WI-13 Legion appliance** [blocked: B-7] [M3]
  - Base system: Ubuntu Server 24.04 + NVIDIA driver, uv, systemd units per service (or one `oculus.target`).
  - Hardware access: udev rules for `/dev/ttyACM*` and the camera.
  - Laptop-as-server settings: ignore lid close, `ideapad_laptop conservation_mode=1`, BIOS power-on after AC loss.
  - Networking: a named Cloudflare tunnel on your own domain (fixes I-8), and the dashboard on Tailscale only.
  - Done when: it survives a reboot with everything back up and the Echo still answering.

### Wave 5: phone control + room automations (planned 2026-12-02)
Goal: control the room from anywhere (Telegram + Alexa app on the phone), and give the smart lights real jobs. The room is a bedroom, so: local-first, privacy mode one tap away, no night-vision features, nothing public except the `/alexa` and `/webhook/*` paths.
Hardware reality: one pan servo, a 10+ year old Microsoft LifeCam, an Arduino Uno (no wifi, USB via the laptop), smart lights, no other smart devices.

- **WI-17 Public address (Tailscale Funnel / ngrok)** [blocked: B-8, do on M2 or M3] [M2/M3]
  Install Tailscale on M2 (then M3). Enable HTTPS and Funnel. Serve alexa-bridge `:8200` at `/alexa` and n8n `:5678` at `/webhook/`. Put the stable URL into the Alexa console endpoint (fixes I-8) and n8n `WEBHOOK_URL`. If Tailscale is unavailable, use an ngrok free static domain (account + auth token go in the machine's `.env` only, never in chat or git).
  Done when: the address survives a restart and the Alexa console Test tab passes through it.
- **WI-18 n8n + Telegram bot** [todo, after WI-17] [M2 first, then M3]
  n8n in Docker (or npm: it is already installed on M1 via nvm). Telegram Trigger with the webhook secret token, a chat-ID allowlist as the first node, then: text/voice note -> alexa-bridge `/ask` (Friday) -> reply; commands for privacy mode, look left/center/nod, lights on/off, snapshot. Risky actions ask for a confirmation reply.
  Done when: from mobile data (not the home wifi), a Telegram message reaches Friday and the answer comes back, and a message from any other chat ID is ignored.
- **WI-19 Outgoing event webhooks from our services to n8n** [todo] [any]
  Small addition (contract proposal needed): nudge or the dashboard POSTs events (`arrived`, `left`, `stress_high`, `break_due`, `person_entered`) to a configurable `N8N_WEBHOOK_URL`, with an HMAC header. Degrades quietly if n8n is down.
- **WI-20 Smart-light control** [blocked: B-9] [any]
  A `lights` adapter (local API for the light brand, or a Voice Monkey routine trigger as the fallback) with `set(scene|brightness|colour_temp)`. Exposed to n8n and later to Friday as a tool.
- **WI-21 Light behaviours** [after WI-19, WI-20]
  1. Stress-reactive lighting (warm/dim when stress stays high, cool/bright in focus mode). 2. Lights as silent nudges (pulse for break/stand up; saves the 200/month Voice Monkey budget). 3. Sunrise alarm with anti-snooze (lights ramp, the Echo repeats until vision sees you up). Also: presence lights, and raising the lights a little when vision reports poor rPPG quality.
- **WI-22 Friday gets actions (this is WI-6, scoped for the phone)** [todo, needs D-1 option B]
  Friday needs tools before "turn on my lights" or "look left" works from the phone: `get_user_state`, `describe_scene`, `nod`/`shake`/`move_camera`, `set_mode`, `set_lights`, `announce_on_echo`. Same work as WI-6, plus the lights tool.
- **WI-23 Uno add-ons** [optional] [M2]
  A physical privacy button (press = privacy mode + servo looks at the wall, `look_away` already exists), a status LED ring for stress/mode, a PIR sensor, a temperature sensor, and an IR LED that learns the fan remote (blocked on B-10). No DIY mains relay; use a smart plug if the fan has no IR remote.
- **WI-24 Scheduled night privacy** [todo] [any]
  `/mode privacy` on a schedule (for example 23:00-07:00) plus a manual override from the phone and a visible indicator. A physical lens cover is recommended.
- **WI-25 Security alerts for your own room** [after WI-18, WI-19]
  If vision sees a person while you are away (phone-location routine, or you set away mode from Telegram): lights on plus a snapshot to Telegram. Not a real CCTV (indoor only, one axis, weak in low light).
- **WI-27 Music-reactive pulse lighting** [after WI-20] [any]
  A `light mode` setting decides what drives the lights: `stress`, `workout`, `music`, `idle`. Music mode: the laptop listens (mic or system-audio loopback), finds beat/BPM/energy with an FFT, and pulses the lights. Smart bulbs lag 100-300 ms and take only a few updates a second, so this means pulses and colour washes, not tight beat-for-beat flashing.
  Stage 1 ($0): the existing smart lights, driven by the laptop mic. Proves the idea.
  Stage 2 (optional, about $45): ESP32 + WLED + 5 m WS2812B strip + 5V 10A supply + level shifter, capacitor, fuse, connectors, and an INMP441 I2S mic (the strip can then react to music on its own). Gives real beat sync, no lag. The same strip can show stress, workout reps and "Friday is listening". WLED has a JSON API, so n8n and Friday can control it. Wiring notes: 74AHCT125 level shifter, 330-470 ohm resistor on the data line, 1000 uF capacitor across the power, inline fuse, reputable 5V supply (low voltage only, no mains wiring).
  Done when: "Friday, music mode" (voice or Telegram) makes the lights pulse to what the room is playing, and any other mode takes over cleanly.
- **WI-28 Emotion-aware music** [after WI-20, needs Spotify Premium for playback control (B-12)] [any]
  Stress high -> calm playlist; focus mode -> instrumental; workout mode -> high tempo. Start with fixed rules through n8n. Later, a bandit learns which playlist actually lowers stress (WI-30).
- **WI-29 Digital Trainer in vision (workout mode)** [todo] [M2]
  The Digital Trainer v1 (`~/Desktop/side-projs/MyIdeas/Digital-Trainer`, local-only, no remote yet: squat, curl, push-up; MediaPipe pose; state-machine rep counting; 14 tests passing) becomes a workout mode of the vision service, reading the same frames so there is still one camera owner, and the servo can follow you during sets. Emits rep/set events (webhook to n8n, SSE). Friday coaches by voice, lights pulse on each rep (rep events arrive every few seconds, so bulb latency does not matter; this is the best light use for slow bulbs), and a summary goes to Telegram/Obsidian. Port the code into this repo as a module (it is your own code, so no licence issue) and keep its tests. Limits: one 2D camera cannot judge knee valgus or spinal rounding; the old LifeCam will miss fast reps; the camera must see the whole body from the side; feedback only, not medical advice.
- **WI-30 Nudges that learn (contextual bandit)** [todo; start logging now] [any]
  Today's nudge rules are fixed thresholds. Log every nudge (type, light scene, silent pulse, Echo line, Telegram message), the context (stress, hour, activity) and the outcome (stress 15 min later, dismissed/snoozed) into the dashboard DB from the start, so there is data later. Then a contextual bandit picks the action. Needs 1-2 weeks of data before it means anything. Ties into AI-RL and gives a "random vs learned nudges" chart.
- **WI-26 Extras backlog** (pick later): anti-snooze morning briefing, "where did I leave my keys" (periodic sweep + vision model log), gesture control, mood/stress journal to Notion or Obsidian, day timelapse, outfit check, posture and phone-distraction coach, desk-companion idle behaviours. More ideas: look-to-talk Friday with no wake word (LiveKit side, mic + Echo over Bluetooth); mock interview / presentation coach (eye contact, expression, stress, filler words, pace, scorecard); read my notes (OCR a whiteboard or page into Obsidian/Notion); focus sessions with a score and streaks; weekly quantified-self report (stress, HR, desk hours, calendar, commits) into Obsidian; a little LED-matrix/OLED face for Friday on the Uno; a physical control panel (privacy/focus/lights buttons, dimming knob); an LDR light sensor; lights as an ambient display (stress drift, message pulse, weather colour); a watchdog that sends Telegram alerts and auto-restarts services (important once it runs 24/7); a private local-AI mode on the Legion (Ollama + Whisper) so no snapshot leaves the house.

Resume checklist for M2 and M3 (do in this order):
1. `git pull` main, read this file and `docs/integrations/friday.md`.
2. Install Tailscale (https://tailscale.com/download), sign in, enable HTTPS certificates and Funnel in the admin console (B-8 resolved on that machine).
3. Install Docker (or use npm n8n). Start n8n with `WEBHOOK_URL` set to the Funnel address.
4. Run Friday with `PORT=8110`, set `FRIDAY_URL`/`FRIDAY_API_KEY` in `services/alexa-bridge/.env` (see `docs/integrations/friday.md`).
5. Create a Telegram bot with BotFather, note your numeric chat ID (use `@userinfobot`), keep the bot token in n8n credentials only.
6. Tell the next agent your light brand, fan IR remote yes/no, and phone type (B-9, B-10, B-11).

### Small fixes (good first tasks, any machine)
- **WI-14** [review (M1, `wi-14-small-fixes`)]: fix I-1, I-5, I-6 and I-9; move `/stress/history` to the dashboard memory API (I-4).

## 5. Recommended next session (M2, Arduino laptop)
Order: **WI-7** (firmware + flash) → **WI-9** (camera tuning, with real hardware attached) → **WI-6** (Friday, once D-1 is decided).
Repos side by side on M2:
```
~/code/Oculus-AI      git clone https://github.com/SiddTayi/Oculus-AI.git   (public; push branches, PR into main)
~/code/Follow-Cam     git clone https://github.com/sid-tayi-rp/Follow-Cam    (private, read-only reference)
~/code/Friday-Voice   git clone https://github.com/sid-tayi-rp/Friday-Voice  (private; WI-6 changes go here, on its own branch)
```

## 6. How to pick up work (for humans and AI assistants)
1. `git pull` on main. Read AGENTS.md, this file, then the spec for your item (`docs/specs/`).
2. Pick a `todo` item that isn't blocked and fits your machine. Mark it `in-progress (<you>, <branch>)` in this file in your first commit.
3. Branch `wi-<n>-<slug>` (e.g. `wi-9-camera-tuning`), do the work, and keep the tests passing.
4. Push the branch and open a PR into main. Update this file (status, new issues). The reviewer merges.

## 7. Decision log
- Echo integration is a custom skill (self-hosted endpoint) + Voice Monkey announcements + the Echo as a Bluetooth speaker for Friday. The Echo's wake word and mic can't be replaced.
- Local-first: frames never leave the machine except a single snapshot for visual LLM questions.
- One camera owner (vision). Everything else uses its HTTP/SSE/LiveKit contracts (docs/specs/00-overview.md).
- Develop on macOS, deploy on the Legion (Ubuntu). No OS-specific paths anywhere.
- Opus plans, scopes and reviews; Sonnet implements, one branch per work item.
- 2026-12-02: phone control = Alexa app (works through the existing skill) + Telegram via n8n. Real voice from the phone later over Tailscale to Friday's web page. n8n lives on the Legion. Public address starts with Tailscale Funnel (D-4); M1 cannot reach Tailscale (B-8), so tunnel and camera run only on M2/M3 (I-16).
- 2026-12-02: PS5 screen sync (HDMI splitter + capture card + HyperHDR, about $100-155) is OUT of scope for now. Lighting scope is music-reactive pulses first ($0 with the existing lights, optional $45 WLED strip), plus stress, workout and nudge lighting. Revisit only if wanted later.
- 2026-12-02: bedroom constraints: no night-vision features (old LifeCam), privacy mode must be one tap away, no DIY mains wiring.
