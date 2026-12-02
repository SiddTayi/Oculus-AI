# Oculus-AI: rules for every agent working in this repo

Read `docs/specs/00-overview.md` first, then the spec named in your work item (`docs/work-items/`).

## Branch workflow
- `main` is merged and reviewed code only. Never commit to main, never merge, never push.
- Each work item has its own branch and git worktree under `../Oculus-AI-wt/<branch>`. Work ONLY inside your worktree.
- Commit early and often on your branch with conventional messages (`feat(vision): ...`, `test(nudge): ...`).
- Touch only the files your work item owns. If you need a change outside them, especially
  `services/vision/src/oculus_vision/models.py` or `servo.py` (contracts), STOP and describe it in your final report.

## Code standards
- Python 3.12, `uv` per service (`uv add`, `uv run pytest`). No global pip installs.
- Config via env / `.env` (pydantic-settings). Ship a `.env.example`. No secrets in git.
- Must run on macOS (dev) and Ubuntu (Lenovo Legion, deploy). No hardcoded OS paths or device names.
- Degrade, don't crash, when a dependency service, camera, serial port or API key is missing.
- Tests: pytest. They must pass with NO camera, NO Arduino, NO network and NO API keys. Use fakes/fixtures.
  Hardware/network tests are marked `@pytest.mark.hardware` / `@pytest.mark.network` and skipped by default.
- Keep modules small and typed. No over-engineering (YAGNI).
- Each service gets a README with run, test and env instructions.

## Definition of done (reviewer checks all of these)
1. Acceptance criteria in the work item are met, with tests.
2. `uv run pytest -q` passes in the service dir. Paste the output in your report.
3. The service starts (`uv run <entry>`) and `/health` responds, where applicable.
4. Branch commits are clean, with no stray files (.venv, .env, model weights, caches).
5. The final report lists: branch, commits, files changed, test output, deviations from the spec, and contract change proposals.
