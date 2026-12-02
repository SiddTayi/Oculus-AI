"""Dispatcher, phraser and the full pipeline (service) against respx-mocked bridge."""
import httpx
import pytest
import respx

from oculus_nudge.app import build_service
from oculus_nudge.clock import FakeClock
from oculus_nudge.config import Settings
from oculus_nudge.dispatcher import Dispatcher
from oculus_nudge.phraser import Phraser, validate_phrase
from conftest import RULES_PATH, local, user_state

BRIDGE = "http://bridge.test"
ANNOUNCE = f"{BRIDGE}/announce"


def settings(tmp_path, **kw) -> Settings:
    return Settings(
        _env_file=None, alexa_bridge_url=BRIDGE, dashboard_url="http://dash.test", nudge_rules_path=str(RULES_PATH),
        nudge_state_db=str(tmp_path / "s.db"), **kw,
    )


# ---- dispatcher --------------------------------------------------------
@respx.mock
async def test_announce_202_sends_with_source_and_dedupe_key():
    route = respx.post(ANNOUNCE).respond(202, json={"sent": True, "reason": "sent"})
    async with httpx.AsyncClient() as c:
        res = await Dispatcher(c, BRIDGE).send("stand_up", "stand up", "low")
    assert res.outcome == "sent"
    import json
    body = json.loads(route.calls[0].request.content)
    assert body["text"] == "stand up" and body["priority"] == "low" and body["source"] == "nudge"
    assert body["dedupe_key"].startswith("nudge:stand_up:")


@respx.mock
async def test_announce_429_is_blocked_with_reason():
    respx.post(ANNOUNCE).respond(429, json={"sent": False, "reason": "quiet hours"})
    async with httpx.AsyncClient() as c:
        res = await Dispatcher(c, BRIDGE).send("r", "t", "normal")
    assert (res.outcome, res.reason) == ("blocked", "quiet hours")


@respx.mock
async def test_announce_503_is_down():
    respx.post(ANNOUNCE).respond(503, json={"sent": False, "reason": "not configured"})
    async with httpx.AsyncClient() as c:
        d = Dispatcher(c, BRIDGE)
        res = await d.send("r", "t", "normal")
    assert res.outcome == "down" and "not configured" in res.reason and d.bridge_ok is False


@respx.mock
async def test_announce_connection_error_is_down():
    respx.post(ANNOUNCE).mock(side_effect=httpx.ConnectError("refused"))
    async with httpx.AsyncClient() as c:
        res = await Dispatcher(c, BRIDGE).send("r", "t", "normal")
    assert res.outcome == "down"


@respx.mock
async def test_dry_run_never_calls_bridge():
    route = respx.post(ANNOUNCE).respond(202)
    async with httpx.AsyncClient() as c:
        res = await Dispatcher(c, BRIDGE, dry_run=True).send("r", "t", "low")
    assert res.outcome == "dry_run" and not route.called


@respx.mock
async def test_quota_refresh():
    respx.get(f"{BRIDGE}/quota").respond(200, json={"configured": True, "sent_last_hour": 1, "max_per_hour": 6, "quiet_hours": "23-7"})
    async with httpx.AsyncClient() as c:
        d = Dispatcher(c, BRIDGE)
        await d.refresh_quota()
    assert d.bridge_ok and d.quota["max_per_hour"] == 6


# ---- phraser -----------------------------------------------------------
@pytest.mark.parametrize("text,ok", [
    ("Hey, maybe take a short break soon.", True),
    ("You've been stressed for about 20 minutes, take a break?", True),
    ("", False), ("x" * 201, False),
    ("Check https://example.com now", False), ("see example.com", False),
    ("Take a **break**", False), ("# break", False), ("Take a break \U0001F600", False),
    ('"Take a break"', False), ("You have been stressed for 45 minutes", False),
    (None, False), (42, False),
])
def test_validate_phrase(text, ok):
    assert (validate_phrase(text, "stressed about 20 minutes") is not None) == ok


async def _decision(tmp_path, rule="stress_break"):
    svc = build_service(settings(tmp_path), httpx.AsyncClient(), FakeClock(local(2026, 12, 1, 12)))
    d = svc.engine.make_decision(svc.ruleset.get(rule), svc.clock.now())
    return svc, d


@respx.mock
@pytest.mark.parametrize("answer,by", [
    ({"answer": "Time for a quick break, you've earned it."}, "llm"),
    ({"answer": "x" * 300}, "template"),
    ({"answer": "go to http://x.io"}, "template"),
    ({"answer": "Break for 99 minutes"}, "template"),
])
async def test_phraser_validation_and_fallback(tmp_path, answer, by):
    respx.post(f"{BRIDGE}/ask").respond(200, json=answer)
    svc, d = await _decision(tmp_path)
    text, got = await Phraser(svc.http, BRIDGE, True).phrase(d, "fallback")
    assert got == by and (text == "fallback") == (by == "template")


@respx.mock
async def test_phraser_timeout_and_error_fall_back(tmp_path):
    svc, d = await _decision(tmp_path)
    respx.post(f"{BRIDGE}/ask").mock(side_effect=httpx.ReadTimeout("slow"))
    assert await Phraser(svc.http, BRIDGE, True).phrase(d, "fb") == ("fb", "template")
    respx.post(f"{BRIDGE}/ask").respond(500)
    assert await Phraser(svc.http, BRIDGE, True).phrase(d, "fb") == ("fb", "template")


@respx.mock
async def test_phraser_flag_off_or_rule_not_llm_makes_no_call(tmp_path):
    route = respx.post(f"{BRIDGE}/ask").respond(200, json={"answer": "ok"})
    svc, d = await _decision(tmp_path)
    assert (await Phraser(svc.http, BRIDGE, False).phrase(d, "fb"))[1] == "template"
    svc, d2 = await _decision(tmp_path, "stand_up")
    assert (await Phraser(svc.http, BRIDGE, True).phrase(d2, "fb"))[1] == "template"
    assert not route.called


# ---- pipeline ----------------------------------------------------------
async def stressed_for(svc, minutes):
    for _ in range(minutes * 60 + 1):
        await svc.handle_event("state", user_state(level="elevated", score=70))
        svc.clock.advance(1)


@respx.mock
async def test_pipeline_sent_counts_budget(tmp_path):
    route = respx.post(ANNOUNCE).respond(202, json={"sent": True})
    svc = build_service(settings(tmp_path), httpx.AsyncClient(), FakeClock(local(2026, 12, 1, 12)))
    await stressed_for(svc, 20)
    assert route.call_count == 1
    n = svc.status()["last"][0]
    assert (n["status"], n["rule_id"], n["phrased_by"]) == ("sent", "stress_break", "template")
    assert svc.status()["budget"]["sent_today"] == 1


@respx.mock
async def test_pipeline_429_is_silent_and_costs_nothing(tmp_path):
    respx.post(ANNOUNCE).respond(429, json={"sent": False, "reason": "rate limited"})
    svc = build_service(settings(tmp_path), httpx.AsyncClient(), FakeClock(local(2026, 12, 1, 12)))
    await stressed_for(svc, 20)
    n = svc.status()["last"][0]
    assert (n["status"], n["reason"], n["detail"]) == ("silent", "bridge_rejected", "rate limited")
    assert svc.status()["budget"]["sent_today"] == 0


@respx.mock
async def test_pipeline_503_and_connect_error_are_bridge_down_no_budget(tmp_path):
    route = respx.post(ANNOUNCE).respond(503, json={"sent": False, "reason": "not configured"})
    svc = build_service(settings(tmp_path), httpx.AsyncClient(), FakeClock(local(2026, 12, 1, 12)))
    await stressed_for(svc, 20)
    assert svc.status()["last"][0]["reason"] == "bridge_down"
    route.mock(side_effect=httpx.ConnectError("refused"))
    await svc.process(svc.engine.make_decision(svc.ruleset.get("stand_up"), svc.clock.now()))
    assert svc.status()["last"][0]["reason"] == "bridge_down"
    assert svc.status()["budget"]["sent_today"] == 0


@respx.mock
async def test_pipeline_suppressed_never_calls_bridge_and_publishes(tmp_path):
    route = respx.post(ANNOUNCE).respond(202)
    svc = build_service(settings(tmp_path), httpx.AsyncClient(), FakeClock(local(2026, 12, 1, 12)))
    svc.governor.set_mode("off")
    with svc.hub.subscribe() as q:
        await stressed_for(svc, 20)
        item = q.get_nowait()
    assert not route.called
    assert (item["status"], item["reason"]) == ("suppressed", "mode_off")


@respx.mock
async def test_acceptance_replay_twice_one_sent_one_cooldown(tmp_path):
    respx.post(ANNOUNCE).respond(202)
    svc = build_service(settings(tmp_path), httpx.AsyncClient(), FakeClock(local(2026, 12, 1, 12)))
    await stressed_for(svc, 25)
    for _ in range(120):
        await svc.handle_event("state", user_state(level="low", score=10))
        svc.clock.advance(1)
    await stressed_for(svc, 25)
    got = sorted((n["status"], n["reason"]) for n in svc.status()["last"])
    assert got == [("sent", None), ("suppressed", "cooldown")]


@respx.mock
async def test_deferred_normal_retried_when_quiet_hours_end(tmp_path):
    route = respx.post(ANNOUNCE).respond(202)
    svc = build_service(settings(tmp_path), httpx.AsyncClient(), FakeClock(local(2026, 12, 1, 23, 20)))
    await stressed_for(svc, 20)  # fires 23:40, inside quiet hours
    assert svc.status()["last"][0]["status"] == "deferred" and not route.called
    svc.clock.set(local(2026, 12, 2, 7, 31))
    await svc.handle_event("state", user_state(level="elevated", score=70))  # still stressed
    n = svc.status()["last"][0]
    assert n["status"] == "sent" and route.call_count == 1


@respx.mock
async def test_deferred_dropped_if_condition_cleared(tmp_path):
    respx.post(ANNOUNCE).respond(202)
    svc = build_service(settings(tmp_path), httpx.AsyncClient(), FakeClock(local(2026, 12, 1, 23, 20)))
    await stressed_for(svc, 20)
    svc.clock.set(local(2026, 12, 2, 7, 31))
    await svc.handle_event("state", user_state(level="low", score=10))
    assert (svc.status()["last"][0]["status"], svc.status()["last"][0]["reason"]) == ("suppressed", "dropped")


@respx.mock
async def test_focus_defers_normal_until_mode_leaves_focus(tmp_path):
    route = respx.post(ANNOUNCE).respond(202)
    svc = build_service(settings(tmp_path), httpx.AsyncClient(), FakeClock(local(2026, 12, 1, 12)))
    await svc.set_mode("focus")
    await stressed_for(svc, 20)
    assert svc.status()["last"][0]["status"] == "deferred"
    await svc.set_mode("normal")
    assert svc.status()["last"][0]["status"] == "sent" and route.call_count == 1


@respx.mock
async def test_welcome_back_summary_fetched_and_survives_failure(tmp_path):
    ann = respx.post(ANNOUNCE).respond(202)
    summ = respx.get("http://dash.test/api/memory/summary").respond(200, json={"summary": "Stress peaked at 3pm."})
    svc = build_service(settings(tmp_path, nudge_monthly_budget=1000), httpx.AsyncClient(), FakeClock(local(2026, 12, 1, 12)))
    await svc.handle_event("state", user_state())
    await svc.handle_event("presence", {"present": False})
    svc.clock.advance(40 * 60)
    await svc.handle_event("presence", {"present": True})
    assert summ.called and "since" in summ.calls[0].request.url.params
    assert svc.status()["last"][0]["text"] == "Welcome back. You were away 40 minutes. Stress peaked at 3pm."
    # dashboard down: still announced, summary empty
    summ.mock(side_effect=httpx.ConnectError("down"))
    svc.clock.advance(3600)
    await svc.handle_event("presence", {"present": False})
    svc.clock.advance(40 * 60)
    await svc.handle_event("presence", {"present": True})
    assert svc.status()["last"][0]["text"] == "Welcome back. You were away 40 minutes."
    assert ann.call_count == 2


@respx.mock
async def test_llm_phrase_used_after_approval(tmp_path):
    ann = respx.post(ANNOUNCE).respond(202)
    ask = respx.post(f"{BRIDGE}/ask").respond(200, json={"answer": "Twenty minutes of tension. A short break could help."})
    svc = build_service(settings(tmp_path, nudge_llm_phrasing=True), httpx.AsyncClient(), FakeClock(local(2026, 12, 1, 12)))
    await stressed_for(svc, 20)
    n = svc.status()["last"][0]
    assert (n["phrased_by"], n["text"]) == ("llm", "Twenty minutes of tension. A short break could help.")
    assert b"Twenty minutes" in ann.calls[0].request.content and ask.call_count == 1


@respx.mock
async def test_llm_timeout_still_announces_template(tmp_path):
    ann = respx.post(ANNOUNCE).respond(202)
    respx.post(f"{BRIDGE}/ask").mock(side_effect=httpx.ReadTimeout("slow"))
    svc = build_service(settings(tmp_path, nudge_llm_phrasing=True), httpx.AsyncClient(), FakeClock(local(2026, 12, 1, 12)))
    await stressed_for(svc, 20)
    n = svc.status()["last"][0]
    assert n["status"] == "sent" and n["phrased_by"] == "template" and ann.call_count == 1


@respx.mock
async def test_suppressed_nudge_costs_no_llm_call(tmp_path):
    ask = respx.post(f"{BRIDGE}/ask").respond(200, json={"answer": "hi"})
    svc = build_service(settings(tmp_path, nudge_llm_phrasing=True), httpx.AsyncClient(), FakeClock(local(2026, 12, 1, 12)))
    svc.governor.set_mode("off")
    await stressed_for(svc, 20)
    assert not ask.called
