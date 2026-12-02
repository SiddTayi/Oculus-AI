from datetime import datetime, timedelta, timezone

import httpx
import pytest

from alexa_bridge.verify import AlexaVerifier, VerificationError


async def test_rejects_wrong_skill(env):
    v = AlexaVerifier(verify_signature=False, skill_id="amzn1.ask.skill.mine")
    with pytest.raises(VerificationError, match="skill id"):
        await v.verify({}, b"{}", env("AskIntent", "hi"))


async def test_rejects_stale(env):
    old = (datetime.now(timezone.utc) - timedelta(seconds=300)).isoformat()
    v = AlexaVerifier(verify_signature=False, skill_id="")
    with pytest.raises(VerificationError, match="stale"):
        await v.verify({}, b"{}", env("AskIntent", "hi", ts=old))


async def test_signature_required_when_enabled(env):
    v = AlexaVerifier(verify_signature=True, skill_id="")
    with pytest.raises(VerificationError, match="Missing Signature"):
        await v.verify({}, b"{}", env("AskIntent", "hi"))


async def test_cert_fetch_uses_httpx_and_caches(monkeypatch):
    from alexa_bridge import verify as vmod

    calls = []

    def fake_get(url, timeout):
        calls.append(url)
        return httpx.Response(200, content=b"PEM", request=httpx.Request("GET", url))

    monkeypatch.setattr(vmod.httpx, "get", fake_get)
    rv = vmod._HttpxRequestVerifier()
    url = "https://s3.amazonaws.com/echo.api/echo-api-cert.pem"
    assert rv._load_cert_chain(url) == b"PEM" and rv._load_cert_chain(url) == b"PEM"
    assert calls == [url]


async def test_cert_fetch_failure_is_verification_error(monkeypatch, env):
    from alexa_bridge import verify as vmod

    def boom(url, timeout):
        raise httpx.ConnectError("ssl fail")

    monkeypatch.setattr(vmod.httpx, "get", boom)
    v = AlexaVerifier(verify_signature=True, skill_id="")
    headers = {"SignatureCertChainUrl": "https://s3.amazonaws.com/echo.api/echo-api-cert.pem", "Signature-256": "c2ln"}
    with pytest.raises(VerificationError):
        await v.verify(headers, b"{}", env("AskIntent", "hi"))


async def test_unexpected_verifier_error_becomes_400(monkeypatch, env):
    v = AlexaVerifier(verify_signature=True, skill_id="")
    monkeypatch.setattr(v._rv, "verify", lambda *a: (_ for _ in ()).throw(RuntimeError("weird")))
    with pytest.raises(VerificationError, match="verifier error: RuntimeError"):
        await v.verify({}, b"{}", env("AskIntent", "hi"))


async def test_accepts_fresh_when_sig_disabled(env):
    v = AlexaVerifier(verify_signature=False, skill_id="amzn1.ask.skill.test")
    await v.verify({}, b"{}", env("AskIntent", "hi"))
