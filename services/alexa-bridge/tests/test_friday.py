"""WI-16: the Alexa skill speaks as Friday, with the local brain as fallback. All HTTP is mocked (respx)."""
import asyncio
import json

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from alexa_bridge.announce import Announcer
from alexa_bridge.app import create_app
from alexa_bridge.brain import Brain
from alexa_bridge.config import Settings
from alexa_bridge.friday import FridayClient, context_line, strip_wake_words
from alexa_bridge.skill import Deps, handle
from alexa_bridge.vision import MOCK_STATE, VisionClient

FRIDAY = "http://friday.test"
CHAT = f"{FRIDAY}/v1/chat"
LLM = "https://llm.test/v1/chat/completions"


def speech(resp):
    return resp["response"]["outputSpeech"]["ssml"]


@pytest.fixture
async def http():
    async with httpx.AsyncClient() as c:
        yield c


def deps(http, *, friday=True, timeout=4.0, budget=6.5, prog=1.2, mock_vision=True):
    return Deps(
        http=http,
        vision=VisionClient(http, "http://vision.test", mock=mock_vision),
        brain=Brain(http, "https://llm.test/v1", "k", "m"),
        announcer=Announcer(http, "", ""),
        answer_budget_s=budget,
        progressive_after_s=prog,
        friday=FridayClient(http, FRIDAY, "key", "asst_friday", timeout) if friday else None,
    )


def chat_reply(text, sid="call_1", ended=False):
    return httpx.Response(200, json={"session_id": sid, "reply": text, "tool_calls": [], "ended": ended})


def llm_reply(text):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


async def test_ask_goes_to_friday_with_state_context_and_auth(http, env):
    with respx.mock:
        route = respx.post(CHAT).mock(return_value=chat_reply("Canberra. Easy one."))
        llm = respx.post(LLM).mock(return_value=llm_reply("brain"))
        r = await handle(env("AskIntent", "what is the capital of australia"), deps(http))
    assert "Canberra. Easy one." in speech(r)
    assert not llm.called
    req = route.calls[0].request
    assert req.headers["authorization"] == "Bearer key"
    body = json.loads(req.content)
    assert body["assistant_id"] == "asst_friday" and "session_id" not in body
    assert "capital of australia" in body["message"] and "stress 62 elevated" in body["message"]
    assert r["sessionAttributes"]["friday_session"] == "call_1"
    assert r["response"]["shouldEndSession"] is False


async def test_follow_up_continues_same_friday_session(http, env):
    with respx.mock:
        route = respx.post(CHAT).mock(return_value=chat_reply("Sure.", sid="call_1"))
        await handle(env("AskIntent", "and its population", attrs={"friday_session": "call_1"}), deps(http))
    assert json.loads(route.calls[0].request.content)["session_id"] == "call_1"


async def test_friday_down_falls_back_to_brain(http, env):
    with respx.mock:
        respx.post(CHAT).mock(side_effect=httpx.ConnectError("refused"))
        respx.post(LLM).mock(return_value=llm_reply("From the backup brain."))
        r = await handle(env("AskIntent", "tell me a joke"), deps(http))
    assert "backup brain" in speech(r)
    assert "friday_session" not in r["sessionAttributes"]


async def test_friday_5xx_and_empty_reply_fall_back(http, env):
    for resp in (httpx.Response(500), chat_reply("")):
        with respx.mock:
            respx.post(CHAT).mock(return_value=resp)
            respx.post(LLM).mock(return_value=llm_reply("fallback"))
            r = await handle(env("AskIntent", "hello there"), deps(http))
        assert "fallback" in speech(r)


async def test_friday_slow_times_out_then_brain_answers_within_budget(http, env):
    async def slow(_req):
        await asyncio.sleep(1.0)
        return chat_reply("too late")

    with respx.mock:
        respx.post(CHAT).mock(side_effect=slow)
        respx.post(LLM).mock(return_value=llm_reply("brain was quicker"))
        r = await handle(env("AskIntent", "hi"), deps(http, timeout=0.1, prog=5))
    assert "brain was quicker" in speech(r)


async def test_visual_question_uses_brain_with_snapshot_not_friday(http, env):
    with respx.mock:
        respx.get("http://vision.test/state").mock(return_value=httpx.Response(200, json={"present": True}))
        respx.get("http://vision.test/snapshot.jpg").mock(return_value=httpx.Response(200, content=b"\xff\xd8jpeg"))
        chat = respx.post(CHAT).mock(return_value=chat_reply("no eyes"))
        llm = respx.post(LLM).mock(return_value=llm_reply("A coffee mug."))
        r = await handle(env("AskIntent", "what am i holding"), deps(http, mock_vision=False))
    assert "coffee mug" in speech(r) and not chat.called and llm.called


async def test_visual_question_without_camera_frame_goes_to_friday(http, env):
    with respx.mock:  # mock vision returns no snapshot -> Friday can still answer from context
        respx.post(CHAT).mock(return_value=chat_reply("I can't see right now."))
        r = await handle(env("AskIntent", "what am i holding"), deps(http))
    assert "can't see" in speech(r)


async def test_friday_end_call_ends_alexa_session(http, env):
    with respx.mock:
        respx.post(CHAT).mock(return_value=chat_reply("Catch you later.", ended=True))
        r = await handle(env("AskIntent", "ok I'm done for today", attrs={"friday_session": "call_1"}), deps(http))
    assert r["response"]["shouldEndSession"] is True
    assert "friday_session" not in r["sessionAttributes"]


async def test_goodbye_closes_friday_session(http, env):
    d = deps(http)
    with respx.mock:
        route = respx.post(CHAT).mock(return_value=httpx.Response(200, json={"ended": True}))
        r = await handle(env("AskIntent", "goodbye", attrs={"friday_session": "call_9"}), d)
        await asyncio.gather(*d.background)
    assert r["response"]["shouldEndSession"] is True
    assert json.loads(route.calls[0].request.content) == {"session_id": "call_9", "assistant_id": "asst_friday", "end": True}


async def test_session_ended_request_closes_friday_session(http, env):
    d = deps(http)
    with respx.mock:
        route = respx.post(CHAT).mock(return_value=httpx.Response(200, json={"ended": True}))
        await handle(env(rtype="SessionEndedRequest", attrs={"friday_session": "call_9"}), d)
        await asyncio.gather(*d.background)
    assert route.called


async def test_status_intent_stays_instant_and_local(http, env):
    with respx.mock:  # no routes: any HTTP call (Friday or LLM) would fail the test
        r = await handle(env("StatusIntent"), deps(http))
    assert "elevated" in speech(r)


async def test_disabled_friday_uses_brain(http, env):
    with respx.mock:
        respx.post(LLM).mock(return_value=llm_reply("brain only"))
        r = await handle(env("AskIntent", "hi"), deps(http, friday=False))
    assert "brain only" in speech(r)


def test_wake_words_are_stripped_and_markdown_cleaned():
    assert strip_wake_words("Ask Alexa or the Echo, or Amazon. Computer!") == (
        "Ask the speaker or the the speaker, or the speaker. the speaker!"
    )
    assert "alexa" not in strip_wake_words("alexander? no: ALEXA").lower().replace("alexander", "")


def test_context_line_privacy_with_two_people():
    s = {**MOCK_STATE, "faces": 2}
    line = context_line(s)
    assert "2 people" in line and "stress 62" not in line and "HR" not in line
    assert context_line(None) == "camera offline"
    assert context_line({"present": False}) == "user not in view"


def test_ask_endpoint_reports_source_and_session():
    s = Settings(_env_file=None, vision_mock=True, friday_url=FRIDAY, friday_api_key="key")  # type: ignore[call-arg]
    with respx.mock:
        respx.post(CHAT).mock(return_value=chat_reply("Hi from Friday", sid="call_7"))
        respx.get(f"{FRIDAY}/health").mock(return_value=httpx.Response(200, json={"ok": True}))
        with TestClient(create_app(s)) as c:
            j = c.post("/ask", json={"text": "hello"}).json()
            h = c.get("/health").json()
    assert j == {"answer": "Hi from Friday", "source": "friday", "session_id": "call_7"}
    assert h["friday"] is True


def test_health_friday_false_when_unconfigured():
    s = Settings(_env_file=None, vision_mock=True)  # type: ignore[call-arg]
    with TestClient(create_app(s)) as c:
        assert c.get("/health").json()["friday"] is False


async def test_visual_question_goes_to_friday_when_local_brain_unconfigured(http, env):
    d = deps(http, mock_vision=False)
    d.brain = Brain(http, "https://llm.test/v1", "", "")  # no LLM key: Friday's describe_scene tool does the looking
    with respx.mock:
        respx.get("http://vision.test/state").mock(return_value=httpx.Response(200, json={"present": True}))
        respx.get("http://vision.test/snapshot.jpg").mock(return_value=httpx.Response(200, content=b"\xff\xd8jpeg"))
        chat = respx.post(CHAT).mock(return_value=chat_reply("A blue mug."))
        r = await handle(env("AskIntent", "what am i holding"), d)
    assert "blue mug" in speech(r) and chat.called
