import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from oculus_dashboard.config import Settings
from oculus_dashboard.security import AccessMiddleware, ip_allowed, parse_cidrs

CIDRS = Settings().dashboard_allowed_cidrs


def app(token=""):
    a = FastAPI()
    a.add_middleware(AccessMiddleware, allowed_cidrs=CIDRS, token=token)
    a.get("/")(lambda: {"hi": 1})
    a.get("/health")(lambda: {"ok": True})
    return a


@pytest.mark.parametrize("ip,ok", [
    ("127.0.0.1", True), ("::1", True), ("192.168.1.20", True), ("10.4.5.6", True), ("172.20.0.1", True),
    ("100.64.0.1", True), ("100.127.255.254", True), ("::ffff:192.168.1.5", True),
    ("8.8.8.8", False), ("172.32.0.1", False), ("100.128.0.1", False), ("100.63.255.255", False),
    ("2606:4700::1111", False), ("testclient", False), ("", False), (None, False),
])
def test_ip_allowed(ip, ok):
    assert ip_allowed(ip, parse_cidrs(CIDRS)) is ok


def test_middleware_accepts_loopback_and_rejects_public():
    assert TestClient(app(), client=("127.0.0.1", 5)).get("/").status_code == 200
    r = TestClient(app(), client=("8.8.8.8", 5)).get("/")
    assert r.status_code == 403
    assert TestClient(app(), client=("8.8.8.8", 5)).get("/health").status_code == 403


def test_forwarded_for_is_ignored():
    r = TestClient(app(), client=("8.8.8.8", 5)).get("/", headers={"X-Forwarded-For": "127.0.0.1"})
    assert r.status_code == 403


def test_token_required_when_configured():
    c = TestClient(app("s3cret"), client=("127.0.0.1", 5))
    assert c.get("/").status_code == 401
    assert c.get("/health").status_code == 200
    assert c.get("/", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.get("/", headers={"Authorization": "Bearer s3cret"}).status_code == 200
    r = c.post("/login", content="token=s3cret", headers={"content-type": "application/x-www-form-urlencoded"}, follow_redirects=False)
    assert r.status_code == 303 and "oculus_token" in r.headers["set-cookie"]
    assert c.get("/").status_code == 200  # cookie jar kept
    assert TestClient(app("s3cret"), client=("8.8.8.8", 5)).get("/", headers={"Authorization": "Bearer s3cret"}).status_code == 403
