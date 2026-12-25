"""Local, per-record review and consent controls. No model is called by this page."""
from __future__ import annotations

from datetime import datetime
import sqlite3
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QInputDialog, QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPlainTextEdit, QSizePolicy, QWidget)

from ..application.adapters import FOLLOWUP
from ..application.extensions import MEMORY
from ..memory import followup
from ..core.contact import Contact, normalize_name
from ..memory.legacy import import_pending, legacy_database
from ..memory.store import KINDS, Policy
from ..memory.wording import edited_text, wording
from .panels import action, actions, caption, card, hint, page
from .preferences import check, combo
from .widgets import layout

ERRORS = (OSError, sqlite3.Error, ValueError, TypeError, OverflowError)
ORIGINS = {"legacy": "旧版导入", "explicit": "本人原话", "dream": "后台整理"}


def stamp(value):
    return datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M")


def state(note):
    return "待核对" if note.state == "pending" else "有效" if note.active else "已过期"


class MemoryPage:
    def __init__(self, console):
        self.win = console.window
        self.app = self.win.worker.app
        self.book = self.app.extensions.open_book()
        self.snapshot, self.items, self.rows = None, [], []
        self.follow = {}
        self.next_update = 0
        self.view, column = page("记忆中心", "只用于主会话。桌面文字和语音" +
                                 ("与已绑定的主人 QQ 私聊共享。" if self.win.owner else "共用本机记忆。") +
                                 "独立对话、其他人、群聊和图片不参与整理。")
        column.setContentsMargins(36, 24, 36, 18)
        column.setSpacing(14)
        block, top = card("主会话记忆")
        top.setSpacing(10)
        self.contact = Contact.read(self.win.store.options(), self.win.primary)
        header = layout(None, row=True, gap=10)
        header.addWidget(top.takeAt(0).widget())
        header.addStretch()
        self.person = QLineEdit(self.contact.name)
        self.person.setAccessibleName("我的名字")
        self.person.setPlaceholderText("未填写")
        self.person.setMaxLength(24)
        self.person.setFixedWidth(136)
        self.person.setToolTip("仅用于当前主会话。留空并保存可恢复默认显示，不改写原话。")
        self.chat_name = check("聊天时也使用", self.contact.in_chat)
        self.chat_name.setToolTip("开启后，名字也随主会话的正常回复请求发送。关闭后，仅随匹配的记忆提供。")
        self.save_name = action("保存名字", self.save_contact)
        self.save_name.setEnabled(False)
        header.addWidget(caption("我的名字", "muted"))
        header.addWidget(self.person)
        header.addWidget(self.chat_name)
        header.addWidget(self.save_name)
        top.addLayout(header)
        self.person.textChanged.connect(self.contact_changed)
        self.chat_name.toggled.connect(self.contact_changed)
        self.person.returnPressed.connect(self.save_contact)
        self.contact_changed()
        self.local = check("启用本地记忆", False)
        self.remote = check("用当前回复主模型后台整理", False)
        self.now = action("立即整理", self.request)
        self.load = action("导入旧记忆", self.import_old)
        actions(top, self.local, self.remote, self.now, self.load)
        self.info = hint("")
        top.addWidget(self.info)
        self.activity = caption("", wrap=True)
        top.addWidget(self.activity)
        self.usage = hint("")
        top.addWidget(self.usage)
        column.addWidget(block)
        block, bottom = card("记忆条目")
        self.filter = combo([(s, s) for s in ("全部", "待核对", "有效", "已过期", "庄方宜的经历", "未完事项", "待跟进")], "全部")
        self.filter.setAccessibleName("按状态筛选")
        self.query = QLineEdit()
        self.query.setPlaceholderText("搜索内容、类别或关联词…")
        self.query.setMaxLength(120)
        self.query.setClearButtonEnabled(True)
        self.totals = caption("", "muted")
        row = layout(None, row=True, gap=12)
        row.addWidget(self.filter)
        row.addWidget(self.query, 1)
        row.addWidget(self.totals)
        bottom.addLayout(row)
        row = layout(None, row=True, gap=18)
        self.list = QListWidget()
        self.list.setAccessibleName("记忆条目")
        self.list.setMinimumHeight(196)
        self.list.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.ElideRight)
        self.list.setStyleSheet(
            "QListWidget{background:#fbfcff;color:#263247;border:1px solid #dfe6f2;border-radius:9px;padding:4px;}"
            "QListWidget::item{padding:10px 8px;border-radius:6px;}"
            "QListWidget::item:hover{background:#f1f4fb;}"
            "QListWidget::item:selected{background:#e3eafa;color:#254397;}")
        row.addWidget(self.list, 4)
        panel = QWidget()
        detail = layout(panel, gap=8)
        self.title = caption("", "cardTitle", wrap=True)
        self.meta = hint("")
        self.body = QPlainTextEdit()
        self.body.setReadOnly(True)
        self.body.setAccessibleName("记忆正文")
        self.body.setMinimumHeight(72)
        self.body.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.body.setStyleSheet("background:#f6f8fd;color:#243451;border:0;border-radius:8px;padding:9px;")
        self.help = hint("")
        for item in (self.title, self.meta, self.body, self.help):
            detail.addWidget(item, 1 if item == self.body else 0)
        self.approve = action("确认使用", lambda: self.change("approve"), primary=True)
        self.edit = action("编辑", self.edit_note)
        self.forget = action("忘记", self.forget_note)
        self.evidence = action("查看原话", self.show_evidence)
        self.finish = action("结束事项", self.finish_topic)
        actions(detail, self.approve, self.finish, self.edit, self.forget, self.evidence)
        row.addWidget(panel, 5)
        bottom.addLayout(row, 1)
        column.addWidget(block, 1)
        self.list.currentRowChanged.connect(self.select)
        self.query.textChanged.connect(self.populate)
        self.filter.currentIndexChanged.connect(self.populate)
        self.local.clicked.connect(self.configure)
        self.remote.clicked.connect(self.configure)
        self.refresh()

    def ask(self, title, message):
        return QMessageBox.question(self.win, title, message, QMessageBox.Yes | QMessageBox.No,
                                    QMessageBox.No) == QMessageBox.Yes

    def contact_changed(self):
        filled = bool(self.person.text().strip())
        self.chat_name.setEnabled(filled)
        if not filled:
            self.chat_name.setChecked(False)
        self.save_name.setEnabled(self.person.text().strip() != self.contact.name or
                                  self.chat_name.isChecked() != self.contact.in_chat)

    def save_contact(self):
        if not self.save_name.isEnabled():
            return
        try:
            contact = Contact(normalize_name(self.person.text()), self.chat_name.isChecked())
            contact.save(self.win.store, self.win.primary)
        except ValueError:
            self.win.notify("请输入 1–24 个字的姓名或昵称，不能含换行或特殊符号。")
            return
        except (OSError, sqlite3.Error):
            self.win.notify("未能保存名字，请检查本地资料库。")
            return
        self.contact = contact
        self.person.setText(contact.name)
        self.contact_changed()
        self.populate()
        self.win.notify("名字已保存，下一轮主会话生效。" if contact.in_chat else
                        "名字已用于记忆条目和召回内容。" if contact.name else "已恢复默认显示。")

    def configure(self):
        enabled = self.local.isChecked()
        remote = enabled and self.remote.isChecked()
        try:
            if remote and not self.book.policy().remote and not self.ask(
                    "允许后台整理", "将启用之后主会话中已送达的文字问答发给当前回复主模型整理，"
                    "会额外消耗 Token。关闭可停止后续整理。是否允许？"):
                return
            self.book.configure(enabled=enabled, remote=remote)
        except ERRORS:
            self.win.notify("无法保存记忆设置，请检查本地资料库。")
        finally:
            self.refresh(force=True)

    def request(self):
        try:
            self.book.request()
            self.refresh(force=True)
        except ERRORS:
            self.win.notify("无法提交整理请求，请检查本地资料库。")

    def import_old(self):
        if not self.ask("导入待核对区", "只读检查旧库中身份与授权一致的主人记忆。逐条确认后才能用于回复，已导入的条目会跳过。"):
            return
        try:
            source = legacy_database()
            if not source:
                self.win.notify("未找到旧记忆库，请检查本机外部目录配置。")
                return
            count = import_pending(self.book, self.win.owner, source)
            self.refresh(force=True)
            self.filter.setCurrentIndex(self.filter.findData("待核对"))
            self.query.clear()
            self.win.notify(f"新增 {count} 条待核对的旧记忆。")
        except ERRORS:
            self.win.notify("无法导入，请检查旧库、主人绑定及时间线和整理授权。")

    def refresh(self, *, force=False):
        if not force and time.monotonic() < self.next_update:
            return
        self.next_update = time.monotonic() + 2
        try:
            p = self.book.policy()
            running = MEMORY in self.app.available
            key = (p, running, self.win.model, int(time.time() // 60))
            if key == self.snapshot and not force:
                return
            self.items = self.book.notes(review=True)
            self.follow = followup.details(self.book)
            self.snapshot = key
            self.status(p, running)
        except ERRORS:
            self.snapshot, self.items, self.follow = None, [], {}
            self.status(Policy(), False)
            self.info.setText("记忆库读取失败，暂时停止使用。请检查资料目录。")
        self.populate()

    def status(self, p, running):
        self.local.setChecked(p.enabled)
        self.remote.setEnabled(p.enabled)
        self.remote.setChecked(p.remote)
        self.load.setEnabled(bool(self.win.owner and p.enabled))
        self.now.setEnabled(running and p.remote and not p.requested)
        self.now.setText("等待整理" if p.requested else "立即整理")
        self.info.setText(
            "已暂停。保留已有条目，暂停期间的对话不会补录。最近几轮聊天仍按会话设置使用。" if not p.enabled else
            "已保存。请从托盘退出后再启动，加载记忆插件。" if not running else
            "每满 6 轮或空闲 90 秒后，整理新送达的文字问答，额外消耗 Token。待核对的旧记忆不会发给模型。" if p.remote else
            "仅本地记录明确的记忆请求。相关条目可随正常回复发送，不额外调用模型整理。")
        result = ("已请求整理" if p.requested else p.result) or "尚无整理记录"
        when = stamp(p.last_run) + "  ·  " if p.last_run and p.result and not p.requested else ""
        self.activity.setText(f"待整理 {p.pending} 轮    ·    {when}{result}")
        model = "当前模型 " + self.win.model if p.remote else "后台整理已关闭"
        self.usage.setText(f"{model}    ·    累计整理 {p.calls} 次    ·    已报告 Token 输入 {p.tokens_in:,} / 输出 {p.tokens_out:,}")
        self.usage.setToolTip("上次整理模型 " + p.last_model if p.last_model else "")

    def current(self):
        i = self.list.currentRow()
        return self.rows[i] if 0 <= i < len(self.rows) else None

    def populate(self):
        previous = self.current()
        index = max(0, self.list.currentRow())
        text = self.query.text().strip().casefold()
        selected = self.filter.currentData()
        def matches(n):
            if selected == "庄方宜的经历":
                return n.kind in ("experience", "episode")
            if selected == "未完事项":
                return n.kind == "topic" and n.active
            if selected == "待跟进":
                return (n.id in self.follow and not self.follow[n.id][2]
                        and self.follow[n.id][1] + 5*86400 > time.time())
            return selected in ("全部", state(n))
        self.rows = [n for n in self.items if matches(n) and
                     text in " ".join((wording(n, self.contact.name), n.cues, KINDS[n.kind], ORIGINS[n.origin])).casefold()]
        self.list.blockSignals(True)
        self.list.clear()
        for i, n in enumerate(self.rows):
            preview = " ".join(wording(n, self.contact.name).split())
            item = QListWidgetItem(f"{state(n)}  ·  {KINDS[n.kind]}    {preview}")
            self.list.addItem(item)
            if previous and n.id == previous.id:
                index = i
        self.list.setCurrentRow(min(index, len(self.rows)-1))
        self.list.blockSignals(False)
        self.totals.setText(f"有效 {sum(n.active for n in self.items)}    ·    "
                            f"待核对 {sum(n.state == 'pending' for n in self.items)}")
        self.select()

    def select(self):
        n = self.current()
        self.approve.setVisible(bool(n and n.state == "pending"))
        self.finish.setVisible(bool(n and n.kind == "topic" and n.active))
        self.evidence.setVisible(bool(n and n.sources))
        self.edit.setEnabled(bool(n))
        self.forget.setEnabled(bool(n))
        if not n:
            self.title.setText("没有匹配的条目" if self.items else "暂无记忆")
            self.meta.setText("")
            self.body.setPlainText("")
            self.help.setText("可以更换筛选条件或搜索词。" if self.items else "启用后，可以直接告诉角色「记住，……」。")
            return
        self.title.setText(f"{KINDS[n.kind]}  ·  {ORIGINS[n.origin]}" + ("  ·  已编辑" if n.edited else ""))
        self.meta.setText(stamp(n.created) + ("  至  " + stamp(n.expires) if n.expires else "  ·  长期"))
        if n.id in self.follow:
            subject, due, used = self.follow[n.id]
            status = ("已在成功回合提供线索" if used else "已过跟进期" if due + 5*86400 <= time.time() else
                      "插件已停用" if FOLLOWUP not in self.app.available else "最早 " + stamp(due) + " 在闲聊时提起")
            self.meta.setText(self.meta.text() + f"\n{subject} · {status}")
        self.body.setPlainText(wording(n, self.contact.name))
        self.help.setText("待核对。编辑只修改本地内容，点击「确认使用」后才能用于回复。" if n.state == "pending"
                          else "条目已过期，不会召回。编辑并保存后可转为长期记忆。" if not n.active
                          else "关联词    " + n.cues if n.cues else "启用记忆时，只有相关问题才会引用这条内容。")

    def change(self, action, value="", *, note=None):
        n = note or self.current()
        if n:
            try:
                self.book.review(n.id, action, value)
                self.win.notify({"approve": "已确认这条记忆。", "forget": "已从记忆中移除，原聊天记录仍保留。",
                                 "finish": "已结束事项，停止召回和跟进。",
                                 "edit": "已保存本地修改。"}[action])
            except ERRORS:
                self.win.notify("未能保存。请检查条目是否仍有效，内容需在 400 字以内且不含敏感凭据。")
            self.refresh(force=True)

    def finish_topic(self):
        n = self.current()
        if n and n.kind == "topic" and self.ask("结束事项", "结束这条事项并停止跟进？原始聊天记录保留。"):
            self.change("finish", note=n)

    def edit_note(self):
        n = self.current()
        if n:
            original = wording(n, self.contact.name, editing=True)
            value, ok = QInputDialog.getMultiLineText(
                self.win, "编辑记忆", "保存为长期记忆。待核对条目仍需确认。原会话保持不变。", original)
            if ok and value.strip() != original:
                self.change("edit", edited_text(n, self.contact.name, value), note=n)

    def forget_note(self):
        n = self.current()
        if n and self.ask("忘记这条内容", "移除这条记忆和同一原话生成的其他自动摘要。"
                          "原聊天记录和旧库保留，最近聊天仍可作为短期上下文。是否继续？"):
            self.change("forget", note=n)

    def show_evidence(self):
        n = self.current()
        if not n or not n.sources:
            return
        try:
            rows = self.book.history(sources=n.sources)
        except ERRORS:
            rows = []
        if not rows:
            self.win.notify("原话已不可用，或主会话记忆已暂停。")
            return
        dialog = QDialog(self.win)
        dialog.setWindowTitle("记忆来源 · 主会话")
        dialog.resize(660, 460)
        body = layout(dialog, margins=(20, 20, 20, 20), gap=12)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setPlainText("\n\n".join(
            f"{stamp(t.created)}\n{self.contact.name or '对方'}　{t.question}\n已送达回复　{t.answer}" for t in rows))
        body.addWidget(view)
        actions(body, action("关闭", dialog.accept))
        dialog.exec()
        dialog.deleteLater()
