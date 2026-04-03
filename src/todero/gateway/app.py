"""FastAPI application factory for the Todero gateway."""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from todero.gateway.auth import AuthMiddleware

_GATEWAY_DIR = Path(__file__).parent
_TEMPLATES_DIR = _GATEWAY_DIR / "templates"
_STATIC_DIR = _GATEWAY_DIR / "static"

templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))


@asynccontextmanager
async def _lifespan(app: FastAPI):
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="Todero Gateway", docs_url=None, redoc_url=None, lifespan=_lifespan)
    app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")
    app.add_middleware(AuthMiddleware)

    # App state — set by __main__.py after boot
    app.state.store = None
    app.state.vault = None
    app.state.audit = None
    app.state.allowlist = None
    app.state.agent = None
    app.state.pipeline = None
    app.state.task_scheduler = None
    app.state.automation = None
    app.state.channel_manager = None
    app.state.queue = None
    app.state.confirmation = None
    app.state.vespa = None
    app.state.scheduler = None
    app.state.phase_b_done = False
    app.state.boot_phase_b = None  # async callable set by __main__.py

    # Import and include routers
    from todero.gateway.routes_pages import router as pages_router
    from todero.gateway.routes_api import router as api_router
    from todero.gateway.routes_oauth import router as oauth_router
    app.include_router(pages_router)
    app.include_router(api_router)
    app.include_router(oauth_router)

    return app
