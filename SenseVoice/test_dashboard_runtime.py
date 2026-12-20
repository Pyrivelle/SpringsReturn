"""Runtime console events and restart wiring without launching services."""

import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QProcess, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from dashboard import Dashboard, PAGE_CHAT, PAGE_STREAM, PAGE_MONITOR, PAGE_MODEL, PAGE_PLATFORM, PAGE_PLUGINS, _tts_process_environment, _tts_python
from qq_bridge import QqSettings
from model_management_page import ModelManagementPage


class DashboardRuntimeTests(unittest.TestCase):
    def test_removing_group_allowlist_prunes_group_participation_settings(self):
        window = Dashboard()
        try:
            original_load = QqSettings.load
            previous = QqSettings(
                allowed_private_ids=frozenset({42}),
                allowed_group_ids=frozenset({9}),
                passive_group_ids=frozenset({9}),
                group_ambient_ids=frozenset({9}),
                focus_groups=(("friends", ("private:42", "group:9")),),
            )
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "qq_settings.json"
                window.private_ids.setText("42")
                window.initial_l0_private_ids.setText("")
                window.group_ids.setText("")
                with patch("dashboard.QQ_SETTINGS_FILE", path), \
                        patch.object(QqSettings, "load", side_effect=lambda candidate=None:
                                     previous if candidate is None else original_load(candidate)):
                    self.assertTrue(window.save_qq(), window.qq_feedback.text())
                saved = original_load(path)
                self.assertFalse(saved.allowed_group_ids)
                self.assertFalse(saved.passive_group_ids)
                self.assertFalse(saved.group_ambient_ids)
                self.assertEqual(saved.focus_groups, (("friends", ("private:42",)),))
        finally:
            window.quit_app()

    def test_tts_child_does_not_inherit_desktop_python_environment(self):
        with patch.dict(os.environ, {"PYTHONHOME": "wrong-python", "PYTHONPATH": "wrong-path",
                                     "VIRTUAL_ENV": "wrong-venv"}):
            environment = _tts_process_environment()
        for name in ("PYTHONHOME", "PYTHONPATH", "PYTHONEXECUTABLE",
                     "__PYVENV_LAUNCHER__", "VIRTUAL_ENV"):
            self.assertFalse(environment.contains(name))

    def test_tts_uses_real_python_inside_its_own_venv(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = root / "base"
            home.mkdir()
            (home / "python.exe").write_bytes(b"base executable")
            venv = root / ".venv"
            (venv / "Scripts").mkdir(parents=True)
            (venv / "pyvenv.cfg").write_text(f"home = {home}\n", encoding="utf-8")
            with patch("dashboard.ENGINE_ROOT", root):
                interpreter, base_home = _tts_python()
            self.assertEqual(interpreter.read_bytes(), b"base executable")
            self.assertEqual(interpreter.parent.name.lower(), "scripts")
            environment = _tts_process_environment(base_home)
            self.assertEqual(environment.value("PATH").split(os.pathsep)[0], str(base_home))

    @classmethod
    def setUpClass(cls):
        cls.local_data = tempfile.TemporaryDirectory()
        cls.old_data_dir = os.environ.get("ZHUANGFY_DATA_DIR")
        os.environ["ZHUANGFY_DATA_DIR"] = cls.local_data.name
        cls.app = QApplication.instance() or QApplication([])

    @classmethod
    def tearDownClass(cls):
        if cls.old_data_dir is None:
            os.environ.pop("ZHUANGFY_DATA_DIR", None)
        else:
            os.environ["ZHUANGFY_DATA_DIR"] = cls.old_data_dir
        cls.local_data.cleanup()

    def test_dashboard_navigation_and_embedded_chat(self):
        window = Dashboard()
        try:
            self.assertEqual([button.text() for button in window.nav], [
                "首页", "聊天", "聊天流", "记忆中心", "角色设置", "模型管理",
                "平台连接", "插件管理", "运行监控", "系统设置"])
            window.switch_page(PAGE_CHAT)
            self.assertIs(window.pages.currentWidget(), window.chat_page)
            self.assertIsNotNone(window.chat_page.chat_id)
            window.switch_page(PAGE_STREAM)
            self.assertIs(window.pages.currentWidget(), window.chat_stream)
        finally:
            window.quit_app()

    def test_dashboard_delivers_to_reparented_chat_page(self):
        from zhuangfy.agent_v2.scheduled_tasks import ScheduledIntent
        from zhuangfy.agent_v2.desktop_identity import channel_user_id
        from uuid import uuid4
        window = Dashboard()
        try:
            page = window.chat_page
            self.assertIsNot(page.parent(), window)
            self.assertIs(page.host, window)
            task = page.scheduled_store.schedule_for_channel(
                channel="desktop", channel_account_id="local",
                external_user_id=channel_user_id(), conversation_ref="desktop:chat:" + page.chat_id,
                source_message_id=uuid4().hex, source_turn_id=uuid4().hex,
                intent=ScheduledIntent("reminder", 60, "mock"), received_at=0)
            window.hide()
            page._scheduled_reply(task.id, page.chat_id, "displayed")
            self.assertTrue(page.isVisible())
            self.assertEqual(page.scheduled_store.get(task.id).status, "delivered")
            self.assertEqual(page.store.load(page.chat_id)[2][-1]["content"], "displayed")
        finally:
            window.quit_app()

    def test_model_management_page_is_embedded(self):
        window = Dashboard()
        try:
            window.switch_page(PAGE_MODEL)
            self.assertIsInstance(window.pages.currentWidget(), ModelManagementPage)
            self.assertEqual(window.pages.currentWidget().tabs.tabText(0), "任务分配")
            self.assertEqual(window.pages.currentWidget().tabs.tabText(1), "供应商与账号")
        finally:
            window.quit_app()

    def test_tts_ready_is_logged_once_per_online_transition(self):
        window = Dashboard()
        try:
            window._tts_ready_logged = False
            with patch.object(window.tts_server, "state", return_value=QProcess.ProcessState.Running), \
                    patch.object(window, "_log") as log:
                window._update_tts_readiness(False)
                window._update_tts_readiness(True)
                window._update_tts_readiness(True)
                self.assertEqual(log.call_count, 1)
                self.assertIn("已启动", log.call_args.args[0])
                window._update_tts_readiness(False)
                window._update_tts_readiness(True)
                self.assertEqual(log.call_count, 2)
        finally:
            window.quit_app()

    def test_plugin_cards_have_read_only_switches_and_status_lights(self):
        window = Dashboard()
        try:
            window.show()
            window.switch_page(PAGE_PLUGINS)
            self.app.processEvents()
            window.resize(940, 780)
            self.app.processEvents()
            self.assertEqual(window.pages.currentWidget().horizontalScrollBar().maximum(), 0)
            self.assertEqual(len(window.plugin_states), 5)
            from zhuangfy import __version__
            self.assertEqual(window.windowTitle(), f"SpringsReturn v{__version__}")
            brand = window.findChild(QLabel, "brand")
            self.assertEqual(brand.text(), "SpringsReturn")
            self.assertGreaterEqual(brand.width(), brand.fontMetrics().horizontalAdvance(brand.text()))
            self.assertIn("文字统计", window.skill_summary.text())
            self.assertIn("联网搜索", window.skill_summary.text())
            self.assertIs(window.plugin_grid.itemAtPosition(0, 2).widget(),
                          window.plugin_cards["sensevoice"])
            self.assertIs(window.plugin_grid.itemAtPosition(1, 0).widget(),
                          window.plugin_cards["gpt_sovits"])
            for name, toggle in window.plugin_switches.items():
                self.assertFalse(toggle.isEnabled(), name)
                self.assertIsNotNone(window.plugin_indicators[name])
            QTest.mouseClick(window.plugin_switches["snowluma"], Qt.MouseButton.LeftButton)
            self.assertEqual(window.pages.currentIndex(), PAGE_PLUGINS)
            QTest.mouseClick(window.plugin_links["snowluma"], Qt.MouseButton.LeftButton)
            self.assertEqual(window.pages.currentIndex(), PAGE_PLATFORM)
        finally:
            window.quit_app()

    def test_plugin_readiness_separates_snowluma_account_and_voice_assets(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.dict(os.environ, {"ZHUANGFY_MODELS_DIR": folder}), \
                patch("dashboard._port_open", side_effect=lambda url: ":5099" in url or ":3001" in url):
            window = Dashboard()
            try:
                window.ws_url.setText("ws://127.0.0.1:3011/")
                window.refresh_status()
                self.assertIn("等待 OneBot 3011", window.plugin_states["snowluma"].text())
                self.assertTrue(window.plugin_indicators["snowluma"].property("online"))
                self.assertFalse(window.plugin_indicators["qq_bridge"].property("online"))
                self.assertFalse(window.plugin_indicators["sensevoice"].property("online"))
                for name in ("model.int8.onnx", "tokens.txt", "silero_vad.onnx"):
                    (Path(folder) / name).touch()
                window.refresh_status()
                self.assertTrue(window.plugin_indicators["sensevoice"].property("online"))
                self.assertIn("未监听", window.plugin_states["sensevoice"].text())
            finally:
                window.quit_app()

    def test_managed_child_event_reaches_current_session(self):
        window = Dashboard()
        try:
            self.assertGreater(window._event_receiver.localPort(), 0)
            packet = json.dumps({"token": window._event_token, "event": {
                "time": "2026-10-20T22:59:04.588+08:00", "pid": 42,
                "source": "QQ", "phase": "思考内容", "detail": '{"tone":"关切"}',
            }}, ensure_ascii=False).encode("utf-8")
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
                sender.sendto(packet, ("127.0.0.1", window._event_receiver.localPort()))
            window._receive_child_events()
            window.refresh_logs(force=True)
            self.assertIn('"tone":"关切"', window.log_view.toPlainText())
        finally:
            window.quit_app()

    def test_connection_restart_preserves_window_and_restarts_managed_services(self):
        window = Dashboard()
        try:
            window.switch_page(PAGE_MONITOR)
            with patch.object(window.bridge, "state", return_value=QProcess.ProcessState.Running), \
                    patch.object(window.tts_server, "state", return_value=QProcess.ProcessState.Running), \
                    patch.object(window, "_stop") as stop, \
                    patch.object(window, "_start_bridge") as start_bridge, \
                    patch.object(window, "toggle_tts_service") as start_speech, \
                    patch.object(window, "quit_app") as quit_app:
                window.restart_connections()
                self.assertEqual(stop.call_count, 2)
                start_bridge.assert_called_once()
                start_speech.assert_called_once()
                quit_app.assert_not_called()
            self.assertEqual(window.pages.currentIndex(), PAGE_MONITOR)
        finally:
            window.quit_app()
