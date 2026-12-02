# alexa-bridge

Makes "Alexa, ask Friday ..." on your Echo hit your own machine.

Echo --voice--> Alexa cloud --signed HTTPS--> Cloudflare tunnel --> this app (:8200) --> vision + LLM

## 1. Run locally (2 min)

    cd services/alexa-bridge
    cp .env.example .env        # set LLM_* (optional at first), keep VISION_MOCK=true
    uv run pytest -q            # 31 passed
    uv run alexa-bridge         # http://localhost:8200/health

Local fake request (set ALEXA_VERIFY_SIGNATURE=false in .env temporarily):

    uv run python scripts/simulate.py --intent StatusIntent
    uv run python scripts/simulate.py "what am i holding"

## 2. Expose it over HTTPS

    brew install cloudflared      # already installed on this Mac
    cloudflared tunnel --url http://localhost:8200
    # copy the https://<random>.trycloudflare.com URL (it changes every restart)

## 3. Create the skill (one time, about 10 min)

1. Go to https://developer.amazon.com/alexa/console/ask and sign in with the SAME Amazon account your Echo uses.
2. Create Skill: name "Friday", type **Other > Custom > Provision your own**, template "Start from scratch".
3. Build > Interaction Model > **JSON Editor**: paste `skill-package/interactionModels/custom/en-US.json`, then **Save** and **Build skill**.
4. Build > **Endpoint** > HTTPS. Default Region: `https://<random>.trycloudflare.com/alexa`.
   SSL option: "My development endpoint is a sub-domain of a domain that has a wildcard certificate from a certificate authority". Save.
5. Copy the **Skill ID** (amzn1.ask.skill....) into `.env` as `ALEXA_SKILL_ID`. Make sure `ALEXA_VERIFY_SIGNATURE=true`. Restart the app.
6. **Test** tab: set "Skill testing is enabled in" to **Development**. Type "ask friday how stressed am i".
7. Say it to the Echo: "Alexa, ask Friday how stressed am I." Development skills are automatically enabled on devices on the same account.

## 4. Echo announcements (optional, for proactive nudges and late answers)

1. Sign up at https://voicemonkey.io (free: 200 announcements a month) and enable the Voice Monkey skill in the Alexa app.
2. Create a Speaker device for your Echo, then copy the API token and device id into `.env` (VOICEMONKEY_TOKEN, VOICEMONKEY_DEVICE).
3. Test: `curl -X POST localhost:8200/announce -H 'content-type: application/json' -d '{"text":"Hello from Friday","priority":"high"}'`

## Things to say
Start with "Alexa, ask Friday ...", or say "Alexa, open Friday" once and then keep talking (it listens until "goodbye").

| Works without an LLM key (answered from vision state, instant) | Needs `LLM_*` in .env |
|---|---|
| how stressed am I / am I stressed / how tense am I | Camera snapshot to LLM: what do you see / look around / describe the room / what am I holding / what color is my shirt / is anyone behind me / how do I look / do I look tired |
| what's my stress level / what's my heart rate / how are my vitals | Anything else, answered with your stress state in context: should I take a break / what should I work on next / tell me a joke / explain black holes simply |
| how am I doing / check on me / give me a status report | Follow-ups within a session (the last 3 turns are remembered) |
| how's my mood / what's my mood | |
| help / stop / cancel / goodbye | |

Real readings need the webcam (`python3 scripts/dev.py --camera 0`). Heart rate needs about 15 s sitting still. Stress personalises after about 10 min (until then `calibrated=false`).

Local check without Alexa: `curl -s localhost:8200/ask -H 'content-type: application/json' -d '{"text":"hello"}'`

## Troubleshooting
- "There was a problem with the requested skill's response": check this app's logs. A 400 means verification failed (wrong ALEXA_SKILL_ID, or the clock is off). A traceback with `CERTIFICATE_VERIFY_FAILED` was fixed in cef788d: the signing cert is now fetched with httpx, because python.org macOS builds have no CA bundle for urllib. Pull main.
- The skill doesn't trigger: check what Alexa heard in Alexa app > Activity > Voice History.
- Tunnel URL changed: update the Endpoint in the console. For the Legion, use a named tunnel on your own domain.
