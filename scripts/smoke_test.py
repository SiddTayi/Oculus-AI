#!/usr/bin/env python3
"""End-to-end smoke test (stdlib only): `python3 scripts/smoke_test.py`.

Starts the whole stack with the mock camera (via dev.Stack), checks every service, proves alexa-bridge reads REAL
vision state (not its built-in mock) and tears everything down, verifying no port stays bound.
ALEXA_VERIFY_SIGNATURE=false is set for this run only (child env), never written to any .env.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dev  # noqa: E402

V, B, N, D = (dev.BY_NAME[n].url for n in ("vision", "alexa-bridge", "nudge", "dashboard"))
results: list[tuple[str, bool, str]] = []


def http(method: str, url: str, body: dict | None = None, timeout: float = 10.0) -> tuple[int, bytes]:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def jget(url: str) -> dict:
    code, raw = http("GET", url)
    assert code == 200, f"GET {url} -> {code}"
    return json.loads(raw)


def check(name: str, fn) -> None:
    try:
        detail = fn() or ""
        results.append((name, True, str(detail)))
    except Exception as e:  # noqa: BLE001
        results.append((name, False, f"{type(e).__name__}: {e}"))


def status_speech() -> str:
    req = {"type": "IntentRequest", "intent": {"name": "StatusIntent", "slots": {}},
           "requestId": f"amzn1.echo-api.request.{uuid.uuid4()}", "timestamp": datetime.now(timezone.utc).isoformat(),
           "locale": "en-US"}
    env = {"version": "1.0", "session": {"new": True, "sessionId": "smoke", "application": {"applicationId": ""}, "attributes": {}},
           "context": {"System": {"application": {"applicationId": ""}}}, "request": req}
    code, raw = http("POST", B + "/alexa", env)
    assert code == 200, f"POST /alexa -> {code} {raw[:200]!r}"
    speech = json.loads(raw)["response"]["outputSpeech"]
    return speech.get("text") or speech.get("ssml") or ""


def wait_speech(pred, timeout: float = 15.0) -> str:
    end, s = time.monotonic() + timeout, ""
    while time.monotonic() < end:
        s = status_speech()
        if pred(s):
            return s
        time.sleep(0.5)
    raise AssertionError(f"speech never matched; last: {s!r}")


def t_health() -> str:
    for name, url in (("vision", V), ("bridge", B), ("nudge", N), ("dashboard", D)):
        h = jget(url + "/health")
        assert h.get("ok") is not False, f"{name} health {h}"
    return "4/4 /health ok"


def t_vision_state() -> str:
    from_state = {"ts", "present", "faces", "mode", "tracking", "expression", "vitals", "stress", "session"}
    st = jget(V + "/state")
    assert set(st) == from_state, set(st) ^ from_state
    assert set(st["vitals"]) == {"heart_rate_bpm", "hr_confidence", "blink_rate_per_min", "perclos"}
    assert {"score", "level", "calibrated", "drivers", "minutes_elevated"} <= set(st["stress"])
    return f"present={st['present']} faces={st['faces']} mode={st['mode']}"


def t_bridge_real_vision() -> str:
    assert jget(B + "/health")["vision"] is True, "bridge cannot reach vision"
    # Wait until the mock camera's face is seen so the bridge speaks about a present user.
    end = time.monotonic() + 15
    while not jget(V + "/state")["present"] and time.monotonic() < end:
        time.sleep(0.4)
    live = wait_speech(lambda s: "can't see you" not in s and "offline" not in s)
    # Discriminator: the bridge's built-in mock is always "present"; privacy makes REAL vision report absent.
    code, _ = http("POST", V + "/mode", {"mode": "privacy"})
    assert code == 200, f"POST /mode -> {code}"
    try:
        away = wait_speech(lambda s: "can't see you" in s)
    finally:
        http("POST", V + "/mode", {"mode": "normal"})
    return f"present: {live!r} | privacy: {away!r}"


def t_dashboard() -> str:
    code, raw = http("GET", D + "/")
    assert code == 200, f"GET / -> {code}"
    end, frag = time.monotonic() + 10, ""
    while time.monotonic() < end:
        code, raw = http("GET", D + "/fragments/health")
        frag = raw.decode()
        if "vision online" in frag:
            return "/ 200; health fragment: vision online"
        time.sleep(0.5)
    raise AssertionError(f"vision not online in fragment: {frag!r}")


def t_nudge() -> str:
    code, raw = http("GET", N + "/status")
    assert code == 200, f"/status -> {code}"
    return f"/status 200 keys={sorted(json.loads(raw))[:5]}"


def main() -> int:
    busy = [s.name for s in dev.SERVICES if dev.port_in_use(s.port)]
    if busy:
        print(f"ports in use: {busy}; stop them first", file=sys.stderr)
        return 2
    stack = dev.Stack(camera="mock", force=True, extra_env={
        "alexa-bridge": {"ALEXA_VERIFY_SIGNATURE": "false", "VISION_MOCK": "false", "VISION_URL": V},
        "vision": {"CAMERA_SOURCE": "mock", "SERVO": "none"},
    })
    try:
        stack.start()
        status = stack.wait_healthy()
        print("\n" + stack.summary(status) + "\n")
        if not all(ok for ok, _ in status.values()):
            results.append(("services start", False, "not all healthy"))
        else:
            for name, fn in (("health", t_health), ("vision /state shape", t_vision_state),
                             ("bridge reads REAL vision", t_bridge_real_vision), ("dashboard", t_dashboard),
                             ("nudge /status", t_nudge)):
                check(name, fn)
    finally:
        stack.stop()
    time.sleep(0.5)
    leaked = [s.port for s in dev.SERVICES if dev.port_in_use(s.port)]
    results.append(("no ports left bound", not leaked, str(leaked or "8100/8200/8300/8400 free")))
    print("\n=== smoke test ===")
    for name, ok, detail in results:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
