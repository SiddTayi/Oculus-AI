# Oculus-AI — Architecture & Build Plan (v0, pre-inputs)

**Goal:** Turn an Echo (2nd gen) + pan-servo webcam + Arduino Uno + Friday (LiveKit voice agent) into one always-on, vision-aware home assistant running on a Lenovo Legion Y7000P.

**Status:** Vision/architecture draft. Task-level implementation plans per phase get written once Friday's repo, the face-tracker code, and Legion specs are in hand.

---

## 1. The hard constraint (and how we beat it)

An Echo 2 is a closed device. We cannot change its wake word, read its microphone, or swap its brain. So "giving Alexa AI + vision" means wiring into the four doors Amazon leaves open:

| Door | Direction | How | What it gives us |
|---|---|---|---|
| A. Custom Skill "Friday" | Echo -> us | Alexa Skills Kit, HTTPS endpoint on the Legion via Cloudflare Tunnel | "Alexa, ask Friday what am I holding?" Request/response, **8s budget** (use the Progressive Response API to say "let me look..." while the LLM works) |
| B. Announcements | us -> Echo | Voice Monkey `/announce` API (or the Alexa Media Player HA integration; its login flow is flaky now) | Proactive speech: "Sid, you've been tense for 40 minutes, stand up." |
| C. Bluetooth speaker | Legion -> Echo | Pair the Echo as an A2DP sink | Full-duplex, real-time Friday (LiveKit) talking through the Echo's speaker, with a mic on the Legion/webcam |
| D. Smart-home devices | Echo -> us | Emulated Hue / HA virtual switches, or Voice Monkey routine triggers | "Alexa, turn on Friday" / "Alexa, turn on focus mode" fires our webhooks |

Door A gives quick Q&A, B makes it proactive, C gives real conversations, and D starts and stops modes by voice. Used together, Alexa becomes the front door and Friday does the actual work.

## 2. System architecture

```
                 ┌──────────────────── Legion Y7000P (Ubuntu Server, docker compose) ─────────────────────┐
 Webcam ──USB──▶ │ oculus-vision (Python)                                                                  │
                 │   MediaPipe FaceLandmarker (478 pts + 52 blendshapes) ──▶ expression, gaze, blink, yaw  │
                 │   rPPG (POS/CHROM) ──▶ heart rate, HRV                                                  │
                 │   stress model = f(HR, HRV, brow-furrow, blink rate, jaw tension, posture)              │
                 │   PID tracker ──serial──▶ Arduino Uno ──▶ servo           ◀── "look at X" commands      │
                 │   publishes: state events ──▶ event bus  |  video track ──▶ LiveKit room                 │
                 │                                                                                          │
                 │ event bus (Redis pub/sub or MQTT)  +  SQLite timeline (mood/stress/presence history)    │
                 │                                                                                          │
                 │ friday-agent (LiveKit Agents, Python)                                                    │
                 │   realtime model w/ video_input (Gemini Live / OpenAI Realtime) or STT-LLM-TTS + frames │
                 │   tools: get_user_state, get_history, snapshot_and_describe, move_camera, nod/shake,    │
                 │          announce_on_echo, set_mode, remember/recall                                     │
                 │                                                                                          │
                 │ alexa-bridge (FastAPI + ask-sdk)  ◀── Cloudflare Tunnel ◀── Alexa cloud (Door A)        │
                 │ nudge-engine (rules + LLM) ──▶ Voice Monkey ──▶ Echo (Door B)                           │
                 │ dashboard (web) — live feed, vitals, timeline, controls (Tailscale-only)                │
                 └──────────────────────────────────────────────────────────────────────────────────────────┘
                                   Bluetooth A2DP ──▶ Echo speaker (Door C)
```

Design rules:
- **Vision is the source of truth.** It runs all the time, on-device, and publishes small JSON state at 2-5 Hz. Raw video never leaves the machine unless an LLM call explicitly asks for a frame.
- **Friday is the brain, and Alexa is one of its surfaces.** Every path (skill, BT voice, dashboard) goes to the same agent and memory.
- **The servo becomes body language** as well as tracking: nod and shake while talking, turn toward a new person who walks in, "look away" privacy mode.
- **Local-first, cloud when needed.** Local: tracking, expressions, rPPG, wake/VAD, optionally a small VLM (Moondream/Qwen-VL) on the Legion GPU. Cloud: realtime voice LLM.

## 3. Feature menu (pick the pitch)

Tier 1 — the demo that sells it
1. "Alexa, ask Friday how stressed am I?" → "Heart rate around 88, you've been frowning on and off for 20 minutes. Peak was during your 3pm call."
2. "Alexa, ask Friday what am I holding?" → snapshot → VLM → spoken answer.
3. Proactive nudges through the Echo: sustained stress, 90 minutes without moving, slouching, late-night fatigue (PERCLOS/blinks).
4. "Alexa, turn on Friday" → a LiveKit realtime session opens, with Friday's voice coming out of the Echo and the camera feed going in.

Tier 2 — wow factor
5. Presence: the camera turns toward whoever enters, and Friday greets known faces or tells you "someone's behind you".
6. Daily debrief: "Alexa, ask Friday how was my day?" → mood/stress timeline summary.
7. Focus mode: Alexa trigger → do-not-disturb, Pomodoro, and Friday only interrupts when stress spikes.
8. Gesture control: thumbs up, palm to pause music, and so on (MediaPipe Gesture Recognizer).

Tier 3 — later
9. Emotion-aware music (route through Alexa routines).
10. Multi-room: phone or second camera joins the same LiveKit room.

## 4. Repo layout (monorepo)

```
Oculus-AI/
  services/vision/        # capture, tracking, expressions, rPPG, stress, serial servo, LiveKit video publisher
  services/friday/        # existing Friday agent, extended with vision tools (imported from user's repo)
  services/alexa-bridge/  # ASK custom skill endpoint + announce client + smart-home triggers
  services/nudge/         # rules engine on the event bus
  services/dashboard/     # web UI
  firmware/servo_uno/     # Arduino sketch: serial protocol (angle, speed, nod, shake, center)
  shared/                 # event schemas (pydantic), config
  deploy/                 # docker-compose, systemd, cloudflared, udev rules for /dev/ttyACM0 + camera
  docs/
```

## 5. Phases & agent team

Agents (delegated subagents, one workstream each, with a reviewer gate per phase):
- **Architect/Reviewer** — interfaces, event schemas, reviews every PR
- **Vision engineer** — tracking, blendshapes, rPPG, stress score
- **Firmware engineer** — Uno serial protocol, smooth servo motion (no jitter, deadband, easing)
- **Voice/LiveKit engineer** — merges Friday, adds tools + video input
- **Alexa engineer** — skill model, endpoint, request verification, progressive responses, Voice Monkey
- **DevOps** — Legion as an appliance

Phase 0 — Inputs (blocked on user): Friday repo, current face-tracker code + Arduino sketch, Legion model/GPU, LLM provider/budget.
Phase 1 — Legion appliance: Ubuntu Server 24.04, NVIDIA driver, docker, Tailscale, lid-close = ignore, battery conservation mode (ideapad_laptop `conservation_mode=1`, important for a laptop that stays plugged in 24/7), auto-boot on power restore, udev rules.
Phase 2 — Vision service v1: port the existing tracker, add a PID + serial protocol, blendshape expressions, state events. Exit: the servo follows smoothly and `/state` returns expression and presence.
Phase 3 — Vitals: rPPG heart rate + blink/PERCLOS + stress score, calibrated against a smartwatch. Exit: HR within about 5 bpm of the watch in good light.
Phase 4 — Friday + vision: vision publishes a video track to LiveKit, Friday gets `video_input` and state tools, plus servo body-language tools. Exit: a live conversation where Friday comments correctly on what it sees.
Phase 5 — Alexa skill (Door A): Cloudflare Tunnel, ASK skill "Friday" in dev mode (no certification needed for personal use), intents for state/vision/free-form questions, answers in under 8s. Exit: the four Tier-1 questions work on the Echo.
Phase 6 — Proactive (Doors B + D): nudge engine + Voice Monkey + Alexa trigger switches. Exit: a stress nudge plays on the Echo, and "turn on Friday" starts a BT voice session.
Phase 7 — Memory + dashboard + daily debrief.

## 6. Risks / open questions
- **8s skill timeout:** use a fast model for skill answers, progressive responses, and precomputed state (vision already knows the answer, so no LLM call is needed for "how stressed am I").
- **Alexa skill re-prompt UX:** each skill turn is one-shot. Long conversations belong on Door C (BT + LiveKit).
- **Echo BT + Alexa mic coexistence:** the Echo will still hear "Alexa" while it plays Friday audio, and our mic will hear the Echo (echo cancellation in LiveKit helps, but test it early).
- **Voice Monkey** is a third-party service with free-tier limits. The fallback is the Alexa Media Player integration (its Amazon login is currently brittle).
- **rPPG accuracy** depends a lot on lighting and motion, and the servo moving the camera adds motion artifacts. Estimate HR only when tracking is stable.
- **Stress** is an estimate, not a diagnosis. Present it as "tension signals", calibrated per user.
- **Privacy:** local by default, a physical "look away" servo position, and no frames stored unless opted in.
