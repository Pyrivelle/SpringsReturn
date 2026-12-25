"""Event loop local dispatcher. Waiting work never acquires a worker slot."""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from zhuangfy.sdk import Busy, Denied, Outcome, Status
from .events import Envelope, Session


@dataclass(slots=True, eq=False)
class _Job:
    envelope: Envelope
    future: asyncio.Future[Outcome]
    task: asyncio.Task[Outcome] | None = None


class SessionQueue:
    def __init__(self, handle: Callable[[Envelope], Awaitable[Outcome]], *,
                 abandon: Callable[[Outcome], None],
                 concurrency: int, capacity: int, timeout: float):
        self.handle = handle
        self.abandon = abandon
        self.concurrency = concurrency
        self.capacity = capacity
        self.timeout = timeout
        self.waiting: deque[_Job] = deque()
        self.active: dict[Session, _Job] = {}
        self.closed = False

    async def submit(self, envelope: Envelope) -> Outcome:
        if self.closed:
            return Outcome(Status.CANCELLED, reason="closed")
        job = _Job(envelope, asyncio.get_running_loop().create_future())
        if self._available(envelope.session):
            self._run(job)
        elif len(self.waiting) >= self.capacity:
            return Outcome(Status.BUSY, reason="queue_full")
        else:
            self.waiting.append(job)
        try:
            return await asyncio.shield(job.future)
        except asyncio.CancelledError:
            # The dispatch may already have returned a draft, but its reader
            # might be cancelled before it can take possession of the ticket.
            if job.future.done():
                self.abandon(job.future.result())
            else:
                job.future.cancel()
                if job.task is not None:
                    job.task.cancel()
                else:
                    self.waiting.remove(job)
            raise

    def _available(self, key: Session) -> bool:
        return key not in self.active and len(self.active) < self.concurrency

    async def _execute(self, envelope: Envelope) -> Outcome:
        try:
            async with asyncio.timeout(self.timeout):
                return await self.handle(envelope)
        except TimeoutError:
            return Outcome(Status.FAILED, reason="timeout")
        except Denied:
            return Outcome(Status.DENIED, reason="denied")
        except Busy:
            return Outcome(Status.BUSY, reason="pending")
        except Exception:
            return Outcome(Status.FAILED, reason="handler_failed")

    def _run(self, job: _Job):
        self.active[job.envelope.session] = job
        job.task = asyncio.create_task(self._execute(job.envelope), name="host.dispatch")
        job.task.add_done_callback(lambda task: self._done(job, task))

    def _done(self, job: _Job, task: asyncio.Task[Outcome]):
        self.active.pop(job.envelope.session)
        result = Outcome(Status.CANCELLED) if task.cancelled() else task.result()
        if job.future.cancelled():
            self.abandon(result)
        else:
            job.future.set_result(result)
        if not self.closed:
            # Only one slot was released. Choose the oldest runnable session.
            for other in self.waiting:
                if self._available(other.envelope.session):
                    self.waiting.remove(other)
                    self._run(other)
                    break

    async def close(self):
        self.closed = True
        while self.waiting:
            self.waiting.popleft().future.set_result(Outcome(Status.CANCELLED))
        tasks = [j.task for j in self.active.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
