# Oculus-AI: rules for every agent (Claude Code, Codex, Hermes) and human in this repo

## What this is
An always-on assistant that gives an Amazon Echo AI and vision. A webcam on an Arduino pan servo tracks the
user's face. Python services estimate expression, heart rate (rPPG) and stress, answer "Alexa, ask Friday ..."
through a self-hosted Alexa skill, make the Echo speak proactively, and (soon) hand long conversations to Friday,
a LiveKit voice agent.

## Read in this order
1. `docs/STATUS.md`: what works, blockers, issues, and the work items to pick from. **Start here.**
2. `docs/specs/00-overview.md`: services, ports and the contracts between them.
3. The spec for your work item (`docs/specs/01..05`).
4. `docs/SETUP.md`: machine setup (M1 Mac, M2 Arduino laptop, M3 Legion).

## Layout
```
services/vision        8100  camera, face, expressions, tracking, vitals, stress  (uv project)
services/alexa-bridge  8200  Alexa skill endpoint, /announce (Voice Monkey), /ask (LLM brain)
services/nudge         8300  proactive rules engine
services/dashboard     8400  SQLite memory + web UI
firmware/servo_uno           Arduino Uno sketch + host C++ tests
scripts/dev.py               start the whole stack;  scripts/smoke_test.py  end-to-end check
docs/                        specs, status board, setup
```

## Branch workflow (multiple machines and GitHub accounts)
- `main` is reviewed, merged code only. **Never commit or push to main directly.**
- One branch per work item: `wi-<n>-<slug>` (for example `wi-9-camera-tuning`). Pull main before you branch.
- Commit early with conventional messages (`feat(vision): ...`, `fix(bridge): ...`, `test(nudge): ...`).
- Push your branch and open a PR into main. A reviewer (the architect) merges it.
- Update `docs/STATUS.md` in the same PR: item status, plus any new issues or blockers you find.
- Several AI agents on one machine at once: give each its own git worktree (`git worktree add ../Oculus-AI-wt/<branch> -b <branch>`).
- Stay inside your work item's files. **Contract files need a proposal first**: `services/vision/src/oculus_vision/models.py`,
  `services/vision/src/oculus_vision/servo.py`, and the contract sections of `docs/specs/00-overview.md`.
  Describe the change in your PR instead of silently changing them.

## Code standards
- Python 3.12, `uv` per service (`uv sync`, `uv add`, `uv run pytest -q`). No global pip installs.
- Config via env / `.env` (pydantic-settings). Keep `.env.example` current. **Never commit secrets or `.env`.**
- Must run on macOS (dev) and Ubuntu (Legion). No hardcoded OS paths, device names or ports outside config.
- Degrade, don't crash, when another service, the camera, the serial port or an API key is missing.
- Tests must pass with NO camera, NO Arduino, NO network and NO API keys. Use fakes.
  Real-hardware or network tests are marked `@pytest.mark.hardware` / `@pytest.mark.network` (skipped by default).
- Small typed modules, YAGNI. Each service keeps its README current.

## Definition of done (the reviewer checks all of these)
1. The work item's acceptance criteria are met, with tests.
2. `uv run pytest -q` passes in every service you touched. `python3 scripts/smoke_test.py` passes if you touched more than one service.
3. The service starts and `/health` responds.
4. No stray files (.venv, .env, model weights, caches, build output).
5. The PR description lists: what changed, test output, deviations from the spec, contract proposals, and hardware test notes.
6. `docs/STATUS.md` is updated.
