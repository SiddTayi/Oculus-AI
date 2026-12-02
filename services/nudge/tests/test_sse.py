import asyncio

import httpx
import respx

from oculus_nudge.sse import EventSource, parse_sse

CANNED = (
    ": hello\n\n"
    "event: state\ndata: {\"present\": true,\n"
    "data: \"faces\": 1}\n\n"
    "event: presence\r\ndata: {\"present\": false}\r\n\r\n"
    "event: bad\ndata: {not json\n\n"
    "event: list\ndata: [1,2]\n\n"
    "data: {\"x\": 1}\n\n"
    "event: stress_level\ndata: {\"from\": \"low\", \"to\": \"elevated\", \"score\": 61}\n\n"
    "event: dangling\ndata: {\"a\": 1}"  # no terminating blank line: dropped
)


async def lines(text):
    for ln in text.split("\n"):
        yield ln


async def collect(text):
    return [x async for x in parse_sse(lines(text))]


async def test_parse_canned_stream():
    assert await collect(CANNED) == [
        ("state", {"present": True, "faces": 1}),
        ("presence", {"present": False}),
        ("message", {"x": 1}),
        ("stress_level", {"from": "low", "to": "elevated", "score": 61}),
    ]


@respx.mock
async def test_event_source_delivers_events_and_tracks_connection():
    got = []

    async def handler(ev, data):
        got.append(ev)

    respx.get("http://v.test/events").respond(200, content=CANNED + "\n\n", headers={"content-type": "text/event-stream"})
    async with httpx.AsyncClient() as c:
        es = EventSource(c, "http://v.test", handler)
        await es.run_once()
    assert got == ["state", "presence", "message", "stress_level", "dangling"]
    assert es.connected is True  # flipped by run(); run_once leaves it for run()'s finally


@respx.mock
async def test_handler_exception_does_not_kill_stream():
    got = []

    async def handler(ev, data):
        got.append(ev)
        if ev == "state":
            raise RuntimeError("boom")

    respx.get("http://v.test/events").respond(200, content=CANNED + "\n\n")
    async with httpx.AsyncClient() as c:
        await EventSource(c, "http://v.test", handler).run_once()
    assert "stress_level" in got


class Stop(Exception):
    pass


@respx.mock
async def test_reconnect_with_exponential_backoff_then_reset():
    seen = []
    route = respx.get("http://v.test/events")
    route.side_effect = [
        httpx.ConnectError("down"), httpx.ConnectError("down"), httpx.ConnectError("down"),
        httpx.Response(200, content="event: state\ndata: {}\n\n"),  # connects, then ends cleanly
        httpx.ConnectError("down"),
    ]
    delays = []

    async def handler(ev, data):
        seen.append(ev)

    async def sleep(d):
        delays.append(d)
        if len(delays) == 6:
            raise Stop

    async with httpx.AsyncClient() as c:
        es = EventSource(c, "http://v.test", handler, backoff_min=1, backoff_max=4)
        try:
            await es.run(sleep=sleep)
        except Stop:
            pass
    assert delays == [1, 2, 4, 1, 1, 2]  # 3 failures double (capped later); success resets; clean end waits min
    assert seen == ["state"] and es.connected is False and es.last_error


@respx.mock
async def test_non_200_is_an_error():
    respx.get("http://v.test/events").respond(503)
    async with httpx.AsyncClient() as c:
        es = EventSource(c, "http://v.test", lambda *_: asyncio.sleep(0))

        async def sleep(_):
            raise Stop

        try:
            await es.run(sleep=sleep)
        except Stop:
            pass
    assert "503" in es.last_error and not es.connected
