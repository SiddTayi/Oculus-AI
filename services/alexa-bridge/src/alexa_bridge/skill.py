"""Alexa request routing + the 8-second budget logic."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

import httpx

from . import alexa
from .announce import Announcer
from .brain import Brain, needs_image
from .progressive import send_progressive
from .status import describe_status
from .vision import VisionClient

log = logging.getLogger("alexa_bridge")

REPROMPT = "Anything else?"
GOODBYES = {"stop", "cancel", "goodbye", "bye", "nothing", "no", "no thanks", "that's all", "thats all", "never mind"}


@dataclass
class Deps:
    http: httpx.AsyncClient
    vision: VisionClient
    brain: Brain
    announcer: Announcer
    answer_budget_s: float = 6.5
    progressive_after_s: float = 1.2
    keep_session_open: bool = True
    background: set = field(default_factory=set)


def _reply(deps: Deps, text: str, attrs: dict) -> dict:
    if deps.keep_session_open:
        return alexa.speak(text, reprompt=REPROMPT, attributes=attrs)
    return alexa.speak(text, end_session=True, attributes=attrs)


def _remember(attrs: dict, question: str, answer: str) -> dict:
    hist = list(attrs.get("history") or [])
    hist += [{"role": "user", "content": question}, {"role": "assistant", "content": answer}]
    return {**attrs, "history": hist[-6:]}


async def handle(env: dict, deps: Deps) -> dict:
    rtype = alexa.request_type(env)
    attrs = alexa.session_attributes(env)

    if rtype == "LaunchRequest":
        return alexa.speak("Friday here. What do you need?", reprompt="I'm listening.", attributes=attrs)
    if rtype == "SessionEndedRequest":
        return alexa.empty()
    if rtype != "IntentRequest":
        return alexa.empty()

    name = alexa.intent_name(env)
    if name in ("AMAZON.StopIntent", "AMAZON.CancelIntent", "AMAZON.NavigateHomeIntent"):
        return alexa.speak("Later.", end_session=True)
    if name == "AMAZON.HelpIntent":
        return alexa.speak(
            "Ask me how stressed you are, what I can see, or anything else. For example: what am I holding?",
            reprompt=REPROMPT,
            attributes=attrs,
        )
    if name == "StatusIntent":
        text = describe_status(await deps.vision.state())
        return _reply(deps, text, attrs)
    if name == "LookIntent":
        q = alexa.slot_value(env, "utterance") or "Describe what you see right now."
        return await _ask_brain(env, deps, q, attrs, force_image=True)
    if name == "AskIntent":
        q = alexa.slot_value(env, "utterance")
        if not q:
            return alexa.speak("Sorry, I didn't catch that. Say it again?", reprompt=REPROMPT, attributes=attrs)
        if q.lower().strip(" .!?") in GOODBYES:
            return alexa.speak("Later.", end_session=True)
        return await _ask_brain(env, deps, q, attrs)
    # AMAZON.FallbackIntent and anything unknown
    return alexa.speak("Sorry, I didn't get that. Try asking another way.", reprompt=REPROMPT, attributes=attrs)


async def _ask_brain(env: dict, deps: Deps, question: str, attrs: dict, force_image: bool = False) -> dict:
    loop = asyncio.get_running_loop()
    t0 = loop.time()

    async def think() -> str:
        want_image = force_image or needs_image(question)
        state, image = await asyncio.gather(
            deps.vision.state(),
            deps.vision.snapshot() if want_image else asyncio.sleep(0, result=None),
        )
        if want_image and image is None and force_image:
            return "My camera isn't giving me a picture right now, so I can't see."
        return await deps.brain.answer(question, state, image, attrs.get("history"))

    task = asyncio.create_task(think())
    done, _ = await asyncio.wait({task}, timeout=deps.progressive_after_s)
    if not done:
        await send_progressive(deps.http, env, "Let me think." if not needs_image(question) else "Let me take a look.")
        remaining = max(0.1, deps.answer_budget_s - (loop.time() - t0))
        done, _ = await asyncio.wait({task}, timeout=remaining)

    if task in done:
        try:
            answer = task.result()
        except Exception:
            log.exception("brain failed")
            return _reply(deps, "Sorry, my brain glitched. Try again in a second.", attrs)
        log.info("answered in %.2fs", loop.time() - t0)
        return _reply(deps, answer, _remember(attrs, question, answer))

    # Over budget. If we can announce, finish in the background and speak it later.
    if deps.announcer.configured:
        _finish_later(task, deps)
        return alexa.speak("This one's taking a moment. I'll announce the answer shortly.", end_session=True)
    task.cancel()
    return _reply(deps, "That took too long to work out. Try asking a simpler way.", attrs)


def _finish_later(task: asyncio.Task, deps: Deps) -> None:
    async def runner():
        try:
            answer = await asyncio.wait_for(task, timeout=30)
            ok, why = await deps.announcer.announce(answer, priority="high")
            log.info("late answer announced=%s (%s)", ok, why)
        except Exception:
            log.exception("late answer failed")

    t = asyncio.create_task(runner())
    deps.background.add(t)
    t.add_done_callback(deps.background.discard)
