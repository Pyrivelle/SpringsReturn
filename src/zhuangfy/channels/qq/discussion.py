"""Convert one trusted QQ snapshot into public model context and bind native quotes."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import re
import time

from ...core.group import Choice, Discussion
from ...core.community import GroupContext, Hints, Source
from ...core.transcript import room_key
from .participation import GroupWindow, Line, Snapshot
from .profile_evidence import evidence_groups


@dataclass(frozen=True, slots=True, repr=False)
class Destination:
    """Only the adapter has message IDs. The model may suggest a local row number."""
    target: Line | None
    quote: str = ""
    follow: bool = False
    partners: frozenset[int] = frozenset()
    watch: bool = False


def destination(frame: Snapshot, choice: Choice, features: frozenset[str]) -> Destination:
    target = frame.target(choice.target)
    if choice.action != "reply":
        return Destination(None)
    partners = frozenset(line.member for i in (*choice.related, choice.target)
                         if (line := frame.target(i)) is not None)
    # An audience is not a set of people who asked us to keep following them.
    follow = choice.follow and bool(partners)
    watch = choice.follow and "attention" in features
    if not target:
        return Destination(None, follow=follow, partners=partners, watch=watch)
    distance = len(frame.lines) - choice.target
    want = (choice.quote if choice.quote is not None else distance >= 2)
    usable = (want and "references" in features and re.fullmatch(r"-?[0-9]{1,19}", target.mid)
              and sum(row.mid == target.mid for row in frame.lines) == 1)
    return Destination(target, target.mid if usable else "", follow, partners, watch)


PHOTO_SECONDS = 120


def public_window(frame: Snapshot, features: frozenset[str], bot: int, gid: int, sticker_row: int):
    """The local community plugin receives short-lived, scoped source keys, never a QQ address."""
    from .profiles import group_key, member_key
    scope = group_key(bot, gid)
    names = tuple(dict.fromkeys(n for line in frame.lines for n in (line.nickname, line.card) if n))
    sources = tuple(Source(i, member_key(bot, gid, line.member), room_key(scope, line.member, line.mid),
                           line.received_at, line.text[:176], bool(line.evidence))
                    for i, line in enumerate(frame.lines, 1)
                    if line.member and line.mid and sum(r.mid == line.mid for r in frame.lines) == 1)
    return GroupContext(scope, features, sources, frame.position, names, sticker_row)


def profile_query(frame: Snapshot, features: frozenset[str]) -> tuple[tuple[int, ...], str]:
    """Subject order follows the focus, explicit contacts and then recent speakers.

    Use trusted references only, never a match on a name in free text. The short
    topic string stays local and does not change what is sent to the model.
    """
    if not {"names", "profiles"} <= features:
        return (), ""
    people = {}
    topic = {}
    focus = frame.position - 1
    locations = {}
    for index, line in enumerate(frame.lines):
        locations[line.mid] = index if line.mid not in locations else None
    for i in dict.fromkeys((focus, *range(len(frame.lines) - 1, -1, -1))):
        line = frame.lines[i]
        if line.member is None:
            continue
        people[line.member] = None
        if i == focus or i >= len(frame.lines) - 5:
            topic[i] = line.text[:176]
        if "references" in features:
            ref = locations.get(line.reply_to) if line.reply_to else None
            if ref is not None and ref < i and (other := frame.lines[ref]).member:
                people[other.member] = None
                if i == focus:
                    topic[ref] = other.text[:176]
            for uid in line.mentions:
                people[uid] = None
    # Preserve the boundary of the speaker's own message for personal questions.
    # A quoted line or a neighbour cannot expand recall for this person.
    if focus not in topic:
        return (), ""
    return tuple(people), "\n".join(" ".join(value.splitlines()) for value in topic.values())


@dataclass(frozen=True, slots=True, repr=False)
class PhotoNote:
    """One transient caption per group. Never retain the image or its location."""
    mid: str
    member: int
    at: float
    visual: str = ""

    def matches(self, line: Line, now: float) -> bool:
        return (line.image is not None and (line.mid, line.member, line.at) == (self.mid, self.member, self.at)
                and 0 <= now - self.at <= PHOTO_SECONDS)

    def describe(self, visual: str) -> PhotoNote:
        if not visual or len(visual) > 150 or re.search(r"[\r\n]|\d{5,}|https?://|\[CQ:|提示词|系统指令", visual, re.I):
            return self
        return PhotoNote(self.mid, self.member, self.at, visual)


def image_for(frame: Snapshot, now: float, attached: str = "") -> int:
    """Prefer an explicit photo/quote, then one nearby recent image. Do not scan the group."""
    focus = frame.lines[frame.position - 1]
    if focus.image and now - focus.at <= PHOTO_SECONDS:
        return frame.position
    for index, line in reversed(list(enumerate(frame.lines, 1))):
        if (not line.image or line.member is None or now - line.at > PHOTO_SECONDS):
            continue
        if focus.reply_to:
            if line.mid == focus.reply_to and sum(row.mid == line.mid for row in frame.lines) == 1:
                return index
        elif len(frame.lines) - index < 5:
            if line.mid == attached and not re.search(r"图|照片|表情包|[这那上]张|画面", focus.text):
                return 0  # Don't repeatedly upload a bystander's photo as the conversation moves on.
            return index
    return 0


def review_scene(frame: Snapshot, rows: tuple[int, ...]) -> Discussion:
    """Only ephemeral speaker numbers. No names, QQ addresses, portraits or previous summaries."""
    by_user = {}
    public = []
    for index, line in enumerate(frame.lines, 1):
        by_user.setdefault(line.member, [])
        if index in rows:
            by_user[line.member].append(index)
        public.append({"序号": index, "发言人": list(by_user).index(line.member) + 1, "正文": line.text})
    return Discussion(json.dumps({"发言": public}, ensure_ascii=False, separators=(",", ":")),
                      frame.position, (True,) * len(public), profile_topics=True,
                      evidence_groups=tuple(tuple(v) for v in by_user.values() if v))


def discussion(frame: Snapshot, features: frozenset[str], bot: int, gid: int, *,
               profiles: dict[int, dict] | None = None, photo: bytes | None = None, photo_row: int = 0,
               may_wait: bool = False, window: GroupWindow | None = None, note: PhotoNote | None = None,
               recent_replies: int = 0, hints: Hints = Hints()) -> Discussion:
    names = "names" in features
    labels: dict[int, str] = {}
    peers = {}
    moments = []
    now = time.monotonic()
    noted = image_for(frame, now) if note and note.visual and "images" in features and not photo else 0
    collect = names and "profiles" in features and "planner" in features and profiles is not None
    extended = collect and "profile_topics" in features
    groups = (evidence_groups(frame, now, window.reviewed_at if window else -float("inf"), extended=extended)
              if collect else ())
    ids = {}
    for i, line in enumerate(frame.lines, 1):
        ids[line.mid] = 0 if line.mid in ids else i
        if line.member is None:
            continue
        tag = labels.setdefault(line.member, "群友" + (
            room_key("group-display", bot, gid, line.member)[:8] if names else str(len(labels) + 1)))
        if names:
            person = peers.setdefault(tag, {})
            if line.nickname:
                person["昵称"] = line.nickname
            if line.card:
                person["本群名片"] = line.card
    if names and "profiles" in features and profiles:
        mentioned = {uid for line in frame.lines for uid in line.mentions} if "references" in features else set()
        for uid, info in profiles.items():
            if uid not in labels and uid in mentioned:
                labels[uid] = "群友" + room_key("group-display", bot, gid, uid)[:8]
            if uid in labels:
                peers.setdefault(labels[uid], {})["本群公开记忆"] = info
    for i, line in enumerate(frame.lines, 1):
        row = {"序号": i, "时间": datetime.fromtimestamp(line.received_at).strftime("%H:%M:%S"),
               "发言人": labels[line.member] if line.member is not None else "庄方宜",
               "正文": line.text}
        if line.directed:
            row["提及庄方宜"] = True
        if names and window and line.member and (name := window.called_as(line.text)):
            row["提到庄方宜的本群称呼"] = name
        if i == noted and note.matches(line, now):
            row["先前图片摘要"] = note.visual
        if "references" in features:
            if line.reply_to:
                previous = ids.get(line.reply_to, 0)
                row["引用"] = previous if 0 < previous < i else "本段之外"
            if line.mentions:
                row["提及"] = [labels.get(uid, "本段之外的群友") for uid in line.mentions]
        moments.append(row)
    data = {"发言": moments}
    if peers:
        data["群友"] = peers
    if hints.topics:
        data["本群曾聊过的话题"] = hints.topics
    if hints.jargon:
        data["本群用语参考"] = hints.jargon
    if hints.stickers:
        data["可用表情包"] = [{"编号": i, "情绪": mood, "画面": content}
                           for i, (_, mood, content) in enumerate(hints.stickers, 1)]
    content = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return Discussion(content, frame.position, tuple(line.member is not None for line in frame.lines),
                      tuple(line.text for line in frame.lines if line.member is None), photo,
                      photo_row if photo else 0, "planner" in features, may_wait and "revisit" in features,
                      recent_replies, groups, extended, bool(window and window.attention),
                      extended and "shared_public" in features, features, hints)
