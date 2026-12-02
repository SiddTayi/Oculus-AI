"""Tiny helpers for the Alexa request/response JSON (no ASK SDK runtime needed)."""
from __future__ import annotations

from typing import Any
from xml.sax.saxutils import escape


def request_type(env: dict) -> str:
    return env.get("request", {}).get("type", "")


def intent_name(env: dict) -> str:
    return env.get("request", {}).get("intent", {}).get("name", "")


def slot_value(env: dict, name: str) -> str | None:
    slot = env.get("request", {}).get("intent", {}).get("slots", {}).get(name) or {}
    val = slot.get("value")
    return val.strip() if isinstance(val, str) and val.strip() else None


def session_attributes(env: dict) -> dict:
    return dict((env.get("session") or {}).get("attributes") or {})


def application_id(env: dict) -> str:
    sys_ = env.get("context", {}).get("System", {})
    return (sys_.get("application") or {}).get("applicationId") or (
        (env.get("session") or {}).get("application") or {}
    ).get("applicationId", "")


def api_info(env: dict) -> tuple[str, str, str]:
    """(apiEndpoint, apiAccessToken, requestId) for the Progressive Response API."""
    sys_ = env.get("context", {}).get("System", {})
    return sys_.get("apiEndpoint", ""), sys_.get("apiAccessToken", ""), env.get("request", {}).get("requestId", "")


def ssml(text: str) -> str:
    return f"<speak>{escape(text)}</speak>"


def speak(
    text: str,
    *,
    end_session: bool = False,
    reprompt: str | None = None,
    attributes: dict[str, Any] | None = None,
) -> dict:
    response: dict[str, Any] = {
        "outputSpeech": {"type": "SSML", "ssml": ssml(text)},
        "shouldEndSession": end_session,
    }
    if reprompt and not end_session:
        response["reprompt"] = {"outputSpeech": {"type": "SSML", "ssml": ssml(reprompt)}}
    return {"version": "1.0", "sessionAttributes": attributes or {}, "response": response}


def empty() -> dict:
    return {"version": "1.0", "response": {}}
