import asyncio

import httpx
import pytest
import respx

from alexa_bridge.announce import Announcer
from alexa_bridge.brain import Brain, needs_image
from alexa_bridge.skill import Deps, handle
from alexa_bridge.vision import VisionClient

LLM = "https://llm.test/v1/chat/completions"


def speech(resp):
    return resp["response"]["outputSpeech"]["ssml"]


@pytest.fixture
async def http():
    async with httpx.AsyncClient() as c:
        yield c


def deps(http, *, llm=True, announce=False, budget=6.5, prog=1.2, mock_vision=True):
    return Deps(
        http=http,
        vision=VisionClient(http, "http://vision.test", mock=mock_vision),
        brain=Brain(http, "https://llm.test/v1", "k" if llm else "", "m" if llm else ""),
        announcer=Announcer(http, "t" if announce else "", "d" if announce else ""),
        answer_budget_s=budget,
        progressive_after_s=prog,
    )


def llm_reply(text):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


async def test_launch(http, env):
    r = await handle(env(rtype="LaunchRequest"), deps(http))
    assert "Friday here" in speech(r) and r["response"]["shouldEndSession"] is False


async def test_session_ended_returns_empty(http, env):
    assert (await handle(env(rtype="SessionEndedRequest"), deps(http)))["response"] == {}


async def test_status_uses_vision_without_llm(http, env):
    with respx.mock:  # any HTTP call would fail: proves no LLM is used
        r = await handle(env("StatusIntent"), deps(http))
    assert "elevated" in speech(r)


async def test_stop(http, env):
    r = await handle(env("AMAZON.StopIntent"), deps(http))
    assert r["response"]["shouldEndSession"] is True


async def test_ask_calls_llm_with_state_and_keeps_history(http, env):
    with respx.mock:
        route = respx.post(LLM).mock(return_value=llm_reply("**Canberra**, mate."))
        r = await handle(env("AskIntent", "what is the capital of australia"), deps(http))
    assert "Canberra, mate." in speech(r)  # markdown stripped
    body = route.calls[0].request.content.decode()
    assert "stress" in body and "capital of australia" in body
    hist = r["sessionAttributes"]["history"]
    assert hist[-1] == {"role": "assistant", "content": "Canberra, mate."}
    assert r["response"]["reprompt"]


async def test_goodbye_via_catch_all(http, env):
    r = await handle(env("AskIntent", "goodbye"), deps(http))
    assert r["response"]["shouldEndSession"] is True


async def test_visual_question_attaches_snapshot(http, env):
    with respx.mock:
        respx.get("http://vision.test/state").mock(return_value=httpx.Response(200, json={"present": True}))
        respx.get("http://vision.test/snapshot.jpg").mock(return_value=httpx.Response(200, content=b"\xff\xd8jpeg"))
        route = respx.post(LLM).mock(return_value=llm_reply("A coffee mug."))
        r = await handle(env("AskIntent", "what am i holding"), deps(http, mock_vision=False))
    assert "coffee mug" in speech(r)
    assert "data:image/jpeg;base64" in route.calls[0].request.content.decode()


async def test_look_intent_camera_down(http, env):
    with respx.mock:
        respx.get(url__startswith="http://vision.test/").mock(side_effect=httpx.ConnectError("down"))
        r = await handle(env("LookIntent"), deps(http, mock_vision=False))
    assert "camera" in speech(r)


async def test_slow_llm_sends_progressive_then_answers(http, env):
    async def slow(request):
        await asyncio.sleep(0.3)
        return llm_reply("Done thinking.")
    with respx.mock:
        prog = respx.post("https://api.amazonalexa.com/v1/directives").mock(return_value=httpx.Response(204))
        respx.post(LLM).mock(side_effect=slow)
        r = await handle(env("AskIntent", "explain black holes"), deps(http, prog=0.05, budget=2))
    assert prog.called and "Done thinking." in speech(r)
    assert b"VoicePlayer.Speak" in prog.calls[0].request.content


async def test_over_budget_without_announcer(http, env):
    async def very_slow(request):
        await asyncio.sleep(2)
        return llm_reply("late")
    with respx.mock:
        respx.post("https://api.amazonalexa.com/v1/directives").mock(return_value=httpx.Response(204))
        respx.post(LLM).mock(side_effect=very_slow)
        r = await handle(env("AskIntent", "explain everything"), deps(http, prog=0.05, budget=0.2))
    assert "too long" in speech(r)


async def test_over_budget_with_announcer_announces_later(http, env):
    async def slowish(request):
        await asyncio.sleep(0.3)
        return llm_reply("Here is the late answer.")
    with respx.mock:
        respx.post("https://api.amazonalexa.com/v1/directives").mock(return_value=httpx.Response(204))
        respx.post(LLM).mock(side_effect=slowish)
        vm = respx.post("https://api-v3.voicemonkey.io/announce").mock(return_value=httpx.Response(200))
        d = deps(http, announce=True, prog=0.05, budget=0.1)
        r = await handle(env("AskIntent", "explain everything"), d)
        assert "announce" in speech(r) and r["response"]["shouldEndSession"] is True
        await asyncio.gather(*list(d.background))
    assert vm.called and b"late answer" in vm.calls[0].request.content


async def test_no_llm_configured_echoes(http, env):
    r = await handle(env("AskIntent", "hello there"), deps(http, llm=False))
    assert "I heard: hello there" in speech(r)


def test_needs_image():
    assert needs_image("what am I holding")
    assert needs_image("what do you see")
    assert needs_image("how do I look")
    assert not needs_image("what is the capital of australia")


def test_ssml_escaped():
    from alexa_bridge.alexa import speak
    assert "&amp;" in speak("salt & pepper")["response"]["outputSpeech"]["ssml"]
