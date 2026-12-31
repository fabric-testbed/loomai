"""LoomAI Hub — FastAPI application entry point.

Multi-user hub service that handles CILogon OIDC authentication,
FABRIC Core API authorization, Kubernetes pod spawning, and
configurable-http-proxy route management.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.config import settings
from app.culler.idle_culler import start_culler, stop_culler
from app.proxy.reconciler import ensure_route, start_reconciler, stop_reconciler
from app.db.session import async_session_maker, init_db
from app.proxy.chp_client import add_route
from app.routes import activity, admin, archive_api, auth_check, health, login, metrics, record_anchors, spawn

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan: startup and shutdown tasks."""
    # --- Startup ---
    logger.info("LoomAI Hub starting up")

    # 1. Initialize database tables
    await init_db()

    # 2. Register the hub itself with the CHP proxy
    #    so that /hub/* requests are routed to this FastAPI service
    try:
        hub_target = settings.HUB_BASE_URL
        await add_route(f"{settings.HUB_PREFIX}/", hub_target)
        logger.info(
            "Registered hub route: %s/ -> %s",
            settings.HUB_PREFIX,
            hub_target,
        )
    except Exception as e:
        logger.warning(
            "Could not register hub route with proxy (proxy may not be running): %s",
            e,
        )

    # 3. Start idle culler background task
    culler_task = start_culler(async_session_maker)
    if culler_task:
        logger.info("Idle culler started")

    # 4. Start proxy route reconciler. CHP holds routes in memory, so a proxy
    #    restart silently drops every user route while the DB still reports
    #    those servers as ready; the reconciler puts them back.
    reconciler_task = start_reconciler(async_session_maker)
    if reconciler_task:
        logger.info("Proxy route reconciler started")

    yield

    # --- Shutdown ---
    logger.info("LoomAI Hub shutting down")
    stop_culler()
    stop_reconciler()
    try:
        from app.spawner.kubespawner import close_k8s_client
        await close_k8s_client()
    except Exception:
        logger.warning("closing the Kubernetes client failed", exc_info=True)


app = FastAPI(
    title="LoomAI Hub",
    description="Multi-user hub for LoomAI on Kubernetes",
    version=__version__,
    lifespan=lifespan,
)

# Serve static assets (logos, images) — must be mounted before routers
_static_dir = Path(__file__).parent / "static"
app.mount("/hub/static", StaticFiles(directory=str(_static_dir)), name="static")

# Mount route modules
app.include_router(health.router)
app.include_router(auth_check.router)
app.include_router(login.router)
app.include_router(spawn.router)
app.include_router(admin.router)
app.include_router(archive_api.router)
app.include_router(activity.router)
app.include_router(metrics.router)
app.include_router(record_anchors.router)

# Root redirect → login
@app.get("/")
async def root_redirect():
    """Redirect root to hub login."""
    from fastapi.responses import RedirectResponse

    return RedirectResponse(url=f"{settings.HUB_PREFIX}/login", status_code=302)


# Catch-all for /user/* when the proxy route is missing. CHP falls back to the
# hub default target for paths with no matching route, so the browser lands
# here either because the pod died (the 503 handler removed the route) or
# because the proxy restarted and lost its in-memory routing table.
@app.get("/user/{path:path}")
async def user_catch_all(path: str, request: Request):
    """Recover a lost proxy route if possible, else send the user to login."""
    from fastapi.responses import RedirectResponse

    safe_name = path.split("/", 1)[0]

    # Only attempt recovery once per request chain: if the route is restored
    # the retry is served by CHP and never reaches the hub again, so a second
    # arrival here means recovery did not take effect.
    if safe_name and "route_retry" not in request.query_params:
        try:
            if await ensure_route(safe_name):
                logger.info(
                    "Restored missing proxy route for %s, retrying %s",
                    safe_name,
                    request.url.path,
                )
                return RedirectResponse(
                    url=f"{request.url.path}?route_retry=1", status_code=302
                )
        except Exception:
            logger.warning(
                "Route recovery failed for %s", safe_name, exc_info=True
            )

    return RedirectResponse(url=f"{settings.HUB_PREFIX}/login", status_code=302)
