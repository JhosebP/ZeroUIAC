"""Factory for the local ZeroUI-AC HTTP API."""

import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from presentation.api.routes import create_router

from pathlib import Path


from fastapi import Request
from fastapi.responses import JSONResponse
from application.security.control import Control
from presentation.api.security import Boundary, HOST


logger = logging.getLogger(__name__)

LOCAL_FRONTEND_ORIGINS = (
    "http://localhost:8100",
    "http://127.0.0.1:8100",
    "http://localhost:4200",
    "http://127.0.0.1:4200",
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]

FRONTEND_DIR = (
    PROJECT_ROOT
    / "frontend"
    / "zeroui-dashboard"
    / "www"
)

class MissingApiRoute:
    """ASGI endpoint for all methods, ahead of the SPA fallback."""

    async def __call__(self, scope, receive, send):
        await JSONResponse({"detail": "Not Found"}, 404)(scope, receive, send)


def create_app(facade, *, control=None, development=False):
    control = control or Control(object())
    app = FastAPI(docs_url="/docs" if development else None, redoc_url=None,
                  openapi_url="/openapi.json" if development else None)
    app.state.control = control
    origins = ["http://" + HOST]
    if development:
        origins.extend(LOCAL_FRONTEND_ORIGINS)
        app.add_middleware(CORSMiddleware, allow_origins=origins,
                           allow_methods=["GET", "POST"], allow_headers=["Content-Type", "Authorization"])
    app.add_middleware(Boundary, control=control, origins=origins, development=development)

    @app.post("/api/link")
    def link():
        status, data = control.request()
        return JSONResponse(data, status)

    @app.post("/api/exchange")
    def exchange(request: Request):
        status, data = control.exchange(**request.state.exchange)
        return JSONResponse(data, status)

    @app.post("/api/revoke")
    def revoke(request: Request):
        with control.lock:
            if not control.valid(request.headers.get("authorization", "")):
                return JSONResponse({}, 401)
            control.revoke()
            return {}

    app.include_router(create_router(facade), prefix="/api")
    for path in ("/api", "/api/{rest:path}"):
        app.add_route(path, MissingApiRoute(), include_in_schema=False)
    if FRONTEND_DIR.is_dir() and (FRONTEND_DIR / "index.html").is_file():
        app.frontend("/", directory=FRONTEND_DIR, fallback="index.html")
    else:
        logger.warning("Frontend unavailable: missing index.html")
    return app
