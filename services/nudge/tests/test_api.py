import asyncio
import json
from datetime import timedelta

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from oculus_nudge.app import create_app, sse_stream
from oculus_nudge.clock import FakeClock
from oculus_nudge.config import Settings
from conftest import RULES_PATH, local, user_state


@pytest.fixture
def ctx(tmp_path):
    rules = tmp_path / "rules.yaml"
    rules.write_text(RULES_PATH.read_text())
    s = Settings(_env_file=None, nudge_rules_path=str(rules), nudge_state_db=str(tmp_path / "s.db"),
                 alexa_bridge_url="http://bridge.test", vision_url="http://127.0.0.1:9", nudge_monthly_budget=1000)
    clock = FakeClock(local(2026, 12, 1, 12))
    app = create_app(s, clock=clock, start_background=False)
    return TestClient(app), app.state.svc, clock, rules


def test_health_reports_vision_down_without_crashing(ctx):
    client, *_ = ctx
    body = client.get("/health").json()
    assert body["ok"] is True and body["vision_connected"] is False
    assert body["rules_loaded"] and body["rules_count"] == 4 and body["bridge_ok"] is None


def test_status_initial(ctx):
    client, *_ = ctx
    body = client.get("/status").json()
    assert body["mode"] == "normal" and body["snooze_until"] is None and body["last"] == []
    assert set(body["budget"]) == {"allowance_today", "sent_today", "month_sent", "month_remaining"}
    assert body["budget"]["allowance_today"] == 4


def test_mode(ctx):
    client, *_ = ctx
    assert client.post("/mode", json={"mode": "focus"}).status_code == 204
    assert client.get("/status").json()["mode"] == "focus"
    assert client.post("/mode", json={"mode": "party"}).status_code == 422


def test_snooze_roundtrip(ctx):
    client, _, clock, _ = ctx
    r = client.post("/snooze", json={"minutes": 30})
    assert r.status_code == 200 and r.json()["snooze_until"] == (clock.now() + timedelta(minutes=30)).isoformat()
    assert client.get("/status").json()["snooze_until"] == r.json()["snooze_until"]
    assert client.delete("/snooze").json() == {"snooze_until": None}
    assert client.get("/status").json()["snooze_until"] is None
    assert client.post("/snooze", json={"minutes": 0}).status_code == 422
    assert client.post("/snooze", json={"minutes": 481}).status_code == 422


@respx.mock
def test_ack_by_id_and_latest(ctx):
    client, svc, clock, _ = ctx
    respx.post("http://bridge.test/announce").respond(202)

    async def make():
        d = svc.engine.make_decision(svc.ruleset.get("stand_up"), clock.now())
        return await svc.process(d)

    n = asyncio.run(make())
    assert client.post("/ack", json={"response": "helpful"}).status_code == 204  # latest within 15 min
    assert svc.store.get_nudge(n["id"])["response"] == "helpful"
    assert client.post("/ack", json={"nudge_id": n["id"], "response": "dismissed"}).status_code == 204
    assert svc.store.get_nudge(n["id"])["response"] == "dismissed"
    assert client.post("/ack", json={"nudge_id": "nope", "response": "helpful"}).status_code == 404
    clock.advance(timedelta(minutes=16))
    assert client.post("/ack", json={"response": "helpful"}).status_code == 404
    assert client.post("/ack", json={"response": "complied"}).status_code == 422


def test_rules_and_reload_keeps_old_on_invalid(ctx):
    client, _, _, path = ctx
    body = client.get("/rules").json()
    assert body["version"] == 1 and len(body["rules"]) == 5 and body["rules"][0]["for"] == 1200
    path.write_text(path.read_text().replace("cooldown: 60m", "cooldown: 61m"))
    assert client.post("/rules/reload").json()["ok"] is True
    assert client.get("/rules").json()["rules"][0]["cooldown"] == 3660
    path.write_text(path.read_text().replace("priority: low", "priority: urgent"))
    r = client.post("/rules/reload")
    assert r.status_code == 422 and any("priority" in e for e in r.json()["errors"])
    assert client.get("/rules").json()["rules"][0]["cooldown"] == 3660  # old ruleset kept
    path.write_text(":\n  - [")
    assert client.post("/rules/reload").status_code == 422


@respx.mock
def test_rule_test_dry_run_renders_and_governs_without_sending(ctx):
    client, svc, clock, _ = ctx
    route = respx.post("http://bridge.test/announce").respond(202)
    asyncio.run(svc.handle_event("state", user_state(msb=50)))
    r = client.post("/rules/stand_up/test?dry_run=true").json()
    assert r["dry_run"] and r["verdict"]["status"] == "allow"
    assert "50 minutes" in r["decision"]["text"]
    assert not route.called and client.get("/status").json()["last"] == []
    client.post("/mode", json={"mode": "off"})
    assert client.post("/rules/stand_up/test").json()["verdict"]["reason"] == "mode_off"
    assert client.post("/rules/nope/test").status_code == 404


@respx.mock
def test_rule_test_live_sends(ctx):
    client, *_ = ctx
    route = respx.post("http://bridge.test/announce").respond(202)
    r = client.post("/rules/stand_up/test?dry_run=false").json()
    assert r["nudge"]["status"] == "sent" and route.called


def test_sse_stream_emits_nudge_events(ctx):
    _, svc, *_ = ctx

    async def go():
        gen = sse_stream(svc, keepalive_s=0.05)
        assert await gen.__anext__() == ": connected\n\n"
        assert await gen.__anext__() == ": keepalive\n\n"
        svc.hub.publish({"id": "1", "rule_id": "stand_up", "status": "silent"})
        frame = await gen.__anext__()
        await gen.aclose()
        return frame

    frame = asyncio.run(go())
    assert frame.startswith("event: nudge\n")
    assert json.loads(frame.split("data: ", 1)[1]) == {"id": "1", "rule_id": "stand_up", "status": "silent"}
    assert not svc.hub._subs  # unsubscribed on close


def test_events_route_registered(ctx):
    client, *_ = ctx
    assert any(r.path == "/events" for r in client.app.routes)
