"""A content-free activity viewer and a separate synthetic conversation workbench."""
from __future__ import annotations

from datetime import datetime
from html import escape
import sqlite3

from PySide6.QtCore import Signal, Slot
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QMessageBox, QPlainTextEdit,
                               QTabWidget, QTextBrowser, QVBoxLayout, QWidget)

from ..application.replay import CASES, replay, sample_model
from ..llm.group import DEFAULT_STYLE, MAX_STYLE_CHARS, style_from
from ..llm.routes import load_routes
from ..observability.group_activity import Journal, RESULTS
from .panels import action, actions, caption, hint
from .settings_worker import SettingsWorker


class SampleJob(SettingsWorker):
    ready = Signal(object)

    def __init__(self, args):
        super().__init__()
        self.args = args

    def run(self):
        try:
            result = sample_model(*self.args)
        except Exception:
            result = None
        self.ready.emit(result)


class Comparison(QWidget):
    def __init__(self, name, models, style):
        super().__init__()
        self.case, self.job, self.result = None, None, None
        stack = QVBoxLayout(self)
        stack.setContentsMargins(3, 0, 3, 0)
        self.model = QComboBox()
        for item in models:
            if item.enabled:
                self.model.addItem(f"{item.model} · {item.provider} · {item.id}", item.id)
        self.model.setMinimumWidth(140)
        self.model.setPlaceholderText("未配置可用模型 · 可离线回放")
        self.model.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.sample = action("联网试跑", self.online)
        self.sample.setEnabled(self.model.count() > 0)
        actions(stack, caption(name, "cardTitle"), self.model, self.sample).setStretch(1, 1)
        self.style = QPlainTextEdit(style)
        self.plan = QPlainTextEdit()
        self.reply = QPlainTextEdit()
        for title, widget, height in (("群聊风格", self.style, 94), ("Planner 输出", self.plan, 75),
                                      ("Replyer 输出", self.reply, 65)):
            widget.setAccessibleName(name + title)
            stack.addWidget(hint(title))
            widget.setFixedHeight(height)
            widget.textChanged.connect(self.invalidate)
            stack.addWidget(widget)
        self.details = action("查看本轮提示词", self.inspect)
        self.details.setEnabled(False)
        stack.addWidget(self.details)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setMinimumHeight(65)
        stack.addWidget(self.output, 1)

    def invalidate(self):
        self.result = None
        self.output.clear()
        self.details.setEnabled(False)

    def reset(self, case, alternate):
        self.case = case
        self.plan.setPlainText('{"action":"stop"}' if alternate else case.plan)
        self.reply.setPlainText("" if alternate else case.reply)
        self.invalidate()

    def online(self):
        model = self.model.currentData()
        style = self.style.toPlainText().strip()
        if not model or not 0 < len(style) <= MAX_STYLE_CHARS or self.job:
            self.output.setPlainText("请选已启用的模型，并将风格控制在 1–600 字。")
            return
        if QMessageBox.question(self, "联网试跑一个样例",
                                f"向 {self.model.currentText()} 发送当前虚构样例、公开角色卡和本栏风格。"
                                "最多调用两次，会消耗用量并替换本栏输出。继续吗？") != QMessageBox.Yes:
            return
        self.job = SampleJob((self.case, style, model))
        self.job.ready.connect(self.finished)
        self.setEnabled(False)
        self.output.setPlainText("正在试跑…")
        self.job.start()

    @Slot(object)
    def finished(self, result):
        job, self.job = self.job, None
        self.setEnabled(True)
        if self.case != job.args[0]:
            return
        if not result:
            self.invalidate()
            self.output.setPlainText("试跑未完成，请检查模型管理或运行监控。未调用备用模型。")
            return
        self.plan.setPlainText(result.plan)
        self.reply.setPlainText(result.draft)
        self.show_result(result)

    def offline(self):
        if self.job:
            return
        try:
            self.show_result(replay(self.case, self.style.toPlainText(), self.plan.toPlainText(),
                                    self.reply.toPlainText()))
        except (ValueError, TypeError):
            self.output.setPlainText("请检查样例和风格，风格上限 600 字。")

    def show_result(self, result):
        self.result = result
        self.output.setPlainText(result.summary)
        self.details.setEnabled(True)

    def inspect(self):
        if not self.result:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("本次回放使用的请求")
        dialog.resize(760, 560)
        layout = QVBoxLayout(dialog)
        tabs = QTabWidget()
        for name, prompt in zip(("Planner", "Replyer"), self.result.prompts):
            body = QPlainTextEdit(prompt)
            body.setReadOnly(True)
            tabs.addTab(body, name)
        layout.addWidget(tabs)
        dialog.exec()


class GroupLab(QDialog):
    def __init__(self, parent, store, active, views=None):
        super().__init__(parent)
        self.setWindowTitle("群聊行为与回放")
        self.setObjectName("groupProfiles")
        self.resize(1030, 735)
        self.journal = Journal(store.path)
        self.views = views
        self.names = {v.profile_scope: f"群 · {str(g)[-4:]}" for g, v in active.items()}
        tabs = QTabWidget()
        QVBoxLayout(self).addWidget(tabs)
        view, lab = QWidget(), QWidget()
        tabs.addTab(view, "群聊行为")
        tabs.addTab(lab, "离线回放与对比")
        stack = QVBoxLayout(view)
        stack.addWidget(hint("最近 7 天，最多 2,000 批。只记调度、反馈标签与结果。聊天流可展开本次连接的临时预览。"))
        self.groups, self.reasons = QComboBox(), QComboBox()
        self.reasons.addItem("所有结果", "")
        for key, label in RESULTS.items():
            self.reasons.addItem(label, key)
        self.count = hint("")
        actions(stack, self.groups, self.reasons, action("刷新", self.refresh), action("清除记录", self.clear),
                self.count)
        self.body = QTextBrowser()
        self.body.setOpenExternalLinks(False)
        self.body.setOpenLinks(False)
        stack.addWidget(self.body, 1)
        self.groups.currentIndexChanged.connect(self.render)
        self.reasons.currentIndexChanged.connect(self.render)
        self.refresh()
        right = QVBoxLayout(lab)
        self.cases = QComboBox()
        self.cases.addItems([item.name for item in CASES])
        actions(right, self.cases, action("离线回放 A / B", self.compare, primary=True),
                hint("离线使用下方已有输出，只验证决策和回复。联网试跑才会重新生成。"))
        self.sample_text = caption("", wrap=True)
        right.addWidget(self.sample_text)
        row = QHBoxLayout()
        try:
            models = load_routes(stages=("reply",)).reply.candidates
        except (OSError, ValueError, TypeError):
            models = ()
        self.sides = [Comparison("A", models, style_from(store.options())), Comparison("B", models, DEFAULT_STYLE)]
        for side in self.sides:
            row.addWidget(side, 1)
        right.addLayout(row)
        self.cases.currentIndexChanged.connect(self.select)
        self.select()

    def compare(self):
        for side in self.sides:
            side.offline()

    def select(self):
        case = CASES[self.cases.currentIndex()]
        sample = "    ".join(f"{i} {who}　{text}" for i, (who, text) in enumerate(case.messages, 1))
        if case.hints.stickers:
            sample += "\n模拟已审核表情　#1 庆祝 · 小猫鼓掌"
        if case.hints.jargon:
            sample += "\n模拟话题　星云摄影改到周六　　模拟群内梗　云开会指阴天看不到星星"
        self.sample_text.setText(sample)
        for i, side in enumerate(self.sides):
            side.reset(case, i)
        self.compare()

    def refresh(self):
        try:
            self.rows = self.journal.read()
        except (OSError, sqlite3.Error):
            self.body.setPlainText("群聊行为暂不可读，请稍后刷新。")
            return
        previous = self.groups.currentData()
        self.groups.blockSignals(True)
        self.groups.clear()
        self.groups.addItem("所有群", "")
        for scope in dict.fromkeys(row[1] for row in self.rows):
            self.groups.addItem(self.names.get(scope, "群 · " + scope[:6]), scope)
        self.groups.setCurrentIndex(max(0, self.groups.findData(previous)))
        self.groups.blockSignals(False)
        self.render()

    def render(self):
        group, reason = self.groups.currentData(), self.reasons.currentData()
        items = []
        for stamp, scope, _, record in self.rows:
            if group and group != scope or reason and reason != record.result:
                continue
            label = self.names.get(scope, "群 · " + scope[:6])
            when = datetime.fromtimestamp(stamp).strftime("%m-%d %H:%M:%S")
            items.append(f'<p style="color:#5269c8"><b>{escape(label)}</b>　{when}</p>'
                         f'<p>{escape(record.describe())}</p><hr style="background-color:#e1e7f0">')
        self.body.setHtml("".join(items) or "没有符合筛选条件的行为记录。")
        self.count.setText(f"{len(items)} 批")

    def clear(self):
        if QMessageBox.question(self, "清除行为记录", "清除所有群的行为记录？聊天记录、画像和发言额度都会保留。") == QMessageBox.Yes:
            try:
                self.journal.clear()
                if self.views:
                    self.views.clear()
            except (OSError, sqlite3.Error):
                self.body.setPlainText("清除失败，请稍后重试。")
                return
            self.refresh()
