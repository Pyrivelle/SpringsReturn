"""SpringsReturn's direct desktop composition root."""
from __future__ import annotations

from concurrent.futures import InvalidStateError
from pathlib import Path
import re

from PySide6.QtCore import QBuffer, QIODevice, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QPixmap, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QFileDialog, QFrame, QMainWindow, QMessageBox, QScrollArea, QWidget,
)

from .. import APP_NAME, __version__
from ..application.adapters import INPUT, OUTPUT, SNOWLUMA
from ..application.direct import Draft, OwnerLink, valid_text
from ..core.transcript import DEFAULT_TURNS, Transcript
from ..llm.direct import model_name, select_routes, use_desktop_selection
from ..llm.providers import load_settings
from ..llm.routes import load_routes
from ..observability.activity_log import log_event
from .controller import ChatWorker
from .console import Console
from .history import History
from .style import QSS
from .widgets import Editor, GRAY, LIGHT, MINT, PINE, avatar, button, icon, label, layout, pict

PAGE = 24


class ChatWindow(QMainWindow):
    closed = Signal()

    def __init__(self, store: Transcript, owner: OwnerLink | None):
        super().__init__()
        self.store, self.owner = store, owner
        self.worker = ChatWorker(store, owner, self)
        self.primary = self.room = self.worker.app.primary
        self.limit = PAGE
        self.started = self.closing = False
        self._exit_requested = False
        self.busy, self.unread = set(), set()
        self.drafts, self.previews = {}, {}
        self.attachment = None
        self.is_voice = False
        self.qq = "off"
        self.voice = None
        self.services = None
        self.options = store.options()
        self.setWindowTitle(f"{APP_NAME} v{__version__}")
        self.setWindowIcon(QIcon(avatar(128)))
        self.setMinimumSize(940, 620)
        self.setStyleSheet(QSS)
        self.console = Console(self, self._chat())
        self._signals()
        self.refresh_settings()
        self._refresh()
        self._status("off")
        self.navigate("overview")
        self.adapt_composer()

    @property
    def role(self):
        return self.options.get("display_name") or "庄方宜"

    def navigate(self, page):
        self.console.open(page)

    def _chat(self):
        panel = QWidget()
        panel.setObjectName("chatPage")
        frame = layout(panel, row=True)
        side = QFrame()
        side.setFixedWidth(231)
        side.setObjectName("chatRail")
        frame.addWidget(side)
        self._sidebar(side)
        content = layout(None)
        frame.addLayout(content, 1)
        header = QFrame()
        header.setObjectName("top")
        top = layout(header, row=True, margins=(30, 16, 26, 16), gap=12)
        top.addWidget(pict(avatar(45)))
        about = layout(None, gap=3)
        self.name = label(size=18, weight=600)
        self.caption = label(size=12, color=GRAY)
        about.addWidget(self.name)
        about.addWidget(self.caption)
        top.addLayout(about, 1)
        self.volume = button("", self.toggle_speech, name="mute", tip="自动朗读回复", height=36, size=20)
        self.volume.setCheckable(True)
        top.addWidget(self.volume)
        self.erase = button("", self.clear_room, name="clear", tip="清空本机对话", height=36, size=19)
        top.addWidget(self.erase)
        content.addWidget(header)
        self.scroll = History()
        content.addWidget(self.scroll, 1)
        below = layout(None, margins=(28, 5, 28, 19), gap=9)
        content.addLayout(below)
        self.note = QFrame()
        self.note.setObjectName("notice")
        info = layout(self.note, row=True, margins=(13, 5, 5, 5), gap=8)
        self.note_text = label(size=13, wrap=True)
        info.addWidget(self.note_text, 1)
        info.addWidget(button("", self.note.hide, tip="关闭提示", name="close", height=26, size=16))
        self.note.hide()
        self.expire = QTimer(self, singleShot=True, interval=7000)
        self.expire.timeout.connect(self.note.hide)
        below.addWidget(self.note)
        self._composer(below)
        return panel

    def _sidebar(self, side):
        rail = layout(side, margins=(15, 24, 15, 16), gap=12)
        rail.addWidget(label(" 聊天", size=21, weight=700))
        rail.addSpacing(3)
        rail.addWidget(button("  新建本地对话", self.new_room, name="add", color=MINT, kind="new",
                              height=42, tip="新建独立的本地对话  Ctrl+N"))
        rail.addSpacing(6)
        rail.addWidget(label("  常用", size=12, color="#7283A0", weight=600))
        self.home = button("", lambda: self.switch(self.primary), name="link", kind="sideButton",
                           tip="打开主会话", height=43)
        self.home.setCheckable(True)
        self.home.setFixedWidth(201)
        rail.addWidget(self.home)
        rail.addSpacing(5)
        rail.addWidget(label("  本地对话", size=12, color="#7283A0", weight=600))
        self.locals = QScrollArea()
        self.locals.setWidgetResizable(True)
        self.locals.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        rail.addWidget(self.locals, 1)
        service = QFrame()
        service.setObjectName("service")
        group = layout(service, row=True, margins=(12, 13, 10, 13), gap=5)
        info = layout(None, gap=3)
        info.addWidget(label("SnowLuma", size=14, weight=600, color="#23375b"))
        self.qq_state = label(size=12, color=LIGHT)
        info.addWidget(self.qq_state)
        group.addLayout(info, 1)
        self.connect_button = button("连接", self.toggle_qq, kind="join", height=31)
        group.addWidget(self.connect_button)
        rail.addWidget(service)
        rail.addWidget(button("  角色与上下文", self.settings, kind="sideButton", name="sliders",
                              color=LIGHT, tip="角色与上下文  Ctrl+,", height=39))

    def _composer(self, below):
        self.composer = QFrame()
        self.composer.setObjectName("input")
        fields = layout(self.composer, margins=(13, 12, 13, 11), gap=5)
        self.attachment_bar = QWidget()
        small = layout(self.attachment_bar, row=True, gap=7)
        self.thumb = label()
        small.addWidget(self.thumb)
        small.addWidget(button("", self.remove_photo, name="close", tip="移除图片"))
        small.addStretch()
        self.attachment_bar.hide()
        fields.addWidget(self.attachment_bar)
        self.editor = Editor()
        fields.addWidget(self.editor)
        line = layout(None, row=True, gap=5)
        line.addWidget(button("", self.attach, tip="添加图片  Ctrl+O", name="photo", size=19))
        self.mic = button("", self.record, tip="语音输入，再点一次结束  Ctrl+R", name="record", size=19)
        self.mic.setCheckable(True)
        line.addWidget(self.mic)
        self.wav = button("", self.open_wav, tip="导入 WAV 转写", name="soundfile", size=18)
        line.addWidget(self.wav)
        self.live = button(" 语音对话", self.listen, name="wave", kind="quiet", color=PINE, height=32)
        self.live.setCheckable(True)
        line.addWidget(self.live)
        self.silence = button(" 停止朗读", self.stop_reading, name="stop", kind="link", size=15)
        self.silence.hide()
        line.addWidget(self.silence)
        line.addStretch()
        self.share = QCheckBox("本轮也发到 QQ")
        self.share.setToolTip("把本轮桌面提问和回复文字发送给已绑定的主人私聊，不转发原图。每轮单独选择。")
        self.share.setStyleSheet("font-size:12px;color:#4c617b;")
        self.share.setMinimumWidth(124)
        self.share.hide()
        line.addWidget(self.share)
        line.addSpacing(5)
        self.send_button = button("", self.send_or_stop, name="send", color="white", tip="发送  Enter",
                                  height=36, size=21, kind="send")
        line.addWidget(self.send_button)
        fields.addLayout(line)
        below.addWidget(self.composer)
        footer = layout(None, row=True, gap=6)
        self.route = button("模型管理", lambda: self.navigate("models"), kind="hint", height=24)
        footer.addWidget(self.route)
        self.voice_state = label(size=12, color=PINE)
        footer.addWidget(self.voice_state)
        footer.addStretch()
        self.hint = label("Enter 发送   ·   Shift + Enter 换行", size=12, color="#7283A0")
        footer.addWidget(self.hint)
        below.addLayout(footer)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "silence"):
            self.adapt_composer()
        if hasattr(self, "console"):
            self.console.resized()

    def adapt_composer(self):
        tight = self.width() < 1100
        live = "停止监听" if self.live.isChecked() else "语音对话"
        for control, title, normal_width in ((self.live, live, 109), (self.silence, "停止朗读", 96)):
            control.setText("" if tight else " " + title)
            control.setToolTip(title)
            control.setAccessibleName(title)
            control.setFixedWidth(36 if tight else normal_width)
        self.hint.setText("Enter 发送" if tight else "Enter 发送   ·   Shift + Enter 换行")

    def _signals(self):
        self.worker.ready.connect(self._ready)
        self.worker.changed.connect(self._changed)
        self.worker.problem.connect(self.notify)
        self.worker.present.connect(self._present)
        self.worker.completed.connect(self._completed)
        self.worker.bridge.connect(self._status)
        self.worker.finished.connect(self._finished)
        self.scroll.retry.connect(self.retry)
        self.scroll.earlier.connect(self.earlier)
        self.scroll.read.connect(self.read)
        self.scroll.attach.connect(self.attach)
        self.scroll.listen.connect(self.listen)
        self.editor.send.connect(self.send)
        self.editor.picture.connect(self.paste_photo)
        self.editor.file.connect(self.open_file)
        self.editor.textChanged.connect(self._controls)
        for key, fn in (("Ctrl+N", self.new_room), ("Ctrl+,", self.settings), ("Ctrl+O", self.attach),
                        ("Ctrl+R", self.record), ("Escape", self.stop_reading)):
            QShortcut(QKeySequence(key), self, activated=fn)

    def start(self):
        self.worker.start()
        self.console.start()

    def _ready(self, ok):
        self.started = ok
        self._controls()
        active = self.worker.app.available
        self.connect_button.setEnabled(ok and SNOWLUMA in active)
        self.volume.setEnabled(ok and OUTPUT in active)
        for control in (self.mic, self.live, self.wav):
            control.setEnabled(ok and INPUT in active)
        self.scroll.voice_in = ok and INPUT in active
        self.scroll.voice_out = ok and OUTPUT in active
        if ok:
            self._history()
        if ok and SNOWLUMA not in active:
            self.qq_state.setText("插件未加载")
        self.console.ready(ok)

    def notify(self, text: str):
        if not self.closing:
            self.statusBar().showMessage(text, 8000)
            log_event("控制台", "提示", text)
            self.note_text.setText(text)
            self.note.show()
            self.expire.start()

    def _sidebar_rooms(self):
        home = "主人会话" if self.owner else "默认会话"
        self.home.setText("  " + home + ("   •" if self.primary in self.unread else ""))
        self.home.setChecked(self.primary == self.room)
        self.home.setIcon(icon("link" if self.owner else "chat", PINE if self.home.isChecked() else LIGHT))
        old = self.locals.takeWidget()
        if old:
            old.deleteLater()
        items = QWidget()
        rail = layout(items, gap=5)
        rooms = self.store.rooms()
        if not rooms:
            rail.addWidget(label("  暂无本地对话", size=13, color="#8190A9"))
        for room in rooms:
            active = self.room == room.id
            text = self.fontMetrics().elidedText(room.title.replace("&", "&&"), Qt.ElideRight, 123)
            mark = " •" if room.id in self.unread else ""
            item = button("  " + text + mark, lambda _, key=room.id: self.switch(key), name="chat",
                          color=PINE if active else LIGHT, kind="sideButton", height=38, tip=room.title)
            item.setCheckable(True)
            item.setChecked(active)
            item.setFixedWidth(191)
            rail.addWidget(item)
        rail.addStretch()
        self.locals.setWidget(items)

    def refresh_settings(self):
        self.options = self.store.options()
        self.name.setText(self.name.fontMetrics().elidedText(self.role, Qt.ElideRight, 250))
        self.name.setToolTip(self.role)
        try:
            routes = select_routes(load_routes(stages=("reply",)), self.options.get("route", ""))
            model = model_name(load_settings(), routes, desktop=use_desktop_selection(self.options))
        except (OSError, ValueError, TypeError):
            model = "检查模型配置"
        self.model = model
        turns = self.options.get("turns", DEFAULT_TURNS)
        context = f"最近 {turns} 轮" if turns else "仅本轮"
        self.route.setText(self.fontMetrics().elidedText(model, Qt.ElideMiddle, 155) + "  ·  " + context)
        self.route.setToolTip(model + "    打开模型管理")
        self.volume.setChecked(bool(self.options.get("tts")))
        self.volume.setIcon(icon("volume" if self.volume.isChecked() else "mute", PINE, 20))
        self.console.update_settings()

    def _refresh(self, *, position="bottom"):
        self._sidebar_rooms()
        self._history(position)
        self._controls()

    def _history(self, position="bottom"):
        turns = self.store.page(self.room, limit=self.limit + 1)
        shared = self.room == self.primary and self.owner is not None
        self.caption.setText("主人会话   ·   桌面与 QQ 私聊" if shared else "本地对话   ·   仅此设备")
        self.scroll.render(turns[-self.limit:], more=len(turns) > self.limit, name=self.role, shared=shared,
                           preview=self.previews.get(self.room), position=position)

    def earlier(self):
        self.limit += PAGE
        self._history("keep")

    def _controls(self):
        busy = self.room in self.busy
        self.share.setVisible(bool(self.owner and self.qq == "online" and self.room == self.primary))
        self.share.setEnabled(not busy)
        self.send_button.setEnabled(self.started and (busy or bool(self.editor.toPlainText().strip())
                                                       or self.attachment is not None))
        self.send_button.setIcon(icon("stop" if busy else "send", "white", 21))
        self.send_button.setToolTip("停止生成" if busy else "发送  Enter")
        self.erase.setEnabled(not busy)
        self.erase.setToolTip("清空本机记录" if self.room == self.primary else "删除这段本地对话")

    def new_room(self):
        self.navigate("chat")
        self.switch(self.store.create_local())

    def switch(self, room: str):
        if room != self.room:
            self.share.setChecked(False)
            if self.voice:
                self.voice.reset()
            self.drafts[self.room] = (self.editor.toPlainText(), self.attachment, self.is_voice)
            self.room, self.limit = room, PAGE
            text, image, self.is_voice = self.drafts.pop(room, ("", None, False))
            self.editor.setPlainText(text)
            self._photo(image)
        self.unread.discard(room)
        self._refresh()
        self.editor.setFocus()

    def clear_room(self):
        local = self.room != self.primary
        msg = ("删除这段本地对话及其中的图片？" if local else
               "清空这段会话的本机记录、图片和从中生成的记忆？QQ 客户端记录与导入的旧记忆会保留。")
        if QMessageBox.question(self, "确认删除", msg, QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            self.store.clear(self.room, remove_local=local)
        except RuntimeError:
            self.notify("请先等当前对话完成或停止回复")
            return
        old = self.room
        self.stop_reading()
        self.editor.clear()
        self.remove_photo()
        self.switch(self.primary)
        self.drafts.pop(old, None)

    def send_or_stop(self):
        if self.room in self.busy:
            self.worker.cancel(self.room)
        else:
            self.send()

    def send(self):
        text = self.editor.toPlainText().strip()
        if not text and self.attachment:
            text = "请看看这张图片。"
        if self._submit(text, self.attachment, self.is_voice, share=self.share.isChecked()):
            self.share.setChecked(False)
            self.editor.clear()
            self.is_voice = False
            self.remove_photo()
            self.editor.setFocus()

    def retry(self, turn):
        if turn.room == self.room and turn.source in ("desktop", "voice"):
            self._submit(turn.text, turn.image, turn.source == "voice")

    def _submit(self, text, image=None, voice=False, *, share=False) -> bool:
        if not text or not self.started or self.closing:
            return False
        if self.room in self.busy:
            self.notify("请等本轮回复完成，或点击停止")
            return False
        if not valid_text(text):
            self.notify("消息过长，请分次发送")
            return False
        self.stop_reading()
        if not self.worker.submit(self.room, text, image, voice, share):
            return False
        self.busy.add(self.room)
        self._controls()
        return True

    def _changed(self, room):
        if self.closing:
            return
        self.console.changed(room)
        if room == self.room:
            self._refresh()
        elif room == self.primary or self.store.is_local(room):
            self.unread.add(room)
            self._sidebar_rooms()

    def _present(self, draft: Draft, receipt):
        if self.closing or receipt.done():
            return
        try:
            # Store in the desktop inbox before acknowledging. Switching rooms
            # while a reply is being generated must never deliver it to another room.
            self.previews[draft.room] = draft
            self._changed(draft.room)
            receipt.set_result(True)
        except InvalidStateError:
            self.previews.pop(draft.room, None)

    def _completed(self, room, result):
        self.busy.discard(room)
        draft = self.previews.pop(room, None)
        if self.closing:
            return
        if room == self.room:
            self._refresh()
            live = (draft and draft.source == "voice" and self.voice and self.voice.mode == "continuous"
                    and self.voice.options["speak_live"])
            if draft and result == "handled" and (self.volume.isChecked() or live) and self.volume.isEnabled():
                self.read(draft.answer)

    def _status(self, state: str):
        self.qq = state
        self.share.setChecked(False)
        self._controls()
        self.qq_state.setText({"off": "QQ 未连接", "connecting": "正在连接…", "online": "QQ 已连接",
                               "retrying": "等待重连…", "closing": "正在断开…"}[state])
        self.connect_button.setText("连接" if state == "off" else "断开")
        self.connect_button.setEnabled(self.started and state != "closing" and SNOWLUMA in self.worker.app.available)
        self.console.bridge(state)

    def toggle_qq(self):
        if not self.connect_button.isEnabled():
            return
        enabled = self.qq == "off"
        self._status("connecting" if enabled else "closing")
        self.worker.connect_qq(enabled)

    def attach(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择图片", "", "图片 (*.jpg *.jpeg *.png *.webp *.bmp)")
        if path:
            self.open_file(path)

    def open_file(self, path: str):
        if Path(path).suffix.lower() == ".wav":
            self.open_wav(path)
            return
        from ..channels.qq.images import MAX_DOWNLOAD_BYTES, encode_jpeg
        try:
            with Path(path).open("rb") as source:
                self._photo(encode_jpeg(source.read(MAX_DOWNLOAD_BYTES + 1)))
        except (OSError, ValueError):
            self.notify("图片读取失败，请选取 12 MB 以内的本机图片")

    def paste_photo(self, image):
        from ..channels.qq.images import MAX_IMAGE_PIXELS, encode_jpeg
        if image.isNull() or image.width() * image.height() > MAX_IMAGE_PIXELS:
            self.notify("粘贴的图片为空或尺寸过大")
            return
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        try:
            if not image.save(buffer, "PNG"):
                raise ValueError()
            self._photo(encode_jpeg(bytes(buffer.data())))
        except ValueError:
            self.notify("图片过大或格式不支持")

    def _photo(self, image: bytes | None):
        self.attachment = image
        self.attachment_bar.setVisible(bool(image))
        if image:
            pix = QPixmap()
            pix.loadFromData(image, "JPEG")
            self.thumb.setPixmap(pix.scaled(84, 58, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            self.thumb.clear()
        self._controls()

    def remove_photo(self):
        self._photo(None)

    def settings(self):
        self.navigate("persona")

    def _audio(self):
        if self.voice is None:
            from .voice import DesktopVoice
            self.voice = DesktopVoice(self)
        return self.voice

    def record(self):
        if INPUT in self.worker.app.available:
            self._audio().record()

    def listen(self):
        if INPUT in self.worker.app.available:
            self._audio().listen()

    def open_wav(self, path=""):
        if INPUT not in self.worker.app.available:
            self.notify("请先启用语音输入插件")
            return
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "选择语音", "", "WAV (*.wav)")
        if path:
            self._audio().transcribe(Path(path))

    def read(self, text):
        # Citations remain visible and copyable. Do not spell out long URLs.
        text = re.sub(r"https://[^\s。！？，、）]+", "", text).strip()
        if not text:
            return
        if OUTPUT in self.worker.app.available:
            self._audio().speak(text)

    def stop_reading(self):
        if self.voice:
            self.voice.stop_reading()

    def toggle_speech(self, enabled):
        self.store.save_options(tts=enabled)
        self.refresh_settings()
        if not enabled:
            self.stop_reading()
        self.notify("桌面回复会自动朗读" if enabled else "已关闭自动朗读")

    def minimize_to_tray(self) -> bool:
        tray = self.console.tray
        if self.closing or not tray or not tray.isVisible() or not tray.isSystemTrayAvailable():
            return False
        self.hide()
        return True

    def request_exit(self):
        """Explicit exit, including when the main window is already hidden."""
        self._exit_requested = True
        self.close()

    def closeEvent(self, event):
        if (not self._exit_requested and not self.closing
                and not QApplication.instance().isSavingSession() and self.minimize_to_tray()):
            event.ignore()
            return
        if not self.closing:
            self.closing = True
            self.console.close()
            if self.voice:
                self.voice.close()
            if self.services:
                self.services.close()
            self.worker.shutdown()
        if self.worker.isRunning():
            event.ignore()
            self.setEnabled(False)
            return
        event.accept()
        self.closed.emit()

    def _finished(self):
        if self.closing:
            QTimer.singleShot(0, self, self.close)
        else:
            self._ready(False)

    def shutdown(self):
        self.worker.shutdown()
        self.worker.wait(5000)
