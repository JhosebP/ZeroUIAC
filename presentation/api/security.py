"""Restrict the local ASGI boundary before dispatch, including simple requests."""
import json
import re
from pathlib import PurePosixPath
from starlette.responses import JSONResponse

HOST = "127.0.0.1:8765"


PROFILE = r"/api/profiles/[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
NAME_BODY = re.compile(r"/api/profiles|" + PROFILE + "/rename")
BODY = re.compile(
    r"/api/(?:adaptation/enabled|history/(?:page|detail)|profiles/selection)|"
    + PROFILE + r"/(?:enabled|manual|channels|capture|assisted/(?:begin|channels|voice|limb|pose|verify|confirm|cancel))"
)
ENGINE = {"status", "session", "system", "adaptation", "devices", "fatigue", "commands", "history"}


def unique_fields(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Repeated field")
    return result


class Boundary:
    def __init__(self, app, control, origins, development):
        self.app, self.control = app, control
        self.origins, self.development = origins, development

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                return await send({"type": "websocket.close"})
            return await self.app(scope, receive, send)

        async def secure(message):
            if message["type"] == "http.response.start":
                message["headers"] = [(k, v) for k, v in message["headers"] if k != b"cache-control"] + [
                    (b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"content-security-policy", b"frame-ancestors 'none'; object-src 'none'; base-uri 'self'")]
            await send(message)

        async def reject(status):
            await JSONResponse({"detail": "Request denied"}, status)(scope, receive, secure)

        headers = {}
        for key, raw in scope["headers"]:
            name = key.decode("latin1").lower()
            if name.startswith(("forwarded", "x-forwarded")):
                return await reject(400)
            if name in ("host", "origin", "authorization", "content-length", "content-type", "transfer-encoding"):
                if name in headers or not raw.isascii():
                    return await reject(401 if name == "authorization" else 400)
                headers[name] = raw.decode()
        if not scope.get("client") or scope["client"][0] != "127.0.0.1" or headers.get("host") != HOST:
            return await reject(400)
        if "origin" in headers and headers["origin"] not in self.origins:
            return await reject(403)
        path, method = scope["path"], scope["method"]
        if not self.development and path.split("/")[1] in ("docs", "redoc", "openapi.json"):
            return await reject(404)
        api = path == "/api" or path.startswith("/api/")
        docs = self.development and path in {"/docs", "/docs/oauth2-redirect", "/openapi.json"}
        if not api and not docs:
            suffix = PurePosixPath(path).suffix.lower()
            if ("\\" in path or ":" in path or any(part.startswith(".") for part in path.split("/"))
                    or suffix not in {"", ".js", ".css", ".woff", ".woff2", ".ttf", ".ico", ".png",
                                      ".svg", ".webp", ".jpg"} and path != "/index.html"):
                return await reject(404)
        if api:
            if scope["query_string"]:
                return await reject(400)
            public = (method, path) in {("GET", "/api/health"), ("POST", "/api/link"),
                                        ("POST", "/api/exchange")}
            if not public and not (method == "OPTIONS" and self.development) and not self.control.valid(headers.get("authorization", "")):
                return await reject(401)
            family = path.split("/")[2] if path.startswith("/api/") else ""
            if ((family == "profiles" and self.control.scope != "administration")
                    or (family in ENGINE and self.control.scope != "engine")):
                return await reject(403)
            # 120 supplementary characters can occupy 1440 bytes as surrogate escapes.
            name_body = method == "POST" and NAME_BODY.fullmatch(path)
            limit = 2048 if name_body else 1024
            data = bytearray()
            while True:
                chunk = await receive()
                if chunk["type"] == "http.disconnect":
                    return
                data.extend(chunk.get("body", b""))
                if len(data) > limit:
                    return await reject(413)
                if not chunk.get("more_body"):
                    break
            if data:
                if method != "POST" or headers.get("content-type", "").split(";")[0] != "application/json":
                    return await reject(415)
                try:
                    payload = json.loads(data.decode("utf8"), object_pairs_hook=unique_fields)
                except (ValueError, RecursionError):
                    return await reject(400)
                if path == "/api/exchange":
                    if not isinstance(payload, dict) or set(payload) != {"proof", "code"}:
                        return await reject(400)
                    scope.setdefault("state", {})["exchange"] = payload
                elif name_body or BODY.fullmatch(path):
                    if not isinstance(payload, dict):
                        return await reject(400)
                elif payload != {}:
                    return await reject(400)
            elif path == "/api/exchange":
                return await reject(400)
        replay = api

        async def bounded_receive():
            nonlocal replay
            if replay:
                replay = False
                return {"type": "http.request", "body": bytes(data), "more_body": False}
            return await receive()

        await self.app(scope, bounded_receive, secure)
