import httpx
import pytest
import respx
from starlette.testclient import TestClient

from oculus_dashboard.app import create_app
from oculus_dashboard.config import Settings
from oculus_dashboard.memory.timeutil import iso

from conftest import DAY_START_UTC, seed_run

V, N, B = "http://vision.test", "http://nudge.test", "http://bridge.test"
HX = {"HX-Request": "true"}


@pytest.fixture
def client(tmp_path):
    s = Settings(vision_url=V, nudge_url=N, alexa_bridge_url=B, memory_db_path=str(tmp_path / "m.db"), _env_file=None)
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{V}/events").mock(side_effect=httpx.ConnectError("x"))
        with TestClient(create_app(s, background=False), client=("127.0.0.1", 1)) as c:
            c.router = router
            yield c


def offline(c):
    for base in (V, N, B):
        c.router.route(url__startswith=base).mock(side_effect=httpx.ConnectError("refused"))


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["ok"] is True


def test_index_and_fragments_render_with_everything_offline(client):
    offline(client)
    r = client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "htmx.min.js" in r.text and "Start Friday" not in r.text and "http" not in r.text.replace("http-equiv", "")
    st = client.get("/fragments/state")
    assert st.status_code == 200 and "offline" in st.text
    h = client.get("/fragments/health")
    assert h.status_code == 200 and h.text.count("offline") == 3
    assert client.get("/fragments/nudges").status_code == 200


def test_state_fragment_online_via_direct_read(client):
    client.router.get(f"{V}/state").mock(return_value=httpx.Response(200, json={
        "present": True, "faces": 1, "mode": "normal", "stress": {"score": 62, "level": "elevated", "drivers": ["brow furrow"]},
        "vitals": {"heart_rate_bpm": 84, "hr_confidence": 0.3}, "expression": {"dominant": "frown"},
        "session": {"minutes_since_break": 74}}))
    t = client.get("/fragments/state").text
    assert "live" in t and "62" in t and "frown" in t and "dim" in t and "elevated" in t


def test_health_fragment_online(client):
    client.router.get(f"{V}/health").mock(return_value=httpx.Response(200, json={"ok": True, "camera": True, "serial": False}))
    client.router.get(f"{N}/health").mock(return_value=httpx.Response(200, json={"ok": True}))
    client.router.get(f"{B}/health").mock(return_value=httpx.Response(500))
    t = client.get("/fragments/health").text
    assert "vision online" in t and "nudge online" in t and "alexa offline" in t and "servo offline" in t


def test_snapshot_proxy_and_placeholder(client):
    client.router.get(f"{V}/snapshot.jpg").mock(return_value=httpx.Response(200, content=b"\xff\xd8jpg", headers={"content-type": "image/jpeg"}))
    r = client.get("/snapshot.jpg")
    assert r.content == b"\xff\xd8jpg" and r.headers["content-type"] == "image/jpeg"
    client.router.get(f"{V}/snapshot.jpg").mock(return_value=httpx.Response(503))
    r = client.get("/snapshot.jpg")
    assert r.status_code == 200 and r.headers["x-preview"] == "offline" and "svg" in r.headers["content-type"]
    offline(client)
    assert client.get("/snapshot.jpg").headers["x-preview"] == "offline"


def test_controls_proxy_to_upstreams(client):
    mode = client.router.post(f"{V}/mode").mock(return_value=httpx.Response(204))
    servo = client.router.post(f"{V}/servo").mock(return_value=httpx.Response(204))
    snooze = client.router.post(f"{N}/snooze").mock(return_value=httpx.Response(200, json={"snooze_until": "x"}))
    ann = client.router.post(f"{B}/announce").mock(return_value=httpx.Response(202, json={"sent": True}))
    assert client.post("/ctl/mode/focus", headers=HX).status_code == 200
    assert client.post("/ctl/servo/look_away", headers=HX).status_code == 200
    assert client.post("/ctl/snooze/30", headers=HX).status_code == 200
    r = client.post("/ctl/announce", headers=HX, content="text=hello+there", )
    assert r.status_code == 200 and "sent" in r.text
    import json
    assert json.loads(mode.calls[0].request.content) == {"mode": "focus"}
    assert json.loads(servo.calls[0].request.content) == {"cmd": "look_away"}
    assert json.loads(snooze.calls[0].request.content) == {"minutes": 30}
    body = json.loads(ann.calls[0].request.content)
    assert body["text"] == "hello there" and body["source"] == "dashboard"


def test_controls_degrade_with_502_fragment_when_offline(client):
    offline(client)
    for path in ("/ctl/mode/normal", "/ctl/servo/center", "/ctl/snooze/15", "/ctl/announce"):
        r = client.post(path, headers=HX)
        assert r.status_code == 502 and "offline" in r.text and "toast err" in r.text


def test_control_reports_upstream_rejection(client):
    client.router.post(f"{B}/announce").mock(return_value=httpx.Response(429, json={"sent": False, "reason": "quiet hours"}))
    r = client.post("/ctl/announce", headers=HX)
    assert r.status_code == 502 and "quiet hours" in r.text


def test_controls_reject_cross_origin_and_bad_input(client):
    assert client.post("/ctl/mode/focus").status_code == 403
    assert client.post("/ctl/mode/focus", headers={"Origin": "http://evil.example"}).status_code == 403
    assert client.post("/ctl/mode/bogus", headers=HX).status_code == 422
    assert client.post("/ctl/snooze/9999", headers=HX).status_code == 422
    client.router.post(f"{V}/mode").mock(return_value=httpx.Response(204))
    assert client.post("/ctl/mode/focus", headers={"Origin": "http://testserver"}).status_code == 200


def test_memory_api_roundtrip(client):
    db = client.app.state.db
    seed_run(db, DAY_START_UTC + __import__("datetime").timedelta(hours=5), 10, stress=70)
    day = "2026-12-01"
    assert client.get(f"/api/memory/stress?day={day}").json()["max"] == 70
    assert client.get(f"/api/memory/peaks?day={day}").json()[0]["peak"] == 70
    tl = client.get(f"/api/memory/timeline?day={day}&res=hour").json()
    assert set(tl) >= {"ts", "stress", "hr", "present", "nudges"}
    assert "desk" in client.get(f"/api/memory/debrief?day={day}").json()["text"]
    assert client.get("/api/memory/debrief").json()["facts"]["day"]
    assert client.get("/api/memory/summary?since=2026-12-01T14:00:00Z").json()["summary"].startswith("Since 8:00 AM")
    n = {"id": "01ABC", "ts": "2026-12-01T20:00:00Z", "rule_id": "stand_up", "priority": "low", "text": "stand", "status": "sent"}
    assert client.post("/api/memory/nudges", json=n).json() == {"ok": True, "id": "01ABC"}
    assert client.post("/api/memory/nudges", json={**n, "response": "accepted"}).status_code == 200
    got = client.get("/api/memory/nudges?since=2026-12-01T00:00:00Z").json()
    assert len(got) == 1 and got[0]["response"] == "accepted"
    c = {"started_ts": "2026-12-01T21:00:00Z", "source": "friday", "summary": "talked", "topics": ["a"]}
    r = client.post("/api/memory/conversations", json=c)
    assert r.status_code == 201 and r.json()["id"]
    assert client.get(f"/api/memory/conversations?day={day}").json()[0]["topics"] == ["a"]
    assert "stand" in client.get("/fragments/nudges").text


def test_memory_api_validation(client):
    assert client.get("/api/memory/stress?day=nope").status_code == 422
    assert client.get("/api/memory/summary?since=garbage").status_code == 422
    assert client.get("/api/memory/summary").status_code == 422
    assert client.post("/api/memory/conversations", json={"started_ts": "2026-12-01T21:00:00Z", "source": "bogus"}).status_code == 422
    assert client.post("/api/memory/nudges", json={"id": "x", "ts": "garbage"}).status_code == 422


def test_non_allowed_ip_gets_403(tmp_path):
    s = Settings(memory_db_path=str(tmp_path / "m.db"), _env_file=None)
    with TestClient(create_app(s, background=False), client=("8.8.8.8", 1)) as c:
        assert c.get("/").status_code == 403
        assert c.get("/api/memory/stress").status_code == 403
