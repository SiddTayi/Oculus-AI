from datetime import datetime, timedelta, timezone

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


async def test_accepts_fresh_when_sig_disabled(env):
    v = AlexaVerifier(verify_signature=False, skill_id="amzn1.ask.skill.test")
    await v.verify({}, b"{}", env("AskIntent", "hi"))
