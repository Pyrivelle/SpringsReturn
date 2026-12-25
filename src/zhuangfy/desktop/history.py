"""Scrollable, selectable conversation view with explicit source and delivery state."""
from __future__ import annotations

from datetime import datetime
from html import escape

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QFrame, QScrollArea, QWidget

from ..core.transcript import Turn
from ..observability.activity_log import reply_failure
from .widgets import Bubble, GRAY, PINE, avatar, button, label, layout, pict

SOURCES = {"desktop": "桌面", "voice": "语音", "qq": "QQ 私聊"}


class History(QScrollArea):
    earlier = Signal()
    retry = Signal(object)
    read = Signal(str)
    attach = Signal()
    listen = Signal()

    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.NoFrame)
        self.bubbles = []
        self.revision = 0
        self.voice_in = self.voice_out = False

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._resize_bubbles()

    def _resize_bubbles(self):
        width = max(230, min(710, int((self.viewport().width() - 84) * .82)))
        for item in self.bubbles:
            item.fit(width)

    def render(self, turns: list[Turn], *, more: bool, name: str, shared: bool,
               preview=None, position="bottom"):
        self.revision += 1
        version = self.revision
        bar = self.verticalScrollBar()
        offset = bar.maximum() - bar.value()
        old = self.takeWidget()
        if old:
            old.deleteLater()
        self.bubbles = []
        canvas = QWidget()
        rows = layout(canvas, margins=(36, 16, 36, 14), gap=16)
        if more:
            rows.addWidget(button("加载更早的记录", self.earlier.emit, kind="hint", height=26),
                           0, Qt.AlignHCenter)
        if not turns:
            self._welcome(rows, name, shared)
        day = ""
        for turn in turns:
            stamp = datetime.fromtimestamp(turn.created)
            today = datetime.now().date()
            new_day = "今天" if stamp.date() == today else stamp.strftime("%Y 年 %m 月 %d 日")
            if day != new_day:
                rows.addWidget(label(new_day, size=12, color="#7C8CA5"), 0, Qt.AlignHCenter)
                day = new_day
            self._turn(rows, turn, name, stamp.strftime("%H:%M"),
                       preview.answer if preview and turn.id == preview.turn else "")
        if turns:
            rows.addStretch(1)
        self.setWidget(canvas)
        self._resize_bubbles()

        def position_content():
            if version == self.revision:
                bar.setValue(bar.maximum() if position == "bottom" else bar.maximum() - offset)

        QTimer.singleShot(0, self, position_content)

    def _welcome(self, rows, name, shared):
        rows.addStretch(4)
        rows.addWidget(pict(avatar(88)), 0, Qt.AlignHCenter)
        rows.addWidget(label("和" + name + "聊聊", size=24, weight=600), 0, Qt.AlignHCenter)
        text = ("主人 QQ 私聊和桌面共用这段对话。" if shared else "这段对话只保存在本机。")
        rows.addWidget(label(text, color=GRAY, size=14), 0, Qt.AlignHCenter)
        row = layout(None, row=True, gap=10)
        row.addStretch()
        row.addWidget(button(" 添加图片", self.attach.emit, name="photo", kind="outline", color=PINE, height=38))
        if self.voice_in:
            row.addWidget(button(" 语音对话", self.listen.emit, name="wave", kind="outline", color=PINE, height=38))
        row.addStretch()
        rows.addSpacing(2)
        rows.addLayout(row)
        rows.addStretch(5)

    def _turn(self, rows, turn: Turn, name: str, clock: str, preview: str):
        source = SOURCES.get(turn.source, "桌面")
        mine = layout(None, gap=6)
        mine.addWidget(label(f"{source}  ·  {clock}", size=12, color=GRAY), 0, Qt.AlignRight)
        question = Bubble(turn.text, True, turn.image)
        mine.addWidget(question, 0, Qt.AlignRight)
        self.bubbles.append(question)
        rows.addLayout(mine)
        status = {
            "working": "正在回复…",
            "sending": "正在发送到 QQ…",
            "uncertain": f"QQ 已确认 {turn.confirmed}/{turn.total} 段 · 请在私聊中核对后使用 /continue 或 /discard",
            "failed": "未能完成回复",
            "cancelled": "已停止",
        }.get(turn.state, "")
        if turn.state == "failed":
            detail = reply_failure(turn.id)
            if turn.image:
                status = "图片回复未完成"
            if detail:
                status += f" · {detail}"
        answer = turn.answer or preview
        row = layout(None, row=True, gap=10)
        row.addWidget(pict(avatar(34)), 0, Qt.AlignTop)
        body = layout(None, gap=6)
        top = layout(None, row=True, gap=6)
        who = label(size=13, weight=600)
        who.setText(who.fontMetrics().elidedText(name, Qt.ElideRight, 115))
        who.setToolTip(name)
        top.addWidget(who)
        if turn.model:
            model = label(size=11, color="#71849F")
            model.setText(model.fontMetrics().elidedText(turn.model, Qt.ElideMiddle, 126))
            model.setToolTip(turn.model)
            top.addWidget(model)
        top.addStretch(1)
        if answer:
            top.addWidget(button("", lambda: QApplication.clipboard().setText(answer), tip="复制回复",
                                 name="copy", size=15, height=24))
            if self.voice_out:
                top.addWidget(button("", lambda: self.read.emit(answer), tip="朗读回复",
                                     name="volume", size=15, height=24))
        body.addLayout(top)
        tags = layout(None, row=True, gap=12)
        if turn.skill:
            text = "资料未能读取" if turn.skill == "unavailable" else "Skill · " + turn.skill
            tag = label(text, size=11, color=PINE)
            tag.setToolTip("庄方宜角色资料" if turn.skill == "unavailable"
                           else f"本轮已查阅 {turn.skill}.md")
            tags.addWidget(tag)
        if turn.copy_state:
            state = {"sending": "同步中", "delivered": "已发到 QQ", "uncertain": "QQ 未确认"}
            tags.addWidget(label(state[turn.copy_state], size=12, color=PINE))
        if turn.web.label:
            badge = label(turn.web.label, size=11, color=PINE)
            badge.setToolTip("<p>" + "<br>".join(escape(q) for q in turn.web.queries) + "</p>"
                             if turn.web.queries else turn.web.label)
            tags.addWidget(badge)
        if turn.skill or turn.copy_state or turn.web.label:
            tags.addStretch()
            body.addLayout(tags)
        if answer:
            response = Bubble(answer, False, web=turn.web)
            self.bubbles.append(response)
            body.addWidget(response, 0, Qt.AlignLeft)
        if status and not preview:
            line = layout(None, row=True, gap=10)
            line.addWidget(label(status, size=13, color=GRAY if turn.state in ("working", "sending")
                                 else "#966240", wrap=True))
            if turn.state in ("failed", "cancelled") and turn.source != "qq":
                line.addWidget(button(" 重试", lambda: self.retry.emit(turn), kind="link",
                                      name="retry", size=14, height=27))
            line.addStretch()
            body.addLayout(line)
        row.addLayout(body, 1)
        rows.addLayout(row)
