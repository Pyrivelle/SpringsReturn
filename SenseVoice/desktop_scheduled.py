"""Desktop timer adapter: model generation off the Qt event loop."""
from __future__ import annotations

from PySide6.QtCore import QObject, QThread, QTimer, Signal, Slot
import time

from dialogue_context import DialogueStore
from turn_planner import PlannerSettings
from zhuangfy.application.scheduler import DueScheduler
from zhuangfy.agent_v2.desktop_identity import channel_user_id
from zhuangfy.agent_v2.scheduled_tasks import bounded_context
from zhuangfy.paths import Paths
from zhuangfy.observability.activity_log import log_event
import os

from llm import load_key, load_settings
from zhuangfy.agent_v2.scheduled_generation import generate_due_reply
from zhuangfy.agent_v2.scheduled_tasks import ScheduledTask
from zhuangfy.agent_v2.scheduled_tasks import ScheduledTaskStore
from zhuangfy.memory.client import MemoryChannel, MemoryClient


class DesktopScheduledWorker(QThread):
    generated = Signal(str, str)
    failed = Signal(str, str)

    def __init__(self, task: ScheduledTask, recent: list[dict[str, str]], parent=None):
        super().__init__(parent)
        self.task = task
        self.recent = recent

    def run(self) -> None:
        try:
            settings = load_settings()
            key = load_key(settings.provider)
            reply = generate_due_reply(self.task, self.recent, settings, key)
            self.generated.emit(self.task.id, reply)
        except Exception as error:
            self.failed.emit(self.task.id, type(error).__name__)


class DesktopPersonLinkWorker(QThread):
    """Attach PersonID only after the local Memory Service verifies it."""

    def __init__(self, task: ScheduledTask, store: ScheduledTaskStore, parent=None):
        super().__init__(parent)
        self.task, self.store = task, store

    def run(self) -> None:
        try:
            client = MemoryClient.from_environment(enabled_var="ZHUANGFY_MEMORY_DESKTOP")
            external_id = os.environ.get("ZHUANGFY_MEMORY_DESKTOP_USER_ID", "").strip()
            if client is None or not external_id:
                return
            person_id = client.resolve_identity(
                MemoryChannel("desktop", "local", external_id))
            self.store.set_verified_person(
                self.task.id, channel="desktop", channel_account_id="local",
                external_user_id=self.task.external_user_id, person_id=person_id)
        except Exception:
            # Missing link or missing Timeline consent keeps the timer local.
            return


class DesktopScheduleDriver(QObject):
    """One Qt timer for the application. A page is only a desktop delivery target."""

    def __init__(self, host, page):
        super().__init__(host)
        self.host = host
        self.page = page
        self.scheduler = DueScheduler(page.scheduled_store)
        self.worker = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.pending_display: tuple[str, str, str] | None = None
        self.missing_targets: set[str] = set()
        self.closed = False
        try:
            if self._config().scheduled_tasks_enabled:
                self.timer.start(1000)
        except (OSError, ValueError) as error:
            log_event("定时", "配置无效", type(error).__name__)

    @staticmethod
    def _config():
        return PlannerSettings.load(Paths.current().config_file("cognition_settings.json"))

    def _recent(self, task):
        data = Paths.current().data_root / "conversation_data"
        if task.channel == "qq":
            if task.user_id not in self._config().persist_private_ids:
                return []
            scope = f"bot:{task.bot_id}:private:0:{task.user_id}"
            return DialogueStore(data / "qq_context.sqlite3").load(scope).history
        if task.conversation_ref == "desktop:voice":
            if self.host.voice_window is not None:
                return self.host.voice_window.chat_history
            return DialogueStore(data / "desktop_context.sqlite3").load("desktop:voice").history
        return self.page.store.load(task.conversation_ref.removeprefix("desktop:chat:"))[2]

    @Slot()
    def poll(self):
        if self.closed or self.worker is not None:
            return
        try:
            if self.pending_display and self.page._scheduled_reply(*self.pending_display):
                self.pending_display = None
            task = self.scheduler.next_task(
                time.time(), desktop_user=channel_user_id(),
                desktop_busy=self.page.worker is not None or self.pending_display is not None,
                skip=self.missing_targets)
            if task is None:
                return
            try:
                recent = bounded_context(self._recent(task)[-8:])
            except KeyError:
                # Do not generate a message for a deleted destination.
                self.missing_targets.add(task.id)
                return
            worker = DesktopScheduledWorker(task, recent, self)
            worker.generated.connect(self._generated)
            worker.failed.connect(self._failed)
            worker.finished.connect(self._finished)
            self.worker = worker
            worker.start()
        except Exception as error:
            log_event("定时", "检查失败", type(error).__name__)

    @Slot(str, str)
    def _generated(self, task_id, text):
        if self.closed or not self.worker or self.worker.task.id != task_id:
            return
        task = self.worker.task
        if task.channel == "qq":
            try:
                if self.scheduler.queue_qq(task, text):
                    log_event("QQ", "定时已生成", f"{task_id} · 等待原 QQ 通道投递")
            except Exception as error:
                self._failed(task_id, type(error).__name__)
            return
        target = ("voice" if task.conversation_ref == "desktop:voice" else
                  task.conversation_ref.removeprefix("desktop:chat:"))
        self.pending_display = (task_id, target, text)
        if self.page._scheduled_reply(*self.pending_display):
            self.pending_display = None

    @Slot(str, str)
    def _failed(self, task_id, kind):
        if not self.closed and self.worker and self.worker.task.id == task_id:
            self.scheduler.generation_failed(self.worker.task, kind)
            log_event("定时", "生成失败", kind)

    @Slot()
    def _finished(self):
        if self.worker is not None:
            self.worker.deleteLater()
            self.worker = None

    def shutdown(self):
        self.closed = True
        self.timer.stop()
        self.pending_display = None
        if self.worker is not None and self.worker.isRunning():
            self.worker.wait()
