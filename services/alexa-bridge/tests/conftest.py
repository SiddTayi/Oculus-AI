import uuid
from datetime import datetime, timezone

import pytest


def make_env(intent=None, text=None, rtype="IntentRequest", attrs=None, skill_id="amzn1.ask.skill.test", ts=None, api=True):
    request = {"type": rtype, "requestId": f"amzn1.echo-api.request.{uuid.uuid4()}",
               "timestamp": ts or datetime.now(timezone.utc).isoformat(), "locale": "en-US"}
    if rtype == "IntentRequest":
        slots = {"utterance": {"name": "utterance", "value": text}} if text else {}
        request["intent"] = {"name": intent, "slots": slots}
    system = {"application": {"applicationId": skill_id}}
    if api:
        system.update(apiEndpoint="https://api.amazonalexa.com", apiAccessToken="tok")
    return {"version": "1.0",
            "session": {"new": False, "sessionId": "s", "application": {"applicationId": skill_id}, "attributes": attrs or {}},
            "context": {"System": system}, "request": request}


@pytest.fixture
def env():
    return make_env
