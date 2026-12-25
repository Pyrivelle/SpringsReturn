"""One read-only timeline for desktop, speech and authenticated QQ receipts."""
from __future__ import annotations

from datetime import date, datetime
from html import escape
import re
import sqlite3

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QLineEdit, QTextBrowser

from ..observability.activity_log import reply_failure
from ..observability.group_activity import Journal

from .panels import action, actions, card, hint, page
from .preferences import combo
from .token_usage import UsageBar, UsageDialog, call_label, usage_html
from .widgets import layout
from .web_links import answer_html, open_citation

STATES = {"working": "正在生成", "sending": "等待投递确认", "delivered": "已送达",
          "cancelled": "已取消", "failed": "未完成", "uncertain": "部分或全部未确认"}


def _html(text):
    return escape(text).replace("\n", "<br>")


def _observation(turn, record, preview, expanded, quiet):
    if not record:
        return ('<p style="color:#66758b">没有这轮的查看明细，无法核对所看消息和未发言原因。</p>'
                if quiet else "")
    parts = []
    if quiet:
        label = "模型反馈" if record.result == "quiet" and record.action else "处理结果"
        parts.append(f'<p style="margin-top:6px"><b>{label}</b>　{_html(record.feedback())}</p>')
    toggle = ""
    if preview and re.fullmatch(r"[a-f0-9]{32}", turn.id):
        label = "收起消息" if expanded else f"展开本轮 {len(preview)} 条消息"
        toggle = f'　<a href="sr-view:{turn.id}" style="color:#435eb4">{label}</a>'
    parts.append(f'<p style="color:#556889;font-size:13px">{_html(record.describe(compact=quiet))}{toggle}</p>')
    if expanded and preview:
        parts.append('<p style="color:#66758b;font-size:12px">按请求顺序显示，时间为接收时间。'
                     '每条最多预览 180 字，部分信息隐藏。仅当前 QQ 连接可看，最长 2 小时、最近 96 轮。</p>')
    if not preview and quiet and record.position:
        parts.append('<p style="color:#66758b;font-size:12px">临时消息预览已不可用，原文未写入行为记录。</p>')
    for line in preview:
        tags = []
        if line.row == record.position:
            tags.append("触发")
        if line.row in record.focus:
            tags.append("模型关注")
        if line.row == record.photo_row:
            tags.append("附图")
        if not expanded and not (quiet and tags):
            continue
        if line.reference:
            tags.append(line.reference)
        info = " · ".join(tags)
        badge = f'<b style="color:#435eb4">　〔{_html(info)}〕</b>' if info else ""
        body = line.text if expanded or len(line.text) <= 58 else line.text[:58] + "…"
        parts.append(f'<p style="margin-top:3px;margin-bottom:3px"><span style="color:#64748b">'
                     f'#{line.row}　{_html(line.at)}　{_html(line.author)}</span>{badge}　{_html(body)}</p>')
    return "".join(parts)


def entry(turn, name, primary, trace=None, decision=None, preview=(), expanded=False, group_label=""):
    stamp = datetime.fromtimestamp(turn.created).strftime("%Y-%m-%d   %H:%M:%S")
    origin = "语音" if turn.source == "voice" else "桌面"
    if turn.source == "qq":
        origin = "QQ 群聊" if turn.scope == "group" else "QQ 私聊"
    if turn.room == primary:
        origin += " · 主会话"
    elif turn.source == "qq":
        # An opaque per-conversation tag distinguishes equally named senders.
        origin += " · " + (group_label if group_label and turn.scope == "group" else turn.room[:6])
        name = "庄方宜"
    else:
        origin += " · 本地对话"
    quiet = turn.scope == "group" and turn.state == "cancelled" and not turn.text
    earlier = turn.scope == "group" and turn.state == "delivered" and not turn.text
    status = "已查看，未发言" if quiet else STATES.get(turn.state, "未知")
    if quiet and decision:
        status = ({"watch": "未发言 · 继续听", "stop": "未发言 · 结束关注", "wait": "未发言 · 等补充"}
                  .get(decision.action, status) if decision.result == "quiet" else "未发言 · 系统处理")
    details = [status]
    if turn.scope == "private_shared_v1":
        details.append("参考了共同群聊")
    if earlier:
        details.append("参与话题 · 承接群聊前文")
    if turn.state == "failed" and (reason := reply_failure(turn.id)):
        details.append(reason)
    if turn.copy_state:
        details.append({"sending": "同步中", "delivered": "QQ 副本已送达",
                        "uncertain": "QQ 副本未确认"}[turn.copy_state])
    if turn.state == "uncertain" and turn.total:
        details.append(f"已确认 {turn.confirmed}/{turn.total} 段")
    if turn.model:
        details.append(turn.model[:62])
    if len(turn.calls) == 1:
        details.append(call_label(turn.calls[0]))
    if turn.skill:
        details.append("角色资料不可用" if turn.skill == "unavailable" else "Skill · " + turn.skill + ".md")
    if turn.web.label:
        details.append(turn.web.label)
    if trace and turn.room == primary:
        details.append(f"记忆召回 {trace['injected']} 条")
        if trace.get("followup") and turn.state == "delivered":
            details.append("提供了未完事项线索")
        if trace["searched"]:
            details.append(f"主动检索 {trace['searched']} 次，命中 {trace['hits']} 条")
        details.append(f"{trace['method']} {trace['elapsed_ms']} ms")
    lookup = (f'<p style="color:#566889"><b>搜索词</b>　{_html(" / ".join(turn.web.queries))}</p>'
              if turn.web.queries else "")
    response = (f'<p style="margin-top:8px"><b>{_html(name)}</b>　{answer_html(turn.answer, turn.web)}</p>'
                if turn.answer else "")
    question = "" if quiet or earlier else f'<p><b>收到</b>　{_html(turn.text)}</p>'
    activity = _observation(turn, decision, preview, expanded, quiet) if turn.scope == "group" else ""
    return (f'<p style="color:#5269c8;margin-top:12px"><b>{_html(origin)}</b>　'
            f'<span style="color:#66758b">{stamp}　{_html("  ·  ".join(details))}</span></p>'
            f'{question}{lookup}{response}{activity}{usage_html(turn)}'
            '<hr style="background-color:#e1e7f0" />')


class StreamPage:
    def __init__(self, console):
        self.console = console
        self.win = console.window
        self.limit = 40
        self.expanded = ""
        self.preview_ids = set()
        self.citation_urls = set()
        self.view, column = page("聊天流", "查看对话与模型用量。筛选同时更新今日统计，后台记忆整理另计。")
        box, stack = card("近期对话")
        self.source = combo([("所有入口", ""), ("桌面文字", "desktop"),
                             ("语音输入", "voice"), ("QQ", "qq"), ("QQ 群聊", "qq_group"),
                             ("QQ 私聊", "qq_private")], "")
        self.rooms = combo([("全部会话", "")], "")
        self.query = QLineEdit()
        self.query.setPlaceholderText("搜索提问或回复…")
        self.query.setMaxLength(120)
        self.query.setClearButtonEnabled(True)
        row = layout(None, row=True, gap=10)
        row.addWidget(self.source)
        row.addWidget(self.rooms)
        row.addWidget(self.query, 1)
        stack.addLayout(row)
        self.day = None
        self.usage = UsageBar(self.open_usage)
        stack.addWidget(self.usage)
        self.body = QTextBrowser()
        self.body.setMinimumHeight(300)
        self.body.setOpenLinks(False)
        self.body.setOpenExternalLinks(False)
        self.body.anchorClicked.connect(self.toggle)
        self.body.setStyleSheet("QTextBrowser {background:#fbfcfe; color:#263247; border:1px solid #e1e7f0;"
                                "border-radius:9px; padding:12px; font-size:14px;}")
        self.body.setPlaceholderText("暂无记录。开始对话后，在这里查看收到的消息与回复。")
        stack.addWidget(self.body, 1)
        self.older = action("加载更早的记录", self.more)
        self.info = hint("")
        actions(stack, self.older, action("群聊行为与回放", self.open_lab),
                action("回到聊天  →", self.go_chat), self.info)
        column.addWidget(box, 1)
        self.timer = QTimer(self.view, singleShot=True, interval=180)
        self.timer.timeout.connect(self.refresh)
        self.expiry = QTimer(self.view, interval=60000)
        self.expiry.timeout.connect(self.expire_previews)
        self.expiry.start()
        for signal in (self.query.textChanged, self.rooms.currentIndexChanged, self.source.currentIndexChanged):
            signal.connect(self.filter)

    def expire_previews(self):
        if self.console.current == "stream" and (self.preview_ids or self.day != date.today()):
            self.refresh()

    def filters(self):
        return dict(room=self.rooms.currentData(), source=self.source.currentData(),
                    query=self.query.text().strip())

    def open_usage(self):
        dialog = UsageDialog(self.win, self.win.store, self.filters())
        dialog.exec()
        dialog.deleteLater()
        self.refresh()

    def toggle(self, url):
        if url.scheme() == "https":
            open_citation(url, self.citation_urls)
            return
        key = url.path()
        if url.scheme() == "sr-view" and key in self.preview_ids:
            self.expanded = "" if key == self.expanded else key
            self.refresh()

    def open_lab(self):
        from .group_lab import GroupLab
        panel = GroupLab(self.win, self.win.store, self.win.worker.app.active_groups.copy(),
                         self.win.worker.app.group_views)
        panel.exec()
        panel.deleteLater()
        self.refresh()

    def go_chat(self):
        room = self.rooms.currentData()
        if room and (room == self.win.primary or self.win.store.is_local(room)):
            self.win.switch(room)
        self.console.open("chat")

    def filter(self):
        self.expanded = ""
        self.limit = 40
        self.body.verticalScrollBar().setValue(0)
        self.timer.start()

    def changed(self):
        if self.console.current == "stream":
            self.timer.start()

    def more(self):
        self.limit += 40
        self.refresh()

    def refresh(self):
        self.timer.stop()
        chosen = self.rooms.currentData()
        self.rooms.blockSignals(True)
        self.rooms.clear()
        self.rooms.addItem("全部会话", "")
        self.rooms.addItem("主人会话" if self.win.owner else "默认会话", self.win.primary)
        for room in self.win.store.rooms():
            self.rooms.addItem(room.title[:18], room.id)
        self.rooms.setCurrentIndex(max(0, self.rooms.findData(chosen)))
        self.rooms.blockSignals(False)
        filters = self.filters()
        self.day = date.today()
        turns = self.win.store.stream(**filters, limit=self.limit + 1)
        self.usage.show_day(self.win.store.daily_usage(self.day, **filters), any(filters.values()))
        self.older.setEnabled(len(turns) > self.limit)
        bar = self.body.verticalScrollBar()
        position = bar.value()
        book = self.win.worker.app.extensions.book
        try:
            traces = book.traces([t.id for t in turns[:self.limit] if t.room == self.win.primary]) if book else {}
        except (OSError, sqlite3.Error, ValueError):
            traces = {}
        try:
            records = Journal(self.win.store.path).read([t.id for t in turns[:self.limit] if t.scope == "group"])
            decisions = {key: (scope, record) for _, scope, key, record in records}
        except (OSError, sqlite3.Error, ValueError):
            decisions = {}
        self.preview_ids.clear()
        self.citation_urls = {url for t in turns[:self.limit] for url, _ in t.web.citations}
        blocks = []
        labels = {g.profile_scope: "尾号 " + str(n)[-4:] for n, g in self.win.worker.app.active_groups.copy().items()
                  if g.profile_scope}
        for t in turns[:self.limit]:
            scope, decision = decisions.get(t.id, ("", None))
            preview = self.win.worker.app.group_views.get(scope, t.id) if scope else ()
            if preview:
                self.preview_ids.add(t.id)
            blocks.append(entry(t, self.win.role, self.win.primary, traces.get(t.id), decision, preview,
                                t.id == self.expanded, labels.get(scope, "")))
        self.body.setHtml("".join(blocks))
        bar.setValue(position)
        self.info.setText(f"显示 {min(len(turns), self.limit)} 轮    ·    最新消息在上方")
