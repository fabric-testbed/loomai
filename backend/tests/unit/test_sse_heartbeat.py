"""Tests for app.sse_heartbeat.with_heartbeat."""
import asyncio
import contextvars

import pytest

from app.sse_heartbeat import HEARTBEAT, with_heartbeat


async def _collect(agen):
    return [item async for item in agen]


async def test_passes_items_through_without_heartbeats_when_fast():
    async def inner():
        yield "a"
        yield "b"

    assert await _collect(with_heartbeat(inner(), interval=1.0)) == ["a", "b"]


async def test_sends_heartbeats_while_inner_is_quiet():
    async def inner():
        yield "start"
        await asyncio.sleep(0.12)
        yield "end"

    items = await _collect(with_heartbeat(inner(), interval=0.05))
    assert items[0] == "start"
    assert items[-1] == "end"
    assert items.count(HEARTBEAT) >= 2
    assert set(items[1:-1]) == {HEARTBEAT}


async def test_context_variables_persist_across_steps():
    var = contextvars.ContextVar("var", default="unset")
    seen = []

    async def inner():
        var.set("set in step 1")
        yield 1
        await asyncio.sleep(0.03)  # forces a heartbeat between steps
        seen.append(var.get())
        yield 2

    await _collect(with_heartbeat(inner(), interval=0.01))
    assert seen == ["set in step 1"]


async def test_exceptions_from_inner_propagate():
    async def inner():
        yield "a"
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        await _collect(with_heartbeat(inner(), interval=1.0))


async def test_cancelling_consumer_cancels_inner_step():
    cancelled = asyncio.Event()

    async def inner():
        yield "first"
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        yield "never"

    async def consume():
        async for _ in with_heartbeat(inner(), interval=0.01):
            pass

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set()


async def test_closing_early_closes_inner():
    closed = asyncio.Event()

    async def inner():
        try:
            yield "a"
            yield "b"
        finally:
            closed.set()

    agen = with_heartbeat(inner(), interval=1.0)
    assert await agen.__anext__() == "a"
    await agen.aclose()
    assert closed.is_set()
