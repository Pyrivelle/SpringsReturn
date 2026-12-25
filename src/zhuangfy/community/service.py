"""On-demand local adapter. No access to a QQ socket, private memory or providers."""
from __future__ import annotations

import time

from ..core.community import CommunityRequest, FEATURES, Hints
from ..core.text import sensitive
from ..core.embeddings import LocalEncoder
from . import selection, store


def thumbnail(raw):
    """Use the existing decoded input, never open a remote image or save original media."""
    if not raw or len(raw) > 2_500_000 or not raw.startswith(b"\xff\xd8"):
        return None
    from PySide6.QtCore import QBuffer, QIODevice, Qt
    from PySide6.QtGui import QImageReader
    source = QBuffer()
    source.setData(raw)
    source.open(QIODevice.ReadOnly)
    reader = QImageReader(source, b"JPEG")
    size = reader.size()
    if not size.isValid() or max(size.width(), size.height()) > 2048:
        return None
    if max(size.width(), size.height()) > 480:
        reader.setScaledSize(size.scaled(480, 480, Qt.KeepAspectRatio))
    image = reader.read()
    output = QBuffer()
    output.open(QIODevice.WriteOnly)
    if image.isNull() or not image.save(output, "JPEG", 86):
        return None
    data = bytes(output.data())
    return data if len(data) <= store.MAX_BYTES else None


class Service:
    def __init__(self):
        self.encoder = LocalEncoder()

    def handle(self, request: CommunityRequest):
        context = request.context
        feature = context.features
        if (not context.scope or not feature.intersection(FEATURES)
                or not {"planner", "profiles", "names"} <= feature):
            return
        if request.operation == "lookup":
            request.hints = self._lookup(request)
        elif request.operation == "learn":
            self._learn(request)
        elif (request.operation in ("resolve", "ack") and {"stickers", "images"} <= feature
              and request.key and any(request.key == key for key, *_ in request.hints.stickers)):
            with request.database() as db:
                store.prepare(db)
                if request.operation == "ack":
                    store.sent(db, context.scope, request.key, time.time())
                else:
                    request.media = store.image(db, context.scope, request.key, time.time())

    def _lookup(self, request):
        ctx = request.context
        now, scope, flags = time.time(), ctx.scope, ctx.features
        media = {"images", "stickers"} <= flags
        with request.database() as db:
            store.prepare(db)
            topics = store.entries(db, scope, "topic", now) if "topics" in flags else []
            jargon = store.entries(db, scope, "jargon", now) if "jargon" in flags else []
            stickers = (store.entries(db, scope, "sticker", now)
                        if media and store.available(db, scope, now) else [])
            valid = [r for r in ctx.lines if store.eligible(db, scope, (r,), now)]
        # Embed outside the write transaction. A final read checks for deletion during scoring.
        messages = [r.text for r in sorted(ctx.lines, key=lambda r: (r.row == ctx.focus, r.row),
                                           reverse=True) if r.text][:5]
        found = selection.topic_matches(topics, messages, self.encoder)
        terms = selection.visible_terms(jargon, messages)
        album = selection.album(stickers, messages, now)
        rows = tuple(r.row for r in valid if selection.safe_line(r))[-10:]
        receive = bool(media and ctx.sticker_row and any(r.row == ctx.sticker_row for r in valid))
        if found or terms or album:
            with request.database() as db:
                stamp = time.time()
                def current(kind, previous):
                    return not previous or previous == store.entries(db, scope, kind, stamp)
                if not current("topic", topics):
                    found = ()
                if not current("jargon", jargon):
                    terms = ()
                if not current("sticker", stickers) or not store.available(db, scope, stamp):
                    album = ()
        return Hints(found, terms, album, rows, receive)

    def _learn(self, request):
        ctx = request.context
        photo = None
        receive = (request.hints.receive and ctx.sticker_row and {"stickers", "images"} <= ctx.features)
        if receive and any(p.kind == "sticker" for p in request.proposals):
            photo = thumbnail(request.photo)
        with request.database() as db:
            store.prepare(db)
            now = time.time()
            for item in request.proposals[:5]:
                if item.kind == "sticker":
                    if (not photo or item.row != ctx.sticker_row or request.collected
                            or not store.safe_label(item.title, 12) or not store.safe_label(item.detail, 20)):
                        continue
                    line = next((r for r in ctx.lines if r.row == item.row), None)
                    if line and not sensitive(line.text):
                        request.collected = store.insert(db, ctx.scope, item.kind, item.title, item.detail,
                                                         (line,), now, jpeg=photo)
                    continue
                sources = selection.validate(ctx, item, request.hints.rows)
                if sources:
                    request.learned += store.insert(db, ctx.scope, item.kind, item.title, item.detail, sources, now)
