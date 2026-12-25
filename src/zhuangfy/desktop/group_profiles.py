"""Local-only viewer for one authenticated group's public member notes."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from html import escape
import sqlite3

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QHeaderView, QLineEdit,
                               QMessageBox, QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ..channels.qq.profiles import GroupProfiles
from ..channels.qq.profile_evidence import valid_correction
from .panels import action, actions, caption, hint
from .settings_worker import SettingsWorker


_SOURCE = {"direct": "本人自述", "context": "结合前文", "local": "本机修正",
           "legacy": "已核对的旧记录", "exchange": "接话已送达", "public": "群聊已送达"}


def _display(person):
    names = dict.fromkeys(person.facts[k] for k in ("card", "nick") if person.facts.get(k))
    return " / ".join(names) or f"本群成员 · {person.member[:6]}"


class EditPreference(QDialog):
    def __init__(self, parent, item):
        super().__init__(parent)
        self.setObjectName("groupProfiles")
        self.setWindowTitle("纠正公开偏好")
        self.resize(440, 206)
        body = QVBoxLayout(self)
        body.setContentsMargins(20, 16, 20, 16)
        body.setSpacing(12)
        body.addWidget(hint("只填写群友本人公开表达过的偏好。修正会标为「本机修正」，保留原有效期。"))
        self.kind = QComboBox()
        self.kind.addItem("喜欢", "likes")
        self.kind.addItem("不喜欢", "avoids")
        self.kind.setCurrentIndex(self.kind.findData(item.kind))
        self.value = QLineEdit(item.value)
        self.value.setMaxLength(36)
        self.value.setAccessibleName("偏好内容")
        row = actions(body, self.kind, self.value)
        row.setStretch(1, 1)
        self.save = action("保存修正", self.accept, primary=True)
        actions(body, self.save, action("取消", self.reject))
        def check():
            change = self.result_value()
            self.save.setEnabled(valid_correction(change[1]) and change != (item.kind, item.value))
        self.kind.currentIndexChanged.connect(check)
        self.value.textChanged.connect(check)
        check()

    def result_value(self):
        return self.kind.currentData(), self.value.text().strip()


class ProfileWorker(SettingsWorker):
    loaded = Signal(object, str)

    def __init__(self, book, scope, remove, revision):
        super().__init__()
        self.book, self.scope, self.remove = book, scope, remove
        self.revision = revision

    def run(self):
        status = ""
        try:
            if self.revision is not None:
                if self.book.revise(self.scope, *self.revision):
                    status = "已修正这条偏好" if self.revision[-1] else "已忘记这条记忆"
                else:
                    status = "条目已变化或与已有偏好重复，请核对刷新后的记录。"
            elif self.remove is not None:
                self.book.clear(self.scope, self.remove or None)
            rows = self.book.inspect(self.scope)
        except (ValueError, OSError, sqlite3.Error):
            rows = None
        self.loaded.emit(rows, status)


class ProfilesDialog(QDialog):
    def __init__(self, parent, gid, scope, transcript):
        super().__init__(parent)
        self.setObjectName("groupProfiles")
        self.setWindowTitle(f"群友画像 · {gid}")
        self.resize(900, 505)
        self.setMinimumSize(650, 360)
        self.book = GroupProfiles(transcript)
        self.scope = scope
        self.job = None
        self.people = []
        self.person = None
        self.stack = QStackedWidget()
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self.stack)
        page = QWidget()
        self.stack.addWidget(page)
        body = QVBoxLayout(page)
        body.setContentsMargins(22, 20, 22, 20)
        body.setSpacing(12)
        body.addWidget(hint("名片和昵称来自 QQ。双击群友查看本群记忆、核对来源时间或逐条纠正。"
                            "同名成员分开记录，清除画像不会删除聊天记录。"))
        self.search = QLineEdit()
        self.search.setPlaceholderText("查找群名片、昵称、称呼或记忆内容…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter)
        body.addWidget(self.search)
        self.table = QTableWidget(0, 6)
        self.table.setObjectName("groupMembers")
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setHorizontalHeaderLabels(["群名片 / 昵称", "本人称呼", "本群记忆", "发言", "被接话", "最近互动"])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(42)
        head = self.table.horizontalHeader()
        for col in range(6):
            head.setSectionResizeMode(col, QHeaderView.Stretch if col in (0, 2) else QHeaderView.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._state)
        self.table.cellDoubleClicked.connect(self.open_details)
        body.addWidget(self.table, 1)
        self.status = hint("")
        self.reload = action("刷新", lambda: self.load())
        self.details = action("查看记忆", self.open_details, primary=True)
        self.remove = action("清除所选", lambda: self.clear(False))
        self.clear_all = action("清除本群画像", lambda: self.clear(True))
        row = actions(body, self.reload, self.details, self.remove, self.clear_all, self.status, action("关闭", self.reject))
        row.setStretch(4, 1)
        self._detail_page()
        self.load()

    def _detail_page(self):
        page = QWidget()
        self.stack.addWidget(page)
        body = QVBoxLayout(page)
        body.setContentsMargins(22, 20, 22, 20)
        body.setSpacing(12)
        self.subject = caption("", "cardTitle", wrap=True)
        actions(body, action("返回列表", self.back), self.subject)
        self.summary = hint("")
        body.addWidget(self.summary)
        self.notes = QTableWidget(0, 5)
        self.notes.setObjectName("groupMembers")
        self.notes.setHorizontalHeaderLabels(["类型", "记忆内容", "依据", "最近提及", "保留至"])
        self.notes.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.notes.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.notes.setSelectionMode(QAbstractItemView.SingleSelection)
        self.notes.setShowGrid(False)
        self.notes.setAlternatingRowColors(True)
        self.notes.setWordWrap(False)
        self.notes.verticalHeader().hide()
        self.notes.verticalHeader().setDefaultSectionSize(42)
        head = self.notes.horizontalHeader()
        for col in range(5):
            head.setSectionResizeMode(col, QHeaderView.Stretch if col == 1 else QHeaderView.ResizeToContents)
        body.addWidget(self.notes, 1)
        self.detail_hint = hint("")
        body.addWidget(self.detail_hint)
        self.edit = action("纠正偏好", self.edit_note)
        self.forget = action("忘记本条", self.forget_note)
        actions(body, self.edit, self.forget, action("关闭", self.reject))
        self.notes.itemSelectionChanged.connect(self._detail_state)

    def open_details(self, *_):
        if not self.details.isEnabled():
            return
        self.person = self.people[self.table.currentRow()]
        self._render_details()
        self.stack.setCurrentIndex(1)

    def back(self):
        self.person = None
        self.stack.setCurrentIndex(0)

    def _render_details(self):
        p = self.person
        self.subject.setText(self.member_names[p.member])
        self.summary.setText(f"近 30 天发言 {p.messages} 条，庄方宜明确接话 {p.replies} 次。"
                             f"本群记忆共 {len(p.details)} 条。参与话题保留 30 天，可单条忘记。")
        self.notes.setRowCount(0)
        self.notes.setRowCount(len(p.details))
        for i, note in enumerate(p.details):
            source = _SOURCE.get(note.source, "本人自述")
            if len(note.times) > 1:
                source += f" · {len(note.times)} 次"
            values = (note.label, note.value, source, datetime.fromtimestamp(note.at).strftime("%m-%d %H:%M"),
                      datetime.fromtimestamp(note.expires).strftime("%Y-%m-%d %H:%M"))
            for j, value in enumerate(values):
                widget = QTableWidgetItem(value)
                widget.setToolTip("<span>" + escape(value) + "</span>")
                self.notes.setItem(i, j, widget)
        if p.details:
            self.notes.selectRow(0)
        self._detail_state()

    def _selected_note(self):
        i = self.notes.currentRow()
        if self.person and 0 <= i < len(self.person.details) and self.notes.selectedItems():
            return self.person.details[i]
        return None

    def _detail_state(self):
        item = self._selected_note()
        self.edit.setEnabled(self.job is None and item is not None and item.kind in ("likes", "avoids"))
        self.forget.setEnabled(self.job is None and item is not None)
        if not item:
            self.detail_hint.setText("还没有可用记忆，群友的名片与互动次数仍会正常显示。")
            return
        times = "、".join(datetime.fromtimestamp(t).strftime("%m-%d %H:%M:%S") for t in item.times)
        self.detail_hint.setText("来源时间　" + times)

    def edit_note(self):
        if not self.edit.isEnabled() or not (item := self._selected_note()):
            return
        dialog = EditPreference(self, item)
        if dialog.exec() == QDialog.Accepted:
            self.load(revision=(self.person.member, item, dialog.result_value()))
        dialog.deleteLater()

    def forget_note(self):
        if not self.forget.isEnabled() or not (item := self._selected_note()):
            return
        if QMessageBox.question(self, "忘记本条", "忘记这条记忆和对应的佐证时间？其他记忆、互动计数和聊天记录会保留。",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.load(revision=(self.person.member, item, None))

    def _state(self):
        row = self.table.currentRow()
        self.remove.setEnabled(self.job is None and 0 <= row < len(self.people)
                               and not self.table.isRowHidden(row) and bool(self.table.selectedItems()))
        self.clear_all.setEnabled(self.job is None and bool(self.people))
        self.details.setEnabled(self.remove.isEnabled())
        self.reload.setEnabled(self.job is None)

    def filter(self):
        term = self.search.text().strip().casefold()
        for i, p in enumerate(self.people):
            names = [p.facts.get(key, "") for key in ("alias", "nick", "card")]
            names.append(self.member_names[p.member])
            names.extend(item.value for item in p.details)
            self.table.setRowHidden(i, not any(term in name.casefold() for name in names))
        self._state()

    def load(self, remove=None, revision=None):
        if self.job is not None:
            return
        self.status.setText("正在读取本地画像…" if remove is None else "正在清除…")
        self.job = ProfileWorker(self.book, self.scope, remove, revision)
        if revision:
            self._detail_state()
            self.detail_hint.setText("正在更新本群记忆…")
        self.job.loaded.connect(self._show)
        self._state()
        self.job.start()

    @Slot(object, str)
    def _show(self, people, status):
        self.job = None
        self.people = people or []
        names = Counter(_display(p) for p in self.people)
        self.member_names = {}
        self.table.setRowCount(0)
        self.table.setRowCount(len(self.people))
        for i, p in enumerate(self.people):
            name = _display(p)
            self.member_names[p.member] = name if names[name] == 1 else f"{name} · {p.member[:6]}"
            prefs = [note.label + note.value for note in p.details if note.kind != "alias"]
            summary = prefs[0] if prefs else "—"
            if len(prefs) > 1:
                summary = f"{len(p.details)} 条 · {summary}"
            cells = (self.member_names[p.member], p.facts.get("alias", "—"),
                     summary, str(p.messages), str(p.replies),
                     datetime.fromtimestamp(p.seen).strftime("%m-%d %H:%M"))
            for j, value in enumerate(cells):
                item = QTableWidgetItem(value)
                item.setTextAlignment(Qt.AlignVCenter | (Qt.AlignHCenter if j in (3, 4) else Qt.AlignLeft))
                fields = {1: ("alias",), 2: ("likes", "avoids", "interest", "activity", "interaction")}.get(j, ())
                stamps = [f"{note.label} {escape(note.value)} · 本人发言 {datetime.fromtimestamp(note.at):%m-%d %H:%M:%S}"
                          for note in p.details if note.kind in fields][:8]
                item.setToolTip("<span>" + "<br>".join(stamps or [escape(value)]) + "</span>")
                self.table.setItem(i, j, item)
        self.status.setText("读取失败，请检查资料目录。" if people is None else
                            f"共 {len(people)} 位群友" if people else "本群暂无画像")
        self.filter()
        if self.person:
            target = next((p for p in self.people if p.member == self.person.member), None)
            if target is None:
                self.back()
            else:
                self.person = target
                self._render_details()
                if status:
                    self.detail_hint.setText(status)

    def clear(self, all_members: bool):
        index = self.table.currentRow()
        if self.job or not self.people or (not all_members and not self.remove.isEnabled()):
            return
        who = "本群所有成员" if all_members else "当前选中成员"
        resources = "本群全部话题、梗用例和表情包" if all_members else "以该成员发言为依据的话题、梗用例和表情包"
        if QMessageBox.question(self, "清除群友画像",
                                f"清除{who}的本地画像？同时会移除{resources}，包括已批准的表情。\n"
                                "聊天记录保留。此操作无法撤销。若仍启用画像，今后的互动会重新记录。",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            if getattr(self.parent(), "worker", None):
                self.parent().worker.app.group_views.clear(self.scope)
            self.load("" if all_members else self.people[index].member)
