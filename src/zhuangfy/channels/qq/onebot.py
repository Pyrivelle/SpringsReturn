"""Shared SnowLuma settings, admission, payload parsing, locking and voice formatting."""

from __future__ import annotations

from collections import defaultdict, deque
from contextlib import contextmanager
from dataclasses import dataclass, field
import html
import json
import math
import os
from pathlib import Path
import re
import time
from urllib.parse import urlparse

from ...core.delivery import classify_delivery, mode_from_history
from ...paths import Paths
from .images import ImageReference
from .participation import MAX_CONTEXT_MESSAGES, PACES


CQ_CODE = re.compile(r"\[CQ:[^\]]+\]")
CQ_AT = re.compile(r"\[CQ:at,qq=(\d+)(?:,[^\]]*)?\]")
CQ_IMAGE = re.compile(r"\[CQ:image(?:,([^\]]*))?\]")
IMAGE_ONLY_PROMPT = "（发来一张图，没说话）"
GROUP_FEATURES = frozenset({"names", "references", "images", "profiles", "revisit", "planner",
                            "profile_180d", "profile_topics", "attention", "profile_review", "shared_public",
                            "topics", "jargon", "stickers"})
RESPONSE_LIMIT = 30
RESPONSE_VIEWS = 60


def _ids(value: object) -> frozenset[int]:
    if not isinstance(value, list) or any(type(item) not in (str, int) for item in value):
        raise ValueError("QQ 白名单必须是号码数组")
    try:
        ids = frozenset(int(item) for item in value)
    except (ValueError, TypeError) as error:
        raise ValueError("QQ 白名单必须只包含号码") from error
    if any(item <= 0 for item in ids):
        raise ValueError("QQ 号码必须大于零")
    return ids


@dataclass(frozen=True)
class QqSettings:
    ws_url: str = "ws://127.0.0.1:3001/"
    allowed_private_ids: frozenset[int] = frozenset()
    allowed_group_ids: frozenset[int] = frozenset()
    allow_all_private: bool = False  # Explicit opt-in; default remains whitelist-only.
    private_cooldown_seconds: float = 5
    group_cooldown_seconds: float = 12
    private_max_replies_per_hour: int = 30
    group_max_replies_per_hour: int = 8
    quiet_seconds: float = 1.2
    private_voice_enabled: bool = True
    group_voice_enabled: bool = True
    private_max_reply_parts: int = 3
    # Only an explicit entry in this profile enables non-@ messages. Older
    # passive_group_ids and group_reply_frequency have different semantics.
    group_participation: tuple[tuple[int, str], ...] = ()
    group_context_messages: tuple[tuple[int, int], ...] = ()
    group_features: tuple[tuple[int, tuple[str, ...]], ...] = ()

    def features(self, group: int) -> frozenset[str]:
        return frozenset(dict(self.group_features).get(group, ()))

    def group_mode(self, group: int) -> str:
        return dict(self.group_participation).get(group, "mention")

    def context_size(self, group: int) -> int:
        """Zero keeps the previous policy, including no listening for @-only groups."""
        return dict(self.group_context_messages).get(group, 0)

    @classmethod
    def load(cls, path: Path | None = None) -> "QqSettings":
        path = Paths.current().settings_source(path or Paths.current().config_file("qq_settings.json"))
        if not path.is_file():
            raise FileNotFoundError(f"请先从 qq_settings.example.json 创建 {path.name}，填写允许回复的 QQ 号")
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8-sig")))

    @classmethod
    def from_dict(cls, raw: dict) -> "QqSettings":
        if not isinstance(raw, dict):
            raise ValueError("QQ 配置必须是 JSON 对象")
        defaults = cls()
        url = str(raw.get("ws_url", defaults.ws_url)).strip()
        try:
            parsed = urlparse(url)
            port = parsed.port
        except ValueError as exc:
            raise ValueError("OneBot 地址或端口号无效") from exc
        if (parsed.scheme != "ws" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
                or parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment):
            raise ValueError("仅接受本机 ws:// OneBot 地址，且 URL 中不能包含 token")
        if not port or any(c.isspace() or not c.isprintable() for c in url) or "\\" in url:
            raise ValueError("OneBot 请使用带端口号的本机 WebSocket 地址")
        values = {key: raw.get(key, getattr(defaults, key)) for key in (
            "private_cooldown_seconds", "group_cooldown_seconds",
            "private_max_replies_per_hour", "group_max_replies_per_hour", "quiet_seconds",
            "private_max_reply_parts")}
        for key in ("private_cooldown_seconds", "group_cooldown_seconds", "quiet_seconds"):
            values[key] = float(values[key])
            if not math.isfinite(values[key]) or not 0 <= values[key] <= 120:
                raise ValueError(f"{key} 必须在 0 到 120 秒之间")
        for key in ("private_max_replies_per_hour", "group_max_replies_per_hour"):
            values[key] = int(values[key])
            if not 1 <= values[key] <= 120:
                raise ValueError(f"{key} 必须在 1 到 120 之间")
        if type(values["private_max_reply_parts"]) is not int or not 1 <= values["private_max_reply_parts"] <= 3:
            raise ValueError("private_max_reply_parts 只能是 1–3")
        flags = {name: raw.get(name, getattr(defaults, name)) for name in (
            "allow_all_private", "private_voice_enabled", "group_voice_enabled")}
        if any(type(v) is not bool for v in flags.values()):
            raise ValueError("QQ 准入和语音开关必须是布尔值")
        groups = _ids(raw.get("allowed_group_ids", []))

        def per_group(name):
            mapping = raw.get(name, {})
            if not isinstance(mapping, dict):
                raise ValueError("群聊配置需要按群号设置")
            for key, value in mapping.items():
                if (type(key) is not str or not key.isascii() or not key.isdecimal()
                        or len(key) > 96 or key.startswith("0") or int(key) not in groups):
                    raise ValueError("仅可为白名单中的群设置参与方式与前文条数")
                yield int(key), value

        participation = []
        for gid, mode in per_group("group_participation"):
            if type(mode) is not str or mode not in PACES:
                raise ValueError("未知的群聊参与方式")
            participation.append((gid, mode))
        sizes = []
        for gid, count in per_group("group_context_messages"):
            if type(count) is not int or not 1 <= count <= MAX_CONTEXT_MESSAGES:
                raise ValueError(f"群聊前文条数必须在 1–{MAX_CONTEXT_MESSAGES} 之间")
            sizes.append((gid, count))
        features = []
        for gid, enabled in per_group("group_features"):
            if (not isinstance(enabled, list) or
                    any(type(item) is not str or item not in GROUP_FEATURES for item in enabled)):
                raise ValueError("群聊功能需要按白名单群选择")
            if "profiles" in enabled and "names" not in enabled:
                raise ValueError("群友画像需要同时启用昵称和群名片")
            if {"profile_180d", "profile_topics"}.intersection(enabled) and "profiles" not in enabled:
                raise ValueError("人物记忆需要同时启用本群画像")
            if "profile_topics" in enabled and "planner" not in enabled:
                raise ValueError("公开兴趣和近况整理需要本群 Planner")
            if "attention" in enabled and "planner" not in enabled:
                raise ValueError("话题关注需要本群 Planner")
            if {"profile_review", "shared_public"}.intersection(enabled) and "profile_topics" not in enabled:
                raise ValueError("补充整理与共同经历需要启用公开兴趣和近况")
            if {"topics", "jargon", "stickers"}.intersection(enabled) and not {"profiles", "planner"} <= set(enabled):
                raise ValueError("本群话题、群内梗和表情包需要本群画像和 Planner")
            if "stickers" in enabled and "images" not in enabled:
                raise ValueError("表情包待审需要启用本群图片")
            if enabled:
                features.append((gid, tuple(sorted(set(enabled)))))
        return cls(url, _ids(raw.get("allowed_private_ids", [])), groups,
                   group_features=tuple(sorted(features)),
                   group_participation=tuple(sorted(participation)),
                   group_context_messages=tuple(sorted(sizes)), **flags, **values)


MAX_VOICE_CHARS = 160
MAX_VOICE_BYTES = 12_000_000


VOICE_STAGE_CUE = re.compile(
    r"(?:我|她|这就|现在)?(?:给你)?发(?:一条|个)?语音(?:了|吧|给你)?"
    r"|(?:用语音|语音)(?:回复|说)"
    r"|(?:她|庄方宜)?(?:(?:轻声|低声|柔声|温柔地|缓缓地|清楚地|清楚的|清晰地|清晰的)[\s、，,]*){1,3}"
    r"(?:说|说道|开口|讲)"
)
VOICE_STAGE_END = re.compile(r"[，,：:。！!]\s*")


def spoken_reply(text: str) -> str:
    """Remove only short, leading delivery directions from a voice reply."""
    spoken = text.strip()
    for _ in range(3):
        if spoken.startswith(("（", "(")):
            closing = "）" if spoken[0] == "（" else ")"
            end = spoken.find(closing, 1, 65)
            if end > 0 and VOICE_STAGE_CUE.fullmatch(spoken[1:end].strip()):
                spoken = spoken[end + 1:].lstrip(" ，,：:")
                continue
        match = VOICE_STAGE_END.search(spoken[:65])
        if not match or not VOICE_STAGE_CUE.fullmatch(spoken[:match.start()].strip()):
            break
        spoken = spoken[match.end():].lstrip()
    return spoken


def wants_voice(history: list[dict[str, str]], message: str) -> bool:
    """Compatibility shim over zhuangfy.core.delivery.

    A one-off "用语音说" applies to its own turn only; only a standing request
    ("以后都用语音") persists. Callers that need the decision reason should use
    classify_delivery()/resolve_voice() directly.
    """
    preference = classify_delivery(message)
    if preference.request != "none":
        return preference.request == "voice"
    return mode_from_history(history) == "voice"


def synthesize_qq_voice(text: str) -> bytes:
    """Generate a short WAV with the same saved local voice as the desktop UI."""
    from ...speech.gpt_sovits import load_settings as load_speech_settings
    from ...speech.synthesis import GPTSoVITS, synthesize_wav
    return synthesize_wav(GPTSoVITS(load_speech_settings()), text, limit=MAX_VOICE_BYTES)


def load_snowluma_token(ws_url: str | None = None, *, root: Path | None = None) -> str:
    """Reuse the ignored local env file without ever printing the token."""
    local = (root or Paths.current().data_root) / ".env.local"
    path = Paths.current().secret_source(local, "SNOWLUMA_ACCESS_TOKEN")
    if not path.is_file():
        return ""
    if path != local:
        try:
            configured = QqSettings.load(path.parent / "qq_settings.json")
            if (ws_url or QqSettings.load().ws_url) != configured.ws_url:
                return ""
        except (OSError, TypeError, ValueError):
            return ""
    fields = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        name, separator, value = line.partition("=")
        if separator and name.strip() in {"SNOWLUMA_ACCESS_TOKEN", "SNOWLUMA_ACCESS_TOKEN_TARGET"}:
            fields[name.strip()] = value.strip().strip('"').strip("'")
    target = fields.get("SNOWLUMA_ACCESS_TOKEN_TARGET")
    if target and (ws_url or QqSettings.load().ws_url) != target:
        return ""
    return fields.get("SNOWLUMA_ACCESS_TOKEN", "")


def verified_login(login: dict) -> int:
    """Reject another logged-in account before draining queued OneBot events."""
    raw = login.get("user_id")
    if type(raw) not in (int, str) or not str(raw).isdecimal() or int(raw) <= 0:
        raise ValueError("OneBot 未返回有效的机器人身份")
    actual = int(raw)
    previous = Paths.current().linked_settings
    if previous:
        try:
            identity = json.loads((previous / "qq_identity.json").read_text(encoding="utf-8-sig"))
            expected = identity.get("bot_id") if isinstance(identity, dict) else None
        except (OSError, ValueError):
            expected = None
        if type(expected) is not int or expected != actual:
            raise ValueError("当前 QQ 账号与关联配置的机器人身份不符，未接收消息")
    return actual


@contextmanager
def single_instance(path: Path | None = None):
    """Prevent the standalone launcher and dashboard from replying twice."""
    previous = Paths.current().linked_settings
    path = path or Paths.current().config_file(".qq_bridge.lock")
    lock = previous / path.name if previous is not None else path
    with lock.open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit("QQ 桥接已经运行；请先停止现有进程，避免重复回复。") from None
        try:
            yield
        finally:
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@dataclass(frozen=True)
class Incoming:
    kind: str
    user_id: int
    group_id: int | None
    message_id: str
    text: str
    image: ImageReference | None = None
    image_count: int = 0
    directed: bool = True  # group @; private always direct
    nickname: str = field(default="", repr=False)  # Display only; never an identity or merge key.
    archive_text: str = ""  # Full group text; model-facing text remains bounded.
    reply_to: str = ""  # Quoted OneBot message id, never trusted as identity.
    plain: bool = True  # Only text and a possible OneBot reply segment.
    card: str = field(default="", repr=False)
    mentions: tuple[int, ...] = field(default=(), repr=False)
    contextual: bool = False  # Supported, opted-in segments only, never a direct mention.
    face: bool = False
    # Use the same local receipt time for the activity row and later evidence checks.
    received_at: float = field(default_factory=lambda: time.time(), compare=False, repr=False)
    addressed_text: bool = False

    @property
    def scope(self) -> str:
        return f"{self.kind}:{self.group_id or 0}:{self.user_id}"


def _cq_segments(body: str) -> list[dict]:
    """Normalize OneBot's string form without interpreting CQ inside text segments."""
    result = []
    cursor = 0
    for match in CQ_CODE.finditer(body):
        if match.start() > cursor:
            result.append({"type": "text", "data": {"text": body[cursor:match.start()]}})
        kind, *args = match.group()[4:-1].split(",")
        data = {}
        for item in args:
            key, sep, value = item.partition("=")
            if not sep or key in data:
                kind = "invalid"
                break
            data[key] = html.unescape(value)
        result.append({"type": kind, "data": data})
        cursor = match.end()
    if cursor < len(body):
        result.append({"type": "text", "data": {"text": body[cursor:]}})
    return result


def _display(value: object) -> str:
    if not isinstance(value, str):
        return ""
    name = "".join(c for c in value[:128] if c.isprintable()).strip()[:48]
    # A numeric default nickname can be the actual account number.
    return re.sub(r"\d{5,}", "…", name) if not name.isdecimal() else ""


def parse_message(event: dict, bot_id: int, settings: QqSettings) -> Incoming | None:
    if bot_id <= 0:
        return None
    if event.get("post_type") != "message" or event.get("sub_type") == "self":
        return None
    kind = event.get("message_type")
    if kind not in {"private", "group"}:
        return None
    try:
        user_id = int(event["user_id"])
        group_id = int(event["group_id"]) if kind == "group" else None
    except (KeyError, ValueError, TypeError):
        return None
    if user_id == bot_id:
        return None
    if kind == "private" and not settings.allow_all_private and user_id not in settings.allowed_private_ids:
        return None
    if kind == "group" and group_id not in settings.allowed_group_ids:
        return None
    message = event.get("message", event.get("raw_message", ""))
    features = settings.features(group_id) if group_id else frozenset()
    if features and isinstance(message, str) and "[CQ:" in message:
        message = _cq_segments(message)
    contextual = bool(features) and isinstance(message, list)
    mentions = []
    face = False
    mentioned = False
    plain = True
    reply_to = ""
    image = None
    image_count = 0
    if isinstance(message, list):
        texts = []
        for segment in message:
            if not isinstance(segment, dict):
                plain = False
                contextual = False
                continue
            data = segment.get("data") or {}
            if not isinstance(data, dict):
                return None
            kind_name = segment.get("type")
            if not isinstance(kind_name, str):
                return None
            if (kind_name not in ("text", "at", "reply", "image", "face")
                    or (kind_name in ("image", "face") and "images" not in features)
                    or (kind_name == "at" and "references" not in features)
                    or (kind_name == "text" and type(data.get("text")) is not str)):
                contextual = False
            if (segment.get("type") not in ("text", "reply") or not isinstance(data, dict)
                    or (segment.get("type") == "text" and type(data.get("text")) is not str)):
                plain = False
            if segment.get("type") == "reply" and isinstance(data, dict):
                # Quoted message id only: the quoted author is not an identity.
                identifier = data.get("id")
                if (reply_to or type(identifier) not in (int, str)
                        or not str(identifier).strip() or len(str(identifier)) > 96):
                    plain = False
                    contextual = False
                reply_to = str(identifier)[:96]
                continue
            if segment.get("type") == "at" and isinstance(data, dict) and str(data.get("qq")) == str(bot_id):
                mentioned = True
            elif segment.get("type") == "at" and isinstance(data, dict):
                mention = str(data.get("qq", ""))
                if re.fullmatch(r"[1-9][0-9]{0,18}", mention) and len(mentions) < 6:
                    mentions.append(int(mention))
                    texts.append("[提及群友]" if kind == "group" else f"[提及 QQ {mention}]")
                else:
                    contextual = False
            if segment.get("type") == "text" and isinstance(data, dict):
                texts.append(str(data.get("text", "")))
            if segment.get("type") == "image" and isinstance(data, dict):
                if kind == "group":
                    texts.append("[图片]")
                file = str(data.get("file") or "")[:2048]
                url = str(data.get("url") or "")[:4096]
                if file or url:
                    image_count += 1
                    if image is None or (kind == "group" and "images" in features):
                        # SnowLuma normalizes custom faces to sub_type 1. Never collect plain photos,
                        # flash media, or images identified only by a filename or a model guess.
                        marked = (kind == "group" and "stickers" in features
                                  and str(data.get("sub_type", "")) == "1"
                                  and data.get("type") in (None, "", "image"))
                        image = ImageReference(file, url, marked)
                else:
                    contextual = False
            if kind_name == "face":
                face = True
                if kind == "group":
                    # A native QQ face is not a downloadable image. Use only
                    # the optional accessible label, never guess from the ID.
                    label = _display(data.get("text") or data.get("summary") or data.get("name"))
                    label = label.strip("[]/ ")[:18] if "images" in features else ""
                    texts.append(f"[表情：{label}]" if label else "[表情]")
            if kind == "group" and kind_name in {"record", "video", "file"}:
                texts.append({"record": "[语音]", "video": "[视频]", "file": "[文件]"}[kind_name])
            if kind == "group" and segment.get("type") not in {
                    "text", "at", "image", "record", "video", "file", "face"}:
                kind_label = str(segment.get("type", "unknown"))
                kind_label = re.sub(r"[^A-Za-z0-9_]", "", kind_label)[:24]
                texts.append(f"[消息类型:{kind_label or 'unknown'}]")
        text = "".join(texts).strip()
    elif isinstance(message, str):
        mentioned = str(bot_id) in CQ_AT.findall(message)
        reply_match = re.search(r"\[CQ:reply,id=(-?\d{1,95})\]", message)
        if reply_match:
            reply_to = reply_match.group(1)
        plain = "[CQ:" not in (message.replace(reply_match[0], "", 1) if reply_match else message)
        for fields in CQ_IMAGE.findall(message):
            values = dict(part.split("=", 1) for part in fields.split(",") if "=" in part)
            file = html.unescape(values.get("file", ""))[:2048]
            url = html.unescape(values.get("url", ""))[:4096]
            if file or url:
                image_count += 1
                if image is None:
                    image = ImageReference(file, url)
        text = CQ_CODE.sub("", message).strip()
        if kind == "group" and not text and message.strip():
            text = "[富媒体消息]"
    else:
        return None
    if kind == "group" and mentioned and not text and image is None:
        text = "[提及庄方宜]"
    if not text and image is None:
        return None
    sender = event.get("sender")
    sender = sender if isinstance(sender, dict) else {}
    nickname = _display(sender.get("nickname"))
    card = _display(sender.get("card")) if kind == "group" else ""
    return Incoming(kind, user_id, group_id, str(event.get("message_id", "")),
                    text[:1500] or IMAGE_ONLY_PROMPT, image, image_count,
                    directed=kind == "private" or mentioned, nickname=nickname,
                    archive_text=text if kind == "group" else "", reply_to=reply_to, plain=plain,
                    card=card, mentions=tuple(mentions), contextual=contextual and not mentioned, face=face,
                    addressed_text=bool(contextual and mentioned and not (mentions or reply_to or face or image_count)))


class ReplyLimiter:
    def __init__(self, settings: QqSettings) -> None:
        self.settings = settings
        self.last_sent: dict[str, float] = {}
        self.sent_hours: dict[str, deque[float]] = defaultdict(deque)
        self.view_hours: dict[int, deque[float]] = defaultdict(deque)
        self.responses: dict[int, deque[float]] = defaultdict(deque)
        self.response_views: dict[int, deque[float]] = defaultdict(deque)
        self.review_hours: dict[int, deque[float]] = defaultdict(deque)

    def _series(self, group: int):
        return (("sent", self.sent_hours[f"group:{group}"]), ("views", self.view_hours[group]),
                ("responses", self.responses[group]), ("response_views", self.response_views[group]),
                ("reviews", self.review_hours[group]))

    def reserve_response_view(self, group: int, now: float) -> bool:
        views = self.response_views[group]
        while views and now - views[0] >= 3600:
            views.popleft()
        if len(views) >= RESPONSE_VIEWS:
            return False
        views.append(now)
        return True

    def restore(self, group: int, values: dict, *, now: float, wall: float):
        """Convert saved wall times to this process's monotonic clock once after login."""
        key = f"group:{group}"
        if key in self.sent_hours or not isinstance(values, dict):
            return
        for name, target in self._series(group):
            stamps = values.get(name)
            if isinstance(stamps, list):
                target.extend(sorted(now - (wall - stamp) for stamp in stamps[-360:]
                                     if type(stamp) is float and -5 <= wall - stamp < 3600))
        last = [q[-1] for q in (self.sent_hours[key], self.responses[group]) if q]
        if last:
            self.last_sent[key] = max(last)

    def snapshot(self, group: int, *, now: float, wall: float) -> dict:
        return {name: [wall - (now - stamp) for stamp in stamps if now - stamp < 3600]
                for name, stamps in self._series(group) if stamps or name in ("sent", "views")}

    def check(self, incoming: Incoming, now: float, *, minimum: float = 0,
              response: bool = False) -> tuple[float, bool]:
        # A direct interaction and an unsolicited post share the cooldown, never the quota.
        bucket = f"group:{incoming.group_id}" if incoming.kind == "group" else incoming.scope
        cooldown = self.settings.group_cooldown_seconds if incoming.kind == "group" else self.settings.private_cooldown_seconds
        limit = self.settings.group_max_replies_per_hour if incoming.kind == "group" else self.settings.private_max_replies_per_hour
        if response and incoming.kind == "group":
            times, limit = self.responses[incoming.group_id], RESPONSE_LIMIT
        else:
            times = self.sent_hours[bucket]
        while times and now - times[0] >= 3600:
            times.popleft()
        if len(times) >= limit:
            return 0, True
        return max(0.0, self.last_sent.get(bucket, -float("inf")) + max(cooldown, minimum) - now), False

    def mark_sent(self, incoming: Incoming, now: float, *, response: bool = False) -> None:
        bucket = f"group:{incoming.group_id}" if incoming.kind == "group" else incoming.scope
        self.last_sent[bucket] = now
        if response and incoming.kind == "group":
            self.responses[incoming.group_id].append(now)
        else:
            self.sent_hours[bucket].append(now)
