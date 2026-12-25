"""Bounded provider receipts for the chat timeline and the local-day breakdown."""
from __future__ import annotations

from datetime import date, timedelta
from html import escape

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QDialog, QFrame, QHeaderView, QTableWidget, QTableWidgetItem

from ..core.usage import CHANNELS, STAGES, DailyUsage, UsageSummary
from .panels import action, actions, caption, hint
from .widgets import layout


def _percent(rate: float | None) -> str:
    if rate is None:
        return "—"
    number = f"{rate:.1%}"
    if 0 < rate < 1:
        if number == "0.0%":
            return "<0.1%"
        if number == "100.0%":
            return ">99.9%"
        if rate < .01 or rate > .99:
            return f"{rate:.2%}"
    return number


def call_label(call) -> str:
    return f"{STAGES[call.stage]} · {CHANNELS[call.provider]}"


def usage_html(turn) -> str:
    def count(value):
        return "未提供" if value is None else f'<b style="color:#374963">{value:,}</b>'

    def line(label, usage, *, detail=False):
        margin = 3 if detail else 8
        style = f'style="color:#5c6e89;font-size:13px;margin-top:{margin}px;margin-bottom:3px"'
        if not usage.reported:
            return f'<p {style}>{label}未提供</p>'
        rate = escape(_percent(usage.cache_hit_rate))
        percent = f'<b style="color:#435eb4">{rate}</b>' if usage.cache_hit_rate is not None else rate
        metrics = (f"输入&nbsp;{count(usage.input_tokens)}", f"输出&nbsp;{count(usage.output_tokens)}",
                   f"缓存命中&nbsp;{count(usage.cached_tokens)}", f"命中率&nbsp;{percent}",
                   f"缓存写入&nbsp;{count(usage.cache_write_tokens)}")
        values = ' &nbsp;·&nbsp; '.join(metrics)
        return f'<p {style}>{label}&nbsp;&nbsp;&nbsp;{values}</p>'

    if not turn.usage.reported and turn.state == "working":
        return ""
    label = "Token 用量（部分统计）" if turn.usage.partial else "Token 用量"
    parts = [line(label, turn.usage)]
    if len(turn.calls) > 1:
        for call in turn.calls:
            parts.append(line(f"<b>{escape(call_label(call))}</b>　", call.usage, detail=True))
    return "".join(parts)


def _amount(summary: UsageSummary, name: str) -> str:
    known = summary.coverage.get(name, 0)
    if not known:
        return "—"
    return f"{getattr(summary, name):,}" + ("*" if known < summary.count else "")


def _values(summary: UsageSummary) -> tuple[str, ...]:
    return (*(_amount(summary, field) for field in ("inputs", "outputs", "reads", "writes")),
            _percent(summary.rate))


def _overview(report: DailyUsage) -> str:
    values = _values(report.total)
    return "    ·    ".join(f"{name} {value}" for name, value in zip(
        ("输入", "输出", "缓存命中", "缓存写入", "命中率"), values))


_NOTE = ("— 表示未提供，* 表示仅部分已知。命中率按同时提供命中量与输入量的记录加权。"
         "缓存命中和写入已包含在输入中。")


class UsageBar(QFrame):
    def __init__(self, open_details):
        super().__init__()
        self.setObjectName("usageBar")
        self.setStyleSheet("QFrame#usageBar {background:#eff3fc; border-radius:9px;}")
        row = layout(self, row=True, margins=(14, 9, 12, 9), gap=12)
        stack = layout(None, gap=4)
        self.title = caption("")
        self.title.setStyleSheet("color:#263d76; font-weight:600;")
        self.totals = hint("")
        self.totals.setStyleSheet("color:#42567a; font-size:13px;")
        self.totals.setToolTip(_NOTE)
        stack.addWidget(self.title)
        stack.addWidget(self.totals)
        row.addLayout(stack, 1)
        self.details = action("用量明细", open_details)
        row.addWidget(self.details)

    def show_day(self, report: DailyUsage, filtered: bool):
        scope = "当前筛选" if filtered else "全部会话"
        self.title.setText(f"今日用量   ·   {scope}   ·   {report.reported_turns:,} / {report.turns:,} 轮有记录")
        self.totals.setText(_overview(report) if report.turns else "今天还没有符合条件的对话")


class UsageDialog(QDialog):
    def __init__(self, parent, store, filters):
        super().__init__(parent)
        self.setObjectName("usageDialog")
        self.store, self.filters, self.day = store, filters, date.today()
        self.setWindowTitle("聊天流 · 每日用量")
        self.resize(920, 445)
        stack = layout(self, margins=(22, 18, 22, 18), gap=12)
        self.title = caption("", "cardTitle")
        self.next = action("后一天", lambda: self.shift(1))
        row = actions(stack, self.title, action("前一天", lambda: self.shift(-1)),
                      self.next, action("今天", lambda: self.shift(0)))
        row.setStretch(0, 1)
        self.summary = hint("")
        stack.addWidget(self.summary)
        self.table = QTableWidget(0, 8)
        table = self.table
        table.setObjectName("usageStages")
        table.setWordWrap(False)
        table.setHorizontalHeaderLabels(("阶段", "供应商", "有用量 / 总数", "输入", "输出", "缓存命中", "缓存写入", "命中率"))
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(38)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setShowGrid(False)
        table.setAlternatingRowColors(True)
        head = table.horizontalHeader()
        head.setMinimumSectionSize(81)
        head.setSectionResizeMode(QHeaderView.ResizeToContents)
        head.setSectionResizeMode(1, QHeaderView.Stretch)
        stack.addWidget(table, 1)
        stack.addWidget(hint("按本地收到消息的日期和聊天流筛选条件统计，含旁听、识图和工具续答，不含后台整理。"
                             "新记录按模型调用计数，未分阶段的历史记录按轮计数。\n" + _NOTE))
        actions(stack, hint(""), action("关闭", self.accept)).setStretch(0, 1)
        self.shift(0)

    def shift(self, step: int):
        self.day = self.day + timedelta(days=step) if step else date.today()
        self.next.setEnabled(self.day < date.today())
        report = self.store.daily_usage(self.day, **self.filters)
        self.title.setText(f"{self.day:%Y-%m-%d}    ·    {report.reported_turns:,} / {report.turns:,} 轮有记录")
        self.summary.setText(_overview(report) if report.turns else "当天没有符合条件的对话")
        self.table.setRowCount(0)
        for stage in (*STAGES, ""):
            for (key, provider), item in sorted(report.stages.items()):
                if key != stage:
                    continue
                row = self.table.rowCount()
                self.table.insertRow(row)
                data = (STAGES.get(stage, "未分阶段"), CHANNELS[provider],
                        f"{item.reported:,} / {item.count:,}", *_values(item))
                for col, value in enumerate(data):
                    cell = QTableWidgetItem(value)
                    cell.setToolTip(value)
                    if col >= 2:
                        cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                    self.table.setItem(row, col, cell)
