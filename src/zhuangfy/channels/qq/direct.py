"""One authenticated local SnowLuma connection for the direct desktop application."""
from __future__ import annotations

import asyncio
import base64
from collections import deque
from collections.abc import Callable
import json
from pathlib import Path
import sqlite3
import tempfile
import time
from uuid import uuid4

from ...application.background import local_io, run_blocking
from ...application.adapters import ActiveGroup, BridgeRequest
from ...application.direct import Address, Draft
from ...core.group import GroupTurn
from ...core.community import CommunityRequest, FEATURES, Hints
from ...core.delivery import voice_friendly
from ...core.transcript import DEFAULT_TURNS, room_key
from ...observability.group_activity import Journal, Record
from ...paths import Paths
from ...sdk import Status
from . import onebot
from .images import ImageReference, image_jpeg
from .onebot import Incoming, QqSettings
from .discussion import PHOTO_SECONDS, Destination, PhotoNote, destination, discussion, image_for, profile_query
from .discussion import public_window, review_scene
from .profile_evidence import explicit_statement, interaction, public_moment, review_frame, verify
from .profiles import GroupProfiles, Interaction, group_key, member_key
from .participation import Batch, GroupWindow, MAX_AGE, PACES, Snapshot
from . import participation, shared
from .reply_formatter import MAX_QQ_CHARS, format_qq_reply

RECONNECT_DELAY = 5.0
REVIEW_DELAY = 35.
REVIEW_GAP = 120.
REVIEWS_PER_HOUR = 4


class LoginMismatch(ValueError):
    pass


def _identifier(value) -> bool:
    return type(value) in (int, str) and bool(str(value).strip()) and len(str(value)) <= 96


def _account(value) -> int:
    if _identifier(value) and str(value).isascii() and str(value).isdecimal():
        return int(value)
    return 0


def admitted(event: dict, bot: int, settings: QqSettings) -> Incoming | None:
    """Bind sender and destination to the authenticated event, never to quoted text."""
    if not bot or _account(event.get("self_id")) != bot or not _identifier(event.get("message_id")):
        return None
    user = _account(event.get("user_id"))
    sender = event.get("sender", {})
    if not user or not isinstance(sender, dict) or _account(sender.get("user_id", user)) != user:
        return None
    if event.get("message_type") == "private":
        if event.get("group_id") or event.get("sub_type") not in (None, "", "friend", "other"):
            return None
    elif event.get("message_type") == "group":
        if (not _account(event.get("group_id")) or event.get("anonymous")
                or event.get("sub_type") in ("anonymous", "notice")):
            return None
    else:
        return None
    incoming = onebot.parse_message(event, bot, settings)
    if incoming and incoming.directed:
        return incoming
    if (incoming and incoming.kind == "group" and (incoming.plain or incoming.contextual)
            and (settings.group_mode(incoming.group_id) in PACES or settings.context_size(incoming.group_id))
            and event.get("sub_type") in (None, "", "normal")):
        # A reconnect can replay old messages. Do not join old conversations.
        sent = event.get("time")
        if sent is None or (type(sent) in (int, float) and -10 <= time.time() - sent <= MAX_AGE):
            return incoming
    return None


class Connection:
    """No actions, credentials or pending receipts survive a socket change."""

    def __init__(self, ws, app: BridgeRequest, settings: QqSettings, *,
                 notify: Callable[[str], None], limiter: onebot.ReplyLimiter, spacing: float = 1.2):
        self.ws, self.app, self.settings = ws, app, settings
        self.notify, self.limiter, self.spacing = notify, limiter, spacing
        self.bot = 0
        self._pending: dict[str, asyncio.Future] = {}
        self._early: deque[dict] = deque(maxlen=32)
        self._tasks: set[asyncio.Task] = set()
        self._send_lock = asyncio.Lock()
        self._next_send = 0.0
        self._groups = {}
        for gid in settings.allowed_group_ids:
            pace = PACES.get(settings.group_mode(gid))
            size = settings.context_size(gid)
            features = settings.features(gid)
            if pace or size or features:
                self._groups[gid] = GroupWindow(pace, size, features=features)
        self._wakes: dict[int, asyncio.Event] = {}
        self._at_batches: dict[int, Batch] = {}
        self._observing: dict[int, GroupTurn] = {}
        self._reviewing: set[int] = set()
        self._last_photo: dict[int, PhotoNote] = {}
        self._photo_expiry: dict[int, asyncio.TimerHandle] = {}
        self._profiles = GroupProfiles(self.app.store.path)
        self._journal = Journal(self.app.store.path)
        self._notes: deque[Interaction] = deque(maxlen=512)
        self._writer: asyncio.Task | None = None
        self._maintenance: asyncio.Task | None = None

    def idle(self) -> bool:
        return bool(self.bot and not (self._pending or self._early or self._observing or self._at_batches
                    or self._reviewing or self._send_lock.locked() or self._notes
                    or (self._writer and not self._writer.done())
                    or any(t is not self._maintenance and not t.done() for t in self._tasks)))

    def _note(self, entry: Interaction):
        self._notes.append(entry)
        if self._writer is None or self._writer.done():
            self._writer = asyncio.create_task(self._flush_notes())

    async def _flush_notes(self):
        while self._notes:
            entries = tuple(self._notes)
            self._notes.clear()
            try:
                await asyncio.to_thread(self._profiles.add, entries)
            except (OSError, sqlite3.Error, ValueError, RuntimeError):
                self.notify("群友画像写入失败，本批未记录")

    async def _forget(self, gid: int, uid: int):
        scope, member = group_key(self.bot, gid), member_key(self.bot, gid, uid)
        try:
            if self._writer:
                await asyncio.shield(self._writer)
            await asyncio.to_thread(self._profiles.clear, scope, member)
            if self.app.views:
                self.app.views.clear(scope)
            self.notify("已按群友请求清除本群个人画像")
        except (OSError, sqlite3.Error, ValueError, RuntimeError):
            self.notify("本群个人画像清除失败")

    async def _expire_profiles(self):
        # Each read/write also purges expired fields. Don't retain dormant
        # groups indefinitely when the connection has been idle for days.
        while self.bot:
            try:
                await asyncio.to_thread(self._profiles.purge)
            except (OSError, sqlite3.Error, ValueError, RuntimeError):
                self.notify("群友画像过期清理未完成，下次访问时重试")
            await asyncio.sleep(3600)

    def _schedule_review(self, gid: int, window: GroupWindow):
        if (not self.app.review_public or not window.pace or gid in self._reviewing or len(self._tasks) >= 46
                or not {"names", "profiles", "planner", "profile_topics", "profile_review"} <= window.features
                or not explicit_statement(window.recent_lines[-1])):
            return
        self._reviewing.add(gid)
        self._track(self._review(gid, window))

    async def _review(self, gid: int, window: GroupWindow):
        """Yield to normal viewing. No model-driven wakeup, transcript replay or send path."""
        try:
            await asyncio.sleep(REVIEW_DELAY)
            if not self.bot or window.addressed or gid in self._observing or window.pending:
                return
            now = time.monotonic()
            times = self.limiter.review_hours[gid]
            while times and now - times[0] >= 3600:
                times.popleft()
            if len(times) >= REVIEWS_PER_HOUR or (times and now - times[-1] < REVIEW_GAP):
                return
            pending = review_frame(window.recent_lines, now, window.reviewed_at)
            if not pending:
                return
            frame, rows = pending
            if self._writer:
                await asyncio.shield(self._writer)
            sources = tuple((line.member, line.received_at) for line in frame.lines)
            if not await asyncio.to_thread(self._profiles.current, self.bot, gid, sources):
                return
            if (not self.bot or window.addressed or gid in self._observing or window.pending
                    or any(frame.lines[i-1].at <= window.reviewed_at for i in rows)):
                return
            window.reviewed_at = max(frame.lines[i-1].at for i in rows)
            times.append(time.monotonic())
            self._remember_limits(gid)
            claims = await run_blocking(self.app.review_public, self.app.store, review_scene(frame, rows))
            facts = verify(frame, rows, claims, extended=True)
            count = 0
            if facts and self.bot:
                count = await asyncio.to_thread(self._profiles.apply, self.bot, gid, facts, features=window.features)
            self.notify(f"群友画像 · 补充整理 {len(rows)} 条自述，更新 {count} 项")
        except Exception as exc:
            self.notify(f"群友画像 · 补充整理跳过（{type(exc).__name__}）")
        finally:
            self._reviewing.discard(gid)

    async def action(self, name: str, params: dict, timeout: float = 15) -> dict:
        key = uuid4().hex
        future = self._pending[key] = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(timeout):
                await self.ws.send(json.dumps({"action": name, "params": params, "echo": key},
                                              ensure_ascii=False))
                result = await future
            data = result.get("data")
            if (result.get("status") != "ok" or type(result.get("retcode")) is not int
                    or result.get("retcode") != 0 or not isinstance(data, dict)):
                raise RuntimeError("OneBot 未确认操作")
            return data
        finally:
            self._pending.pop(key, None)

    def _group_status(self, gid: int):
        window = self._groups.get(gid)
        self.app.active_groups[gid] = ActiveGroup(
            self.settings.group_mode(gid), self.settings.context_size(gid),
            window.buffered if window else 0, self.settings.features(gid), group_key(self.bot, gid),
            window.attention_status if window else (0., 0),
            tuple(self.limiter.sent_hours.get(f"group:{gid}", ())), tuple(self.limiter.responses.get(gid, ())))

    def _schedule(self, event: dict, *, early: bool = False):
        try:
            incoming = admitted(event, self.bot, self.settings)
        except (ValueError, TypeError, OverflowError):
            return
        if not incoming or (early and not incoming.directed):
            return
        gid = incoming.group_id
        window = self._groups.get(gid)
        if (window and incoming.text in ("/forget_me", "/删除我的记忆", "/删除群画像")
                and "profiles" in window.features and not incoming.image_count):
            if len(self._tasks) < 48:
                self._track(self._forget(gid, incoming.user_id))
            return
        if not incoming.directed:
            if not window or (gid not in self._wakes and len(self._tasks) >= 48):
                return
            revision, serial = window.revision, window.serial
            ready = window.push(incoming, time.monotonic())
            if window.serial != serial and "profiles" in window.features:
                self._note(Interaction.received(self.bot, incoming))
                self._schedule_review(gid, window)
            if (gid in self._observing and (window.revision != revision
                    or (window.pending and window.pending.count >= 3))):
                self._observing[gid].cancelled.set()
            self._group_status(gid)
            if not ready:
                if not window.pending and gid in self._wakes:
                    self._wakes[gid].set()
                return
            if gid in self._wakes:
                self._wakes[gid].set()
                return
            wake = self._wakes[gid] = asyncio.Event()
            self._track(self._listen(gid, window, wake))
            return
        if len(self._tasks) >= 48:
            self.notify("QQ 队列已满，未处理新消息")
            return
        previous, frame = None, None
        if window:
            now = time.monotonic()
            if window.context_size:
                previous = window.context(incoming, now)
            if (window.features and not incoming.text.startswith("/")
                    and (not incoming.image or "images" in window.features)):
                frame = window.before(incoming, now)
            if not window.mention(incoming, now):
                return
            if "profiles" in window.features and not incoming.text.startswith("/"):
                self._note(Interaction.received(self.bot, incoming))
            if gid in self._observing:
                self._observing[gid].cancelled.set()
            self._group_status(gid)
            if gid in self._wakes:
                self._wakes[gid].set()
            if frame and window.planner and window.pace:
                # Multiple direct calls in the same small burst are one discussion.
                pending = self._at_batches.get(gid)
                if pending is None:
                    pending = self._at_batches[gid] = Batch(incoming, "at", now, now + participation.CALLED)
                    window.addressed += 1
                    self._track(self._mention(gid, window))
                else:
                    pending.count += 1
                pending.message = incoming
                pending.previous, pending.focus = frame.lines[:-1], frame.lines[-1]
                return
            window.addressed += 1
        self._track(self.handle(incoming, previous=previous, frame=frame))

    async def _mention(self, gid: int, window: GroupWindow):
        batch = self._at_batches[gid]
        await asyncio.sleep(max(0, batch.due - time.monotonic()))
        self._at_batches.pop(gid, None)
        if self.bot:
            await self.handle(batch.message, frame=window.snapshot(batch, time.monotonic()), merged=batch.count)

    async def _record(self, scope: str, turn_id: str, record: Record):
        try:
            await local_io(self._journal.save, scope, turn_id, record)
        except (OSError, sqlite3.Error, ValueError, TypeError):
            self.notify("本轮群聊行为记录不可用，聊天照常运行")

    def _track(self, coroutine):
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _remember_limits(self, gid: int):
        key = "qq.rate.v1." + room_key(self.bot, gid)
        times = self.limiter.snapshot(gid, now=time.monotonic(), wall=time.time())
        try:
            self.app.store.save_options(**{key: times})
        except sqlite3.Error:
            # Never invalidate an ACK because a secondary write failed.
            self.notify("群聊限频仅在本次连接中生效，本地保存失败")

    async def _listen(self, gid: int, window: GroupWindow, wake: asyncio.Event):
        """One pending window and at most one speculative model call per group."""
        try:
            while self.bot and window.pending:
                wake.clear()
                if window.attention and window.addressed:
                    # Keep bubbles arriving during an explicit reply until the host
                    # knows whether to follow the topic. No periodic wakeups.
                    await wake.wait()
                    continue
                delay = window.pending.due - time.monotonic()
                if delay > 0:
                    try:
                        await asyncio.wait_for(wake.wait(), timeout=delay)
                    except TimeoutError:
                        pass
                    continue
                due = window.pending
                batch = window.select(time.monotonic(), self.limiter)
                if not batch and due.skipped:
                    await self._record(group_key(self.bot, gid), "", Record(
                        due.cue, due.skipped, merged=due.count, direct=int(due.response)))
                if batch:
                    self._remember_limits(gid)
                    label = {"chat": "普通聊天", "name": "叫名字", "quote": "引用本人",
                             "follow": "继续聊天", "revisit": "静默重看", "watch": "关注话题"}[batch.cue]
                    self.notify(f"群聊查看 · {window.pace.label} · {label} · 合并 {batch.count} 条")
                    await self.handle(batch.message, batch)
        finally:
            self._wakes.pop(gid, None)

    async def _read(self):
        try:
            async for raw in self.ws:
                try:
                    event = json.loads(raw)
                except (TypeError, ValueError, RecursionError):
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get("post_type") == "message":
                    if self.bot:
                        self._schedule(event)
                    elif len(self._early) < self._early.maxlen:
                        self._early.append(event)
                elif "post_type" not in event and type(event.get("echo")) is str:
                    future = self._pending.get(event["echo"])
                    if future and not future.done():
                        future.set_result(event)
        finally:
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(ConnectionError("连接已关闭"))

    def _verify(self, login: dict) -> int:
        try:
            actual = onebot.verified_login(login)
            local = Paths.current().config_file("qq_identity.json")
            if local.is_file():
                expected = json.loads(local.read_text(encoding="utf-8-sig"))["bot_id"]
                if type(expected) is not int or expected != actual:
                    raise LoginMismatch()
            if self.app.owner and actual != self.app.owner.bot:
                raise LoginMismatch()
            return actual
        except (ValueError, TypeError, OSError, KeyError):
            raise LoginMismatch("机器人身份与本机绑定不符，已断开") from None

    async def _read_own_cards(self):
        """Only query our verified account, once per eligible group per connection."""
        for gid, window in self._groups.items():
            if "names" not in window.features:
                continue
            try:
                data = await self.action("get_group_member_info",
                                         {"group_id": gid, "user_id": self.bot, "no_cache": True}, timeout=3)
            except (OSError, RuntimeError, TimeoutError):
                continue
            if _account(data.get("user_id")) == self.bot and _account(data.get("group_id")) == gid:
                window.add_self_names(onebot._display(data.get("card")), onebot._display(data.get("nickname")))

    async def _shared_context(self, text: str) -> str:
        """Only a live connection can attest to both memberships. No stale success cache."""
        owner, bot = self.app.owner, self.bot
        if not bot or not owner or owner.bot != bot or not self._profiles.path.is_file():
            return ""
        enabled = tuple(gid for gid, w in self._groups.items()
                        if {"shared_public", "names", "profiles", "profile_topics", "planner"} <= w.features)
        groups = shared.relevant_groups(text, enabled)
        if not groups:
            return ""

        async def member(gid, uid):
            try:
                data = await self.action("get_group_member_info",
                                         {"group_id": gid, "user_id": uid, "no_cache": True}, timeout=1.5)
            except (OSError, RuntimeError, TimeoutError):
                return False
            return (_account(data.get("user_id")) == uid and _account(data.get("group_id")) == gid
                    and not data.get("is_left") and not data.get("is_deleted"))

        checks = await asyncio.gather(*(member(gid, uid) for gid in groups for uid in (bot, owner.user)))
        verified = tuple(gid for i, gid in enumerate(groups) if checks[i*2] and checks[i*2+1])
        if self.bot != bot or not verified:
            return ""
        data = await asyncio.to_thread(shared.recall, self._profiles, bot, owner.user, verified, text)
        return data if self.bot == bot and self.app.owner == owner else ""

    async def run(self, online: Callable[[], None]):
        reader = asyncio.create_task(self._read())
        try:
            login = await self.action("get_login_info", {})
            self.bot = self._verify(login)
            if reader.done():
                raise ConnectionError()
            options = self.app.store.options()
            if self._profiles.path.is_file():
                try:
                    await asyncio.to_thread(self._profiles.configure, self.bot,
                                            {gid: w.features for gid, w in self._groups.items()})
                except (OSError, sqlite3.Error, ValueError, RuntimeError):
                    self.notify("群友记忆保留期限更新失败，请检查资料目录后重连")
            for gid in self.settings.allowed_group_ids:
                self.limiter.restore(gid, options.get("qq.rate.v1." + room_key(self.bot, gid)),
                                     now=time.monotonic(), wall=time.time())
                self._group_status(gid)
            if any("names" in w.features for w in self._groups.values()):
                for window in self._groups.values():
                    window.add_self_names(onebot._display(login.get("nickname")))
                self._track(self._read_own_cards())
            if self.app.owner:
                self.app.bind_copy(self.copy_to_owner)
                if self.app.bind_public:
                    self.app.bind_public(self._shared_context)
            if self._profiles.path.is_file() or any("profiles" in w.features for w in self._groups.values()):
                self._maintenance = self._track(self._expire_profiles())
            if self.app.bind_idle:
                self.app.bind_idle(self.idle)
            online()
            while self._early:
                self._schedule(self._early.popleft(), early=True)
            await reader
        finally:
            self.bot = 0
            for turn in self._observing.values():
                turn.cancelled.set()
            self.app.bind_copy(None)
            if self.app.bind_public:
                self.app.bind_public(None)
            if self.app.bind_idle:
                self.app.bind_idle(None)
            tasks = [reader, *self._tasks]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if self._writer:
                await asyncio.shield(self._writer)
            self.app.active_groups.clear()
            if self.app.views:
                self.app.views.clear()
            self._groups.clear()
            self._wakes.clear()
            self._at_batches.clear()
            self._observing.clear()
            self._last_photo.clear()
            for handle in self._photo_expiry.values():
                handle.cancel()
            self._photo_expiry.clear()
            # A user-requested disconnect must not be reported as a server fault
            # by the WebSocket context manager when CancelledError propagates.
            await self.ws.close(code=1000)

    async def copy_to_owner(self, turn: str) -> bool:
        """Single-use, user-initiated desktop copy. Never sent to a group or a new socket."""
        owner = self.app.owner
        if (not owner or self.bot != owner.bot
                or not (self.settings.allow_all_private or owner.user in self.settings.allowed_private_ids)):
            return False
        request = Incoming("private", owner.user, None, "", "")
        async with self._send_lock:
            delay, capped = self.limiter.check(request, time.monotonic())
            if capped:
                return False
            await asyncio.sleep(delay)
            await self._space()
            if self.bot != owner.bot:
                return False
            body = self.app.store.begin_copy(turn, owner.primary, MAX_QQ_CHARS)
            if not body:
                return False
            ok = False
            try:
                self._next_send = time.monotonic() + self.spacing
                result = await self.action("send_private_msg", {
                    "user_id": owner.user, "message": body, "auto_escape": True})
                ok = _identifier(result.get("message_id"))
                if ok:
                    self.limiter.mark_sent(request, time.monotonic())
                return ok
            finally:
                self.app.store.finish_copy(turn, ok)
                self.app.changed(owner.primary)

    async def _photo(self, reference: ImageReference) -> bytes:
        url = reference.url
        if reference.file:
            try:
                image = await self.action("get_image", {"file": reference.file})
                url = str(image.get("url") or url or image.get("file") or "")
            except (RuntimeError, TimeoutError):
                pass
        # Never open a file path supplied by the sender or a returned file:// URI.
        return await run_blocking(image_jpeg, url or reference.file)

    async def _community(self, request: CommunityRequest):
        if self.app.community and self.bot:
            try:
                await self.app.community(request)
                return True
            except Exception as error:
                # Never retry a supplementary action or a missing send receipt.
                self.notify(f"群聊记忆与表情 · 本次操作跳过（{type(error).__name__}）")
        return False

    async def _group_input(self, window: GroupWindow, frame: Snapshot, gid: int,
                           batch: Batch | None) -> GroupTurn:
        photo = None
        now = time.monotonic()
        note = self._last_photo.get(gid)
        index = image_for(frame, now) if "images" in window.features else 0
        if index and note and note.matches(frame.lines[index - 1], now):
            index = 0 if batch and batch.requested else image_for(frame, now, note.mid)
        if index:
            try:
                async with asyncio.timeout(6):
                    line = frame.lines[index - 1]
                    photo = await self._photo(line.image)
                    if gid in self._photo_expiry:
                        self._photo_expiry[gid].cancel()
                    self._last_photo[gid] = PhotoNote(line.mid, line.member, line.at)
                    self._photo_expiry[gid] = asyncio.get_running_loop().call_later(
                        max(0., line.at + PHOTO_SECONDS - time.monotonic()), self._last_photo.pop, gid, None)
            except (OSError, ValueError, RuntimeError, TimeoutError):
                self.notify("群聊附图未能读取，本次只参考文字")
        profiles = None
        if "profiles" in window.features:
            try:
                if self._writer and not self._writer.done():
                    await asyncio.shield(self._writer)
                members, topic = profile_query(frame, window.features)
                profiles = await asyncio.to_thread(self._profiles.recall, self.bot, gid, members, topic,
                                                   extended="profile_topics" in window.features)
            except (OSError, sqlite3.Error, ValueError, RuntimeError):
                self.notify("本轮群友画像读取失败，继续使用当前讨论")
        community = None
        hints = Hints()
        if (self.app.community and window.planner and profiles is not None and self.bot
                and window.features.intersection(FEATURES)):
            marked = bool(photo and index and frame.lines[index - 1].image.sticker)
            context = public_window(frame, window.features, self.bot, gid, index if marked else 0)
            request = CommunityRequest("lookup", self._profiles.community_db, context)
            if await self._community(request):
                community, hints = context, request.hints
        recent = sum(0 <= now - stamp <= 120 for stamps in
                     (self.limiter.sent_hours[f"group:{gid}"], self.limiter.responses[gid]) for stamp in stamps)
        scene = discussion(frame, window.features, self.bot, gid, profiles=profiles, window=window,
                           photo=photo, photo_row=index, note=note, recent_replies=recent,
                           may_wait=bool(batch and batch.cue != "revisit"), hints=hints)
        return GroupTurn(scene, community=community)

    async def _accept_observation(self, window: GroupWindow, gid: int, frame: Snapshot, turn: GroupTurn,
                                  audit: Record):
        if not turn.planned or turn.cancelled.is_set() or not self.bot:
            return
        note = self._last_photo.get(gid)
        if turn.scene.photo and turn.choice.visual and note:
            line = frame.lines[turn.scene.photo_row - 1]
            if note.matches(line, time.monotonic()):
                self._last_photo[gid] = note.describe(turn.choice.visual)
        if "profiles" not in window.features:
            return
        if turn.community and turn.choice.proposals:
            request = CommunityRequest("learn", self._profiles.community_db, turn.community,
                                       hints=turn.scene.hints, proposals=turn.choice.proposals,
                                       photo=turn.scene.photo if turn.image_seen else None)
            if await self._community(request):
                audit.learned, audit.pending = request.learned, int(request.collected)
            if not self.bot:
                return
        rows = tuple(i for i in turn.scene.profile_rows if frame.lines[i-1].at > window.reviewed_at)
        if rows:
            window.reviewed_at = max(frame.lines[i-1].at for i in rows)
        facts = verify(frame, rows, turn.choice.claims, extended=turn.scene.profile_topics)
        if turn.scene.profile_topics and (exchange := interaction(frame, turn.choice, time.monotonic())):
            facts.append(exchange)
        if moment := public_moment(frame, turn, time.monotonic()):
            try:
                await asyncio.to_thread(self._profiles.remember, self.bot, gid, moment, window.features)
            except (OSError, sqlite3.Error, ValueError, RuntimeError):
                self.notify("本轮公开话题未保存")
        if facts:
            try:
                count = await asyncio.to_thread(self._profiles.apply, self.bot, gid, facts, features=window.features)
                if count:
                    self.notify(f"群友画像 · 已核对本群依据，更新 {count} 项")
            except (OSError, sqlite3.Error, ValueError, RuntimeError):
                self.notify("群友画像更新失败，本轮自述未记录")

    async def handle(self, msg: Incoming, batch: Batch | None = None, *,
                     previous: str | None = None, frame: Snapshot | None = None, merged: int = 1):
        address = Address(self.bot, msg.user_id, msg.group_id)
        room = self.app.qq_room(address)
        private = msg.kind == "private"
        text, picture = msg.text, None
        window = self._groups.get(msg.group_id)
        turn = None
        started = time.monotonic()
        audit = Record(batch.cue if batch else "at", merged=batch.count if batch else merged)
        audit_scope = group_key(self.bot, msg.group_id) if not private else ""
        track = not private and not text.startswith("/")
        turn_id = ""
        try:
            if not msg.directed and (not window or batch is None):
                return
            response = bool(window and window.attention and (msg.directed or (batch and batch.response)))
            audit.direct = int(response)
            if not private and self.limiter.check(msg, time.monotonic(), response=response)[1]:
                audit.result = "quota"
                self.notify("QQ 已达到每小时回复上限")
                return
            if msg.image and not batch and not frame:
                async def picture():
                    return await self._photo(msg.image)
            elif text in {"/continue", "/discard", "/cancel"}:
                if private:
                    async with self.app.serialized(room):
                        origin = room_key(address.target, msg.message_id)
                        if self.app.store.claim_command(origin):
                            await self._resume(room, msg, discard=text != "/continue")
                return
            elif text in {"/forget_me", "/删除我的记忆"}:
                # No memory service in this profile. Avoid a fictitious deletion receipt.
                return
            elif text == "/retry":
                previous = self.app.store.last_qq(room)
                if not previous or previous[0] != "failed":
                    return
                _, text, picture = previous

            options = {}
            guard = None
            if batch:
                revision = window.revision
                serial = window.serial
                if window.features:
                    frame = window.snapshot(batch, time.monotonic())
                else:
                    context, after = window.observation(batch, time.monotonic())
                    options.update(group_cue=batch.cue, group_context=context, group_after=after)

                def guard():
                    return (self.bot == address.bot and window.revision == revision
                            and (not turn or not turn.cancelled.is_set())
                            and window.available(batch, time.monotonic(), self.limiter)
                            and (not window.pending or window.pending.count < 3))
            elif not frame and window and not msg.text.startswith("/") and (not picture or previous is not None):
                # When someone asks "@你 这个呢？", the preceding bubbles matter.
                if previous is not None:
                    options["group_context"] = previous
                elif context := window.context(msg, time.monotonic()):
                    options["group_context"] = context

            if frame:
                # A reconnect may replay an already processed picture or review.
                # Wait can reuse the original input exactly once, never its review.
                if (self.app.store.received(room_key("qq-review", address.target, msg.message_id))
                        or (not (batch and batch.requested)
                            and self.app.store.received(room_key(address.target, msg.message_id)))):
                    track = False
                    return
                if response and not batch:
                    if not self.limiter.reserve_response_view(msg.group_id, time.monotonic()):
                        audit.result = "view_cap"
                        self.notify("本群呼叫过于频繁，已暂停查看")
                        return
                    self._remember_limits(msg.group_id)
                turn = await self._group_input(window, frame, msg.group_id, batch)
                if guard and not guard():
                    audit.result = "stale"
                    return
                if batch:
                    self._observing[msg.group_id] = turn
                options.update(group_cue=batch.cue if batch else "at", group_turn=turn)

            async def deliver(draft):
                nonlocal turn_id
                turn_id = draft.turn
                dest = destination(frame, turn.choice, window.features) if turn else Destination(None)
                responding = response and (not dest.partners or msg.user_id in dest.partners)
                audit.direct = int(responding)
                sent = await self._deliver(msg, draft, text, guard=guard, dest=dest, response=responding,
                                           audit=audit if track else None, group_turn=turn)
                if sent is None and audit.result == "failed":
                    audit.result = "withdrawn"
                if sent:
                    audit.quoted = int(bool(dest.quote))
                    audit.result = "delivered"
                if sent and turn and turn.scene.shared:
                    turn.delivered = format_qq_reply(draft.answer, private=False,
                                                   max_parts=self.settings.private_max_reply_parts)[1][0]
                return sent

            status = await self.app.qq(address, msg.message_id, text, deliver, image=picture, **options)
            if status == Status.UNHANDLED and audit.result == "failed":
                if not turn or not turn.trace_id:
                    track = False
                elif turn.issue:
                    audit.result = turn.issue
                elif turn.cancelled.is_set() or (guard and not guard()):
                    audit.result = "stale"
                else:
                    audit.result = "quiet"
            if turn and (status == Status.HANDLED or (status == Status.UNHANDLED
                        and turn.choice.action in ("stop", "wait", "watch") and (not guard or guard()))):
                await self._accept_observation(window, msg.group_id, frame, turn, audit)
            if (turn and turn.planned and status == Status.UNHANDLED and self.bot and
                    (not batch or guard()) and not turn.cancelled.is_set()):
                if turn.choice.action == "watch":
                    if window.watch(time.monotonic()):
                        self.notify("群聊关注 · 等待本群后续发言")
                elif turn.choice.action == "wait" and batch and serial == window.serial:
                    window.leave()
                    if window.wait_once(batch, time.monotonic(), turn.choice.seconds):
                        audit.waiting = min(participation.MAX_REVIEW, max(participation.MIN_REVIEW, turn.choice.seconds))
                        self.notify("群聊等待 · 收到新消息会取消原定重看")
                elif turn.choice.action == "stop":
                    window.leave()
            if status not in (Status.HANDLED, Status.UNHANDLED):
                self.notify("QQ 消息未完成，可查看所属会话")
        except Exception:
            self.notify("QQ 本轮处理失败，未自动重发")
        except asyncio.CancelledError:
            if audit.result == "failed":
                audit.result = "cancelled"
            raise
        finally:
            if turn and self._observing.get(msg.group_id) is turn:
                self._observing.pop(msg.group_id, None)
            if window and msg.directed:
                window.addressed -= 1
                if msg.group_id in self._wakes:
                    self._wakes[msg.group_id].set()
            if window and self.bot:
                self._group_status(msg.group_id)
            if track:
                audit.elapsed = int(1000 * (time.monotonic() - started))
                if turn:
                    turn_id = turn.trace_id
                    audit.action = turn.choice.action if turn.planned else ""
                    audit.reason, audit.focus = turn.choice.reason, turn.choice.focus
                    audit.target = turn.choice.target
                    audit.planner, audit.writer = int(turn.asked_planner), int(turn.wrote_reply)
                    audit.context = len(turn.scene.speakers) - 1
                    if turn.responded:
                        audit.position = turn.scene.position
                        if self.app.views:
                            self.app.views.capture(audit_scope, turn_id, turn.scene, started)
                    audit.photo_row = turn.scene.photo_row if turn.image_seen else 0
                    audit.members = len({l.member for l in frame.lines if l.member})
                    audit.photo = int(turn.image_seen)
                    audit.topics = len(turn.scene.hints.topics)
                    audit.jargon = len(turn.scene.hints.jargon)
                    audit.profiles = sum("本群公开记忆" in p for p in
                                         json.loads(turn.scene.content).get("群友", {}).values())
                    audit.remaining = window.attention_status[1] if window.watching(time.monotonic()) else 0
                await self._record(audit_scope, turn_id, audit)
                if turn_id:
                    self.app.changed(room)

    async def _deliver(self, msg: Incoming, draft: Draft, question: str, *,
                       guard: Callable[[], bool] | None = None, dest: Destination = Destination(None),
                       response: bool = False, audit: Record | None = None,
                       group_turn: GroupTurn | None = None) -> bool | None:
        private = msg.kind == "private"
        is_sticker = bool(group_turn and group_turn.choice.action == "sticker")
        if is_sticker:
            if private or not group_turn.community or not audit:
                return None
            body, parts = "", [draft.answer]
        else:
            body, parts = format_qq_reply(draft.answer, private=private,
                                          max_parts=self.settings.private_max_reply_parts)
        if not parts:
            return None if guard else False
        allowed = self.settings.private_voice_enabled if private else self.settings.group_voice_enabled
        store = self.app.store
        voice = None
        spoken = onebot.spoken_reply(body)
        if (not is_sticker and not guard and allowed and self.app.synthesize_qq
                and voice_friendly(spoken, limit=onebot.MAX_VOICE_CHARS)):
            history = store.recent(draft.room, store.options().get("turns", DEFAULT_TURNS))
            if onebot.wants_voice(history, question):
                try:
                    voice = await self.app.synthesize_qq(spoken)
                    parts = [spoken]
                except Exception:
                    if not private:
                        return False
                    self.notify("QQ 语音合成失败，本次改发文字")
        async with self._send_lock:
            if guard and not guard():
                self.notify("群聊未发言 · 本轮已过时或达到频率限制")
                return None
            wait, capped = self.limiter.check(msg, time.monotonic(), response=response)
            if capped:
                if audit:
                    audit.result = "quota"
                self.notify("QQ 已达到每小时回复上限")
                return False
            if wait:
                await asyncio.sleep(wait)
            await self._space()
            if guard and not guard():
                self.notify("群聊未发言 · 等待发送期间会话已变化")
                return None
            media = None
            if is_sticker:
                hints, index = group_turn.scene.hints, group_turn.choice.sticker
                if (type(index) is not int or not 1 <= index <= len(hints.stickers)
                        or group_turn.community.scope != group_key(self.bot, msg.group_id)):
                    return None
                request = CommunityRequest("resolve", self._profiles.community_db, group_turn.community,
                                           hints=hints, key=hints.stickers[index-1][0])
                if not await self._community(request) or not request.media:
                    audit.result = "unavailable"
                    return None
                if not self.bot or group_turn.cancelled.is_set() or (guard and not guard()):
                    return None
                media = request.media
                audit.sticker = 1
            store.prepare_qq(draft.turn, tuple(parts))
            if audit:
                audit.result = "uncertain"
            sent = await self._send(msg, draft.turn, parts, 0, voice, dest, response, media)
            if sent and is_sticker:
                audit.result = "delivered"
                await self._community(CommunityRequest("ack", self._profiles.community_db,
                                                      group_turn.community, hints=hints, key=request.key))
            return sent

    async def _resume(self, room: str, msg: Incoming, discard: bool):
        store = self.app.store
        pending = store.resume_qq(room, discard=discard)
        if not pending:
            self.app.changed(room)
            return
        try:
            async with self._send_lock:
                await self._space()
                sent = await self._send(msg, pending.turn, pending.parts, pending.confirmed, None)
            store.settle(pending.turn, accepted=sent, text="")
        finally:
            store.fail(pending.turn)
            self.app.changed(room)

    async def _space(self):
        await asyncio.sleep(max(0.0, self._next_send - time.monotonic()))

    async def _send(self, msg: Incoming, turn: str, parts, start: int, audio: bytes | None,
                    dest: Destination = Destination(None), response: bool = False,
                    media: bytes | None = None) -> bool:
        name = "send_private_msg" if msg.kind == "private" else "send_group_msg"
        address = {"user_id": msg.user_id} if msg.kind == "private" else {"group_id": msg.group_id}
        for index in range(start, len(parts)):
            if index > start:
                await self._space()
            self._next_send = time.monotonic() + self.spacing
            if media is not None:
                if not msg.group_id or msg.kind != "group" or len(parts) != 1 or audio is not None:
                    return False
                segment = {"type": "image", "data": {"file": "base64://" + base64.b64encode(media).decode("ascii"),
                                                     "sub_type": 1, "summary": "[表情包]"}}
                result = await self.action(name, {**address, "message": [segment]})
            elif audio is not None:
                with tempfile.TemporaryDirectory(prefix="springsreturn-voice-") as temp:
                    path = Path(temp) / "reply.wav"
                    path.write_bytes(audio)
                    record = [{"type": "record", "data": {"file": path.as_uri()}}]
                    result = await self.action(name, {**address, "message": record}, timeout=60)
            elif msg.group_id and dest.quote and index == 0:
                # Structured OneBot segments keep generated text literal. No retry on a missing ACK.
                segments = [{"type": "reply", "data": {"id": dest.quote}},
                            {"type": "text", "data": {"text": parts[index]}}]
                result = await self.action(name, {**address, "message": segments})
            else:
                result = await self.action(name, {**address, "message": parts[index], "auto_escape": True})
            if not _identifier(result.get("message_id")):
                return False
            self.app.store.ack_part(turn, index)
            if index == 0:
                self.limiter.mark_sent(msg, time.monotonic(), response=response)
                if msg.group_id:
                    self._remember_limits(msg.group_id)
                window = self._groups.get(msg.group_id)
                if window:
                    window.confirmed(str(result["message_id"]), parts[index], time.monotonic(),
                                     target=dest.target, follow=dest.follow, quoted=bool(dest.quote),
                                     partners=dest.partners, watch=dest.watch)
                    if "profiles" in window.features and dest.target:
                        self._note(Interaction.answered(self.bot, msg.group_id, dest.target.member))
                    self._group_status(msg.group_id)
        return True


async def run_bridge(app: BridgeRequest, status: Callable[[str], None], notify: Callable[[str], None]):
    """Only the explicit desktop connect action starts this task. Cancel to disconnect."""
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed

    try:
        limiter = None
        with onebot.single_instance():
            while True:
                settings = QqSettings.load()
                if not (settings.allow_all_private or settings.allowed_private_ids or settings.allowed_group_ids):
                    notify("请先在 QQ 设置中允许至少一个会话")
                    return
                if (app.owner and not settings.allow_all_private
                        and app.owner.user not in settings.allowed_private_ids):
                    notify("主人私聊不在 QQ 白名单中，未连接")
                    return
                token = onebot.load_snowluma_token(settings.ws_url)
                headers = {"Authorization": "Bearer " + token} if token else None
                if limiter is None:
                    limiter = onebot.ReplyLimiter(settings)
                else:
                    limiter.settings = settings
                try:
                    status("connecting")
                    async with connect(settings.ws_url, additional_headers=headers, proxy=None,
                                       open_timeout=10, close_timeout=2, ping_interval=20,
                                       max_size=2_000_000) as ws:
                        connection = Connection(ws, app, settings, notify=notify, limiter=limiter)
                        await connection.run(lambda: status("online"))
                except LoginMismatch:
                    notify("机器人身份校验失败，未接收任何消息")
                    return
                except (ConnectionClosed, OSError, TimeoutError, RuntimeError):
                    pass
                status("retrying")
                await asyncio.sleep(RECONNECT_DELAY)
    except SystemExit:
        notify("已有 QQ 桥正在运行。请先在旧程序中手动停止，再连接直聊。")
    except (ValueError, OSError, TypeError, KeyError):
        notify("无法读取 QQ 配置，请检查本地设置和 SnowLuma 地址")
    except Exception:
        notify("SnowLuma 连接失败，请确认已登录并启用本机 OneBot")
    finally:
        status("off")
