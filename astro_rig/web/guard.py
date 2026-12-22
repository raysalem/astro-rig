"""Who may talk to the server. It drives motors, so other web pages must not reach it.

- Host must be localhost or 127.0.0.1 with our port: stops DNS rebinding.
- Origin must be our own page: required on the WebSocket, checked on requests whenever sent.
- A token made at every start: needed for every state-changing request and for the WebSocket. Only our
  own page can read it, because no CORS header is ever sent.
"""
from __future__ import annotations

import secrets

SUBPROTOCOL = "astro-rig"
SAFE = {"GET", "HEAD"}


class Guard:
    def __init__(self, app, token: str, port: int):
        self.app, self.token = app, token.encode()
        self.hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
        sockets = " ".join(f"ws://{h}" for h in sorted(self.hosts))
        self.headers = [(k.encode(), v.encode()) for k, v in {
            "content-security-policy": f"default-src 'self'; img-src 'self' blob:; connect-src 'self' {sockets}; "
                                       "frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
            "x-frame-options": "DENY",
            "x-content-type-options": "nosniff",
            "referrer-policy": "no-referrer",
            "cross-origin-resource-policy": "same-origin",
            "cache-control": "no-store",
        }.items()]

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers: dict[str, str] = {}
        for k, v in scope["headers"]:
            headers.setdefault(k.decode("latin-1"), v.decode("latin-1"))
        why = self._refusal(scope, headers)
        if scope["type"] == "websocket":
            if why:
                await receive()                                   # websocket.connect
                return await send({"type": "websocket.close", "code": 1008, "reason": why})
            return await self.app(scope, receive, send)
        if why:
            body = why.encode()
            await send({"type": "http.response.start", "status": 403, "headers": [
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"content-length", str(len(body)).encode()), *self.headers]})
            return await send({"type": "http.response.body", "body": body})

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                message["headers"] = [*message.get("headers", []), *self.headers]
            await send(message)
        await self.app(scope, receive, send_with_headers)

    def _refusal(self, scope, headers: dict[str, str]) -> str:
        host, origin = headers.get("host", ""), headers.get("origin")
        if host not in self.hosts:
            return "This address is not allowed."
        if scope["type"] == "websocket":
            offered = [p.strip() for p in headers.get("sec-websocket-protocol", "").split(",")]
            token = next((p[6:] for p in offered if p.startswith("token.")), "")
            if origin is None:
                return "This page is not allowed."
        elif scope["method"] in SAFE:
            return ""
        else:
            token = headers.get("x-astro-token", "")
        if origin is not None and origin != f"http://{host}":
            return "This page is not allowed."
        if not secrets.compare_digest(token.encode(), self.token):
            return "The page is out of date. Load it again."
        return ""
