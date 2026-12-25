"""Small Qt controls shared by the desktop conversation and preferences."""
from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QSize, Qt, Signal, QRectF
from PySide6.QtGui import QColor, QFontMetrics, QIcon, QPainter, QPainterPath, QPixmap, QImage, QTextOption
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QSizePolicy, QVBoxLayout,
    QTextBrowser, QWidget,
)

from ..paths import Paths
from .web_links import answer_html, open_citation

INK = "#263247"
PINE = "#4259B6"
GRAY = "#66758B"
MINT = "#EEF2FA"
LIGHT = "#657797"

_PATHS = {
    "add": "M5 12h14M12 5v14",
    "chat": "M5 4h14a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-8l-6 4v-4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM8 9h8M8 13h5",
    "link": "M10 13a4.5 4.5 0 0 0 6.4 0l3.2-3.2a4.5 4.5 0 0 0-6.4-6.4L11.6 5M14 11a4.5 4.5 0 0 0-6.4 0L4.4 14.2a4.5 4.5 0 0 0 6.4 6.4l1.6-1.6",
    "user": "M16 8a4 4 0 1 1-8 0a4 4 0 0 1 8 0ZM4 21a8 7 0 0 1 16 0",
    "record": "M9 5a3 3 0 0 1 6 0v7a3 3 0 0 1-6 0ZM5 11v1a7 7 0 0 0 14 0v-1M12 19v3",
    "wave": "M3 10v4M7.5 6v12M12 3v18M16.5 7v10M21 10v4",
    "volume": "M3 9h4l5-5v16l-5-5H3ZM16 8a5 5 0 0 1 0 8M18.5 4.5a10 10 0 0 1 0 15",
    "mute": "M3 9h4l5-5v16l-5-5H3ZM16 10l5 5M21 10l-5 5",
    "sliders": "M3 6h3m4 0h11M3 12h11m4 0h3M3 18h5m4 0h9M10 6a2 2 0 1 1-4 0a2 2 0 1 1 4 0M18 12a2 2 0 1 1-4 0a2 2 0 1 1 4 0M12 18a2 2 0 1 1-4 0a2 2 0 1 1 4 0",
    "photo": "M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2ZM3 17l6-6 7 8M13 15l3-3 5 5M17 8a1.5 1.5 0 1 1-3 0a1.5 1.5 0 0 1 3 0",
    "send": "M12 20V4M5 11l7-7 7 7",
    "stop": "M6 5h12a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1Z",
    "close": "M6 6l12 12M18 6 6 18",
    "clear": "M3 6h18M6 6l1 14c0 1 9 1 10 0l1-14M9 6V3h6v3M10 10v7M14 10v7",
    "desktop": "M4 4h16a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1ZM8 20h8M12 16v4",
    "power": "M12 2v10M6 5a9 9 0 1 0 12 0",
    "copy": "M10 8h9a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-9a2 2 0 0 1-2-2v-9a2 2 0 0 1 2-2ZM4 16a2 2 0 0 1-1-2V5a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2",
    "retry": "M3 4v6h6M3 10a9 9 0 1 1 2 8",
    "soundfile": "M9 17V5l12-2v12M9 17a3 3 0 1 1-6 0a3 3 0 0 1 6 0M21 15a3 3 0 1 1-6 0a3 3 0 0 1 6 0",
    "down": "M6 9l6 6 6-6",
    "up": "M6 15l6-6 6 6",
    "leaf": "M4 17C1 7 14 7 20 2C23 13 15 22 6 18M3 22Q9 14 16 10",
}


@lru_cache(maxsize=100)
def icon(name: str, color: str = GRAY, size: int = 18):
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
           f'<path d="{_PATHS[name]}" stroke="{color}" stroke-width="1.7" '
           'fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>')
    result = QPixmap(size * 2, size * 2)
    result.fill(Qt.transparent)
    with QPainter(result) as painter:
        QSvgRenderer(svg.encode()).render(painter)
    result.setDevicePixelRatio(2)
    return QIcon(result)


@lru_cache(maxsize=12)
def avatar(size: int) -> QPixmap:
    source = QPixmap(str(Paths.current().resources_root / "images" / "zhuangfy.png"))
    out = QPixmap(size * 2, size * 2)
    out.fill(Qt.transparent)
    with QPainter(out) as painter:
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        clip = QPainterPath()
        clip.addEllipse(QRectF(out.rect()))
        painter.setClipPath(clip)
        painter.fillRect(out.rect(), QColor("#DCE4EF"))
        if not source.isNull():
            painter.drawPixmap(out.rect(), source)
    out.setDevicePixelRatio(2)
    return out


def label(text: str = "", *, color: str = INK, size: int = 14, weight: int = 400,
          wrap: bool = False) -> QLabel:
    item = QLabel()
    item.setTextFormat(Qt.PlainText)
    item.setText(text)
    item.setWordWrap(wrap)
    item.setStyleSheet(f"color:{color};font-size:{size}px;font-weight:{weight};background:transparent;")
    return item


def pict(pixmap: QPixmap) -> QLabel:
    item = QLabel()
    item.setPixmap(pixmap)
    item.setFixedSize(pixmap.deviceIndependentSize().toSize())
    return item


def button(text: str, fn, *, tip: str = "", name: str = "", kind: str = "tool",
           color: str = GRAY, size: int = 18, height: int = 34) -> QPushButton:
    item = QPushButton(text)
    item.setObjectName(kind)
    item.setFixedHeight(height)
    item.setCursor(Qt.PointingHandCursor)
    item.setToolTip(tip or text)
    item.setAccessibleName(tip or text)
    item.setAutoDefault(False)
    if not text:
        item.setFixedWidth(height)
    if name:
        item.setIcon(icon(name, color, size))
        item.setIconSize(QSize(size, size))
    if fn is not None:
        item.clicked.connect(fn)
    return item


def layout(parent: QWidget | None, *, row: bool = False, margins=(0, 0, 0, 0), gap=0):
    box = QHBoxLayout(parent) if row else QVBoxLayout(parent)
    box.setContentsMargins(*margins)
    box.setSpacing(gap)
    return box


class Editor(QPlainTextEdit):
    send = Signal()
    picture = Signal(object)
    file = Signal(str)

    def __init__(self):
        super().__init__()
        self.composing = False
        self.setObjectName("editor")
        self.setPlaceholderText("输入消息…")
        self.setFrameShape(QFrame.NoFrame)
        self.setAcceptDrops(True)
        self.setTabChangesFocus(True)
        self.document().setDocumentMargin(1)
        self.document().documentLayout().documentSizeChanged.connect(self.resize_editor)
        self.resize_editor()

    def resize_editor(self, *_):
        self.setFixedHeight(max(50, min(136, self.blockCount() * self.fontMetrics().lineSpacing() + 14)))

    def inputMethodEvent(self, event):
        self.composing = bool(event.preeditString())
        super().inputMethodEvent(event)

    def keyPressEvent(self, event):
        if (event.key() in (Qt.Key_Return, Qt.Key_Enter) and not self.composing
                and not event.modifiers() & Qt.ShiftModifier):
            if not event.isAutoRepeat():
                self.send.emit()
            return
        super().keyPressEvent(event)

    def canInsertFromMimeData(self, source):
        return source.hasImage() or source.hasUrls() or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source):
        urls = source.urls()
        if len(urls) == 1 and urls[0].isLocalFile():
            self.file.emit(urls[0].toLocalFile())
        elif source.hasImage():
            self.picture.emit(QImage(source.imageData()))
        else:
            super().insertFromMimeData(source)


class MessageText(QTextBrowser):
    def wheelEvent(self, event):
        event.ignore()


class Bubble(QFrame):
    """Height follows the actual wrapped text, including long unbroken words."""

    def __init__(self, text: str, mine: bool, image: bytes | None = None, *, web=None):
        super().__init__()
        self.setObjectName("mine" if mine else "answer")
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.words = self.photo = None
        self.text = text
        self.extra = 0 if mine else 2
        body = layout(self, margins=(16, 12, 16, 12), gap=7)
        if image:
            pix = QPixmap()
            if pix.loadFromData(image, "JPEG"):
                self.photo = pict(pix.scaled(230, 174, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                body.addWidget(self.photo)
        if text:
            words = self.words = MessageText()
            words.setReadOnly(True)
            words.setFrameShape(QFrame.NoFrame)
            words.setStyleSheet("background:transparent;border:0;padding:0;font-size:15px;")
            words.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            words.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            words.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
            words.document().setDocumentMargin(0)
            words.setOpenLinks(False)
            words.setOpenExternalLinks(False)
            if not mine and web and web.citations:
                words.setHtml(answer_html(text, web))
                words.anchorClicked.connect(lambda url: open_citation(url, (u for u, _ in web.citations)))
            else:
                words.setPlainText(text)
            body.addWidget(words)

    def fit(self, maximum: int):
        width = self.photo.width() if self.photo else 0
        height = self.photo.height() if self.photo else 0
        if self.words:
            self.words.ensurePolished()
            metrics = QFontMetrics(self.words.font())
            natural = max((metrics.horizontalAdvance(line) for line in self.text.splitlines()), default=1)
            width = max(width, min(maximum - 32 - self.extra, natural + 6))
            self.words.setFixedWidth(width)
            doc = self.words.document()
            doc.setTextWidth(width - 2)
            lines = int(doc.size().height() + 2)
            self.words.setFixedHeight(lines)
            height += lines + (7 if self.photo else 0)
        self.setFixedSize(width + 32 + self.extra, height + 24 + self.extra)
