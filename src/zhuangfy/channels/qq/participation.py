"""Short-lived, per-socket group attention. No model calls, persistence or delivery here."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, replace
import random
import re
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .images import ImageReference
    from .onebot import Incoming, ReplyLimiter


@dataclass(frozen=True, slots=True)
class Pace:
    label: str
    frequency: float
    view_gap: int
    reply_gap: int

    @property
    def probability(self) -> float:
        # MaiBot's talk_value selects a batch for consideration, never a send.
        return self.frequency ** 2


PACES = {
    "quiet": Pace("安静", 0.30, 60, 180),
    "balanced": Pace("均衡", 0.50, 30, 90),
    "lively": Pace("活跃", 0.70, 15, 45),
}
CONTEXT_SECONDS = 180
MAX_CONTEXT_MESSAGES = 30
MAX_AGE = 45
TOPIC_SECONDS = 90
MAX_FOLLOWUPS = 2
PRIORITY_GAP = 8
MIN_REVIEW, MAX_REVIEW = 8, 24
# Natural group debounce. Recompute the deadline on each additional message.
QUIET, ACTIVE, SAME, OTHER, MAX_BATCH, CALLED = 2.5, 6.0, 2.5, 1.0, 10.0, 2.0
_CALL = re.compile(r"^(?:嗨|请问|那个|诶|哎|喂)?[，,、！! \t]*(?:庄方宜|小庄|方宜|庄天师)")
_NAME = re.compile(r"庄方宜|小庄|方宜|庄天师")
_DIRECT = re.compile(r"^(?:$|[，,、！!~～？?：:\s]|你|您|在吗|在不在|帮|请|来|觉得呢|怎么看|出来|看看|说说|快|晚上好|早安|晚安|呢[？！?!。~～]*$)")
_GREETING = re.compile(r"(?:^|[，,。！!？?\s])(?:嗨|请问|那个|诶|哎|喂|早安|晚安|你好)?[，,、！! \t]*$")
_LABEL = re.compile(r"[\w· -]{2,20}")
_FACES = re.compile(r"(?:\[表情(?:：[^]]{1,18})?\]\s*)+")
_NOISE = re.compile(r"(?:[哈啊额哦嗯噢欸哇嘿呵嘻唉嗷草好笑呃诶昂呀啦6]+|收到|好的|好哒|谢谢|ok|[+＋]1)[!！。~～…\s]*", re.I)
_GREETING_ONLY = re.compile(
    r"(?:(?:大家|各位|群友们|朋友们)[，,、\s]*)?"
    r"(?:早{1,3}|早安|早上好|上午好|中午好|午安|下午好|晚上好|晚安|大家好|嗨|哈喽)"
    r"[呀啊哇啦哟哦噢吖喽咯]*[^\w\[\]]*(?:\[表情(?:：[^]]{1,18})?\]\s*)*"
)


def spaced(times: deque[float], now: float, limit: int) -> bool:
    """Allow a pair close together, then spread the remaining slots across the hour."""
    if len(times) >= limit:
        return False
    if len(times) < 2:
        return True
    interval = 3600 / (limit - 1)
    return all(now - stamp >= i * interval for i, stamp in enumerate(reversed(times)))


@dataclass(frozen=True, slots=True)
class Line:
    at: float
    member: int | None = field(repr=False)  # None denotes our own confirmed message.
    mid: str = field(repr=False)
    text: str = field(repr=False)
    nickname: str = field(default="", repr=False)
    card: str = field(default="", repr=False)
    reply_to: str = field(default="", repr=False)
    mentions: tuple[int, ...] = field(default=(), repr=False)
    image: ImageReference | None = field(default=None, repr=False)
    directed: bool = False
    # Freeze the wall clock with the message. Monotonic 'at' is for timers only.
    received_at: float = field(default_factory=lambda: time.time(), compare=False, repr=False)
    evidence: bool = field(default=False, repr=False)

    @classmethod
    def incoming(cls, msg: Incoming, at: float, features: frozenset[str]) -> Line:
        names, refs = "names" in features, "references" in features
        evidence = (names and "profiles" in features and "planner" in features
                    and (msg.plain or (msg.addressed_text and "profile_topics" in features))
                    and not (msg.reply_to or msg.mentions or msg.face or msg.image or msg.image_count)
                    and not msg.text.startswith(("/", "／", "!", "！", "#", "@", "＠"))
                    and len(msg.text) <= 160 and msg.text.isprintable())
        return cls(at, msg.user_id, msg.message_id, msg.text,
                   msg.nickname if names else "", msg.card if names else "",
                   msg.reply_to if refs else "", msg.mentions if refs else (),
                   msg.image if "images" in features else None, msg.directed,
                   msg.received_at, evidence)


@dataclass(frozen=True, slots=True, repr=False)
class Snapshot:
    """Row numbers always refer to this snapshot, even after the live deque rolls."""
    lines: tuple[Line, ...]
    position: int

    def target(self, index: int) -> Line | None:
        if type(index) is int and 1 <= index <= len(self.lines):
            line = self.lines[index - 1]
            if line.member is not None:
                return line
        return None


@dataclass(slots=True)
class Batch:
    message: Incoming = field(repr=False)
    cue: str
    first: float
    due: float
    count: int = 1
    called_by: float = float("inf")
    # Capture the history *before* the focus message enters a full ring.
    previous: tuple[Line, ...] | None = field(default=None, repr=False)
    focus: Line | None = field(default=None, repr=False)
    requested: bool = False
    response: bool = False  # Decided by authenticated input, never by the model.
    skipped: str = ""


class GroupWindow:
    """Only verified, explicitly enabled groups get a window. All times are monotonic."""

    def __init__(self, pace: Pace | None, context_size: int = 0, *, features=frozenset()):
        if type(context_size) is not int or not 0 <= context_size <= MAX_CONTEXT_MESSAGES:
            raise ValueError("invalid group context size")
        self.pace = pace
        self.context_size = context_size
        self.features = frozenset(features)
        self.planner = "planner" in self.features
        self.attention = bool(self.planner and pace and "attention" in self.features)
        self.pending: Batch | None = None
        self._lines: deque[Line] = deque(maxlen=context_size or 12)
        self._seen: deque[tuple[int, str]] = deque(maxlen=256)
        self._previous = -float("inf")
        self._member = None
        self.revision = 0
        self.addressed = 0
        self._partners: frozenset[int] = frozenset()
        self._until = 0.
        self._followups = 0
        self._watch_until = 0.
        self._looks = 0
        self._interval: float | None = None
        self.serial = 0
        self.reviewed_at = -float("inf")
        self.self_names: tuple[str, ...] = ()

    def add_self_names(self, *names: str):
        """Only called with this account's verified login/member data."""
        if "names" in self.features:
            accepted = [name for name in names if _LABEL.fullmatch(name)
                        and any(c.isalpha() for c in name) and not re.search(r"\d{5,}", name)]
            self.self_names = tuple(dict.fromkeys((*self.self_names, *accepted)))

    def called_as(self, text: str) -> str:
        for name in self.self_names:
            pattern = re.escape(name)
            if name.isascii():
                pattern = r"(?<![a-zA-Z0-9_])" + pattern + r"(?![a-zA-Z0-9_])"
            if re.search(pattern, text, re.I):
                return name
        return ""

    @property
    def buffered(self) -> int:
        return len(self._lines)

    @property
    def recent_lines(self) -> tuple[Line, ...]:
        return tuple(self._lines)

    def _line(self, line: Line):
        compact = " ".join(line.text[:320].split())
        compact = "".join(c for c in compact if c.isprintable())
        if compact:
            self._lines.append(replace(line, text=compact[:176]))
            self.serial += 1

    def before(self, msg: Incoming, now: float) -> Snapshot:
        self._expire(now)
        return Snapshot((*self._lines, Line.incoming(msg, now, self.features)), len(self._lines) + 1)

    def _expire(self, now: float):
        if self.context_size:
            return  # An explicitly sized ring rolls by count, even in a quiet group.
        while self._lines and now - self._lines[0].at > CONTEXT_SECONDS:
            self._lines.popleft()

    def mention(self, msg: Incoming, now: float) -> bool:
        # A direct request supersedes any speculative answer, even during generation.
        key = (msg.user_id, msg.message_id)
        if key in self._seen:
            return False
        self._seen.append(key)
        self.pending = None
        self.revision += 1
        self.leave()
        if (not msg.text.startswith("/") and (not msg.image or "images" in self.features)
                and (not msg.face or "images" in self.features)
                and (not msg.mentions or "references" in self.features)):
            self._line(Line.incoming(msg, now, self.features))
        self._previous, self._member = now, msg.user_id
        return True

    def leave(self):
        self._partners, self._until, self._followups = frozenset(), 0., 0
        self._watch_until, self._looks = 0., 0

    def watching(self, now: float) -> bool:
        return self.attention and now < self._watch_until and self._looks > 0

    @property
    def attention_status(self) -> tuple[float, int]:
        return self._watch_until, self._looks

    def watch(self, now: float) -> bool:
        """No timer or polling. Consecutive decisions cannot renew their own allowance."""
        if not self.attention:
            return False
        if self._watch_until:
            if not self.watching(now):
                self.leave()
                return False
        else:
            self._watch_until, self._looks = now + TOPIC_SECONDS, MAX_FOLLOWUPS
        # A different speaker can have arrived while the Planner was deciding.
        if self.pending and self.pending.cue == "chat":
            self.pending.cue = "watch"
        return True

    def _call(self, text: str) -> tuple[bool, bool]:
        matches = list(_NAME.finditer(text))
        if name := self.called_as(text):
            matches.extend(re.finditer(re.escape(name), text, re.I))
        addressed = any((_GREETING.search(text[:m.start()])
                         and (_DIRECT.match(text[m.end():]) or _GREETING_ONLY.fullmatch(text[m.end():])))
                        or (_GREETING_ONLY.fullmatch(text[:m.start()]) and not text[m.end():].strip("？！?!。 ~～"))
                        or (re.search(r"(?:你呢|你怎么看|你觉得呢|你说呢|怎么看|在吗)[，,？? ]*$", text[:m.start()])
                            and not text[m.end():].strip("？！?!。 ~～"))
                        for m in matches)
        return bool(matches), addressed

    def following(self, member: int, now: float) -> bool:
        return member in self._partners and now <= self._until and self._followups < MAX_FOLLOWUPS

    def confirmed(self, mid: str, body: str, now: float, *, target: Line | None = None,
                  follow: bool = False, quoted: bool = False, partners: frozenset[int] = frozenset(),
                  watch: bool = False):
        self._line(Line(now, None, mid, body, reply_to=target.mid if quoted and target else ""))
        self.revision += 1
        if self.pending and self.pending.cue == "revisit":
            self.pending = None
        if not partners and target and target.member is not None:
            partners = frozenset((target.member,))
        if self.attention and (watch or follow):
            if self.watch(now):
                self._partners, self._until = (partners if follow else frozenset()), self._watch_until
        elif follow and partners and self.pace:
            continuing = now <= self._until and not self._partners.isdisjoint(partners)
            self._followups = self._followups + 1 if continuing else 0
            self._partners, self._until = partners, now + TOPIC_SECONDS
        else:
            self.leave()

    def push(self, msg: Incoming, now: float) -> bool:
        """Only a quote of our own acknowledged message can elevate a quote."""
        if (msg.directed or not (msg.plain or msg.contextual)
                or ((msg.image or msg.image_count or msg.face) and "images" not in self.features)
                or (msg.mentions and "references" not in self.features)
                or msg.text.startswith(("/", "／", "@", "＠", "!", "！", "#", "[CQ:"))
                or not any(c.isalnum() for c in msg.text)):
            return False
        self._expire(now)
        if self._watch_until and now >= self._watch_until:
            self.leave()
        mention, called = self._call(msg.text) if self.attention else (False, False)
        if msg.reply_to:
            matches = [line for line in self._lines if line.mid == msg.reply_to]
            if (len(matches) == 1 and matches[0].member is None
                    and now - matches[0].at <= CONTEXT_SECONDS and not msg.mentions):
                cue = "quote"
            elif "references" in self.features:
                cue = "name" if mention else "chat"
            else:
                return False
        elif msg.mentions:
            cue = "name" if mention else "chat"
        elif _CALL.match(msg.text) or (self.planner and (_NAME.search(msg.text) or self.called_as(msg.text))):
            cue = "name"
        elif self.following(msg.user_id, now):
            cue = "follow"
        else:
            cue = "chat"
        if cue == "chat" and self.watching(now):
            cue = "watch"
        response = self.attention and (cue in ("quote", "follow")
                                       or (cue == "name" and called and not msg.mentions))
        key = (msg.user_id, msg.message_id)
        if key in self._seen:
            return False
        self._seen.append(key)
        if self.pending and self.pending.cue == "revisit":
            self.pending = None
        line = Line.incoming(msg, now, self.features)
        if (self.pace is None or (cue in ("chat", "follow", "watch") and
                                   (_NOISE.fullmatch(msg.text) or _FACES.fullmatch(msg.text)
                                    or _GREETING_ONLY.fullmatch(msg.text)))):
            # Keep greetings in context without opening a batch or displacing its topic.
            # A direct call, @ or verified quote still follows its usual path.
            if self.context_size or self.features:
                self._line(line)
            return False
        batch = self.pending
        if batch is None:
            delay = QUIET if now - self._previous > 30 else ACTIVE
            if msg.image and msg.text == "[图片]":
                delay = max(delay, 4.)
            self.pending = batch = Batch(msg, cue, now, now + delay, response=response)
        else:
            batch.count += 1
            batch.due = now + (SAME if self._member == msg.user_id else OTHER)
            # Keep a call addressed to us ahead of an unrelated speaker. The
            # caller's own follow-up can complete a sentence split over bubbles.
            same = batch.message.user_id == msg.user_id
            if ((not batch.response or response or same) and
                    (cue in ("name", "quote") or batch.cue in ("chat", "watch")
                     or (batch.cue == "follow" and cue == "follow") or same)):
                batch.message = msg
                batch.response = response or (same and batch.response)
                if cue not in ("chat", "watch") and (cue != "follow" or batch.cue in ("chat", "watch")):
                    batch.cue = cue
        if cue not in ("chat", "watch"):
            batch.called_by = min(batch.called_by, now + CALLED)
            self.revision += 1
        if batch.message is msg:
            batch.focus = line
            if self.context_size:
                batch.previous = tuple(self._lines)
        self._line(line)
        batch.due = min(batch.due, batch.first + MAX_BATCH, batch.called_by)
        self._previous, self._member = now, msg.user_id
        return True

    def context(self, msg: Incoming, now: float, previous: tuple[Line, ...] | None = None) -> str:
        """Local labels express speaker changes without exporting account metadata."""
        self._expire(now)
        labels = {}
        result = []
        for line in self._lines if previous is None else previous:
            if (line.member, line.mid) == (msg.user_id, msg.message_id):
                continue
            if line.member is None:
                who = "庄方宜"
            elif line.member == msg.user_id:
                who = "本条发言者"
            else:
                who = labels.setdefault(line.member, f"群友{len(labels) + 1}")
            result.append(f"{who}　{line.text}")
        return "\n".join(result)

    def snapshot(self, batch: Batch, now: float) -> Snapshot:
        """Include replies arriving during debounce, even when an earlier call kept priority."""
        self._expire(now)
        msg = batch.message
        lines = tuple(self._lines)
        pos = next((i for i, line in enumerate(lines)
                    if (line.member, line.mid) == (msg.user_id, msg.message_id)), -1)
        # If the focus has already rolled out, the whole ring is newer.
        after = lines[pos + 1:]
        before = batch.previous if batch.previous is not None else lines[:max(pos, 0)]
        recent = (before + after)[-(self.context_size or 12):]
        position = len(recent) - len(after)
        focus = batch.focus or Line.incoming(msg, batch.first, self.features)
        return Snapshot((*recent[:position], focus, *recent[position:]), position + 1)

    def observation(self, batch: Batch, now: float) -> tuple[str, int]:
        frame = self.snapshot(batch, now)
        return self.context(batch.message, now, frame.lines), len(frame.lines) - frame.position

    def wait_once(self, batch: Batch, now: float, seconds: int = 0) -> bool:
        """One cancellable second look. Never wake after a send or on an empty chat."""
        if (not self.pace or "revisit" not in self.features or self.pending or self.addressed
                or batch.cue == "revisit" or now - batch.first >= MAX_AGE - MIN_REVIEW):
            return False
        times = sorted({line.at for line in self._lines if line.member is not None})
        requested = seconds > 0
        if not requested:
            if len(times) < 2:
                return False
            current = (times[-1] - times[0]) / (len(times) - 1)
            seconds = (current + self._interval) / 2 if self._interval is not None else current
            self._interval = current
        # Count a silent gap from the last incoming bubble, including debounce.
        # A planner's deliberate pause starts at the time of its decision.
        start = now if requested else times[-1]
        due = max(now, start + min(MAX_REVIEW, max(MIN_REVIEW, seconds)))
        if due > batch.first + MAX_AGE:
            return False
        self.pending = replace(batch, cue="revisit", due=due, requested=requested)
        return True

    def available(self, batch: Batch, now: float, limiter: ReplyLimiter) -> bool:
        if self.addressed or now - batch.first > MAX_AGE:
            return False
        ordinary = batch.cue in ("chat", "revisit")
        delay, capped = limiter.check(batch.message, now, response=batch.response, minimum=self.pace.reply_gap
                                      if ordinary and not self.planner else 0)
        if delay or capped:
            return False
        limit = limiter.settings.group_max_replies_per_hour
        sent = limiter.sent_hours[f"group:{batch.message.group_id}"]
        if self.attention or batch.cue in ("name", "quote"):
            return True
        if self.planner or batch.cue == "follow":
            return len(sent) < limit - limit // 4
        return spaced(sent, now, limit - limit // 4)

    def select(self, now: float, limiter: ReplyLimiter) -> Batch | None:
        """Apply the shared rolling budgets before choosing whether to consult a model."""
        batch = self.pending
        if self.pace is None or not batch or batch.due > now:
            return None
        gid = batch.message.group_id
        if batch.cue == "watch":
            if not self.watching(now):
                batch.cue = "chat"
            elif self.following(batch.message.user_id, now) and not (batch.message.mentions or batch.message.reply_to):
                batch.cue, batch.response = "follow", True
        if batch.cue == "follow" and self.attention and not self.following(batch.message.user_id, now):
            batch.cue, batch.response = "chat", False
        views = limiter.response_views[gid] if batch.response else limiter.view_hours[gid]
        if self.planner or batch.cue == "follow":
            delay, capped = limiter.check(batch.message, now, response=batch.response)
            if views and batch.cue in ("name", "quote", "follow", "revisit", "watch"):
                delay = max(delay, views[-1] + PRIORITY_GAP - now)
            if delay > 0.001 and not capped and now + delay <= batch.first + MAX_AGE:
                batch.due = now + delay
                return None
        self.pending = None
        if not self.available(batch, now, limiter):
            _, capped = limiter.check(batch.message, now, response=batch.response)
            batch.skipped = ("stale" if self.addressed or now - batch.first > MAX_AGE
                             else "quota" if capped else "cooldown")
            return None
        ordinary = batch.cue in ("chat", "revisit")
        gap = (0 if self.planner else self.pace.view_gap) if ordinary else PRIORITY_GAP
        if views and now - views[-1] < gap:
            batch.skipped = "cooldown"
            return None
        while views and now - views[0] >= 3600:
            views.popleft()
        # A model that often declines should not generate unlimited paid requests.
        limit = limiter.settings.group_max_replies_per_hour
        if batch.response:
            if not limiter.reserve_response_view(gid, now):
                batch.skipped = "view_cap"
                return None
            self._consume(batch)
            return batch
        if len(views) >= 3 * limit:
            batch.skipped = "view_cap"
            return None
        if ordinary or batch.cue == "follow":
            budget = 3 * limit if self.attention else 3 * limit - limit // 2
            if len(views) >= budget or (ordinary and not self.planner and not spaced(views, now, budget)):
                batch.skipped = "view_cap"
                return None
        if ordinary and random.random() >= self.pace.probability:
            scheduled = batch.cue == "chat" and self.wait_once(batch, now)
            batch.skipped = "resample" if scheduled else "sample"
            return None
        views.append(now)
        self._consume(batch)
        return batch

    def _consume(self, batch: Batch):
        if batch.cue in ("follow", "watch") and self.attention:
            self._looks = max(0, self._looks - 1)
            if not self._looks:
                self._partners = frozenset()
