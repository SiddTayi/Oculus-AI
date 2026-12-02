"""Network allow-list (loopback / RFC1918 / Tailscale) and optional shared-token auth."""
from __future__ import annotations

import hmac
import ipaddress

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

COOKIE = "oculus_token"


def parse_cidrs(csv: str) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    return [ipaddress.ip_network(c.strip(), strict=False) for c in csv.split(",") if c.strip()]


def ip_allowed(host: str | None, nets: list) -> bool:
    try:
        ip = ipaddress.ip_address(host or "")
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in n for n in nets if n.version == ip.version)


def same_origin(request: Request) -> bool:
    """Mutating browser calls must be HTMX requests or carry a matching Origin."""
    origin = request.headers.get("origin")
    if origin:
        return origin.split("://", 1)[-1] == request.headers.get("host")
    return request.headers.get("hx-request") == "true"


class AccessMiddleware:
    """403 for non-allowed client IPs. If a token is configured, require it (cookie or Bearer)."""

    OPEN_PATHS = {"/health"}  # still IP-restricted

    def __init__(self, app: ASGIApp, allowed_cidrs: str, token: str = "") -> None:
        self.app, self.nets, self.token = app, parse_cidrs(allowed_cidrs), token

    def _authed(self, request: Request) -> bool:
        if not self.token:
            return True
        cand = request.cookies.get(COOKIE) or ""
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            cand = auth[7:]
        return hmac.compare_digest(cand.encode(), self.token.encode())

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope, receive)
        client = scope.get("client")
        if not ip_allowed(client[0] if client else None, self.nets):
            return await PlainTextResponse("Forbidden", status_code=403)(scope, receive, send)
        if self.token and request.url.path not in self.OPEN_PATHS and not self._authed(request):
            resp = await self._login(request)
            if resp is not None:
                return await resp(scope, receive, send)
        await self.app(scope, receive, send)

    async def _login(self, request: Request) -> Response | None:
        if request.url.path == "/login" and request.method == "POST":
            form = (await request.body()).decode()
            from urllib.parse import parse_qs

            given = parse_qs(form).get("token", [""])[0]
            if hmac.compare_digest(given.encode(), self.token.encode()):
                r = RedirectResponse("/", status_code=303)
                r.set_cookie(COOKIE, given, httponly=True, samesite="strict", max_age=30 * 86400)
                return r
        if request.url.path.startswith(("/api/", "/ctl/")) or request.headers.get("hx-request"):
            return JSONResponse({"detail": "unauthorized"}, status_code=401)
        return HTMLResponse(
            "<!doctype html><meta name=viewport content='width=device-width'><body style='font-family:sans-serif;"
            "background:#0e1116;color:#e6e8eb;padding:2rem'><h3>Oculus dashboard</h3>"
            "<form method=post action=/login><input type=password name=token placeholder='access token' autofocus>"
            f" <button>Enter</button></form>",
            status_code=401,
        )
