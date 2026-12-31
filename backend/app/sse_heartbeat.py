"""Keep a server-sent-events stream alive while the producer is busy.

A chat turn can sit for minutes without sending a byte: one model call may take
up to its read timeout, one tool call up to about 31 minutes. Proxies between
the backend and the browser can drop a silent connection, and the browser
cannot tell a busy turn from a dead one. ``with_heartbeat`` sends an SSE
comment line whenever the wrapped stream has been quiet for ``interval``
seconds. Clients ignore comment lines, but any bytes show them the turn is
still alive, so the chat panel can treat a long silence as a lost connection.

Every step of the wrapped generator runs in one shared ``contextvars.Context``,
so context variables set inside it (telemetry spans, the request actor, the
gate's run binding) carry over from step to step as they would without the
wrapper.
"""
from __future__ import annotations

import asyncio
import contextvars
from collections.abc import AsyncIterator
from typing import Any

HEARTBEAT = ": keepalive\n\n"
DEFAULT_INTERVAL = 15.0


async def with_heartbeat(
    inner: AsyncIterator[Any],
    interval: float = DEFAULT_INTERVAL,
    heartbeat: Any = HEARTBEAT,
) -> AsyncIterator[Any]:
    """Yield ``inner``'s items, plus ``heartbeat`` after each quiet ``interval``."""
    iterator = inner.__aiter__()
    ctx = contextvars.copy_context()
    pending: asyncio.Task | None = None
    try:
        while True:
            if pending is None:
                pending = asyncio.get_running_loop().create_task(
                    iterator.__anext__(), context=ctx,
                )
            done, _ = await asyncio.wait({pending}, timeout=interval)
            if not done:
                yield heartbeat
                continue
            task, pending = pending, None
            try:
                item = task.result()
            except StopAsyncIteration:
                return
            yield item
    finally:
        # Client gone or the consumer stopped: cancel the step in flight so the
        # inner generator sees CancelledError at the point it was waiting.
        if pending is not None and not pending.done():
            pending.cancel()
            try:
                await pending
            except BaseException:
                pass
        aclose = getattr(iterator, "aclose", None)
        if aclose is not None:
            try:
                await aclose()
            except BaseException:
                pass
