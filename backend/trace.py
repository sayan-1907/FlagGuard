"""
trace.py — Structured trace event helpers.

Emits TraceEventModel rows and queues them for SSE streaming.
The SSE queue is per-proposal and held in a module-level dict
(replaced with a proper pub/sub in a persistent deployment).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession

from models import TraceEventModel

logger = logging.getLogger(__name__)

# proposal_id → list of subscriber queues
_queues: dict[str, list[asyncio.Queue]] = defaultdict(list)


async def emit(
    db: AsyncSession,
    *,
    proposal_id: str,
    tool_name: str,
    payload_summary: str | None = None,
    latency_ms: int | None = None,
    status: str = "ok",
    error: str | None = None,
) -> TraceEventModel:
    """
    Persist a trace event to SQLite and push it to any SSE subscribers.

    Args:
        db:              Active database session (caller commits).
        proposal_id:     ID of the owning proposal.
        tool_name:       Short name identifying the pipeline step.
        payload_summary: Human-readable description of the payload (no secrets).
        latency_ms:      Wall-clock duration of the step in milliseconds.
        status:          "ok" | "error" | "warn".
        error:           Error message if status == "error".

    Returns:
        The persisted TraceEventModel.
    """
    event = TraceEventModel(
        proposal_id=proposal_id,
        tool_name=tool_name,
        payload_summary=payload_summary,
        latency_ms=latency_ms,
        status=status,
        error=error,
    )
    db.add(event)
    # Note: caller is responsible for session.commit()

    # Push to SSE subscribers (best-effort; don't let queue errors crash the pipeline)
    _push_to_queues(proposal_id, event)

    return event


def _push_to_queues(proposal_id: str, event: TraceEventModel) -> None:
    """Push a serialised event to all in-memory SSE queues for this proposal."""
    if proposal_id not in _queues:
        return
    payload = {
        "id": event.id,
        "tool_name": event.tool_name,
        "payload_summary": event.payload_summary,
        "latency_ms": event.latency_ms,
        "status": event.status,
        "error": event.error,
        "created_at": event.created_at.isoformat() if event.created_at else None,
    }
    dead: list[asyncio.Queue] = []
    for q in _queues[proposal_id]:
        try:
            q.put_nowait(payload)
        except asyncio.QueueFull:
            dead.append(q)
    for d in dead:
        try:
            _queues[proposal_id].remove(d)
        except ValueError:
            pass


@asynccontextmanager
async def timed_step(
    db: AsyncSession,
    *,
    proposal_id: str,
    tool_name: str,
    payload_summary: str | None = None,
):
    """
    Async context manager that times a pipeline step and emits a trace event.

    Usage:
        async with timed_step(db, proposal_id=pid, tool_name="fetch_pr") as ctx:
            result = await do_something()
            ctx["payload_summary"] = f"fetched PR #{pr_number}"
    """
    ctx: dict = {"payload_summary": payload_summary}
    start = time.monotonic()
    exc_info = None
    try:
        yield ctx
    except Exception as exc:
        exc_info = exc
        raise
    finally:
        latency_ms = int((time.monotonic() - start) * 1000)
        status = "error" if exc_info else "ok"
        error_str = str(exc_info) if exc_info else None
        try:
            await emit(
                db,
                proposal_id=proposal_id,
                tool_name=tool_name,
                payload_summary=ctx.get("payload_summary", payload_summary),
                latency_ms=latency_ms,
                status=status,
                error=error_str,
            )
            await db.commit()
        except Exception as db_exc:
            logger.warning("Failed to persist trace event: %s", db_exc)


def subscribe(proposal_id: str) -> asyncio.Queue:
    """
    Register a new SSE subscriber for a proposal and return its queue.
    The caller must call unsubscribe() when the client disconnects.
    """
    q: asyncio.Queue = asyncio.Queue(maxsize=256)
    _queues[proposal_id].append(q)
    return q


def unsubscribe(proposal_id: str, q: asyncio.Queue) -> None:
    """Remove an SSE subscriber queue."""
    try:
        _queues[proposal_id].remove(q)
    except ValueError:
        pass
    if not _queues[proposal_id]:
        del _queues[proposal_id]


async def stream_events(
    proposal_id: str,
    initial_events: list[dict] | None = None,
) -> AsyncGenerator[str, None]:
    """
    Async generator that yields SSE-formatted strings for a proposal's trace events.

    First yields any `initial_events` already persisted in SQLite (deduplicated
    by event ID), then streams live events as they arrive on the queue.

    Yields:
        SSE data lines: ``data: <json>\\n\\n``
    """
    import json

    seen_ids: set[str] = set()
    q = subscribe(proposal_id)
    try:
        if initial_events:
            for ev in initial_events:
                ev_id = ev.get("id")
                if ev_id:
                    seen_ids.add(ev_id)
                yield f"data: {json.dumps(ev)}\n\n"

        while True:
            try:
                payload = await asyncio.wait_for(q.get(), timeout=30.0)
                ev_id = payload.get("id")
                if ev_id and ev_id in seen_ids:
                    continue
                if ev_id:
                    seen_ids.add(ev_id)
                yield f"data: {json.dumps(payload)}\n\n"
            except asyncio.TimeoutError:
                # Send a keepalive comment so the client doesn't time out
                yield ": keepalive\n\n"
    except asyncio.CancelledError:
        pass
    finally:
        unsubscribe(proposal_id, q)

