"""Per-turn expression brief: total budget, section order, single ownership.

Regression target: the four independently assembled blocks used to exceed the
model client's 2,000-character cap, so the Planner guidance and the CCV2 scene
(both added last) were truncated away. These tests fail if that comes back.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from zhuangfy.agent_v2.planner import PlanDecision, _persona_digest, plan_turn_v2
from zhuangfy.agent_v2.replyer import REPLYER_OUTPUT_RULE
from zhuangfy.persona.character_core_v2 import character_behavior
from zhuangfy.persona.turn_brief import TOTAL_BUDGET, build_turn_brief

PERSONA = (
    "# 角色身份\n\n"
    "你是庄方宜。宏山科学院的人，武陵科学发展区的管代。\n\n"
    "你相信值得追求的未来要一步步落实。\n\n"
    "# 说话方式\n\n"
    "说话自然，带自己的判断和节奏。\n\n"
    "# 记忆\n\n"
    "只把可靠的记录当共同经历。\n"
)

PLAN = PlanDecision(
    social_intent="倾诉通宵改 bug 的疲惫", reply_act="先接住再提醒休息",
    tone="温和克制", attention="用户说要通宵，说很累",
    reply_style="short", confidence=0.85, emotion="关切", emotion_intensity=0.5)
EMOTION = "【当前对话情绪（粗略推断，不是事实或诊断）】\n角色心境：关切；强度：0.55"
SNAPSHOT = ("【关系快照 v7，宿主已确认】层级 L2；可以在对方欢迎的范围内温柔表达；"
            "称呼自然；语气选项：自然。")
SCENE = character_behavior(PERSONA, "我准备通宵一个人扛 Qt 的 bug，真的好累",
                           channel="chat", limit=380).guidance


def brief(**overrides) -> str:
    user_text = overrides.pop("user_text", "今天有点累")
    values = dict(channel="chat", tier="L2", relationship_hint=SNAPSHOT,
                  plan_text=PLAN.prompt(), scene_text=SCENE,
                  emotion_text=EMOTION, extras=())
    values.update(overrides)
    return build_turn_brief(PERSONA, user_text, **values)


class TurnBriefTests(unittest.TestCase):
    def test_brief_is_under_the_model_client_cap_with_every_section(self):
        text = brief(extras=("本轮回复会直接作为语音播放，尽量不超过 160 字。",
                             "对方只是分享图片，没有要求识别清单，抓住一个重点回应即可。"))
        self.assertLessEqual(len(text), TOTAL_BUDGET)
        for label in ("输出", "场合", "关系", "事实", "场景", "策略", "情绪", "备注"):
            self.assertIn(label + "：", text)
        self.assertTrue(text.startswith("【本轮表达简报】"))

    def test_output_rule_and_per_turn_guidance_reach_the_model(self):
        text = brief()
        # Owner rule exactly once, no duplication from the guidance.
        self.assertEqual(text.count("事实来源优先级"), 1)
        self.assertIn(REPLYER_OUTPUT_RULE, text)
        # Per-turn material that used to be truncated away.
        self.assertIn("温和克制", text)          # Planner tone
        self.assertIn("本轮行为：", text)        # CCV2 scene rule
        self.assertIn("角色心境：关切", text)      # emotion context

    def test_low_confidence_plan_still_keeps_scene_and_strategy(self):
        blind = PlanDecision(confidence=0.1)
        text = brief(plan_text=blind.prompt())
        self.assertIn("本轮行为：", text)
        self.assertIn("事实边界", text)

    def test_other_persona_gets_only_the_agnostic_output_rule(self):
        text = build_turn_brief("你是小明。", "你好")
        self.assertEqual(text, REPLYER_OUTPUT_RULE)
        self.assertNotIn("事实边界", text)
        with self.assertRaises(ValueError):
            build_turn_brief("", "你好")

    def test_disabling_r1_keeps_output_rule_and_scene(self):
        text = brief(r1_enabled=False)
        self.assertIn("事实来源优先级", text)
        self.assertIn("本轮行为：", text)
        self.assertNotIn("事实边界", text)

    def test_every_section_ends_at_a_sentence_boundary(self):
        long_scene = "【Character Core V2】" + "这是一句没有句号的说明" * 40 + "。结束。"
        text = brief(scene_text=long_scene,
                     plan_text="【本轮表达方向】" + "很长的计划" * 200)
        for line in text.split("\n"):
            self.assertFalse(line.endswith(("，", "、", "；")), line[-40:])
        scene_line = next(line for line in text.split("\n")
                          if line.startswith("场景："))
        self.assertTrue(scene_line.endswith(("。", "……")), scene_line[-20:])

    def test_extras_are_trimmed_individually_and_total_stays_bounded(self):
        text = brief(extras=("备注内容。" * 100, "第二段。" * 100))
        self.assertLessEqual(len(text), TOTAL_BUDGET)
        self.assertIn("备注：", text)
        self.assertIn("备注2：", text)

    def test_planner_digest_uses_whole_paragraphs(self):
        paragraphs = [f"第{index}段。" + "内容" * 80 for index in range(6)]
        digest = _persona_digest("\n\n".join(paragraphs))
        self.assertLessEqual(len(digest), 800)
        self.assertTrue(digest.endswith("（后文略）"))
        kept = digest.removesuffix("\n\n（后文略）").split("\n\n")
        for paragraph in kept:
            self.assertIn(paragraph, paragraphs, "每个保留段落都必须是完整原文段落")

    def test_planner_gets_decision_notes_without_surface_formatting(self):
        captured = []
        def invoke(*args, **kwargs):
            captured.append(kwargs["system_prompt"])
            return '{"action":"reply","confidence":0.9,"reply_style":"normal"}'
        with patch.dict(sys.modules, {"zhuangfy.llm.routes": SimpleNamespace(invoke_stage=invoke)}):
            plan_turn_v2(SimpleNamespace(system_prompt=PERSONA), "key", [],
                         "Qt 代码怎么优化？", character_core_v2=True,
                         relationship_behavior_r1=True)
        prompt = captured[0]
        self.assertIn("R1-A", prompt)
        self.assertIn("技术话题但没有明确要求", prompt)
        # Formatting has exactly one owner (the reply brief); the Planner does
        # not need stage-direction rules it can never act on.
        self.assertNotIn("不写括号动作", prompt)


if __name__ == "__main__":
    unittest.main()
