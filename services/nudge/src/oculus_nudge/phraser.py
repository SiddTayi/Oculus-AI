"""Optional LLM phrasing via alexa-bridge POST /ask, with strict validation (NDG-16/17)."""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from typing import Any

import httpx

from .engine import Decision

log = logging.getLogger("oculus_nudge.phraser")
_URL = re.compile(r"https?://|www\.|\w+\.(com|org|net|io|ai)\b", re.I)
_MD = re.compile(r"[*_`#\[\]<>|~]|^\s*[-+]\s", re.M)
_NUM = re.compile(r"\d+(?:\.\d+)?")
_QUOTES = "\"'“”‘’«»"


def _has_emoji(s: str) -> bool:
    return any(ord(c) > 0xFFFF or unicodedata.category(c) == "So" for c in s)


def validate_phrase(text: str | None, allowed_text: str) -> str | None:
    """Return the cleaned phrase if acceptable, else None. allowed_text: everything numbers may come from."""
    if not isinstance(text, str):
        return None
    t = " ".join(text.split())
    if not t or len(t) > 200:
        return None
    if _URL.search(t) or _MD.search(t) or _has_emoji(t):
        return None
    if t[0] in _QUOTES and t[-1] in _QUOTES:
        return None
    allowed = set(_NUM.findall(allowed_text))
    if any(n not in allowed for n in _NUM.findall(t)):
        return None
    return t


class Phraser:
    def __init__(self, http: httpx.AsyncClient, bridge_url: str, enabled: bool, timeout_s: float = 4.0):
        self.http, self.url, self.enabled, self.timeout_s = http, bridge_url.rstrip("/") + "/ask", enabled, timeout_s

    async def phrase(self, d: Decision, fallback: str) -> tuple[str, str]:
        """Returns (text, phrased_by). Only call after the Governor approved."""
        if not (self.enabled and d.rule.llm_phrase):
            return fallback, "template"
        ctx = json.dumps(d.ctx.get("derived", {}), default=str)
        prompt = (
            "Rephrase this short spoken nudge in one friendly sentence under 25 words. Plain text only: no "
            "markdown, emoji, quotes or links. Use no numbers except those in the text or context.\n"
            f"Text: {fallback}\nContext: {ctx}"
        )
        try:
            r = await self.http.post(self.url, json={"text": prompt, "with_image": False}, timeout=self.timeout_s)
            r.raise_for_status()
            answer: Any = r.json().get("answer")
        except (httpx.HTTPError, ValueError, AttributeError) as e:
            log.info("llm phrasing failed (%s); using template", e)
            return fallback, "template"
        clean = validate_phrase(answer, fallback + " " + ctx)
        return (clean, "llm") if clean else (fallback, "template")
