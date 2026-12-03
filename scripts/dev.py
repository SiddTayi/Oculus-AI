#!/usr/bin/env python3
"""Oculus-AI dev runner (stdlib only): `python3 scripts/dev.py [--camera 0] [--servo serial] [--tunnel]`.

Starts vision(8100), alexa-bridge(8200), nudge(8300), dashboard(8400) with `uv run <entry>` in their dirs,
wires their URLs, prefixes each log line with the service name, waits for /health, prints a table, and stops
everything on Ctrl-C / SIGTERM.

Env precedence for values the runner provides: real environment > the service's own .env > runner default.
Pass --override-env to make the runner's wiring win over both.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COLORS = {"vision": "36", "alexa-bridge": "35", "nudge": "33", "dashboard": "32", "tunnel": "34"}
HEALTH_TIMEOUT_S = 30.0


@dataclass
class Service:
    name: str
    dir: str
    entry: str
    port: int
    health: str = "/health"

    @property
    def cwd(self) -> Path:
        return ROOT / self.dir

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


SERVICES = [
    Service("vision", "services/vision", "oculus-vision", 8100),
    Service("alexa-bridge", "services/alexa-bridge", "alexa-bridge", 8200),
    Service("nudge", "services/nudge", "oculus-nudge", 8300),
    Service("dashboard", "services/dashboard", "oculus-dashboard", 8400),
]
BY_NAME = {s.name: s for s in SERVICES}


def parse_env_file(path: Path) -> dict[str, str]:
    """Minimal .env reader (KEY=value, # comments, optional quotes). Enough to know which keys are set."""
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(errors="replace").splitlines():
        m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", line)
        if not m:
            continue
        val = m.group(2).strip()
        if val[:1] in "\"'" and val[-1:] == val[:1] and len(val) > 1:
            val = val[1:-1]
        else:
            val = re.split(r"\s+#", val, maxsplit=1)[0].strip()
        out[m.group(1)] = val
    return out


def wiring(camera: str, servo: str | None) -> dict[str, dict[str, str]]:
    """Per-service env the runner would like to provide."""
    v, b, n = BY_NAME["vision"].url, BY_NAME["alexa-bridge"].url, BY_NAME["nudge"].url
    vision = {"CAMERA_SOURCE": camera, "DASHBOARD_URL": BY_NAME["dashboard"].url}
    if servo:
        vision["SERVO"] = servo
    return {
        "vision": vision,
        "alexa-bridge": {"VISION_URL": v, "VISION_MOCK": "false"},
        "nudge": {"VISION_URL": v, "ALEXA_BRIDGE_URL": b, "DASHBOARD_URL": BY_NAME["dashboard"].url},
        "dashboard": {"VISION_URL": v, "ALEXA_BRIDGE_URL": b, "NUDGE_URL": n},
    }


def build_env(
    svc: Service,
    provided: dict[str, str],
    force: set[str] | bool = False,
    base: dict[str, str] | None = None,
    notes: list[str] | None = None,
) -> dict[str, str]:
    """Child env: base env + `provided` for keys not already set (environment or the service's .env).

    `force` is True (override everything) or a set of keys that always win (explicit CLI flags).
    """
    env = dict(os.environ if base is None else base)
    env.pop("VIRTUAL_ENV", None)  # let `uv run` use the service's own .venv
    dotenv = parse_env_file(svc.cwd / ".env")
    for key, val in provided.items():
        forced = force is True or (isinstance(force, set) and key in force)
        if not forced and key in env:
            if env[key] != val and notes is not None:
                notes.append(f"{svc.name}: environment has {key}={env[key]!r}, keeping it (runner wanted {val!r})")
            continue
        if not forced and key in dotenv:
            if dotenv[key] != val and notes is not None:
                notes.append(f"{svc.name}: .env has {key}={dotenv[key]!r}, keeping it (runner wanted {val!r})")
            continue
        env[key] = val
    return env


def log_line(name: str, text: str, lock: threading.Lock = threading.Lock()) -> None:
    color = COLORS.get(name, "37")
    tag = f"{name:<12}"
    if sys.stdout.isatty():
        tag = f"\033[{color}m{tag}\033[0m"
    with lock:
        print(f"{tag} | {text}", flush=True)


@dataclass
class Stack:
    camera: str = "mock"
    servo: str | None = None
    force: set[str] | bool = False
    extra_env: dict[str, dict[str, str]] = field(default_factory=dict)  # per-service, always wins
    procs: dict[str, subprocess.Popen] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    public_url: str | None = None

    def _spawn(self, name: str, cmd: list[str], cwd: Path, env: dict[str, str], on_line=None) -> None:
        p = subprocess.Popen(
            cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            bufsize=1, start_new_session=True,  # own process group so we can stop uv + its child together
        )
        self.procs[name] = p

        def pump() -> None:
            assert p.stdout is not None
            for line in p.stdout:
                line = line.rstrip()
                log_line(name, line)
                if on_line:
                    on_line(line)

        threading.Thread(target=pump, name=f"log-{name}", daemon=True).start()

    def start(self) -> None:
        if shutil.which("uv") is None:
            raise SystemExit("uv not found on PATH (https://docs.astral.sh/uv/)")
        want = wiring(self.camera, self.servo)
        for svc in SERVICES:
            provided = dict(want[svc.name])
            forced = set(self.force) if isinstance(self.force, set) else self.force
            env = build_env(svc, provided, forced, notes=self.notes)
            env.update(self.extra_env.get(svc.name, {}))
            self._spawn(svc.name, ["uv", "run", svc.entry], svc.cwd, env)
        for n in self.notes:
            log_line("runner", "note: " + n)

    def start_tunnel(self) -> None:
        if shutil.which("cloudflared") is None:
            log_line("tunnel", "cloudflared not found; install it (brew install cloudflared) to use --tunnel")
            return

        def on_line(line: str) -> None:
            m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
            if m and not self.public_url:
                self.public_url = m.group(0)
                log_line("tunnel", f"public Alexa endpoint: {self.public_url}/alexa")

        self._spawn("tunnel", ["cloudflared", "tunnel", "--url", BY_NAME["alexa-bridge"].url.replace("127.0.0.1", "localhost")],
                    ROOT, dict(os.environ), on_line)

    def wait_healthy(self, timeout: float = HEALTH_TIMEOUT_S) -> dict[str, tuple[bool, str]]:
        deadline = time.monotonic() + timeout
        status: dict[str, tuple[bool, str]] = {s.name: (False, "waiting") for s in SERVICES}
        while time.monotonic() < deadline and not all(ok for ok, _ in status.values()):
            for svc in SERVICES:
                if status[svc.name][0]:
                    continue
                p = self.procs.get(svc.name)
                if p is not None and p.poll() is not None:
                    status[svc.name] = (False, f"exited ({p.returncode})")
                    continue
                try:
                    with urllib.request.urlopen(svc.url + svc.health, timeout=1.5) as r:
                        status[svc.name] = (200 <= r.status < 300, f"HTTP {r.status}")
                except (urllib.error.URLError, OSError) as e:
                    status[svc.name] = (False, type(e).__name__)
            if all(ok or "exited" in d for ok, d in status.values()):
                break
            time.sleep(0.4)
        return status

    def summary(self, status: dict[str, tuple[bool, str]]) -> str:
        rows = [f"{'service':<13}{'port':<7}{'status':<8}detail", "-" * 44]
        for svc in SERVICES:
            ok, detail = status[svc.name]
            rows.append(f"{svc.name:<13}{svc.port:<7}{'OK' if ok else 'FAIL':<8}{detail}")
        return "\n".join(rows)

    def stop(self, grace_s: float = 8.0) -> None:
        for p in self.procs.values():
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    pass
        deadline = time.monotonic() + grace_s
        for p in self.procs.values():
            try:
                p.wait(max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
                p.wait()
        self.procs.clear()


def port_in_use(port: int) -> bool:
    import socket

    with socket.socket() as sk:
        sk.settimeout(0.3)
        return sk.connect_ex(("127.0.0.1", port)) == 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Run the whole Oculus-AI stack locally.")
    ap.add_argument("--camera", default=None, help="CAMERA_SOURCE for vision: 'mock' (default), 0 for a webcam, a file/URL")
    ap.add_argument("--servo", default=None, choices=["none", "serial"], help="SERVO for vision (default: from its .env)")
    ap.add_argument("--tunnel", action="store_true", help="also run cloudflared and print the public /alexa URL")
    ap.add_argument("--override-env", action="store_true", help="runner wiring wins over environment and service .env files")
    ap.add_argument("--health-timeout", type=float, default=HEALTH_TIMEOUT_S)
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    busy = [f"{s.name}:{s.port}" for s in SERVICES if port_in_use(s.port)]
    if busy:
        print("ports already in use: " + ", ".join(busy) + " (stop the other instance first)", file=sys.stderr)
        return 2
    force: set[str] | bool = True if args.override_env else set()
    if isinstance(force, set):
        if args.camera is not None:
            force.add("CAMERA_SOURCE")
        if args.servo is not None:
            force.add("SERVO")
    stack = Stack(camera=args.camera if args.camera is not None else "mock", servo=args.servo, force=force)
    stopping = threading.Event()

    def on_signal(signum, _frame) -> None:
        stopping.set()

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)
    try:
        stack.start()
        if args.tunnel:
            stack.start_tunnel()
        status = stack.wait_healthy(args.health_timeout)
        print("\n" + stack.summary(status))
        print("\nDashboard: http://localhost:8400   (Ctrl-C stops everything)\n", flush=True)
        while not stopping.is_set():
            dead = [n for n, p in stack.procs.items() if p.poll() is not None]
            if dead:
                log_line("runner", f"{', '.join(dead)} exited; stopping the rest")
                break
            stopping.wait(0.5)
    finally:
        stack.stop()
        log_line("runner", "all services stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
