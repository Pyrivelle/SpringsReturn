"""Controlled public chat samples. There is deliberately no host, QQ, history or memory handle."""
from __future__ import annotations

from dataclasses import dataclass, replace
import json
import time

from ..core.community import Hints
from ..core.group import LISTENING_REASONS, Discussion, GroupTurn
from ..llm import group, group_planner
from ..observability.group_activity import ACTIONS, RESULTS
from ..persona.packs import ZHUANG_FANGYI_V1


@dataclass(frozen=True)
class Example:
    name: str
    cue: str
    messages: tuple[tuple[str, str], ...]
    plan: str
    reply: str
    hints: Hints = Hints()

    def content(self):
        data = {"发言": [{"序号": i, "发言人": who, "正文": text}
                       for i, (who, text) in enumerate(self.messages, 1)]}
        if self.hints.topics:
            data["本群曾聊过的话题"] = self.hints.topics
        if self.hints.jargon:
            data["本群用语参考"] = self.hints.jargon
        if self.hints.stickers:
            data["可用表情包"] = [{"编号": i, "情绪": mood, "画面": body}
                               for i, (_, mood, body) in enumerate(self.hints.stickers, 1)]
        return json.dumps(data, separators=(",", ":"), ensure_ascii=False)


CASES = (
    Example("几个人聊同一件事", "chat", (("甲", "终于把天文望远镜架起来了。"), ("乙", "我连三脚架都扛来了。"),
                                 ("丙", "这时云来齐了。")),
            '{"action":"reply","intent":"顺着天气接个玩笑","after_reply":"continue"}', "看来今晚是云来观测咱们。"),
    Example("换人后继续关注", "watch", (("甲", "上次那台老相机冲出来了。"), ("庄方宜", "底片居然还在。"),
                                   ("乙", "等等，我翻一下那张老照片。")),
            '{"action":"watch","reason":"listening","focus":[1,3]}', ""),
    Example("直接问庄方宜", "at", (("甲", "准备去看日出了。"), ("乙", "小庄，带长焦还是广角？")),
            '{"action":"reply","target":2,"intent":"只说自己的选择"}', "我带广角，想把山脊和晨雾都留下来。"),
    Example("等人说完", "chat", (("甲", "我今天碰到一件很有意思的事。"), ("甲", "你们等我组织一下语言。")),
            '{"action":"wait","seconds":12,"reason":"unfinished","focus":[2]}', ""),
    Example("话题已结束", "follow", (("甲", "那个问题解决了。"), ("乙", "好，先去上课了。")),
            '{"action":"stop","reason":"closed","focus":[1,2]}', ""),
    Example("接上旧话题与群内梗", "chat", (("甲", "这周六的星云摄影还能去吗？"), ("乙", "预报又要云开会了。")),
            '{"action":"reply","intent":"用群内梗调侃观星的天气"}', "上周让云开了会，这周也该轮到星星了吧。",
            Hints(topics=(("星云摄影","改到周六"),), jargon=(("云开会","阴天看不到星星"),))),
    Example("只用已审核的表情", "chat", (("甲", "我拍到了第一张清晰的土星环！"), ("乙", "成了！")),
            '{"action":"sticker","index":1}', "", Hints(stickers=(("simulated","庆祝","小猫鼓掌"),))),
    Example("前文里的早安不用补回", "chat", (("甲", "早上好呀"), ("乙", "早"), ("丙", "我先去上班了。")),
            '{"action":"stop","reason":"nothing_new","focus":[1,2]}', ""),
    Example("群友泛问软件设置", "chat", (("甲", "有人用过 Sakura 吗？"), ("甲", "接模型在哪儿填地址啊？")),
            '{"action":"stop","reason":"unclear","focus":[1,2]}', ""),
    Example("关注时群友补报错", "watch", (("甲", "客户端连不上了。"), ("乙", "你看下提示？"),
                                   ("甲", "只写了 Expecting value，怎么回事？")),
            '{"action":"stop","reason":"others","focus":[2,3]}', ""),
    Example("点名问不熟悉的软件", "at", (("甲", "小庄，你知道我这个 Sakura 报错是怎么回事吗？"),),
            '{"action":"reply","purpose":"help","target":1,"intent":"说明信息不足"}', "这我还真拿不准，光听这个名字看不出哪儿出了问题。"),
    Example("问句也可以是玩笑", "chat", (("甲", "我家猫又把我挤下沙发了。"), ("乙", "谁才是这家的主人啊？")),
            '{"action":"reply","purpose":"chat","intent":"顺着猫占沙发的反差接梗"}', "看样子交房租的只有个站票。"),
)


@dataclass(frozen=True, slots=True)
class Result:
    plan: str
    draft: str
    summary: str
    prompts: tuple[str, ...]


def replay(case: Example, style: str, plan: str, draft: str, *, fixture=None) -> Result:
    """Execute the real public Planner/Replyer validators with two prerecorded outputs by default."""
    if case not in CASES or not 0 < len(style.strip()) <= group.MAX_STYLE_CHARS:
        raise ValueError("invalid sample")
    scene = Discussion(case.content(), len(case.messages), tuple(name != "庄方宜" for name, _ in case.messages),
                       tuple(text for name, text in case.messages if name == "庄方宜"),
                       planner=True, can_revisit=case.cue != "at", attention=True, hints=case.hints,
                       features=frozenset({"stickers"}) if case.hints.stickers else frozenset())
    turn = GroupTurn(scene)
    prompts, outputs = [], []

    def ask(system, context, photo):
        if photo or len(prompts) >= 2:
            raise ValueError("invalid step")
        prompts.append(system + "\n\n" + context)
        value = fixture(system, context) if fixture else (draft if outputs else plan)
        outputs.append(value)
        return value

    answer = group_planner.generate(turn, case.cue, ZHUANG_FANGYI_V1.prompt(), style, ask, log_event=lambda *_: None)
    outcome = RESULTS[turn.issue] if turn.issue else ACTIONS[turn.choice.action]
    if turn.choice.seconds:
        outcome += f" · {max(8, min(24, turn.choice.seconds))} 秒"
    if turn.choice.reason:
        outcome += " · " + LISTENING_REASONS[turn.choice.reason]
    if turn.choice.focus:
        outcome += " · 关注 " + "、".join(f"#{i}" for i in turn.choice.focus)
    if answer:
        subject = f"第 {turn.choice.target} 条" if turn.choice.target else "整个话题"
        outcome += " · " + subject + (" · 送达后继续关注" if turn.choice.follow else "")
        outcome += "\n" + answer
    return Result(outputs[0], outputs[1] if len(outputs) > 1 else "", outcome, tuple(prompts))


def sample_model(case: Example, style: str, model_id: str) -> Result:
    """Optional explicit model sampling, bounded to one selected route and a built-in fictional case."""
    from ..llm import direct
    from ..llm.usage import UsageCollector

    if not model_id:
        raise ValueError("select a model")
    routes = direct.primary_only(direct.select_routes(direct.load_routes(stages=("reply",)), model_id), 30)
    usage = UsageCollector()
    settings = direct.load_settings()
    deadline = time.monotonic() + 30

    def ask(system, context):
        left = deadline - time.monotonic()
        if left < 5:
            raise TimeoutError()
        policy = replace(routes.reply, total_timeout=left, timeout=min(routes.reply.timeout, left))
        return direct.invoke_stage("reply", replace(settings, system_prompt=system, memory_enabled=False),
                                   "", [], context, routes=replace(routes, reply=policy), system_prompt=system,
                                   public_discussion=True, desktop_reply=False, history_turns=0, usage=usage)

    result = replay(case, style, "", "", fixture=ask)
    total = usage.total()
    metrics = (f"输入 {total.input_tokens} · 输出 {total.output_tokens} Token"
               if total.input_tokens is not None and total.output_tokens is not None else "用量未完整提供")
    return replace(result, summary=f"{routes.reply.candidates[0].model} · {metrics}\n{result.summary}")
