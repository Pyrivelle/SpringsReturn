"""Bounded, filterable in-process service log."""
from __future__ import annotations

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QPlainTextEdit

from ..observability.activity_log import format_event, session_snapshot
from .panels import action, actions, card, hint, page
from .preferences import combo


class MonitorPage:
    def __init__(self, console):
        self.console = console
        self.view, column = page("运行监控", "显示本次启动以来的服务和模型状态。查看对话原文请打开聊天流。")
        box, stack = card("运行日志")
        self.source = combo([("所有来源", ""), ("服务与插件", "service"), ("模型", "model"),
                             ("角色资料", "skill"), ("QQ 桥接", "qq")], "")
        self.paused = action("暂停刷新", self.pause)
        actions(stack, self.source, self.paused, action("复制日志", self.copy),
                action("刷新服务状态", self.console.ports.check))
        self.output = QPlainTextEdit()
        self.output.setObjectName("consoleView")
        self.output.setFont(QFont("Consolas", 10))
        self.output.setReadOnly(True)
        self.output.setMinimumHeight(318)
        self.output.setMaximumBlockCount(800)
        self.output.setPlaceholderText("暂无这类运行记录。")
        stack.addWidget(self.output, 1)
        self.info = hint("")
        stack.addWidget(self.info)
        column.addWidget(box, 1)
        self.revision = None
        self.frozen = False
        self.source.currentIndexChanged.connect(self.refresh)

    def refresh(self):
        if self.frozen:
            return
        revision, events = session_snapshot()
        source = self.source.currentData()
        if (revision, source) == self.revision:
            return
        self.revision = revision, source
        categories = {"模型": "model", "模型路由": "model", "模型测试": "model",
                      "庄方宜 Skill": "skill", "QQ 桥接": "qq", "QQ 群聊": "qq"}
        lines = [format_event(item) for item in events
                 if not source or categories.get(item["source"], "service") == source]
        bar = self.output.verticalScrollBar()
        value = bar.value()
        follow = bar.maximum() - value < 3
        self.output.setPlainText("\n".join(lines))
        bar.setValue(bar.maximum() if follow else value)
        self.info.setText(f"当前显示 {len(lines)} 条    ·    本次运行最多保留 800 条")

    def pause(self):
        self.frozen = not self.frozen
        self.paused.setText("继续刷新" if self.frozen else "暂停刷新")
        self.source.setEnabled(not self.frozen)
        self.refresh()

    def copy(self):
        QApplication.clipboard().setText(self.output.toPlainText())
        self.console.window.statusBar().showMessage("已复制当前筛选的运行日志", 4000)
