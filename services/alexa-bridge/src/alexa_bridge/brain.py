"""The shared 'brain': an LLM that sees the vision state (and optionally a frame)."""
from __future__ import annotations

import base64
import json
import re

import httpx

SYSTEM_PROMPT = """You are Friday, a home AI assistant speaking through an Amazon Echo.
You have a camera on a servo that follows the user, and a vision system that estimates their
expression, heart rate, blink rate and a stress/tension score. The current readings are given as JSON;
treat them as what you perceive, but they are estimates, never medical facts.
Rules: answers are SPOKEN, so 1-3 short sentences, no markdown, lists, emojis or URLs.
Be warm, direct and a little witty. If an image is attached it is the live camera frame; describe only
what you actually see. If you don't know, say so briefly."""

_VISUAL = re.compile(
    r"\b(see|look|looking|holding|hold|wearing|wear|color|colour|behind|room|show|read|this|"
    r"who('?s| is)? (here|there)|my (face|hair|shirt|desk|hand)|how do i look)\b",
    re.I,
)


def needs_image(question: str) -> bool:
    return bool(_VISUAL.search(question))


class Brain:
    def __init__(self, http: httpx.AsyncClient, base_url: str, api_key: str, model: str, max_tokens: int = 220):
        self.http, self.base, self.key, self.model, self.max_tokens = http, base_url.rstrip("/"), api_key, model, max_tokens

    @property
    def configured(self) -> bool:
        return bool(self.key and self.model)

    async def answer(
        self,
        question: str,
        state: dict | None,
        image: bytes | None = None,
        history: list[dict] | None = None,
    ) -> str:
        if not self.configured:
            return f"I heard: {question}. My brain isn't connected yet. Set an LLM key and model in the dot env file."

        content: list[dict] = [{"type": "text", "text": question}]
        if image:
            b64 = base64.b64encode(image).decode()
            content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})

        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "system", "content": "Current vision readings: " + json.dumps(state if state is not None else "camera offline")},
            *(history or [])[-6:],
            {"role": "user", "content": content},
        ]
        r = await self.http.post(
            f"{self.base}/chat/completions",
            headers={"Authorization": f"Bearer {self.key}"},
            json={"model": self.model, "messages": messages, "max_tokens": self.max_tokens, "temperature": 0.6},
            timeout=10,
        )
        r.raise_for_status()
        text = r.json()["choices"][0]["message"]["content"] or ""
        return _clean_for_speech(text)


def _clean_for_speech(text: str) -> str:
    text = re.sub(r"[*_`#>]+", "", text)
    return re.sub(r"\s+", " ", text).strip()
