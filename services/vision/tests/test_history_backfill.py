"""I-4: /stress/history backfills from the dashboard memory API after a restart; degrades to in-memory."""
from datetime import datetime, timedelta, timezone

import httpx

from oculus_vision.vitals.backfill import backfill, http_fetcher

NOW = datetime(2026, 12, 2, 18, 30, 20, tzinfo=timezone.utc)


def minute(m):
    return int((NOW.replace(second=0) - timedelta(minutes=m)).timestamp())


def timeline(day):
    return {"ts": [minute(90), minute(10), minute(5), minute(4), minute(3)],
            "stress": [99, 40, None, 70, 55], "hr": [80, 71, None, None, 75.25], "present": [1, 1, None, 1, 1]}


def test_backfill_fills_gaps_only_and_respects_window():
    live = [{"ts": (NOW.replace(second=0) - timedelta(minutes=3)).isoformat().replace("+00:00", "Z"),
             "score": 20, "level": "low", "heart_rate": None}]
    pts = backfill(live, 30, timeline, now=NOW)
    scores = [p["score"] for p in pts]
    assert scores == [40, 70, 20]  # 90 min ago is outside the window; null minute skipped; live point wins at -3
    assert pts[0]["heart_rate"] == 71 and pts[1]["heart_rate"] is None
    assert pts[1]["level"] == "elevated" and set(pts[0]) == {"ts", "score", "level", "heart_rate"}
    assert all(p["ts"].endswith("Z") for p in pts)


def test_backfill_with_dashboard_down_returns_live_points():
    live = [{"ts": "2026-12-02T18:29:00Z", "score": 20, "level": "low", "heart_rate": None}]
    assert backfill(live, 60, lambda d: None, now=NOW) == live


def test_http_fetcher_degrades_on_errors_and_parses_json():
    def ok(req):
        assert req.url.path == "/api/memory/timeline" and req.url.params["res"] == "minute"
        return httpx.Response(200, json={"ts": [], "stress": []})

    assert http_fetcher("http://dash.test", transport=httpx.MockTransport(ok))(NOW.date()) == {"ts": [], "stress": []}
    boom = httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("down")))
    assert http_fetcher("http://dash.test", transport=boom)(NOW.date()) is None
    bad = httpx.MockTransport(lambda r: httpx.Response(500))
    assert http_fetcher("http://dash.test", transport=bad)(NOW.date()) is None
    notjson = httpx.MockTransport(lambda r: httpx.Response(200, text="nope"))
    assert http_fetcher("http://dash.test", transport=notjson)(NOW.date()) is None
