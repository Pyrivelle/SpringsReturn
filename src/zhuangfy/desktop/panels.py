"""Shared building blocks for the console pages."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QBoxLayout, QFrame, QLabel, QScrollArea, QWidget

from .widgets import button, layout


def caption(text="", kind="", *, wrap=False):
    value = QLabel()
    value.setTextFormat(Qt.PlainText)
    value.setText(text)
    value.setWordWrap(wrap)
    value.setObjectName(kind)
    return value


def action(text, callback, *, primary=False):
    return button(text, callback, kind="primary" if primary else "action", height=37)


def actions(parent, *items):
    row = layout(None, row=True, gap=12)
    for item in items:
        row.addWidget(item)
    if items and isinstance(items[-1], QLabel):
        row.setStretch(len(items) - 1, 1)
    else:
        row.addStretch()
    parent.addLayout(row)
    return row


def page(title, subtitle=""):
    wrapper = QScrollArea()
    wrapper.setWidgetResizable(True)
    wrapper.setFrameShape(QFrame.NoFrame)
    body = QWidget()
    body.setObjectName("content")
    stack = layout(body, margins=(36, 28, 36, 34), gap=18)
    stack.addWidget(caption(title, "pageTitle"))
    if subtitle:
        stack.addWidget(caption(subtitle, "muted", wrap=True))
    wrapper.setWidget(body)
    return wrapper, stack


def card(title, description="", kind="card"):
    block = QFrame()
    block.setObjectName(kind)
    stack = layout(block, margins=(22, 20, 22, 20), gap=13)
    stack.addWidget(caption(title, "cardTitle"))
    if description:
        stack.addWidget(caption(description, "muted", wrap=True))
    return block, stack


def hint(text):
    return caption(text, "muted", wrap=True)


def select(widget, prop, value):
    if widget.property(prop) != value:
        widget.setProperty(prop, value)
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()


class Columns(QWidget):
    """Two related controls stay side by side on desktop and stack on narrow screens."""

    def __init__(self, first, second, *, ratio=(1, 1), threshold=975):
        super().__init__()
        self.threshold, self.ratio = threshold, ratio
        self.row = layout(self, gap=18)
        self.row.addWidget(first)
        self.row.addWidget(second)
        self.wide = False

    def resizeEvent(self, event):
        super().resizeEvent(event)
        wide = event.size().width() >= self.threshold
        if wide != self.wide:
            self.wide = wide
            self.row.setDirection(QBoxLayout.LeftToRight if wide else QBoxLayout.TopToBottom)
            for index, value in enumerate(self.ratio):
                self.row.setStretch(index, value if wide else 0)
                self.row.setAlignment(self.row.itemAt(index).widget(), Qt.AlignTop)
