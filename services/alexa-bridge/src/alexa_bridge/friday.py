"""Client for Friday (the CallAssistant / Friday-Voice platform) text chat API.

Friday exposes `POST /v1/chat` (Bearer API key) with
`{"assistant_id", "session_id"?, "message", "end"?}` -> `{"session_id", "reply", "tool_calls", "ended"}`.
The same assistant config, persona and tools drive Friday's voice calls, so answering Alexa through it
makes the Echo "speak as Friday". One Friday chat session is kept per Alexa session (WI-16).

Friday's chat is text-only, so visual questions stay on the local vision brain (see skill.py).
Every failure returns None: the caller falls back to the local brain.
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass

import httpx

from .brain import _clean_for_speech

log = logging.getLogger("alexa_bridge.friday")

SPOKEN_HINT = "(Asked out loud through an Amazon Echo. Reply in 1 to 3 short spoken sentences, no lists.)"
WAKE_WORDS = ("alexa", "echo", "amazon", "computer")


@dataclass
class FridayReply:
    text: str
    session_id: str
    ended: bool = False


def context_line(state: dict | None) -> str:
    """A compact, non-spoken summary of the vision state for Friday (spec 03 FRI-11 style)."""
    if state is None:
        return "camera offline"
    if not state.get("present"):
        return "user not in view"
    parts = ["user present"]
    faces = state.get("faces") or 0
    if faces > 1:
        parts.append(f"{faces} people in view (keep it private: no stress or vitals talk)")
    expr = (state.get("expression") or {}).get("dominant")
    if expr:
        parts.append(f"looks {expr}")
    stress = state.get("stress") or {}
    if stress.get("score") is not None and faces <= 1:
        drivers = ", ".join(stress.get("drivers") or [])
        parts.append(f"stress {stress['score']} {stress.get('level', '')}".strip() + (f" ({drivers})" if drivers else ""))
    vit = state.get("vitals") or {}
    if vit.get("heart_rate_bpm") and (vit.get("hr_confidence") or 0) >= 0.5 and faces <= 1:
        parts.append(f"HR about {round(vit['heart_rate_bpm'])}")
    since = (state.get("session") or {}).get("minutes_since_break")
    if since is not None:
        parts.append(f"{since} min since last break")
    return ", ".join(parts)


def build_message(question: str, state: dict | None) -> str:
    return (
        f"[Oculus camera context, estimates only, do not read out unless relevant: {context_line(state)}] "
        f"{SPOKEN_HINT}\n{question}"
    )


def strip_wake_words(text: str) -> str:
    """The Echo speaks the answer; never let it say its own wake word (spec 03 FRI-15)."""
    return re.sub(r"\b(" + "|".join(WAKE_WORDS) + r")\b", "the speaker", text, flags=re.I)


class FridayClient:
    def __init__(self, http: httpx.AsyncClient, base_url: str, api_key: str, assistant_id: str, timeout_s: float = 4.0):
        self.http, self.base = http, base_url.rstrip("/")
        self.key, self.assistant_id, self.timeout_s = api_key, assistant_id, timeout_s

    @property
    def configured(self) -> bool:
        return bool(self.base and self.key and self.assistant_id)

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.key}"}

    async def reachable(self) -> bool:
        if not self.configured:
            return False
        try:
            r = await self.http.get(f"{self.base}/health", timeout=0.5)
            return r.status_code == 200
        except httpx.HTTPError:
            return False

    async def chat(self, question: str, state: dict | None, session_id: str | None = None) -> FridayReply | None:
        if not self.configured:
            return None
        body: dict = {"assistant_id": self.assistant_id, "message": build_message(question, state)}
        if session_id:
            body["session_id"] = session_id
        try:
            # Hard total deadline: httpx timeouts are per network phase, and Alexa's budget is wall-clock.
            r = await asyncio.wait_for(
                self.http.post(f"{self.base}/v1/chat", headers=self._headers(), json=body, timeout=self.timeout_s),
                timeout=self.timeout_s,
            )
            r.raise_for_status()
            j = r.json()
            text = strip_wake_words(_clean_for_speech(j.get("reply") or ""))
            if not text:
                return None
            return FridayReply(text=text, session_id=j.get("session_id") or session_id or "", ended=bool(j.get("ended")))
        except (httpx.HTTPError, asyncio.TimeoutError, ValueError, KeyError, TypeError) as e:
            log.warning("friday chat failed (%s), falling back to local brain", type(e).__name__)
            return None

    async def end(self, session_id: str | None) -> None:
        """Close Friday's chat session so it logs the call and runs its post-call summary. Best effort."""
        if not (self.configured and session_id):
            return
        try:
            await self.http.post(
                f"{self.base}/v1/chat",
                headers=self._headers(),
                json={"session_id": session_id, "assistant_id": self.assistant_id, "end": True},
                timeout=2.0,
            )
        except httpx.HTTPError:
            pass
