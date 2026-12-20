"""One poller per application. No model/Qt imports or polling thread here."""
from __future__ import annotations

from ..agent_v2.scheduled_tasks import ScheduledTask, ScheduledTaskStore


class DueScheduler:
    def __init__(self, store: ScheduledTaskStore):
        self.store = store

    def next_task(self, now: float, *, desktop_user: str, desktop_busy: bool = False,
                  skip: set[str] | frozenset[str] = frozenset()) -> ScheduledTask | None:
        # A busy or hidden chat must not delay preparation of QQ messages.
        if desktop_user and not desktop_busy:
            for task in self.store.due_for_channel("desktop", now, len(skip) + 1,
                                                   external_user_id=desktop_user):
                if task.id not in skip:
                    return task
        qq = self.store.due_for_channel("qq", now, 1)
        return qq[0] if qq else None

    def queue_qq(self, task: ScheduledTask, text: str) -> bool:
        if task.channel != "qq":
            raise ValueError("Only QQ delivery may enter the ready queue")
        return self.store.prepare(task.id, text)

    def generation_failed(self, task: ScheduledTask, kind: str) -> str:
        return self.store.generation_failed(task.id, error_kind=kind)
