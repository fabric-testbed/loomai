"""Spawn routes for starting/stopping single-user servers."""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, StreamingResponse
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.session import get_current_user
from app.config import settings
from app.db.models import Server, TokenStore, User
from app.db.session import get_db
from app.proxy.chp_client import add_route, delete_route
from app.proxy.reconciler import ensure_route, route_spec_for, target_for
from app.spawner.kubespawner import (
    create_token_secret,
    get_pod_status,
    spawn_user_pod,
    stop_user_pod,
    wait_for_pod_ready,
)
from app.spawner.pvc import ensure_user_pvc
from app.spawner.pod_template import sanitize_username
from app.templates import templates

logger = logging.getLogger(__name__)
router = APIRouter()


def _require_user(request: Request) -> dict[str, Any]:
    """Dependency: require an authenticated user session."""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user


async def _get_or_create_server(db: AsyncSession, user: User) -> Server:
    """Get the default server for a user, creating one if needed."""
    stmt = select(Server).where(Server.user_id == user.id).where(Server.name == "")
    result = await db.execute(stmt)
    server = result.scalar_one_or_none()

    if server is None:
        server = Server(user_id=user.id, name="", state="stopped")
        db.add(server)
        await db.flush()

    return server


async def _do_spawn(username: str, db: AsyncSession) -> str:
    """Execute the full spawn sequence.

    Returns:
        The pod name on success.

    Raises:
        RuntimeError: If spawn fails.
    """
    # Look up user and tokens
    stmt = select(User).where(User.username == username)
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()
    if not user:
        raise RuntimeError(f"User {username} not found")

    stmt = select(TokenStore).where(TokenStore.user_id == user.id)
    result = await db.execute(stmt)
    token_store = result.scalar_one_or_none()

    # Prepare token data for K8s secret
    token_data = {}
    if token_store and token_store.id_token:
        token_data["cilogon_id_token"] = token_store.id_token
    if token_store and token_store.refresh_token:
        token_data["cilogon_refresh_token"] = token_store.refresh_token

    # Pass project_id, projects list, and user UUID as plain env vars
    extra_env = {}
    if token_store and token_store.project_id:
        extra_env["FABRIC_PROJECT_ID"] = token_store.project_id
    if token_store and token_store.projects_json:
        extra_env["FABRIC_PROJECTS_JSON"] = token_store.projects_json
    # Username IS the FABRIC UUID — pass it so backend can resolve bastion_login
    extra_env["FABRIC_USER_UUID"] = username
    if user.bastion_login:
        extra_env["FABRIC_BASTION_LOGIN"] = user.bastion_login

    # Get or create server record
    server = await _get_or_create_server(db, user)
    server.state = "pending"
    # A fresh server has not reported activity yet (see app/culler/policy.py).
    spawned_at = datetime.datetime.utcnow()
    server.started_at = spawned_at
    server.last_activity = spawned_at
    server.last_busy = None
    server.activity_reported = False
    await db.commit()

    try:
        # 1. Ensure PVC
        pvc_name = await ensure_user_pvc(username)

        # 2. Create token secret
        secret_name = await create_token_secret(username, token_data)

        # 3. Spawn pod
        pod_name = await spawn_user_pod(
            username=username,
            token_secret_name=secret_name,
            config={"pvc_name": pvc_name, "extra_env": extra_env},
        )

        server.pod_name = pod_name
        await db.commit()

        # 4. Wait for pod readiness
        ready = await wait_for_pod_ready(username)
        if not ready:
            raise RuntimeError(f"Pod for {username} did not become ready in time")

        # 5. Add proxy route
        await add_route(route_spec_for(username), target_for(username))

        # 6. Update server state
        server.state = "ready"
        await db.commit()

        logger.info("Spawn complete for user %s (pod=%s)", username, pod_name)
        return pod_name

    except Exception as e:
        logger.error("Spawn failed for user %s: %s", username, e)
        server.state = "stopped"
        await db.commit()
        raise


@router.get("/hub/spawn")
async def spawn_page(
    request: Request,
    session: dict = Depends(_require_user),
    db: AsyncSession = Depends(get_db),
):
    """Spawn page: redirect to running server or show spawn progress."""
    username = session["username"]
    safe_name = sanitize_username(username)

    # Check if user already has a running server
    stmt = select(User).where(User.username == username)
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()

    if user:
        stmt = select(Server).where(Server.user_id == user.id).where(Server.name == "")
        result = await db.execute(stmt)
        server = result.scalar_one_or_none()

        if server and server.state == "ready":
            # The DB state survives a proxy restart but the CHP routing table
            # does not. Redirecting without a route sends the browser into a
            # /user/ -> hub -> login -> /user/ loop, so confirm the route is
            # there (restoring it if the pod is still alive) before we do.
            if await ensure_route(username, check_pod=True):
                return RedirectResponse(url=f"/user/{safe_name}/", status_code=302)
            logger.warning(
                "Server for %s is marked ready but has no usable proxy route; "
                "falling back to the spawn page",
                username,
            )

    # Render spawn progress page
    return templates.TemplateResponse(
        request,
        "spawn.html",
        {
            "hub_prefix": settings.HUB_PREFIX,
            "username": username,
            "safe_name": safe_name,
        },
    )


@router.post("/hub/api/users/{username}/server")
async def start_server(
    username: str,
    request: Request,
    session: dict = Depends(_require_user),
    db: AsyncSession = Depends(get_db),
):
    """API endpoint to start a user's server."""
    # Authorization: user can only start their own server (or admin)
    if session["username"] != username and not session.get("admin"):
        raise HTTPException(status_code=403, detail="Forbidden")

    try:
        pod_name = await _do_spawn(username, db)
        safe_name = sanitize_username(username)
        return {
            "status": "ready",
            "pod_name": pod_name,
            "url": f"/user/{safe_name}/",
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("/hub/api/users/{username}/server")
async def stop_server(
    username: str,
    request: Request,
    session: dict = Depends(_require_user),
    db: AsyncSession = Depends(get_db),
):
    """API endpoint to stop a user's server."""
    if session["username"] != username and not session.get("admin"):
        raise HTTPException(status_code=403, detail="Forbidden")

    # Stop the pod
    try:
        await stop_user_pod(username)
    except Exception as e:
        logger.error("Error stopping pod for %s: %s", username, e)

    # Remove proxy route
    safe_name = sanitize_username(username)
    try:
        await delete_route(f"/user/{safe_name}/")
    except Exception:
        pass

    # Update server state
    stmt = select(User).where(User.username == username)
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()
    if user:
        await db.execute(
            update(Server)
            .where(Server.user_id == user.id)
            .where(Server.name == "")
            .values(state="stopped")
        )
        await db.commit()

    return {"status": "stopped"}


async def _ensure_pvc_with_status(username: str):
    """Run ensure_user_pvc, yielding ("status", message) for the progress
    stream while it works (e.g. restoring an archived home), then
    ("pvc", name). Errors propagate."""
    status: asyncio.Queue[str] = asyncio.Queue()
    task = asyncio.create_task(ensure_user_pvc(username, on_status=status.put_nowait))
    try:
        while True:
            get = asyncio.ensure_future(status.get())
            done, _ = await asyncio.wait({task, get}, return_when=asyncio.FIRST_COMPLETED)
            if get in done:
                yield "status", get.result()
                continue
            get.cancel()
            break
        while not status.empty():
            yield "status", status.get_nowait()
        yield "pvc", task.result()
    finally:
        if not task.done():
            # The client went away. A running restore pod is left in place
            # and adopted by the next spawn.
            task.cancel()


@router.get("/hub/api/users/{username}/server/progress")
async def spawn_progress(
    username: str,
    request: Request,
    session: dict = Depends(_require_user),
    db: AsyncSession = Depends(get_db),
):
    """SSE endpoint for spawn progress updates."""
    if session["username"] != username and not session.get("admin"):
        raise HTTPException(status_code=403, detail="Forbidden")

    async def event_stream():
        # Check current server state
        stmt = select(User).where(User.username == username)
        result = await db.execute(stmt)
        user = result.scalar_one_or_none()

        if not user:
            yield f"data: {json.dumps({'event': 'error', 'message': 'User not found'})}\n\n"
            return

        stmt = select(Server).where(Server.user_id == user.id).where(Server.name == "")
        result = await db.execute(stmt)
        server = result.scalar_one_or_none()

        if server and server.state == "ready":
            # Same trap as spawn_page: a "ready" record means nothing if the
            # proxy lost the route. Only send the browser to the server once
            # the route is confirmed, otherwise fall through and respawn.
            if await ensure_route(username, check_pod=True):
                yield f"data: {json.dumps({'event': 'ready', 'url': route_spec_for(username)})}\n\n"
                return
            logger.warning(
                "Server for %s is marked ready but has no usable proxy route; "
                "respawning",
                username,
            )

        # Start the spawn process in the background
        yield f"data: {json.dumps({'event': 'progress', 'message': 'Starting server...'})}\n\n"

        try:
            # Spawn steps with progress
            yield f"data: {json.dumps({'event': 'progress', 'message': 'Creating storage volume...'})}\n\n"
            pvc_name = None
            async for kind, value in _ensure_pvc_with_status(username):
                if kind == "status":
                    yield f"data: {json.dumps({'event': 'progress', 'message': value})}\n\n"
                else:
                    pvc_name = value

            yield f"data: {json.dumps({'event': 'progress', 'message': 'Preparing credentials...'})}\n\n"

            # Get token data
            token_data = {}
            extra_env = {}
            if user:
                stmt2 = select(TokenStore).where(TokenStore.user_id == user.id)
                result2 = await db.execute(stmt2)
                ts = result2.scalar_one_or_none()
                if ts and ts.id_token:
                    token_data["cilogon_id_token"] = ts.id_token
                if ts and ts.refresh_token:
                    token_data["cilogon_refresh_token"] = ts.refresh_token
                if ts and ts.project_id:
                    extra_env["FABRIC_PROJECT_ID"] = ts.project_id
                if ts and ts.projects_json:
                    extra_env["FABRIC_PROJECTS_JSON"] = ts.projects_json
            # Username IS the FABRIC UUID — pass it so backend can resolve bastion_login
            extra_env["FABRIC_USER_UUID"] = username
            if user and user.bastion_login:
                extra_env["FABRIC_BASTION_LOGIN"] = user.bastion_login

            secret_name = await create_token_secret(username, token_data)

            yield f"data: {json.dumps({'event': 'progress', 'message': 'Launching pod...'})}\n\n"

            # Update server state
            if not server:
                server = Server(user_id=user.id, name="", state="pending")
                db.add(server)
                await db.flush()
            server.state = "pending"
            spawned_at = datetime.datetime.utcnow()
            server.started_at = spawned_at
            server.last_activity = spawned_at
            server.last_busy = None
            server.activity_reported = False
            await db.commit()

            pod_name = await spawn_user_pod(
                username=username,
                token_secret_name=secret_name,
                config={"pvc_name": pvc_name, "extra_env": extra_env},
            )
            server.pod_name = pod_name
            await db.commit()

            yield f"data: {json.dumps({'event': 'progress', 'message': 'Waiting for pod to be ready...'})}\n\n"

            # Poll pod status
            timeout = settings.SINGLEUSER_START_TIMEOUT
            elapsed = 0
            interval = 3
            while elapsed < timeout:
                status = await get_pod_status(username)
                phase = status["phase"]
                yield f"data: {json.dumps({'event': 'progress', 'message': f'Pod status: {phase}', 'phase': phase})}\n\n"

                if status["ready"]:
                    break
                if status["phase"] in ("Failed", "Unknown"):
                    msg = status["message"]
                    yield f"data: {json.dumps({'event': 'error', 'message': f'Pod failed: {msg}'})}\n\n"
                    server.state = "stopped"
                    await db.commit()
                    return

                await asyncio.sleep(interval)
                elapsed += interval

            if elapsed >= timeout:
                yield f"data: {json.dumps({'event': 'error', 'message': 'Pod startup timed out'})}\n\n"
                server.state = "stopped"
                await db.commit()
                return

            # Add proxy route
            await add_route(route_spec_for(username), target_for(username))

            server.state = "ready"
            await db.commit()

            yield f"data: {json.dumps({'event': 'ready', 'url': route_spec_for(username)})}\n\n"

        except Exception as e:
            logger.exception("Spawn SSE error for %s", username)
            yield f"data: {json.dumps({'event': 'error', 'message': str(e)})}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
