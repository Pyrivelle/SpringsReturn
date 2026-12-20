"""Desktop timer display acknowledgement stays behind the visible UI."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QStackedWidget, QWidget
from PySide6.QtCore import QEventLoop, QTimer
from desktop_scheduled import DesktopScheduleDriver

from chat_page import ChatPage
from chat_sessions import ChatSessions
from zhuangfy.agent_v2.scheduled_tasks import parse_scheduled_intent
from zhuangfy.paths import Paths


class DesktopScheduledTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_delivery_requires_visible_chat(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = Paths(root, {"ZHUANGFY_DATA_DIR": str(root)})
            with patch("chat_page.Paths.current", return_value=paths), \
                 patch("chat_page.channel_user_id", return_value="a" * 32):
                page = ChatPage(store=ChatSessions(root / "chats.sqlite3"))
                try:
                    page._schedule("一分钟后提醒我喝水",
                                   parse_scheduled_intent("一分钟后提醒我喝水"))
                    task = page.scheduled_store.due_for_channel("desktop", 10**12)[0]
                    page._scheduled_reply(task.id, page.chat_id, "该喝水了。")
                    self.assertEqual(page.scheduled_store.get(task.id).status, "pending")
                    page.show()
                    self.app.processEvents()
                    page._scheduled_reply(task.id, page.chat_id, "该喝水了。")
                    self.assertEqual(page.store.load(page.chat_id)[2][-1]["content"],
                                     "该喝水了。")
                    self.assertEqual(page.scheduled_store.get(task.id).status, "delivered")
                finally:
                    page.shutdown()
                    page.close()

    def test_qq_prepared_while_chat_busy_and_delayed_display_not_regenerated(self):
        from zhuangfy.agent_v2.scheduled_tasks import ScheduledIntent
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            paths = Paths(root, {"ZHUANGFY_DATA_DIR": str(root)})
            with patch("chat_page.Paths.current", return_value=paths), \
                 patch("desktop_scheduled.channel_user_id", return_value="local"), \
                 patch("desktop_scheduled.load_key", return_value=""), \
                 patch("desktop_scheduled.generate_due_reply", return_value="text") as model:
                host = QWidget()
                host.voice_window = None
                stack = QStackedWidget(host)
                page = ChatPage(host, ChatSessions(root / "chats.sqlite3"))
                stack.addWidget(page)
                driver = DesktopScheduleDriver(host, page)
                store = page.scheduled_store
                intent = ScheduledIntent("reminder", 60, "timer")
                task = store.schedule(bot_id=1, user_id=2, source_turn_id="turn",
                                      source_message_id="msg", intent=intent, received_at=0)
                try:
                    page.worker = object()
                    driver.pending_display = ("pending", "voice", "wait")
                    driver.poll()
                    self.assertIsNotNone(driver.worker)
                    loop = QEventLoop()
                    driver.worker.finished.connect(loop.quit)
                    timer = QTimer(loop)
                    timer.setSingleShot(True)
                    timer.timeout.connect(loop.quit)
                    timer.start(4000)
                    loop.exec()
                    self.assertEqual(store.get(task.id).status, "ready")
                    self.assertEqual(store.get(task.id).prepared_reply, "text")
                    self.assertEqual(driver.pending_display, ("pending", "voice", "wait"))
                    driver.poll()
                    model.assert_called_once()
                finally:
                    page.worker = None
                    driver.shutdown()
                    page.shutdown()
                    host.close()
