"""Run a bounded blocking read or inference without holding up application exit."""
from __future__ import annotations

import asyncio
from contextvars import copy_context
from threading import BoundedSemaphore, Thread


# A cancelled HTTP request may still be in a blocking read. Bound the total
# number of such reads even if the user repeatedly stops and restarts a turn.
_slots = BoundedSemaphore(12)


async def local_io(function, /, *args, **kwargs):
    """Join short, bounded local DB operations before releasing a profile or reloading a plugin."""
    task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


async def run_blocking(function, /, *args, **kwargs):
    """For calls with no commit authority. Cancellation discards late results.

    The provider HTTP clients use blocking reads. asyncio.to_thread would leave
    the process waiting for a network timeout when the desktop window is closed.
    """
    loop = asyncio.get_running_loop()
    result = loop.create_future()
    context = copy_context()

    def settle(value, error):
        if result.done():
            return
        if error is None:
            result.set_result(value)
        else:
            result.set_exception(error)

    def work():
        try:
            outcome = context.run(function, *args, **kwargs), None
        except Exception as exc:
            outcome = None, exc
        finally:
            _slots.release()
        try:
            loop.call_soon_threadsafe(settle, *outcome)
        except RuntimeError:
            pass  # closed window

    if not _slots.acquire(blocking=False):
        raise OverflowError("后台任务繁忙")
    try:
        Thread(target=work, name="SpringsReturn.io", daemon=True).start()
    except Exception:
        _slots.release()
        raise
    return await result
