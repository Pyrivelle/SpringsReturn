"""Review or erase one group's short topics, jargon evidence and approved sticker library."""
from __future__ import annotations

from datetime import datetime
import sqlite3
import time

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QHeaderView, QLineEdit, QMessageBox,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ..channels.qq.profiles import GroupProfiles
from ..community import selection, store
from .panels import action, actions, caption, hint
from .settings_worker import SettingsWorker
from .widgets import layout


class Resources(SettingsWorker):
    loaded = Signal(object)

    def __init__(self, book, scope, kind, operation, payload):
        super().__init__()
        self.book, self.scope, self.kind = book, scope, kind
        self.operation, self.payload = operation, payload

    def run(self):
        scope, kind = self.scope, self.kind
        try:
            with self.book.community_db() as db:
                store.prepare(db)
                if self.operation == "remove":
                    store.discard(db, scope, kind, self.payload)
                elif self.operation == "review":
                    item, allow, emotion, content = self.payload
                    if not store.moderate(db, scope, item, allow=allow, emotion=emotion, content=content):
                        raise ValueError("stale review")
                rows = store.entries(db, scope, kind, time.time())
                images = {}
                if kind == "sticker":
                    images = {item.key: store.image(db, scope, item.key, time.time(), preview=True) for item in rows}
            if kind == "jargon":
                data = [(word.sample, word.keys, ("可参考" if word.ready else "待印证")
                         + f" · {word.witnesses}/{len(word.keys)}") for word in selection.meanings(rows)]
            else:
                data = [(item, (item.key,), "话题要点" if kind == "topic" else
                         "已批准" if item.approved else "待审核") for item in rows]
            self.loaded.emit((data, images))
        except (OSError, sqlite3.Error, ValueError):
            self.loaded.emit(None)


class ResourcesDialog(QDialog):
    def __init__(self, parent, group, scope, path):
        super().__init__(parent)
        self.setObjectName("groupProfiles")
        self.setWindowTitle(f"话题、群内梗与表情审核 · {group}")
        self.resize(975, 540)
        self.book, self.scope, self.job = GroupProfiles(path), scope, None
        self.items, self.images = [], {}
        box = QVBoxLayout(self)
        box.setContentsMargins(20, 18, 20, 18)
        box.setSpacing(12)
        self.kind = QComboBox()
        for name, kind in (("话题 · 30 天", "topic"), ("群内梗 · 90 天", "jargon"), ("表情审核 · 30 天", "sticker")):
            self.kind.addItem(name, kind)
        self.info = hint("")
        self.refresh = action("刷新", lambda: self.load())
        actions(box, self.kind, self.refresh, self.info)
        self.description = hint("")
        box.addWidget(self.description)
        row = layout(None, row=True, gap=14)
        self.table = QTableWidget(0, 5)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.setShowGrid(False)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        for i, size in ((0, 104), (2, 119), (3, 102), (4, 102)):
            self.table.setColumnWidth(i, size)
        row.addWidget(self.table, 1)
        self.panel = QWidget()
        self.panel.setFixedWidth(245)
        sidebar = layout(self.panel, gap=8)
        self.preview = caption("请选择一张表情包")
        self.preview.setFixedSize(225, 188)
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setStyleSheet("background:#f5f7fc;border:1px solid #dbe3f4;border-radius:9px")
        sidebar.addWidget(self.preview)
        self.mood = QLineEdit()
        self.mood.setMaxLength(12)
        self.content = QLineEdit()
        self.content.setMaxLength(20)
        for field, name in ((self.mood, "表达的情绪"), (self.content, "画面内容")):
            field.setAccessibleName(name)
            sidebar.addWidget(hint(name))
            sidebar.addWidget(field)
        self.allow = action("批准本群使用", self.review, primary=True)
        sidebar.addWidget(self.allow)
        sidebar.addStretch()
        row.addWidget(self.panel)
        box.addLayout(row, 1)
        self.remove = action("忘记所选", lambda: self.erase(False))
        self.remove_all = action("清空本类", lambda: self.erase(True))
        actions(box, self.remove, self.remove_all, action("关闭", self.accept))
        self.kind.currentIndexChanged.connect(lambda: self.load())
        self.table.itemSelectionChanged.connect(self.changed)
        self.load()

    def load(self, operation="", payload=None):
        if self.job:
            return
        kind = self.kind.currentData()
        self.info.setText("正在读取…")
        self.description.setText({
            "topic": "仅保留本群新讨论里的简短主题和细节。可能已过时，供本群聊天时参考。",
            "jargon": "释义后显示意思相符的用例数与总数。至少三条不同消息、两位群友印证后才使用。删除会移除该词的所有用例。",
            "sticker": "预览就是会发出的静态图片。首次使用前请检查图片和标签。撤销后停止使用，删除后不再保留图片。"
        }[kind])
        self.panel.setVisible(kind == "sticker")
        for field in (self.kind, self.refresh, self.table, self.panel, self.remove, self.remove_all):
            field.setEnabled(False)
        self.job = Resources(self.book, self.scope, kind, operation, payload)
        self.job.loaded.connect(self.display)
        self.job.start()

    @Slot(object)
    def display(self, result):
        self.job = None
        for field in (self.kind, self.refresh, self.table, self.panel):
            field.setEnabled(True)
        self.items, self.images = result or ([], {})
        self.info.setText(f"共 {len(self.items)} 项" if result else "数据已变化或不可用，请刷新后重试。")
        self.remove_all.setEnabled(bool(self.items))
        kind = self.kind.currentData()
        title = {"topic": ["话题", "讨论要点"], "jargon": ["群内梗", "候选释义"], "sticker": ["情绪", "画面"]}[kind]
        self.table.blockSignals(True)
        self.table.clearContents()
        self.table.setHorizontalHeaderLabels(title + ["状态", "来源时间", "到期时间"])
        self.table.setRowCount(len(self.items))
        for i, (item, _, state) in enumerate(self.items):
            text = [item.title, item.detail, state] + [
                datetime.fromtimestamp(t).strftime("%m-%d %H:%M") for t in (item.stamp, item.expires)]
            for col, value in enumerate(text):
                cell = QTableWidgetItem(value)
                cell.setToolTip(value)
                self.table.setItem(i, col, cell)
        if self.items:
            self.table.selectRow(0)
        self.table.blockSignals(False)
        self.changed()

    def current(self):
        row = self.table.currentRow()
        return self.items[row] if 0 <= row < len(self.items) and self.table.selectedItems() else None

    def changed(self):
        entry = self.current()
        self.remove.setEnabled(bool(entry) and not self.job)
        self.preview.clear()
        self.mood.clear()
        self.content.clear()
        self.allow.setEnabled(False)
        if not entry or self.kind.currentData() != "sticker":
            return
        item = entry[0]
        pixmap = QPixmap()
        if not pixmap.loadFromData(self.images.get(item.key) or b"", "JPEG"):
            self.preview.setText("预览不可用")
            return
        self.preview.setPixmap(pixmap.scaled(220, 182, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self.mood.setText(item.title)
        self.content.setText(item.detail)
        self.mood.setEnabled(not item.approved)
        self.content.setEnabled(not item.approved)
        self.allow.setText("撤销批准" if item.approved else "批准本群使用")
        self.allow.setEnabled(True)

    def review(self):
        if self.current():
            item = self.current()[0]
            tags = (self.mood.text().strip(), self.content.text().strip())
            if not item.approved and not (store.safe_label(tags[0], 12) and store.safe_label(tags[1], 20)):
                self.info.setText("请填写简短的情绪和画面，不含身份、指令或敏感信息。")
                return
            self.load("review", (item, not item.approved, *tags))

    def erase(self, all_rows):
        if self.job or not self.current() and not all_rows:
            return
        label = "本群此类全部条目" if all_rows else "选中条目及其依据"
        if QMessageBox.question(self, "清除本地资料", f"确定删除{label}？此操作不会删除聊天记录。") == QMessageBox.Yes:
            self.load("remove", None if all_rows else self.current()[1])
