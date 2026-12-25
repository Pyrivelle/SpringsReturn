"""Drive the real desktop controls with short-lived data and no live accounts."""
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton, QSystemTrayIcon

from zhuangfy.application.adapters import OPTIONAL
from zhuangfy.application.direct import OwnerLink
from zhuangfy.core.transcript import Transcript
from zhuangfy.core.usage import TokenUsage
from zhuangfy.desktop.window import ChatWindow
from zhuangfy.desktop.system import setup_tray
from zhuangfy.llm.direct import Completion
from zhuangfy.llm.providers import LlmSettings
from zhuangfy.llm.routes import ModelRoutes


class Desktop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def wait(self, condition, seconds=5):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.qt.processEvents()
            if condition():
                return
            time.sleep(.01)
        self.fail("desktop did not finish in time")

    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Transcript(tmp / "test.db")
        self.messages = []
        self.owner = OwnerLink(101, 202)

        def respond(store, event, **kw):
            self.messages.append((event, kw.get("image"), store.recent(event.session_id, 3)))
            return Completion("收到 " + event.payload["text"], "unit")

        self.model = self.enterContext(patch("zhuangfy.llm.direct.respond", side_effect=respond))
        for module in ("window", "preferences"):
            self.enterContext(patch(f"zhuangfy.desktop.{module}.load_routes", return_value=ModelRoutes()))
            self.enterContext(patch(f"zhuangfy.desktop.{module}.load_settings", return_value=LlmSettings(
                model="unit", system_prompt="example")))
        self.launch()

    def launch(self):
        self.win = ChatWindow(self.store, self.owner)
        self.addCleanup(self.dispose, self.win)
        self.win.show()
        self.win.start()
        self.wait(lambda: self.win.started)
        self.win.navigate("chat")

    def cleanup(self, win):
        win.request_exit()
        self.wait(lambda: not win.worker.isRunning())
        win.shutdown()
        self.qt.processEvents()

    def dispose(self, win):
        # processEvents alone does not deliver deferred deletes without app.exec().
        # Dispose the complete widget tree on the GUI thread after the last assertion.
        self.cleanup(win)
        win.deleteLater()
        self.qt.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def send(self, text):
        self.win.editor.setPlainText(text)
        QTest.keyClick(self.win.editor, Qt.Key_Return)
        self.wait(lambda: not self.win.busy)

    def enable_tray(self):
        self.enterContext(patch.object(QSystemTrayIcon, "isSystemTrayAvailable", return_value=True))
        with patch.dict(os.environ, ZHUANGFY_TEST_ISOLATION="0"):
            self.win.console.tray = setup_tray(self.win.console)
        return self.win.console.tray

    def test_plugin_reload_uses_worker_and_keeps_window_draft_and_other_plugins(self):
        win = self.win
        win.editor.setPlainText("尚未发送的内容")
        win.navigate("plugins")
        page = win.console.plugins
        self.assertEqual(page.selector.currentData(), "direct.chat")
        manager = win.worker.app.host._plugins
        engine, qq = manager._owners["direct.chat"], manager._owners["channel.snowluma"]
        QTest.mouseClick(page.reload_button, Qt.LeftButton)
        self.wait(lambda: not page.reloading)
        self.assertIn("已重载", page.reload_result.text())
        self.assertIsNot(manager._owners["direct.chat"], engine)
        self.assertIs(manager._owners["channel.snowluma"], qq)
        self.assertTrue(win.worker.isRunning())
        self.assertEqual(win.editor.toPlainText(), "尚未发送的内容")
        self.model.assert_not_called()

    def test_group_person_details_edit_and_forget_just_one_fact(self):
        from PySide6.QtWidgets import QDialog
        from zhuangfy.channels.qq.onebot import GROUP_FEATURES
        from zhuangfy.channels.qq.profiles import GroupProfiles, Interaction, group_key, member_key
        from zhuangfy.channels.qq.profile_evidence import VerifiedFact
        from zhuangfy.desktop.group_profiles import EditPreference, ProfilesDialog
        book = GroupProfiles(self.store.path)
        who, scope, now = member_key(101,404,303), group_key(101,404), time.time()
        book.add([Interaction(scope,who,now-60,{"card":"晴天"})])
        book.apply(101,404,[VerifiedFact(303,now-30,"alias","小晴"),
                            VerifiedFact(303,now-10,"likes","牛奶")],features=GROUP_FEATURES)
        dlg = ProfilesDialog(self.win,404,scope,self.store.path)
        dlg.show()
        self.addCleanup(dlg.close)
        self.wait(lambda: dlg.job is None)
        dlg.table.selectRow(0)
        dlg.details.click()
        self.assertEqual(dlg.notes.rowCount(),2)
        self.assertTrue(dlg.edit.isEnabled())
        expiry = dlg.person.details[0].expires
        with patch.object(EditPreference,"exec",return_value=QDialog.Accepted), \
                patch.object(EditPreference,"result_value",return_value=("likes","燕麦奶")):
            dlg.edit.click()
            self.wait(lambda: dlg.job is None)
        self.assertEqual(dlg.notes.item(0,1).text(),"燕麦奶")
        self.assertEqual((dlg.person.details[0].source,dlg.person.details[0].expires),("local",expiry))
        with patch.object(QMessageBox,"question",return_value=QMessageBox.Yes):
            dlg.forget.click()
            self.wait(lambda: dlg.job is None)
        self.assertEqual(dlg.person.member,who)
        self.assertEqual(dlg.notes.rowCount(),1)
        self.assertEqual(dlg.notes.item(0,1).text(),"小晴")
        self.assertFalse(dlg.edit.isEnabled())
        self.assertTrue(dlg.forget.isEnabled())
        self.assertEqual(book.recall(101,404,[303]),{303:{"本人称呼":"小晴"}})

    def test_close_keeps_worker_and_draft_until_tray_exit(self):
        win = self.win
        tray = self.enable_tray()
        finished = []
        win.closed.connect(lambda: finished.append(True))
        win.editor.setPlainText("临时草稿")
        for activation in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.assertFalse(win.close())
            self.qt.processEvents()
            self.assertFalse(win.isVisible())
            self.assertTrue(tray.isVisible())
            self.assertTrue(win.worker.isRunning())
            self.assertFalse(win.closing)
            self.assertEqual(finished, [])
            tray.activated.emit(activation)
            self.assertTrue(win.isVisible())
            self.assertEqual(win.editor.toPlainText(), "临时草稿")
        win.close()
        tray.contextMenu().actions()[-1].trigger()
        self.wait(lambda: bool(finished))
        self.assertFalse(tray.isVisible())
        self.assertFalse(win.worker.isRunning())

    def test_explicit_settings_exit_and_unavailable_tray(self):
        win = self.win
        tray = self.enable_tray()
        win.navigate("system")
        button = next(b for b in win.console.system.view.findChildren(QPushButton)
                      if b.text() == "退出 SpringsReturn")
        button.click()
        self.wait(lambda: not win.worker.isRunning())
        self.assertTrue(win.closing)
        self.assertFalse(tray.isVisible())
        self.launch()
        self.assertIsNone(self.win.console.tray)
        self.win.close()
        self.wait(lambda: not self.win.worker.isRunning())

    def test_confirmed_data_relocation_still_exits_with_a_tray(self):
        win = self.win
        tray = self.enable_tray()
        win.navigate("system")
        page = win.console.system
        page.change.setEnabled(True)
        destination = self.store.path.parent / "new-profile"
        with patch("zhuangfy.desktop.system.QFileDialog.getExistingDirectory", return_value=str(destination)), \
             patch("zhuangfy.desktop.system.validate_target", return_value=(None, destination)), \
             patch("zhuangfy.desktop.system.QMessageBox.question", return_value=QMessageBox.Yes):
            page.relocate()
        self.wait(lambda: not win.worker.isRunning())
        self.assertTrue(win.closing)
        self.assertFalse(tray.isVisible())
        self.assertEqual(win.relocate, destination)

    def test_lost_tray_does_not_leave_an_unreachable_background_window(self):
        tray = self.enable_tray()
        tray.isSystemTrayAvailable.return_value = False
        self.win.close()
        self.wait(lambda: not self.win.worker.isRunning())
        self.assertTrue(self.win.closing)

    def test_console_navigates_all_pages_and_switches_with_real_clicks(self):
        win = self.win
        shell = win.console
        self.assertEqual([b.text() for b in shell.nav.values()], [
            "首页", "聊天", "聊天流", "记忆中心", "语音交互", "角色设置", "模型管理", "平台连接",
            "插件管理", "运行监控", "系统设置"])
        for key, button in shell.nav.items():
            QTest.mouseClick(button, Qt.LeftButton)
            self.qt.processEvents()
            self.assertEqual(shell.current, key)
            self.assertIs(shell.stack.currentWidget(), shell.pages[key])
        self.assertIsNone(win.voice)
        self.assertIsNone(win.worker.qq)
        self.assertEqual(win.qq, "off")
        self.assertFalse(win.services.processes)
        self.model.assert_not_called()
        win.navigate("plugins")
        page = shell.plugins
        for toggle in page.switches.values():
            self.assertTrue(toggle.isChecked())
            QTest.mouseClick(toggle, Qt.LeftButton)
            self.assertFalse(toggle.isChecked())
        self.assertTrue(page.save_button.isEnabled())
        QTest.mouseClick(page.save_button, Qt.LeftButton)
        self.assertFalse(self.store.options()["character_skill"])
        self.assertEqual(set(self.store.options()["disabled_adapters"]), set(OPTIONAL))
        self.assertEqual(set(win.worker.app.available), {"direct.chat", *OPTIONAL})
        self.cleanup(win)
        self.launch()
        self.win.navigate("voice")
        self.assertFalse(self.win.console.voice.refresh_devices.isEnabled())
        self.assertFalse(self.win.console.voice.test_audio.isEnabled())
        self.assertEqual(self.win.worker.app.available, {"direct.chat"})

    def test_memory_name_renames_list_search_edit_and_preserves_review(self):
        from zhuangfy.core.contact import Contact
        win = self.win
        win.navigate("memory")
        p = win.console.memory
        p.book.configure(enabled=True, remote=False)
        with p.book.connect(write=True) as db:
            p.book.insert(db, kind="preference", body="用户习惯先喝红茶。", origin="legacy",
                          state="pending", created=time.time(), legacy_key="sample")
        p.refresh(force=True)
        self.assertFalse(p.chat_name.isEnabled())
        p.person.setText("小舟")
        self.assertTrue(p.save_name.isEnabled())
        QTest.mouseClick(p.chat_name, Qt.LeftButton)
        QTest.mouseClick(p.save_name, Qt.LeftButton)
        self.assertIn("小舟习惯", p.list.item(0).text())
        self.assertIn("小舟习惯", p.body.toPlainText())
        self.assertEqual(Contact.read(self.store.options(), win.primary), Contact("小舟", True))
        self.assertFalse(p.book.notes())
        self.assertTrue(p.approve.isVisible())
        with patch("zhuangfy.desktop.memory_page.QInputDialog.getMultiLineText",
                   return_value=("小舟习惯先喝绿茶。", True)) as dialog:
            QTest.mouseClick(p.edit, Qt.LeftButton)
        self.assertEqual(dialog.call_args.args[-1], "小舟习惯先喝红茶。")
        p.query.setText("小舟")
        self.assertEqual(p.list.count(), 1)
        p.person.setText("小岚")
        QTest.keyClick(p.person, Qt.Key_Return)
        self.assertEqual(p.list.count(), 0)
        p.query.setText("小岚")
        self.assertEqual(p.body.toPlainText(), "小岚习惯先喝绿茶。")
        p.query.clear()
        p.person.clear()
        QTest.mouseClick(p.save_name, Qt.LeftButton)
        self.assertEqual(p.body.toPlainText(), "用户习惯先喝绿茶。")
        self.assertFalse(p.chat_name.isChecked())
        self.assertEqual(Contact.read(self.store.options(), win.primary), Contact())
        self.assertFalse(p.book.notes())
        self.model.assert_not_called()

    def test_memory_review_consent_and_usage_with_real_widgets(self):
        win = self.win
        win.navigate("memory")
        page = win.console.memory
        self.assertFalse(page.book.path.exists())
        self.assertFalse(page.remote.isEnabled())
        QTest.mouseClick(page.local, Qt.LeftButton)
        self.assertTrue(page.book.policy().enabled)
        self.assertIn("托盘", page.info.text())
        with patch.object(page, "ask", return_value=False):
            QTest.mouseClick(page.remote, Qt.LeftButton)
        self.assertFalse(page.book.policy().remote)
        self.assertFalse(page.remote.isChecked())
        with patch.object(page, "ask", return_value=True):
            QTest.mouseClick(page.remote, Qt.LeftButton)
        self.assertTrue(page.book.policy().remote)
        with page.book.connect(write=True) as db:
            page.book.insert(db, kind="fact", body="旧版蓝色。", origin="legacy", created=time.time(),
                             state="pending", legacy_key="test")
        page.refresh(force=True)
        self.assertTrue(page.approve.isVisible())
        self.assertFalse(page.book.notes())
        with patch("zhuangfy.desktop.memory_page.QInputDialog.getMultiLineText", return_value=("新版绿色。", True)):
            QTest.mouseClick(page.edit, Qt.LeftButton)
        self.assertEqual(page.body.toPlainText(), "新版绿色。")
        self.assertFalse(page.book.notes())
        QTest.mouseClick(page.approve, Qt.LeftButton)
        self.assertEqual(page.book.notes()[0].body, "新版绿色。")
        self.assertFalse(page.approve.isVisible())
        page.query.setText("蓝色")
        self.assertEqual(page.list.count(), 0)
        page.query.clear()
        with patch.object(page, "ask", return_value=True):
            QTest.mouseClick(page.forget, Qt.LeftButton)
        self.assertFalse(page.book.notes(review=True))
        QTest.mouseClick(page.local, Qt.LeftButton)
        self.assertFalse(page.book.policy().remote)
        self.assertFalse(page.book.policy().enabled)
        self.model.assert_not_called()
        self.store.begin("check", win.primary, "desktop", "测试")
        self.store.settle("check", accepted=True, text="收到。")
        page.book.trace("check", 2, 25, "本地文字")
        page.book.trace("check", 3, 9, "本地文字", tool=True)
        win.navigate("stream")
        body = win.console.stream.body.toPlainText()
        self.assertIn("记忆召回 2 条", body)
        self.assertIn("主动检索 1 次，命中 3 条", body)
        self.assertIn("34 ms", body)

    def test_custom_window_size_and_preset_save_only_on_actual_changes(self):
        from zhuangfy.ui.window_preferences import WindowPreferences

        win = self.win
        win.navigate("system")
        page = win.console.system
        with patch("zhuangfy.desktop.console.save_preferences") as save:
            win.resize(1140, 738)
            self.qt.processEvents()
            self.assertTrue(win.console.resize_timer.isActive())
            win.console.save_size()
            save.assert_called_once_with(WindowPreferences(1140, 738))
            page.preset.setCurrentIndex(1)
            page.apply()
            self.qt.processEvents()
            self.assertEqual(save.call_args.args[0], WindowPreferences(1920, 1080))
            self.assertFalse(win.console.resize_timer.isActive())

    def test_group_pacing_is_individually_opted_in_and_saved(self):
        from zhuangfy.application.adapters import ActiveGroup
        from zhuangfy.channels.qq.onebot import QqSettings
        win = self.win
        win.navigate("platform")
        panel = win.console.platform
        panel.private.setText("202")
        panel.groups.setText("404, 405")
        self.assertIn("待保存", panel.group_status.text())
        self.assertEqual(panel.participation.currentData(), "mention")
        panel.participation.setCurrentIndex(panel.participation.findData("balanced"))
        panel.context_size.setValue(30)
        self.assertIn("25%", panel.group_help.text())
        panel.group_selector.setCurrentIndex(1)
        self.assertEqual(panel.context_size.value(), 0)
        self.assertEqual(panel.participation.currentData(), "mention")
        panel.participation.setCurrentIndex(panel.participation.findData("quiet"))
        self.assertIn("9%", panel.group_help.text())
        panel.group_selector.setCurrentIndex(0)
        self.assertEqual(panel.context_size.value(), 30)
        self.assertEqual(panel.participation.currentData(), "balanced")
        with patch.dict(os.environ, ZHUANGFY_DATA_DIR=str(self.store.path.parent)):
            panel.save()
            self.assertEqual(QqSettings.load().group_participation, ((404, "balanced"), (405, "quiet")))
            self.assertEqual(QqSettings.load().group_context_messages, ((404, 30),))
            self.assertIn("等待桥接加载", panel.group_status.text())
            win.worker.app.active_groups[404] = ActiveGroup("balanced", 30, 17)
            with patch.object(win, "qq", "online"):
                panel.refresh()
                self.assertIn("桥接已加载", panel.group_status.text())
                self.assertIn("17 / 30", panel.group_status.text())
                panel.context_size.setValue(18)
                self.assertIn("待保存", panel.group_status.text())
            panel.groups.setText("405, 406")
            panel.save()
            self.assertEqual(QqSettings.load().group_participation, ((405, "quiet"),))
            self.assertFalse(QqSettings.load().group_context_messages)
            panel.groups.setText("404")
            self.assertEqual(panel.context_size.value(), 0)
            self.assertEqual(panel.participation.currentData(), "mention")
            panel.groups.clear()
            self.assertFalse(panel.participation.isEnabled())
            panel.save()
            self.assertFalse(QqSettings.load().group_participation)
        self.model.assert_not_called()

    def test_group_features_are_opt_in_and_kept_separate_on_disk_and_in_the_panel(self):
        from zhuangfy.application.adapters import ActiveGroup
        from zhuangfy.channels.qq.onebot import GROUP_FEATURES, QqSettings
        self.win.navigate("platform")
        panel = self.win.console.platform
        panel.private.setText("202")
        panel.groups.setText("404, 405")
        panel.participation.setCurrentIndex(panel.participation.findData("balanced"))
        boxes = panel.feature_boxes
        self.assertFalse(any(box.isChecked() for box in boxes.values()))
        self.assertFalse(boxes["profile_topics"].isEnabled())
        self.assertFalse(boxes["profile_180d"].isEnabled())
        boxes["profiles"].setChecked(True)
        self.assertTrue(boxes["names"].isChecked())
        self.assertTrue(boxes["profile_180d"].isEnabled())
        self.assertFalse(boxes["profile_topics"].isEnabled())
        boxes["profile_180d"].setChecked(True)
        boxes["planner"].setChecked(True)
        self.assertTrue(boxes["profile_topics"].isEnabled())
        boxes["profile_topics"].setChecked(True)
        for name in ("shared_public", "profile_review", "attention"):
            self.assertTrue(boxes[name].isEnabled())
            boxes[name].setChecked(True)
        boxes["planner"].setChecked(False)
        self.assertFalse(boxes["profile_topics"].isChecked())
        for name in ("shared_public", "profile_review", "attention"):
            self.assertFalse(boxes[name].isChecked())
            self.assertFalse(boxes[name].isEnabled())
        boxes["names"].setChecked(False)
        self.assertFalse(boxes["profiles"].isChecked())
        self.assertFalse(boxes["profile_180d"].isChecked())
        for box in boxes.values():
            box.setChecked(True)
        panel.group_selector.setCurrentIndex(1)
        self.assertFalse(any(box.isChecked() for box in boxes.values()))
        boxes["references"].setChecked(True)
        panel.group_selector.setCurrentIndex(0)
        self.assertTrue(all(box.isChecked() for box in boxes.values()))
        with patch.dict(os.environ, ZHUANGFY_DATA_DIR=str(self.store.path.parent)):
            panel.save()
            saved = QqSettings.load()
            self.assertEqual(saved.features(404), GROUP_FEATURES)
            self.assertEqual(saved.features(405), {"references"})
            now = time.monotonic()
            self.win.worker.app.active_groups[404] = ActiveGroup("balanced", 0, 3, GROUP_FEATURES, "fake",
                                                               (now+20, 1), (now-4000, now-21), (now-18, now))
            with patch.object(self.win, "qq", "online"):
                panel.refresh()
                self.assertIn("Planner + Replyer", panel.group_status.text())
                self.assertIn("最多再看 1 批", panel.group_status.text())
                self.assertIn("主动 1/8，回应 2/30", panel.group_status.text())
                boxes["images"].setChecked(False)
                self.assertIn("待保存", panel.group_status.text())
            panel.groups.setText("405, 406")
            panel.save()
            self.assertEqual(QqSettings.load().group_features, ((405, ("references",)),))
        self.model.assert_not_called()

    def test_profile_viewer_filters_and_clears_only_the_chosen_group(self):
        from zhuangfy.channels.qq.onebot import Incoming
        from zhuangfy.channels.qq.profiles import GroupProfiles, Interaction, group_key
        from zhuangfy.channels.qq.profile_evidence import VerifiedFact
        from zhuangfy.desktop.group_profiles import ProfilesDialog
        book = GroupProfiles(self.store.path)
        book.add(Interaction.received(101, Incoming("group", user, gid, str(i), "我喜欢雨天", card=card))
                 for i, (user, gid, card) in enumerate([(202, 404, "月亮"), (303, 404, "星星"), (202, 405, "太阳")]))
        scope = group_key(101, 404)
        import time
        book.apply(101, 404, [VerifiedFact(303, time.time(), "likes", "雨天")])
        dlg = ProfilesDialog(self.win, 404, scope, self.store.path)
        self.addCleanup(dlg.close)
        dlg.show()
        self.wait(lambda: dlg.job is None)
        self.assertEqual(dlg.table.rowCount(), 2)
        dlg.search.setText("星星")
        index = next(i for i in range(2) if not dlg.table.isRowHidden(i))
        dlg.table.selectRow(index)
        self.assertEqual(dlg.table.item(index, 2).text(), "喜欢雨天")
        self.assertIn("本人发言", dlg.table.item(index, 2).toolTip())
        self.assertTrue(dlg.remove.isEnabled())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            dlg.remove.click()
            self.assertEqual(len(book.list(scope)), 2)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            dlg.remove.click()
            self.wait(lambda: dlg.job is None)
            self.assertEqual([p.facts["card"] for p in book.list(scope)], ["月亮"])
            self.assertFalse(dlg.remove.isEnabled())
            dlg.search.clear()
            dlg.clear_all.click()
            self.wait(lambda: dlg.job is None)
        self.assertFalse(book.list(scope))
        self.assertEqual(book.list(group_key(101, 405))[0].facts["card"], "太阳")
        self.assertFalse(dlg.clear_all.isEnabled())
        self.model.assert_not_called()

    def test_group_style_saves_while_online_without_applying_other_edits(self):
        from zhuangfy.llm.group import DEFAULT_STYLE, MAX_STYLE_CHARS, style_from

        win = self.win
        win.navigate("platform")
        panel = win.console.platform
        self.assertEqual(panel.group_style.toPlainText(), DEFAULT_STYLE)
        self.assertFalse(panel.style_save.isEnabled())
        with patch.object(win, "qq", "online"), patch("zhuangfy.desktop.platform_page.save_config") as save:
            panel.groups.setText("404")
            panel.refresh()
            self.assertFalse(panel.save_button.isEnabled())
            for invalid in ("   ", "字" * (MAX_STYLE_CHARS + 1)):
                panel.group_style.setPlainText(invalid)
                self.assertFalse(panel.style_save.isEnabled())
            text = "接话时轻松一点。\n遇到问题先说重点。"
            panel.group_style.setPlainText(text)
            self.assertTrue(panel.style_save.isEnabled())
            panel.style_save.click()
            self.assertEqual(style_from(Transcript(self.store.path).options()), text)
            self.assertFalse(panel.style_save.isEnabled())
            panel.style_reset.click()
            self.assertEqual(panel.group_style.toPlainText(), DEFAULT_STYLE)
            self.assertEqual(style_from(self.store.options()), text)
            panel.style_save.click()
            self.assertEqual(style_from(self.store.options()), DEFAULT_STYLE)
            self.assertEqual(panel.groups.text(), "404")
            save.assert_not_called()
        self.model.assert_not_called()

    def test_management_port_is_not_a_verified_chat_connection(self):
        win = self.win
        win.navigate("platform")
        shell, panel = win.console, win.console.platform
        shell.update_health({"snowluma": True, "onebot": False})
        self.assertIn("绑定的机器人账号", panel.guidance.text())
        self.assertIn("未连接", shell.values["bridge"].text())
        shell.update_health({"snowluma": True, "onebot": True})
        self.assertIn("才会核验", panel.guidance.text())
        self.assertFalse(win.share.isEnabled() and win.share.isVisible())
        self.assertIsNone(win.worker.qq)
        self.model.assert_not_called()

    def test_skill_prefill_is_a_draft_and_voice_preferences_survive_navigation(self):
        self.store.save_options(card="builtin")
        win = self.win
        with patch("zhuangfy.desktop.console.availability", return_value=(True, 7)):
            win.refresh_settings()
            win.navigate("persona")
            pref = win.console.settings
            win.editor.setPlainText("想去看看")
            pref.subject.setCurrentIndex(pref.subject.findData("wuling"))
            pref._use_document()
            self.assertEqual(win.console.current, "chat")
            self.assertEqual(win.editor.toPlainText(), "/skill wuling 想去看看")
            self.assertFalse(self.messages)
            self.assertFalse(self.store.page(win.primary))
            win.navigate("voice")
            pref.wake.setText("本地测试")
            pref.duration.setValue(57)
            pref.save_voice()
            self.assertEqual(self.store.options()["wake_name"], "本地测试")
            self.assertEqual(self.store.options()["wake_seconds"], 57)
            win.navigate("plugins")
            page = win.console.plugins
            QTest.mouseClick(page.switches["character_skill"], Qt.LeftButton)
            QTest.mouseClick(page.save_button, Qt.LeftButton)
            self.assertEqual(pref.skill_state.text(), "已停用")
            win.navigate("persona")
            pref._use_document()
            self.assertEqual(win.console.current, "persona")
            self.assertEqual(win.editor.toPlainText(), "/skill wuling 想去看看")

    def test_stream_query_preserves_plain_text_and_does_not_change_history(self):
        win = self.win
        self.send("<b>actual text</b>")
        self.store.begin("g", "other", "qq", "only in group", scope="group")
        self.store.record_skill("g", "wuling")
        self.store.settle("g", accepted=False, text="", model="unit")
        win.navigate("stream")
        panel = win.console.stream
        self.assertIn("<b>actual text</b>", panel.body.toPlainText())
        self.assertIn("QQ 群聊", panel.body.toPlainText())
        self.assertIn("Skill · wuling.md", panel.body.toPlainText())
        panel.source.setCurrentIndex(panel.source.findData("desktop"))
        panel.query.setText("actual")
        panel.refresh()
        self.assertIn("actual", panel.body.toPlainText())
        self.assertNotIn("group", panel.body.toPlainText())
        self.assertEqual(len(self.store.recent(win.primary, 5)), 2)

    def test_native_search_switch_and_verified_links_in_history_and_stream(self):
        from PySide6.QtCore import QUrl
        from zhuangfy.core.web import WebUse
        win = self.win
        win.navigate("plugins")
        page = win.console.plugins
        self.assertFalse(page.web.isChecked())
        QTest.mouseClick(page.web, Qt.LeftButton)
        QTest.mouseClick(page.save_button, Qt.LeftButton)
        self.assertTrue(self.store.options()["native_web_search"])
        self.assertIn("按需", page.web_status.text())
        url = "https://docs.example.org/news?v=3&lang=zh"
        fake = '<a href="file:///bad">标签</a>'
        self.store.begin("web", win.primary, "desktop", "新版是什么时候？")
        self.store.record_web("web", WebUse(1,0,("发布日",),((url,"版本更新"),)))
        self.store.settle("web", accepted=True, text="今天。 "+url+" "+fake)
        win.navigate("chat")
        win._refresh()
        view = win.scroll.bubbles[-1].words
        self.assertIn("[1 · docs.example.org]", view.toPlainText())
        self.assertIn(fake, view.toPlainText())
        with patch("zhuangfy.desktop.web_links.QDesktopServices.openUrl",return_value=True) as opened:
            view.anchorClicked.emit(QUrl("file:///bad"))
            view.anchorClicked.emit(QUrl("https://other.example.org/"))
            opened.assert_not_called()
            view.anchorClicked.emit(QUrl(url))
            opened.assert_called_once_with(QUrl(url))
            win.navigate("stream")
            stream = win.console.stream
            body = stream.body.toPlainText()
            for label in ("联网搜索 1 次","搜索词","发布日","[1 · docs.example.org]",fake):
                self.assertIn(label,body)
            stream.body.anchorClicked.emit(QUrl(url))
            self.assertEqual(opened.call_count,2)
            stream.query.setText("不存在的来源")
            stream.refresh()
            stream.body.anchorClicked.emit(QUrl(url))
            self.assertEqual(opened.call_count,2)
        win.navigate("plugins")
        QTest.mouseClick(page.web, Qt.LeftButton)
        QTest.mouseClick(page.save_button, Qt.LeftButton)
        self.assertFalse(self.store.options()["native_web_search"])

    def test_daily_token_table_matches_filter_counts_all_pages_and_moves_between_days(self):
        from zhuangfy.desktop.token_usage import UsageDialog
        from zhuangfy.llm.usage import UsageCollector
        for index in range(42):
            name = f"day-{index}"
            self.store.begin(name, "synthetic", "qq", "虚构", scope="group")
            u = UsageCollector()
            u.stage("planner").attempt("chatgpt_subscription").record({
                "input_tokens": 2000, "output_tokens": 16,
                "input_tokens_details": {"cached_tokens": 1000, "cache_write_tokens": 300}})
            if index == 41:
                u.stage("replyer").attempt("chatgpt_subscription").record({
                    "input_tokens": 1000, "output_tokens": 30,
                    "input_tokens_details": {"cached_tokens": 500, "cache_write_tokens": 0}})
            self.store.record_usage(name, u.total(), u.calls)
            if index < 41:
                self.store.quiet_group(name)
            else:
                self.store.prepare_qq(name, ("天晴了。",))
                self.store.ack_part(name, 0)
                self.store.settle(name, accepted=True, text="")
        self.store.begin("old-format", self.win.primary, "desktop", "旧记录")
        self.store.record_usage("old-format", TokenUsage(100, 5, 50))
        self.store.settle("old-format", accepted=True, text="无分项")
        self.win.navigate("stream")
        page = self.win.console.stream
        self.assertIn("43 / 43", page.usage.title.text())
        self.assertIn("12,600*", page.usage.totals.text())
        page.source.setCurrentIndex(page.source.findData("qq_group"))
        page.refresh()
        self.assertTrue(page.older.isEnabled())
        self.assertIn("42 / 42", page.usage.title.text())
        summary = page.usage.totals.text()
        for s in ("85,000", "42,500", "12,600", "50.0%"):
            self.assertIn(s, summary)
        self.assertNotIn("*", summary)
        page.more()
        self.assertEqual(page.usage.totals.text(), summary)
        body = " ".join(page.body.toPlainText().split())
        for s in ("Planner · ChatGPT 订阅", "Replyer · ChatGPT 订阅", "缓存写入 300", "缓存写入 0"):
            self.assertIn(s, body)
        dialog = UsageDialog(self.win, self.store, page.filters())
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.table.rowCount(), 2)
        self.assertEqual(dialog.table.item(0, 3).text(), "84,000")
        self.assertEqual(dialog.table.item(1, 6).text(), "0")
        self.assertFalse(dialog.next.isEnabled())
        dialog.shift(-1)
        self.assertTrue(dialog.next.isEnabled())
        self.assertEqual(dialog.table.rowCount(), 0)
        dialog.shift(0)
        self.assertEqual(dialog.table.rowCount(), 2)
        page.query.setText("天晴")
        page.refresh()
        self.assertIn("1 / 1", page.usage.title.text())
        self.assertIn("3,000", page.usage.totals.text())

    def test_stream_shows_token_counts_and_hit_rate_only_for_matching_turns(self):
        win = self.win
        for name, usage in (("hit", TokenUsage(2560, 42, 2048)),
                            ("miss", TokenUsage(1200, 18, 0)),
                            ("absent", TokenUsage(500, 14)),
                            ("empty", TokenUsage(0, 0, 0)),
                            ("old", TokenUsage()),
                            ("partial", TokenUsage(600, 15, 300, partial=True)),
                            ("tiny", TokenUsage(5000, 15, 1)),
                            ("almost", TokenUsage(5000, 15, 4999))):
            self.store.begin(name, win.primary, "desktop", name)
            self.store.record_usage(name, usage)
            self.store.settle(name, accepted=True, text="ok")
        history = self.store.recent(win.primary, 8)
        win.navigate("stream")
        panel = win.console.stream

        def find(name):
            panel.query.setText(name)
            panel.refresh()
            return " ".join(panel.body.toPlainText().split())

        body = find("hit")
        for label in ("输入 2,560", "输出 42", "缓存命中 2,048", "命中率 80.0%"):
            self.assertIn(label, body)
        self.assertNotIn("缓存命中 0", body)
        self.assertIn("缓存命中 0 · 命中率 0.0%", find("miss"))
        self.assertIn("缓存命中 未提供 · 命中率 —", find("absent"))
        self.assertIn("命中率 —", find("empty"))
        self.assertIn("Token 用量未提供", find("old"))
        self.assertIn("部分统计", find("partial"))
        self.assertIn("命中率 —", find("partial"))
        self.assertIn("命中率 <0.1%", find("tiny"))
        self.assertIn("命中率 >99.9%", find("almost"))
        self.assertEqual(self.store.recent(win.primary, 8), history)

    def test_exit_from_hidden_window_does_not_wait_for_settings_request(self):
        win = self.win
        win.navigate("models")
        page = win.console.models.subscription_page
        waiting, release, closed = threading.Event(), threading.Event(), threading.Event()
        def pending():
            waiting.set()
            release.wait(5)
            return []
        self.addCleanup(release.set)
        page._start(pending, "等待本地测试")
        self.wait(waiting.is_set)
        win.closed.connect(closed.set)
        win.hide()
        win.close()
        self.wait(closed.is_set, 2)
        self.assertFalse(win.worker.isRunning())
        release.set()
        self.wait(lambda: page.worker is None)

    def test_enter_shift_enter_image_and_independent_local_room(self):
        win = self.win
        win.editor.setPlainText("hello")
        QTest.keyClick(win.editor, Qt.Key_End)
        QTest.keyClick(win.editor, Qt.Key_Return, Qt.ShiftModifier)
        self.assertFalse(win.busy)
        self.assertIn("\n", win.editor.toPlainText())
        image = QImage(64, 80, QImage.Format_RGB32)
        image.fill(Qt.red)
        win.paste_photo(image)
        self.assertTrue(win.attachment)
        QTest.mouseClick(win.send_button, Qt.LeftButton)
        self.wait(lambda: not win.busy)
        self.assertEqual(self.messages[0][0].payload["text"], "hello")
        self.assertTrue(self.messages[0][1].startswith(b"\xff\xd8"))
        self.assertEqual(self.store.page(win.primary)[0].answer, "收到 hello")
        self.assertEqual(len(win.scroll.bubbles), 2)
        self.assertIsNone(win.attachment)
        win.new_room()
        self.send("local")
        self.assertEqual(self.messages[-1][-1], [])
        QTest.mouseClick(win.home, Qt.LeftButton)
        self.send("back")
        self.assertEqual([m["content"] for m in self.messages[-1][-1]], ["hello", "收到 hello"])

    def test_switch_does_not_redirect_pending_reply_or_leak_draft(self):
        win = self.win
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def blocked(*a, **kw):
            started.set()
            release.wait(5)
            return Completion("only for main", "unit")

        self.model.side_effect = blocked
        win.editor.setPlainText("main")
        win.send()
        self.wait(started.is_set)
        win.editor.setPlainText("draft")
        win.new_room()
        self.assertEqual(win.editor.toPlainText(), "")
        win.editor.setPlainText("other draft")
        local = win.room
        release.set()
        self.wait(lambda: not win.busy)
        self.assertIn(win.primary, win.unread)
        self.assertFalse(self.store.page(local))
        self.assertFalse(win.scroll.bubbles)
        win.switch(win.primary)
        self.assertEqual(win.editor.toPlainText(), "draft")
        self.assertEqual(win.scroll.bubbles[-1].text, "only for main")
        win.switch(local)
        self.assertEqual(win.editor.toPlainText(), "other draft")

    def test_cancel_and_close_drop_late_outputs(self):
        win = self.win
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def slow(*a, **kw):
            started.set()
            release.wait(8)
            return Completion("too late", "unit")

        self.model.side_effect = slow
        win._submit("cancel")
        self.wait(started.is_set)
        win.send_or_stop()
        self.wait(lambda: not win.busy)
        self.assertEqual(self.store.page(win.room)[-1].state, "cancelled")
        started.clear()
        win._submit("close")
        self.wait(started.is_set)
        win.close()
        self.wait(lambda: not win.worker.isRunning(), 2)
        release.set()
        self.assertFalse(self.store.recent(win.primary, 2))
        self.assertEqual(self.store.page(win.room)[-1].state, "cancelled")

    def test_preferences_reopen_no_optional_plugins_and_custom_role(self):
        win = self.win
        win.navigate("persona")
        dialog = win.console.settings
        self.assertEqual(dialog.prompt.toPlainText(), "example")
        dialog._copy()
        self.assertFalse(dialog.prompt.isReadOnly())
        dialog.prompt.setPlainText("local role")
        dialog.turns.setValue(12)
        dialog.save()
        win.navigate("plugins")
        plugins = win.console.plugins
        for key in OPTIONAL:
            plugins.switches[key].setChecked(False)
        plugins.save()
        self.assertEqual(self.store.options()["custom_prompt"], "local role")
        self.assertEqual(self.store.options()["turns"], 12)
        self.assertEqual(set(self.store.options()["disabled_adapters"]), set(OPTIONAL))
        self.cleanup(win)
        self.launch()
        self.assertFalse(self.win.mic.isEnabled() or self.win.connect_button.isEnabled())
        self.assertFalse(self.win.volume.isEnabled())
        self.assertEqual(self.win.worker.app.available, {"direct.chat"})
        self.send("text only")
        self.assertEqual(self.store.page(self.win.primary)[-1].state, "delivered")

    def test_wav_to_composer_and_wake_gated_voice(self):
        win = self.win
        with patch("zhuangfy.speech.capture.transcribe", return_value="voice draft"):
            win.open_wav("offline.wav")
            self.wait(lambda: not win.voice.mode)
        self.assertFalse(self.messages)
        self.assertEqual(win.editor.toPlainText(), "voice draft")
        win.send()
        self.wait(lambda: not win.busy)
        self.assertEqual(self.messages[-1][0].source, "voice")
        self.assertEqual(win.room, win.primary)

        def utterances(stop, *, emit, **kwargs):
            emit("ready", "")
            emit("segment", "background")
            emit("segment", "小庄，第二句")
            stop.wait(4)

        with patch("zhuangfy.speech.capture.capture", side_effect=utterances), patch.object(win, "read") as play:
            QTest.mouseClick(win.live, Qt.LeftButton)
            self.wait(lambda: len(self.messages) == 2 and not win.busy)
            play.assert_called_once_with("收到 第二句")
            QTest.mouseClick(win.live, Qt.LeftButton)
            self.assertEqual(win.voice.mode, "")
        self.assertEqual(self.messages[-1][0].payload["text"], "第二句")
        self.assertEqual(self.messages[-1][-1][0]["content"], "voice draft")

    def test_retry_and_long_plain_text_fit(self):
        win = self.win
        respond = self.model.side_effect
        self.model.side_effect = ValueError
        self.send("retry")
        self.assertEqual(self.store.page(win.room)[-1].state, "failed")
        self.model.side_effect = respond
        retry = next(b for b in win.scroll.findChildren(QPushButton) if b.text().strip() == "重试")
        QTest.mouseClick(retry, Qt.LeftButton)
        self.wait(lambda: not win.busy)
        self.assertEqual(len(self.store.recent(win.primary, 8)), 2)
        long = "<b>plain</b>\n" + "a" * 440
        self.send(long)
        win.resize(860, 620)
        self.qt.processEvents()
        last = win.scroll.bubbles[-1]
        self.assertTrue(last.words.toPlainText().endswith(long))
        self.assertLessEqual(last.width(), win.scroll.viewport().width() - 100)
        self.assertGreater(last.height(), 75)
        self.assertGreaterEqual(last.words.height(), last.words.document().size().height() - 2)

    def test_voice_list_is_explicit_and_does_not_start_speech(self):
        from unittest.mock import Mock
        speaker = Mock()
        a, b = Mock(), Mock()
        a.name.return_value = "first"
        b.name.return_value = "second"
        speaker.availableVoices.return_value = [a, b]
        with patch("zhuangfy.desktop.preferences.system_speaker", return_value=speaker) as make:
            self.win.navigate("voice")
            page = self.win.console.voice
            make.assert_not_called()
            page.voice_name.setCurrentText("existing voice")
            QTest.mouseClick(page.refresh_voices, Qt.LeftButton)
            self.assertEqual(page.voice_name.count(), 2)
            self.assertEqual(page.voice_name.currentText(), "existing voice")
            speaker.say.assert_not_called()
            speaker.deleteLater.assert_called_once()
            self.assertIsNone(self.win.voice)

    def test_gpu_failure_uses_qt_system_path_without_opening_a_speaker(self):
        from PySide6.QtTextToSpeech import QTextToSpeech
        from zhuangfy.speech.gpt_sovits import SpeechSettings
        from zhuangfy.speech.synthesis import SpeechDeviceError
        if "mock" not in QTextToSpeech.availableEngines():
            self.skipTest("Qt mock speech backend unavailable")
        engines = []

        class Silent:
            Error = QTextToSpeech.State.Error

            @staticmethod
            def availableEngines():
                return ["mock"]

            def __new__(cls, engine, parent):
                engines.append(engine)
                return QTextToSpeech("mock", parent)

        with patch("PySide6.QtTextToSpeech.QTextToSpeech", Silent), \
             patch("zhuangfy.speech.gpt_sovits.load_settings", return_value=SpeechSettings("gpt_sovits")), \
             patch("zhuangfy.speech.synthesis.synthesize_wav", side_effect=SpeechDeviceError()):
            self.win.read("语音回退测试。")
            self.wait(lambda: not self.win.voice.speaking)
        self.assertEqual(engines, ["mock"])
        self.assertIn("GPU", self.win.note_text.text())
        self.assertFalse(self.win.silence.isVisible())

    def test_speaker_echo_and_interrupted_turn_do_not_create_unwanted_messages(self):
        from zhuangfy.speech.wake import ConversationGate
        controller = self.win._audio()
        controller.gate = ConversationGate("庄方宜", ("小庄",))
        controller.options.update(combine=True, barge="speakers")
        controller.mode = "continuous"
        controller.spoken = "天色快暗了，带好雨伞。"
        controller.speaking = True
        controller._heard("带好雨伞")
        controller._heard("路人正在交谈")
        self.assertTrue(controller.speaking)
        self.assertFalse(controller.segments.has_pending)
        controller._heard("小庄，等一下")
        self.assertFalse(controller.speaking)
        self.assertTrue(controller.segments.has_pending)
        self.win.new_room()
        self.assertFalse(controller.segments.has_pending)
        self.assertFalse(self.messages)
