"""Alexa Progressive Response API: speak a filler line while the brain thinks."""
from __future__ import annotations

import httpx

from .alexa import api_info, ssml


async def send_progressive(http: httpx.AsyncClient, env: dict, text: str) -> bool:
    endpoint, token, request_id = api_info(env)
    if not (endpoint and token and request_id):
        return False
    try:
        r = await http.post(
            f"{endpoint}/v1/directives",
            headers={"Authorization": f"Bearer {token}"},
            json={"header": {"requestId": request_id}, "directive": {"type": "VoicePlayer.Speak", "speech": ssml(text)}},
            timeout=1.5,
        )
        return r.status_code < 300
    except httpx.HTTPError:
        return False
