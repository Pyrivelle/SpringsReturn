"""Settings saved only to the new direct profile. Existing services stay opt-in."""
from __future__ import annotations

import re

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QPainter, QTextCursor
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFormLayout, QLineEdit, QPlainTextEdit, QSpinBox,
)

from ..application.adapters import DeviceList, INPUT
from ..core.transcript import DEFAULT_TURNS, MAX_TURNS
from ..llm.direct import model_name, role_prompt, use_desktop_selection
from ..llm.model_registry import load_registry
from ..llm.providers import load_settings
from ..llm.routes import ModelRoutes, load_routes
from ..speech.gpt_sovits import load_settings as load_speech
from ..paths import Paths
from ..persona.skill_reference import DOCUMENTS
from ..speech.gpt_sovits import (SHARED_VOICE_ID, SpeechSettings, available_models,
                                  save_settings as save_speech)
from .panels import Columns, action, actions, caption, card, hint, page
from .toggle_switch import ToggleSwitch
from .voice import preferences, system_speaker
from .widgets import GRAY, PINE, button, icon, label, layout


class Choice(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as painter:
            icon("down").paint(painter, self.width() - 25, (self.height() - 16) // 2, 16, 16)


class Number(QSpinBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        self.draw_arrows()

    def draw_arrows(self):
        with QPainter(self) as painter:
            for name, y in (("up", self.height() // 4), ("down", 3 * self.height() // 4)):
                icon(name).paint(painter, self.width() - 20, y - 7, 14, 14)


def combo(pairs, selected):
    item = Choice()
    item.setObjectName("choice")
    for title, value in pairs:
        item.addItem(title, value)
    item.setCurrentIndex(max(0, item.findData(selected)))
    item.setMinimumWidth(145)
    item.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    return item


def spin(value, lower: int, upper: int, suffix: str):
    widget = Number()
    widget.setObjectName("number")
    widget.setRange(lower, upper)
    widget.setValue(value)
    widget.setSuffix(suffix)
    return widget


def check(title, value):
    item = ToggleSwitch(title)
    item.setChecked(bool(value))
    return item


def form():
    result = QFormLayout()
    result.setHorizontalSpacing(22)
    result.setVerticalSpacing(11)
    result.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    result.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
    return result


class Preferences(QObject):
    """The two pages save their own fields and share the live desktop controls."""
    devices_ready = Signal(object)

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.sync()

    def sync(self):
        old_config = getattr(self, "config", {})
        self.config = preferences(self.window.store.options())
        self.base = load_settings()
        try:
            self.routes = load_routes(stages=("reply",))
        except (TypeError, ValueError, OSError, KeyError):
            self.routes = None
        if hasattr(self, "route"):
            if self.config.get("route") != old_config.get("route") or self.window.console.current == "models":
                self._routes()
            self.skill_state.setText(self.window.console.skill_status)
        if hasattr(self, "speak") and self.config.get("tts") != old_config.get("tts"):
            self.speak.setChecked(bool(self.config.get("tts")))

    def role_page(self):
        self.modified_card = self.config.get("custom_prompt", "")
        wrapper, column = page("角色设置", "本机和已绑定的主人私聊共享角色卡。其他私聊和群聊使用内置庄方宜，不读取自定义卡。")
        block, box = card("当前角色")
        self._chat(box)
        self.feedback = hint("")
        actions(box, action("保存角色设置", self.save, primary=True),
                action("模型管理  →", lambda: self.window.navigate("models")), self.feedback)
        first = block
        block, box = card("庄方宜 Skill", "遇到角色、人物或世界设定问题时，按需查阅一份本地资料。也可以选好资料，再到聊天页提问。")
        self.skill_state = hint(self.window.console.skill_status)
        box.addWidget(self.skill_state)
        self.subject = combo([(name, key) for key, (_, name) in DOCUMENTS.items()], "wuling")
        self.subject.setMinimumWidth(245)
        self.subject.setMinimumHeight(38)
        box.addWidget(self.subject)
        actions(box, action("带到聊天", self._use_document, primary=True),
                action("插件管理  →", lambda: self.window.navigate("plugins")))
        box.addWidget(hint("带到聊天只会填写草稿。发送后可在聊天流查看本轮查阅的资料。"))
        column.addWidget(Columns(first, block, ratio=(2, 1), threshold=945))
        column.addStretch()
        return wrapper

    def _use_document(self):
        if not self.window.console.skill_status.startswith("按需"):
            self.window.notify("请先保存庄方宜角色卡、启用 Skill 并检查本地资料。")
            return
        editor = self.window.editor
        draft = re.sub(r"^/skill [a-z-]+\s*", "", editor.toPlainText())
        editor.setPlainText(f"/skill {self.subject.currentData()} " + draft)
        editor.moveCursor(QTextCursor.End)
        self.window.navigate("chat")

    def _routes(self):
        selected = self.config.get("route", "")
        default = (model_name(self.base, self.routes, desktop=use_desktop_selection({}))
                   if self.routes else "模型配置无效")
        self.route.clear()
        self.route.addItem("跟随模型管理  ·  " + default, "")
        try:
            registry = load_registry(active_only=True)
            names = {p.id: p.name for p in registry.providers}
            connections = {m.id: names[m.provider_id] for m in registry.models}
        except (TypeError, ValueError, OSError, KeyError):
            connections = {}
        for item in (self.routes or ModelRoutes()).reply.candidates:
            if item.enabled:
                self.route.addItem(item.model + "  ·  " + connections.get(item.id, item.provider), item.id)
        self.route.setCurrentIndex(max(0, self.route.findData(selected)))

    def save(self):
        if self.card.currentData() == "custom":
            self.modified_card = self.prompt.toPlainText().strip()
            if not self.modified_card:
                self.feedback.setText("请填写自定义角色卡")
                return
        if len(self.modified_card) > 32000:
            self.feedback.setText("角色卡最多支持 32000 字")
            return
        self.window.store.save_options(
            display_name=self.display_name.text().strip() or "庄方宜",
            card=self.card.currentData(), custom_prompt=self.modified_card, turns=self.turns.value(),
            route=self.route.currentData())
        self.window.refresh_settings()
        self.window._refresh(position="keep")
        self.feedback.setText("已保存，下轮对话生效。")

    def _chat(self, page):
        cfg = self.config
        fields = form()
        self.display_name = QLineEdit(cfg.get("display_name") or "庄方宜")
        self.display_name.setMaxLength(24)
        fields.addRow("显示名称", self.display_name)
        choices = [("沿用原有角色卡", "configured"), ("内置庄方宜", "builtin"), ("自定义角色卡", "custom")]
        self.card = combo(choices, cfg.get("card", "configured"))
        fields.addRow("角色卡", self.card)
        self.route = combo([], "")
        self._routes()
        self.route.setToolTip("可选择已启用的回复模型。跟随原配置时保留已有的失败切换策略。")
        fields.addRow("对话模型", self.route)
        self.turns = spin(cfg.get("turns", DEFAULT_TURNS), 0, MAX_TURNS, " 轮")
        fields.addRow("最近上下文", self.turns)
        page.addLayout(fields)
        page.addWidget(hint("每轮包含一次提问和已确认的回复。设为 0 时只发送角色卡和本次消息。"))
        self.prompt = QPlainTextEdit()
        self.prompt.setPlaceholderText("在这里写下角色设定与对话风格…")
        self.prompt.setMinimumHeight(246)
        row = layout(None, row=True)
        row.addWidget(label("角色提示词", size=14, weight=600))
        row.addStretch()
        self.copy_card = button("复制到自定义", self._copy, kind="link", height=23)
        row.addWidget(self.copy_card)
        page.addLayout(row)
        page.addWidget(self.prompt, 1)
        self.card.currentIndexChanged.connect(self._card)
        self._card(initial=True)

    def _copy(self):
        self.modified_card = self.prompt.toPlainText()
        self.card.setCurrentIndex(self.card.findData("custom"))
        self.prompt.setFocus()

    def _card(self, _index=0, *, initial=False):
        if not initial and not self.prompt.isReadOnly():
            self.modified_card = self.prompt.toPlainText()
        name = self.card.currentData()
        self.copy_card.setVisible(name != "custom")
        self.prompt.setReadOnly(name != "custom")
        self.prompt.setPlainText(self.modified_card if name == "custom" else
                                 role_prompt(self.base, {"card": name}))

    def voice_page(self):
        wrapper, column = page("语音交互", "和文字聊天共用当前会话。录音或导入只转写到输入框，持续监听按唤醒设置工作。")
        self.config = preferences(self.window.store.options())
        block, box = card("语音对话")
        self.live_state = hint("")
        box.addWidget(self.live_state)
        self.live = action("开始监听", self.window.listen, primary=True)
        self.record = action("开始录音", self.window.record)
        self.file = action("导入 WAV", lambda: self.window.open_wav())
        self.sample = action("试用示例", self._sample)
        actions(box, self.live, self.record, self.file, self.sample,
                action("返回聊天  →", lambda: self.window.navigate("chat")))
        self.draft = hint("")
        box.addWidget(self.draft)
        column.addWidget(block)

        block, body = card("识别与唤醒")
        self._speech(body)
        self.voice_name = combo([], "")
        self.voice_name.setEditable(True)
        self.voice_name.lineEdit().setMaxLength(100)
        self.voice_name.lineEdit().setPlaceholderText("留空使用系统默认声音")
        self.voice_name.setCurrentText(self.config.get("voice_name", ""))
        voices = layout(None, row=True, gap=8)
        voices.addWidget(self.voice_name, 1)
        self.refresh_voices = action("刷新声音", self._voices)
        voices.addWidget(self.refresh_voices)
        self.voice_feedback = hint("")
        actions(body, action("保存语音设置", self.save_voice, primary=True), self.voice_feedback)
        first = block
        block, body = card("声音与试听", "朗读会使用已保存的设置。共享服务使用指定角色音色，不会切换其他程序的全局模型。")
        self.test_text = QLineEdit("你好，今天想聊些什么？")
        self.test_text.setMaxLength(180)
        self.test_text.setPlaceholderText("输入用于试听的文字")
        body.addWidget(self.test_text)
        self.test_audio = action("试听", lambda: self.window.read(self.test_text.text().strip()))
        self.stop = action("停止朗读", self.window.stop_reading)
        actions(body, self.test_audio, self.stop, action("启动 GPT-SoVITS", lambda: self.window.services.start("speech")))
        self.gpt = load_speech()
        self.output = combo([("使用系统语音", "system"), ("GPT-SoVITS", "gpt_sovits")], self.gpt.engine)
        self.voice_id = self.gpt.model_id
        self.audio_path = QLineEdit(self.gpt.reference_audio)
        self.audio_path.setMaxLength(1000)
        self.audio_text = QLineEdit(self.gpt.reference_text)
        self.audio_text.setMaxLength(500)
        files = layout(None, row=True, gap=8)
        files.addWidget(self.audio_path, 1)
        files.addWidget(action("选择音频", self._choose_audio))
        fields = form()
        fields.addRow("桌面朗读", self.engine)
        fields.addRow("系统语音名称", voices)
        fields.addRow("合成服务", self.output)
        self.current_voice = caption("")
        fields.addRow("服务音色", self.current_voice)
        fields.addRow("参考音频", files)
        fields.addRow("参考台词", self.audio_text)
        body.addLayout(fields)
        self.reference_status = hint("")
        self._voice_label()
        actions(body, action("保存音色", self._save_reference, primary=True),
                action("载入庄方宜音色", self._fangyi), self.reference_status)
        column.addWidget(Columns(first, block, threshold=1050))
        column.addStretch()
        self.refresh()
        return wrapper

    def _voices(self):
        try:
            speaker = system_speaker(self)
            try:
                names = list(dict.fromkeys(voice.name() for voice in speaker.availableVoices()))
            finally:
                speaker.deleteLater()
        except (ImportError, RuntimeError):
            names = []
        selected = self.voice_name.currentText()
        self.voice_name.clear()
        self.voice_name.addItems(names)
        self.voice_name.setCurrentText(selected)
        self.reference_status.setText(f"找到 {len(names)} 个系统声音。" if names else "没有找到可用的系统声音。")

    def _voice_label(self):
        self.current_voice.setText("庄方宜 · v3 LoRA" if self.voice_id == SHARED_VOICE_ID
                                   else self.voice_id or "服务默认音色")

    def _choose_audio(self):
        path, _ = QFileDialog.getOpenFileName(self.window, "参考音频", "", "音频 (*.wav *.mp3 *.flac)")
        if path:
            self.audio_path.setText(path)

    def _fangyi(self):
        try:
            item = next(v for v in available_models() if v.model_id == SHARED_VOICE_ID)
        except (OSError, TypeError, KeyError, ValueError, StopIteration):
            self.reference_status.setText("没有找到可用的庄方宜共享音色。")
            return
        self.voice_id = item.model_id
        self._voice_label()
        if item.reference_audio and item.reference_text:
            self.audio_path.setText(item.reference_audio)
            self.audio_text.setText(item.reference_text)
        self.output.setCurrentIndex(self.output.findData("gpt_sovits"))
        self.reference_status.setText("请确认参考音频和台词后保存。")

    def _save_reference(self):
        value = SpeechSettings(self.output.currentData(), self.gpt.endpoint,
                               self.audio_path.text().strip(), self.audio_text.text().strip(), self.voice_id)
        try:
            save_speech(value)
        except ValueError as error:
            self.reference_status.setText(str(error))
            return
        except OSError:
            self.reference_status.setText("无法写入本机语音设置。")
            return
        self.window.store.save_options(engine=self.engine.currentData(),
                                       voice_name=self.voice_name.currentText().strip())
        self.window.refresh_settings()
        self.gpt = value
        self.engine.setItemText(0, "跟随音色设置  ·  " + ("GPT-SoVITS" if value.engine == "gpt_sovits" else "系统语音"))
        self.reference_status.setText("音色已保存。" + (" 桌面仍指定使用系统语音。" if
            self.window.options.get("engine") == "system" else ""))

    def _sample(self):
        root = Paths.current().samples_root
        sample = next((p for p in (root / "zh.wav", *root.glob("*.wav")) if p.is_file()), None)
        if sample:
            self.window.open_wav(str(sample))
        else:
            self.window.notify("未找到本机示例音频，请导入 WAV。")

    def refresh(self):
        if not hasattr(self, "live"):
            return
        win = self.window
        mode = win.voice.mode if win.voice else ""
        self.live.setText("停止监听" if mode == "continuous" else "开始监听")
        self.record.setText("结束录音" if mode == "record" else "开始录音")
        self.live.setEnabled(win.live.isEnabled())
        self.record.setEnabled(win.mic.isEnabled())
        self.sample.setEnabled(win.wav.isEnabled() and not mode)
        self.file.setEnabled(self.sample.isEnabled())
        self.refresh_devices.setEnabled(self.sample.isEnabled() and not self.listing_devices)
        self.refresh_voices.setEnabled(win.volume.isEnabled())
        self.test_audio.setEnabled(win.volume.isEnabled() and bool(self.test_text.text().strip()))
        self.stop.setEnabled(bool(win.voice and win.voice.speaking))
        status = win.voice_state.text() or ("未监听" if win.wav.isEnabled() else "语音输入插件未加载")
        self.live_state.setText(win.caption.text() + "    ·    " + status)
        draft = win.editor.toPlainText().strip()
        self.draft.setText("输入框  " + draft[:240] if draft else "转写结果会显示在这里。")

    def save_voice(self):
        if self.window.voice:
            self.window.voice.reset()
        self.window.store.save_options(
            language=self.language.currentData(), device=self.device.currentData(),
            wake_name=self.wake.text().strip() or "庄方宜", aliases=self.aliases.text().strip(),
            wake_seconds=self.duration.value(), barge=self.barge.currentData(),
            auto_reply=self.auto.isChecked(), tts=self.speak.isChecked(), combine=self.join.isChecked(),
            speak_live=self.speak_live.isChecked())
        self.window.refresh_settings()
        self.voice_feedback.setText("语音设置已保存。")

    def _speech(self, page):
        cfg = self.config
        fields = form()
        self.language = combo([("普通话", "zh"), ("自动", "auto"), ("粤语", "yue"), ("英语", "en"),
                               ("日语", "ja"), ("韩语", "ko")], cfg["language"])
        fields.addRow("识别语言", self.language)
        devices = [("系统默认麦克风", None)]
        if cfg["device"] is not None:
            devices.append((f"设备 {cfg['device']}", cfg["device"]))
        self.device = combo(devices, cfg["device"])
        row = layout(None, row=True, gap=8)
        row.addWidget(self.device, 1)
        self.listing_devices = False
        self.refresh_devices = button("刷新设备", self._devices, kind="outline")
        self.devices_ready.connect(self._devices_ready)
        row.addWidget(self.refresh_devices)
        fields.addRow("麦克风", row)
        self.wake = QLineEdit(cfg["wake_name"])
        self.wake.setMaxLength(20)
        self.aliases = QLineEdit(cfg["aliases"])
        self.aliases.setMaxLength(256)
        self.duration = spin(cfg["wake_seconds"], 10, 180, " 秒")
        fields.addRow("唤醒称呼", self.wake)
        fields.addRow("识别别名", self.aliases)
        fields.addRow("保持对话", self.duration)
        self.barge = combo([("扬声器 · 叫名字打断", "speakers"),
                            ("耳机 · 开口即打断", "headphones")], cfg["barge"])
        fields.addRow("打断方式", self.barge)
        selected = "GPT-SoVITS" if load_speech().engine == "gpt_sovits" else "系统语音"
        self.engine = combo([("跟随音色设置  ·  " + selected, "configured"), ("使用系统语音", "system")],
                            cfg["engine"])
        page.addLayout(fields)
        self.auto = check("唤醒后自动发送识别结果", cfg["auto_reply"])
        self.join = check("合并连续说出的短句", cfg["combine"])
        self.speak = check("自动朗读桌面回复", cfg.get("tts", False))
        self.speak_live = check("连续语音对话时朗读回复", cfg.get("speak_live", True))
        for pair in ((self.auto, self.join), (self.speak_live, self.speak)):
            flags = layout(None, row=True, gap=10)
            for item in pair:
                flags.addWidget(item, 1)
            page.addLayout(flags)

    def _devices(self):
        if not self.refresh_devices.isEnabled():
            return
        self.listing_devices = True
        self.refresh_devices.setEnabled(False)
        signal = self.devices_ready

        def finished(result):
            try:
                if result.cancelled() or result.exception() is not None:
                    signal.emit([])
            except RuntimeError:
                pass

        future = self.window.worker.adapter(INPUT, "listen", DeviceList(signal.emit))
        future.add_done_callback(finished)

    def _devices_ready(self, devices):
        old = self.device.currentData()
        self.device.clear()
        self.device.addItem("系统默认麦克风", None)
        for index, name in devices:
            self.device.addItem(str(name), index)
        self.device.setCurrentIndex(max(0, self.device.findData(old)))
        self.listing_devices = False
        self.refresh()
        if not devices:
            self.voice_feedback.setText("没有发现可用的输入设备")
