# Multi-machine setup

Yes, clone the repo on every machine. Code moves through GitHub (`SiddTayi/Oculus-AI`); secrets (`.env`) never do.

| Machine | Role | Runs | GitHub account |
|---|---|---|---|
| M1 MacBook | architect / dev, Alexa tunnel | everything in mock mode, alexa-bridge + cloudflared | SiddTayi (owner) |
| M2 Arduino laptop | hardware dev: firmware, camera tuning | vision with `--camera 0 --servo serial`, flashing the Uno | second account (collaborator) |
| M3 Lenovo Legion | always-on deploy target (later, WI-13) | the full stack as systemd services | deploy key or either account |

## 1. Give the second account access (once, on M1 / github.com)
1. github.com/SiddTayi/Oculus-AI → Settings → Collaborators → Add people → the second account → it accepts the invite.
2. Recommended: Settings → Branches → add a rule for `main`: require a pull request before merging. This keeps every machine on the branch + PR flow.

## 2. Each machine (macOS or Ubuntu)
```bash
# tools
curl -LsSf https://astral.sh/uv/install.sh | sh        # uv (Python + deps)
# macOS: brew install git cloudflared arduino-cli
# Ubuntu: sudo apt install git build-essential && (cloudflared / arduino-cli from their docs)

git clone https://github.com/SiddTayi/Oculus-AI.git && cd Oculus-AI

# per-repo identity (important on M2 with the second account)
git config user.name  "<name>"
git config user.email "<email of the account you push with>"

# install + test every service
for s in vision alexa-bridge nudge dashboard; do (cd services/$s && uv sync && uv run pytest -q); done
make -C firmware/servo_uno/test test

# secrets: copy the examples and fill in locally (never commit .env)
for s in vision alexa-bridge nudge dashboard; do cp -n services/$s/.env.example services/$s/.env; done

# run
python3 scripts/dev.py                         # mock camera, http://localhost:8400
python3 scripts/smoke_test.py                  # 6/6 expected
```

### M2 (second GitHub account) authentication
If that laptop already has another GitHub identity, pick one:
- `gh auth login` as the second account (HTTPS), or
- an SSH host alias in `~/.ssh/config`:
  ```
  Host github-alt
    HostName github.com
    User git
    IdentityFile ~/.ssh/id_ed25519_alt
  ```
  then `git clone git@github-alt:SiddTayi/Oculus-AI.git`.

### M2 hardware run
```bash
# Flash firmware (see firmware/servo_uno/README.md), then:
python3 scripts/dev.py --camera 0 --servo serial   # SERIAL_PORT auto-detects /dev/cu.usbmodem* or /dev/ttyACM*
# macOS asks the terminal app for camera permission the first time.
```
Clone the two private repos next to Oculus-AI. Use them for reference and for WI-6 work; don't copy them into Oculus-AI, which is public (see STATUS D-1/D-2):
```bash
cd ~/code
git clone https://github.com/sid-tayi-rp/Follow-Cam      # existing face-follower sketch (WI-7)
git clone https://github.com/sid-tayi-rp/Friday-Voice    # LiveKit voice agent "Friday" (WI-6)
```
That account must be able to push to SiddTayi/Oculus-AI (collaborator, §1).

## 3. Daily flow (any machine)
```bash
git checkout main && git pull
git checkout -b wi-9-camera-tuning      # one branch per work item (docs/STATUS.md)
# ...work, commit...
git push -u origin wi-9-camera-tuning   # open a PR into main; update docs/STATUS.md in the same PR
```
Never push to main directly. Pull main before starting each item to avoid drift between machines.

## 4. Using an AI assistant on any machine
- Claude Code reads `CLAUDE.md`, which imports `AGENTS.md`. Codex and Hermes read `AGENTS.md`.
- Kickoff prompt (paste as-is):

  > Read AGENTS.md and docs/STATUS.md in ~/code/Oculus-AI. I'm on machine M2 (Arduino laptop, webcam + Uno attached). The private repos ~/code/Follow-Cam (my old face-follower sketch) and ~/code/Friday-Voice (my LiveKit agent "Friday") are next to it, for reference. Never copy their code into Oculus-AI, because it's a public repo. Follow STATUS.md §5: start with WI-7. Tell me the plan first, then implement it on its own branch following the definition of done, update docs/STATUS.md in the same branch, push, and open a PR.

  For the Friday work later:

  > Read AGENTS.md, docs/STATUS.md and docs/specs/03-friday.md in ~/code/Oculus-AI, then read ~/code/Friday-Voice. Do WI-6: resolve the [RECONCILE] markers against the real Friday code and propose the integration (option B in STATUS D-1 unless I say otherwise). Show me the plan before writing code.
