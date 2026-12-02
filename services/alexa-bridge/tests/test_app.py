import httpx
from fastapi.testclient import TestClient

from alexa_bridge.app import create_app
from alexa_bridge.config import Settings


def client(**kw):
    s = Settings(_env_file=None, vision_mock=True, **kw)  # type: ignore[call-arg]
    return TestClient(create_app(s))


def test_health():
    with client() as c:
        j = c.get("/health").json()
    assert j["ok"] and j["vision"] and j["verify_signature"] is True


def test_unsigned_request_rejected_by_default(env):
    with client() as c:
        r = c.post("/alexa", json=env("StatusIntent"))
    assert r.status_code == 400


def test_status_intent_end_to_end_when_sig_disabled(env):
    with client(alexa_verify_signature=False, alexa_skill_id="amzn1.ask.skill.test") as c:
        r = c.post("/alexa", json=env("StatusIntent"))
    assert r.status_code == 200 and "elevated" in r.json()["response"]["outputSpeech"]["ssml"]


def test_announce_unconfigured():
    with client() as c:
        r = c.post("/announce", json={"text": "hi"})
    assert r.status_code == 503 and r.json() == {"sent": False, "reason": "not configured"}


def test_quota():
    with client() as c:
        j = c.get("/quota").json()
    assert j["configured"] is False and j["sent_last_hour"] == 0
