"""Verify that a request really came from Alexa (required for self-hosted endpoints).

Signature check uses Amazon's own ask-sdk-webservice-support RequestVerifier
(cert-chain URL validation, cert chain, SAN echo-api.amazon.com, SHA-256 signature).
Timestamp + skill-id checks are done here.
"""
from __future__ import annotations

from datetime import datetime, timezone

import anyio
from ask_sdk_webservice_support.verifier import RequestVerifier, VerificationException

from .alexa import application_id

MAX_SKEW_S = 150


class VerificationError(Exception):
    pass


class AlexaVerifier:
    def __init__(self, *, verify_signature: bool, skill_id: str):
        self.verify_signature = verify_signature
        self.skill_id = skill_id
        self._rv = RequestVerifier()

    async def verify(self, headers: dict[str, str], body: bytes, env: dict, now: datetime | None = None) -> None:
        if self.skill_id and application_id(env) != self.skill_id:
            raise VerificationError("wrong skill id")

        ts = env.get("request", {}).get("timestamp")
        if not ts:
            raise VerificationError("missing timestamp")
        try:
            sent = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError as e:
            raise VerificationError("bad timestamp") from e
        now = now or datetime.now(timezone.utc)
        if abs((now - sent).total_seconds()) > MAX_SKEW_S:
            raise VerificationError("stale timestamp")

        if self.verify_signature:
            try:
                # RequestVerifier fetches the cert chain with blocking urllib -> run in a thread.
                await anyio.to_thread.run_sync(self._rv.verify, dict(headers), body.decode("utf-8"), None)  # type: ignore[arg-type]  # 3rd arg unused by RequestVerifier
            except VerificationException as e:
                raise VerificationError(str(e)) from e
