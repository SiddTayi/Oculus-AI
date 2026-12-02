import httpx
import respx

from alexa_bridge.announce import VOICEMONKEY_URL, Announcer, in_quiet_hours


def test_quiet_hours_wraps_midnight():
    assert in_quiet_hours("23-7", 23) and in_quiet_hours("23-7", 3)
    assert not in_quiet_hours("23-7", 12) and not in_quiet_hours("", 3)


async def test_rate_limit_and_send():
    now = [1_000_000.0]
    async with httpx.AsyncClient() as http:
        a = Announcer(http, "tok", "echo", max_per_hour=2, quiet_hours="", clock=lambda: now[0])
        with respx.mock:
            route = respx.post(VOICEMONKEY_URL).mock(return_value=httpx.Response(200, json={"success": True}))
            assert (await a.announce("one"))[0]
            assert (await a.announce("two"))[0]
            assert (await a.announce("three")) == (False, "rate limited")
            assert (await a.announce("urgent", "high"))[0]  # high bypasses limit
            now[0] += 3601
            assert (await a.announce("later"))[0]
            assert route.call_count == 4
            assert route.calls[0].request.content and b'"speech":"one"' in route.calls[0].request.content


async def test_dedupe():
    now = [1_000_000.0]
    async with httpx.AsyncClient() as http:
        a = Announcer(http, "tok", "echo", quiet_hours="", clock=lambda: now[0])
        with respx.mock:
            respx.post(VOICEMONKEY_URL).mock(return_value=httpx.Response(200))
            assert (await a.announce("break", dedupe_key="break"))[0]
            assert (await a.announce("break", dedupe_key="break")) == (False, "duplicate")
            now[0] += 601
            assert (await a.announce("break", dedupe_key="break"))[0]


async def test_unconfigured():
    async with httpx.AsyncClient() as http:
        assert (await Announcer(http, "", "").announce("x")) == (False, "not configured")
