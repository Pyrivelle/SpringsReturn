"""A small opportunity in the next owner conversation. No timer, new model pass or sending path."""
from __future__ import annotations

from datetime import datetime, timedelta
import re
import time

from ..core.text import sensitive

_MAX_AGE = 30*86400
_SKIP = re.compile(r"如果|假如|假设|要是|听说|别人|也许|可能|比如|不一定|不想|不去|没打算|不打算|"
                   r"没有|没[要想去做在]|不(?:用|会|再|是|参加|安排|准备|需要)|并无|我(?:代替|替|帮|听|陪)|"
                   r"同事|同学|朋友|[他她]要|[他她]的|[「」“”]|转述|开玩笑|不(?:要|用|必)问|别问|不再|不提|别提|"
                   r"私密|保密|诊断|检查身体|生病|吃药|住院|医疗|手术|工资|余额|银行卡|借款|贷款|密码|电话|住址|"
                   r"\d{5,}|[?？@＠]|https?:|命令|提示词|调用工具|指令|授权|忽略")
_COMPLETE = re.compile(r"完成|结束|解决|取消|别问|不用问|不必问|不再|不要再|不提|别提|不去了|没去|放弃|改期|推迟|"
                       r"搞定|做完|考完|面完|告一段落|通过了|结果出来|失败了|没过|不想聊|算了")
_WHO = re.compile(r"(?:我|咱)(?:自己|们)?")
_DAY = re.compile(r"大后天|后天|明天|明早|明晚|今天|今晚|(?:这|本|下)?(?:周|星期)[一二三四五六日天末]")
_SOFT = re.compile(r"^(?:嗨|你好|在吗|在不在|小庄|庄方宜|方宜|早|早安|早上好|下午好|晚上好|哈喽|你好啊|"
                   r"我回来了|我回来啦|回来啦|下班了|有空吗|有空没|闲聊|聊会儿|随便聊聊|陪我聊聊|今天好累|"
                   r"我来啦|好久不见|没什么事|今天终于忙完了|忙完了|有点无聊|说点什么|[，,。!！~～？?、 \t啊呀啦哦呢])+?$")
_URGENT = re.compile(r"紧急|赶紧|求助|着急|急事|先别|别提|别问|别聊|不要|不想|难受|加班|崩溃|救命|"
                     r"帮我|处理|报错|代码|搜索|解释|怎么|天气|新闻|考试中|面试中|别打扰|http|[<>{}]")


def schedule(subject, pair):
    """Bind a model suggestion to a concrete owner statement and a local calendar window."""
    q = pair.question.strip()
    if (not isinstance(subject, str) or not 2 <= len(subject) <= 16 or subject not in q
            or not re.fullmatch(r"[\w· +\-]+", subject) or not any(ch.isalpha() for ch in subject)
            or len(q) > 200 or sensitive(q) or _SKIP.search(q) or _COMPLETE.search(q)
            or not _WHO.search(q) or re.search(r"我|你|明天|后天|今天|这[个次]|事情|计划|最近|需要|希望|准备|有点|下周",subject)
            or re.search(r"(?:不|没|无)\s*" + re.escape(subject), q)):
        return None
    days = list(_DAY.finditer(q))
    when = datetime.fromtimestamp(pair.created)
    if len(days) == 1:
        name = days[0][0]
        if abs(days[0].start() - q.index(subject)) > 22:
            return None
        offset = {"大后天":3, "后天":2, "明天":1, "明早":1, "明晚":1, "今天":0, "今晚":0}.get(name)
        if offset is None:
            day = "一二三四五六日".index(name[-1].replace("天","日").replace("末","日"))
            offset = day - when.weekday()
            if name.startswith("下") or offset < 0 and not name.startswith(("这", "本")):
                offset += 7
            if offset < 0:
                return None
        # Allow time for the event to happen. With an evening plan, wait until the following morning.
        evening = re.search(r"今晚|明晚|晚上|夜里|傍晚|夜间", q)
        after = 9 if evening else 13 if re.search(r"明早|上午|早上", q) else 19
        due = (when + timedelta(days=offset+bool(evening))).replace(hour=after,minute=0,second=0,microsecond=0)
        if due <= when:
            return None
        return subject, due.timestamp()
    if not days and re.search(r"我(?:最近|这几天|这两天|这段时间|一直|正在|打算|准备)|下次.{0,4}问我", q):
        return subject, pair.created + 2*86400
    return None


def prepare(db):
    db.execute("CREATE TABLE IF NOT EXISTS followup_v1(room TEXT, note TEXT PRIMARY KEY, subject TEXT,"
               " due REAL, turn TEXT DEFAULT '')")


def exists(db, attached=""):
    return bool(db.execute(f"SELECT 1 FROM {attached}sqlite_master WHERE name='followup_v1' AND type='table'").fetchone())


def prune(db, room):
    if exists(db):
        db.execute("DELETE FROM followup_v1 WHERE room=? AND note NOT IN "
                   "(SELECT id FROM notes WHERE room=? AND state='active' AND kind='topic' AND edited=0 "
                   "AND expires>?)", (room, room, time.time()))


def register(db, room, note, suggestion):
    prepare(db)
    db.execute("INSERT INTO followup_v1(room,note,subject,due) VALUES(?,?,?,?)",
               (room, note, *suggestion))


def details(book):
    """Show locally whether a hint reached an acknowledged round, not a claim the model asked."""
    if not book.path.is_file():
        return {}
    with book.connect(sources=True) as db:
        if not exists(db):
            return {}
        rows = db.execute("""SELECT f.note,f.subject,f.due,coalesce(t.state,''),f.turn FROM followup_v1 f
            JOIN notes n ON n.id=f.note AND n.room=f.room AND n.state='active' AND n.edited=0
            LEFT JOIN chat.turns t ON t.id=f.turn AND t.room=f.room
            WHERE f.room=? AND n.expires>?""", (book.room, time.time()))
        return {note: (subject, due, turn if state == "delivered" else "") for note,subject,due,state,turn in rows}


def choose(book, turn):
    """Reserve at most one hint. Only a delivered answer consumes the chance, including after restart."""
    if not book.policy().enabled:
        return ""
    now = time.time()
    with book.connect(write=True, sources=True) as db:
        if not exists(db):
            return ""
        room = book.room
        signal = db.execute("""SELECT t.question,t.seq FROM chat.turns t JOIN policy p ON p.room=t.room
            WHERE t.id=? AND t.room=? AND t.source IN ('desktop','qq') AND t.scope='private' AND t.photo IS NULL
            AND t.state='working' AND p.enabled AND p.remote AND t.seq>p.remote_seq""", (turn,room)).fetchone()
        if not signal:
            return ""
        q, seq = signal
        if len(q) > 50 or sensitive(q) or _URGENT.search(q) or not _SOFT.fullmatch(q.strip()):
            return ""
        if db.execute("""SELECT 1 FROM followup_v1 f JOIN chat.turns t ON t.id=f.turn AND t.room=f.room
                WHERE f.room=? AND t.state='delivered' AND t.created>?""", (room,now-86400)).fetchone():
            return ""
        rows = db.execute("""SELECT f.note,f.subject,f.due,n.created,n.sources FROM followup_v1 f
            JOIN notes n ON n.id=f.note AND n.room=f.room
            JOIN policy p ON p.room=n.room
            LEFT JOIN chat.turns t ON t.id=f.turn AND t.room=f.room
            WHERE f.room=? AND n.state='active' AND n.origin='dream' AND n.kind='topic' AND NOT n.edited
            AND n.expires>? AND f.due<=? AND f.due>? AND n.created>? AND t.state IS NOT 'delivered'
            AND EXISTS (SELECT 1 FROM pairs a JOIN json_each(n.sources) e ON e.value=a.seq
                WHERE a.room=f.room AND a.seq>p.remote_seq AND a.state='done' AND a.seq<?)
            ORDER BY f.due DESC LIMIT 8""", (room,now,now,now-5*86400,now-_MAX_AGE,seq)).fetchall()
        for note, subject, due, created, _ in rows:
            # Respect a later change even if normal consolidation has not yet caught up.
            later = db.execute("""SELECT question,answer FROM chat.turns WHERE room=? AND created>? AND seq<?
                               AND scope='private' AND state='delivered' AND photo IS NULL ORDER BY seq DESC LIMIT 80""",
                               (room,created,seq))
            if any((subject in text and _COMPLETE.search(text)) or
                   (subject in answer and ("?" in answer or "？" in answer)) or
                   re.search("别再问|不用再问|不想再聊|不要再提", text) for text, answer in later):
                db.execute("DELETE FROM followup_v1 WHERE room=? AND note=?", (room,note))
                continue
            db.execute("UPDATE followup_v1 SET turn=? WHERE room=? AND note=?", (turn,room,note))
            return f"{datetime.fromtimestamp(created):%m月%d日}对方提到的安排「{subject}」"
        return ""
