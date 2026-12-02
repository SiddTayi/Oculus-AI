"""Send a fake Alexa request to the local bridge (needs ALEXA_VERIFY_SIGNATURE=false).

  uv run python scripts/simulate.py "what am i holding"
  uv run python scripts/simulate.py --intent StatusIntent
  uv run python scripts/simulate.py --launch
"""
import argparse
import json
import uuid
from datetime import datetime, timezone

import httpx

p = argparse.ArgumentParser()
p.add_argument("text", nargs="?", default="")
p.add_argument("--intent", default="AskIntent")
p.add_argument("--launch", action="store_true")
p.add_argument("--url", default="http://127.0.0.1:8200/alexa")
p.add_argument("--skill-id", default="")
a = p.parse_args()

if a.launch:
    request = {"type": "LaunchRequest"}
else:
    slots = {"utterance": {"name": "utterance", "value": a.text}} if a.text else {}
    request = {"type": "IntentRequest", "intent": {"name": a.intent, "slots": slots}}
request.update(requestId=f"amzn1.echo-api.request.{uuid.uuid4()}", timestamp=datetime.now(timezone.utc).isoformat(), locale="en-US")
env = {
    "version": "1.0",
    "session": {"new": True, "sessionId": "sim", "application": {"applicationId": a.skill_id}, "attributes": {}},
    "context": {"System": {"application": {"applicationId": a.skill_id}}},
    "request": request,
}
r = httpx.post(a.url, json=env, timeout=15)
print(r.status_code)
print(json.dumps(r.json(), indent=2))
