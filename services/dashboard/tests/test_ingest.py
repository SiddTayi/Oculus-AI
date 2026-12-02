import json
from datetime import datetime, timezone

import httpx
import respx

from oculus_dashboard.ingest import VisionIngest
from oculus_dashboard.memory import MinuteAggregator

from conftest import FakeClock
from test_aggregator import st

URL = "http://vision.test"


def make(db):
    clock = FakeClock(datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc))
    agg = MinuteAggregator(db, clock)
    return clock, agg, VisionIngest(httpx.AsyncClient(), URL, agg, clock)


def sse(*events):
    return "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in events)


@respx.mock
async def test_sse_events_feed_aggregator_and_events(db):
    clock, agg, ing = make(db)
    body = ": comment\n\n" + sse(("state", st()), ("presence", {"present": False}), ("stress_level", {"from": "low", "to": "high", "score": 90}))
    respx.get(f"{URL}/events").mock(return_value=httpx.Response(200, text=body, headers={"content-type": "text/event-stream"}))
    await ing.consume_sse()
    agg.flush()
    assert ing.state["present"] is True
    assert len(db.query("SELECT * FROM minute_agg")) == 1
    assert [r["type"] for r in db.query("SELECT type FROM events ORDER BY id")] == ["presence", "stress_level"]
    assert ing.online is False  # stream ended


@respx.mock
async def test_offline_then_poll_fallback(db):
    clock, agg, ing = make(db)
    respx.get(f"{URL}/events").mock(side_effect=httpx.ConnectError("refused"))
    state = respx.get(f"{URL}/state").mock(side_effect=httpx.ConnectError("refused"))
    sleeps = []

    async def sleep(s):
        sleeps.append(s)
        if len(sleeps) == 2:
            state.mock(return_value=httpx.Response(200, json=st()))
        if len(sleeps) >= 4:
            ing.stop()

    await ing.run(sleep)
    assert ing.offline_since is not None
    assert ing.state is not None and ing.online  # a poll succeeded after vision came back
    assert sleeps[0] == 1


@respx.mock
async def test_http_error_status_is_a_failed_connection(db):
    clock, agg, ing = make(db)
    respx.get(f"{URL}/events").mock(return_value=httpx.Response(503))
    try:
        await ing.consume_sse()
        raised = False
    except httpx.HTTPStatusError:
        raised = True
    assert raised and not ing.online
