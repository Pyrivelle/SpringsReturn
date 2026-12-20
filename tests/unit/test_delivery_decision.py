"""Delivery decision: who may turn a QQ reply into voice, and when.

Regression targets:
- "不用语音" / "不发语音" used to be read as a *voice request* because they
  contain "用语音".
- One "用语音说" used to turn every later reply into voice, and a stale
  preference could override the Planner's explicit text choice.
- Talking about voice ("明天录一段语音") is not an order to speak.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from zhuangfy.core.delivery import (
    DeliveryPreference, classify_delivery, mode_from_history,
    planner_delivery_note, planner_may_voice, resolve_voice, voice_friendly,
)

LONG = "这是一句很长的话。" * 20          # 180 chars, over the spoken limit
CODE = "```python\nprint(1)\n```"
LINK = "资料在这里：https://example.com/page"


def pref(request: str, scope: str = "turn") -> DeliveryPreference:
    return DeliveryPreference(request, scope, "test")


class ClassifyDeliveryTests(unittest.TestCase):
    def test_negated_voice_is_a_text_request(self):
        for text in ("不用语音", "不发语音", "别发语音了", "不要用语音",
                     "先别语音", "停止语音", "不需要语音", "不想听语音"):
            with self.subTest(text=text):
                self.assertEqual(classify_delivery(text).request, "text")

    def test_text_words_are_a_text_request(self):
        for text in ("用文字", "只用文字回复", "打字就行", "换回文字吧", "改成文字"):
            with self.subTest(text=text):
                self.assertEqual(classify_delivery(text).request, "text")

    def test_explicit_voice_request(self):
        for text in ("用语音说", "发条语音给我", "来段语音", "继续用语音",
                     "录一段语音给我", "给我录段语音", "想听你录一段语音"):
            with self.subTest(text=text):
                self.assertEqual(classify_delivery(text).request, "voice")

    def test_talking_about_voice_is_not_an_order(self):
        for text in ("你能用语音吗", "你能录一段语音吗", "语音挺好听的",
                     "听起来像语音", "今天下雨了"):
            with self.subTest(text=text):
                self.assertEqual(classify_delivery(text).request, "none")

    def test_only_standing_wording_becomes_a_mode(self):
        self.assertEqual(classify_delivery("以后都用语音").scope, "mode")
        self.assertEqual(classify_delivery("以后别发语音了").scope, "mode")
        self.assertEqual(classify_delivery("用语音说").scope, "turn")
        self.assertEqual(classify_delivery("不用语音").scope, "turn")


class ModeHistoryTests(unittest.TestCase):
    def history(self, *texts):
        return [{"role": "user", "content": text} for text in texts]

    def test_one_off_request_does_not_stick(self):
        self.assertEqual(mode_from_history(self.history("用语音说")), "none")

    def test_standing_request_survives_unrelated_turns(self):
        self.assertEqual(
            mode_from_history(self.history("以后都用语音", "今天好累", "晚安")), "voice")

    def test_latest_standing_request_wins(self):
        self.assertEqual(
            mode_from_history(self.history("以后都用语音", "以后都用文字")), "text")

    def test_group_never_inherits(self):
        self.assertEqual(
            mode_from_history(self.history("以后都用语音"), enabled=False), "none")


class VoicePermissionTests(unittest.TestCase):
    def test_text_instruction_disables_the_planner_proposal(self):
        self.assertFalse(planner_may_voice(True, pref("text"), "none"))
        self.assertFalse(planner_may_voice(True, pref("none"), "text"))
        self.assertTrue(planner_may_voice(True, pref("none"), "none"))
        self.assertFalse(planner_may_voice(False, pref("none"), "none"))

    def test_text_instruction_beats_a_planner_voice_choice(self):
        self.assertEqual(
            resolve_voice(capability=True, preference=pref("text"), mode="none",
                          plan_delivery="voice", plan_confidence=0.95,
                          text="晚安"), (False, "user_text"))

    def test_explicit_voice_is_honored_within_limits(self):
        self.assertEqual(
            resolve_voice(capability=True, preference=pref("voice"), mode="none",
                          plan_delivery="text", plan_confidence=0.9,
                          text="晚安，早点休息。"), (True, "user_voice"))
        self.assertEqual(
            resolve_voice(capability=True, preference=pref("voice"), mode="none",
                          plan_delivery="text", text=LONG), (False, "voice_unfit"))

    def test_standing_mode_beats_the_planner_and_text_mode_blocks_it(self):
        self.assertEqual(
            resolve_voice(capability=True, preference=pref("none"), mode="voice",
                          plan_delivery="text", plan_confidence=0.9,
                          text="晚安"), (True, "mode_voice"))
        self.assertEqual(
            resolve_voice(capability=True, preference=pref("none"), mode="text",
                          plan_delivery="voice", plan_confidence=0.9,
                          text="晚安"), (False, "mode_text"))

    def test_planner_only_decides_when_nobody_said_anything(self):
        self.assertEqual(
            resolve_voice(capability=True, preference=pref("none"), mode="none",
                          plan_delivery="voice", plan_confidence=0.4, text="晚安"),
            (False, "planner_text"))
        self.assertEqual(
            resolve_voice(capability=True, preference=pref("none"), mode="none",
                          plan_delivery="voice", plan_confidence=0.7, text="晚安"),
            (True, "planner"))
        self.assertEqual(
            resolve_voice(capability=True, preference=pref("none"), mode="none",
                          plan_delivery="text", plan_confidence=0.9, text="晚安"),
            (False, "planner_text"))

    def test_channel_capability_always_wins(self):
        self.assertEqual(
            resolve_voice(capability=False, preference=pref("voice"), mode="voice",
                          plan_delivery="voice", plan_confidence=0.9, text="晚安"),
            (False, "channel_disabled"))


class SuitabilityTests(unittest.TestCase):
    def test_length_boundary(self):
        self.assertTrue(voice_friendly("嗯" * 160))
        self.assertFalse(voice_friendly("嗯" * 161))

    def test_code_and_links_are_not_spoken(self):
        self.assertFalse(voice_friendly(CODE))
        self.assertFalse(voice_friendly(LINK))
        self.assertFalse(voice_friendly("用 `x` 就行"))

    def test_unfit_text_is_downgraded_even_when_voice_was_requested(self):
        self.assertEqual(
            resolve_voice(capability=True, preference=pref("voice"), mode="none",
                          plan_delivery="text", text=LINK), (False, "voice_unfit"))


class PlannerOwnsDeliveryTests(unittest.TestCase):
    """Experiment switch: only channel capability constrains the Planner."""

    def test_switch_ignores_the_user_wish(self):
        self.assertTrue(planner_may_voice(True, pref("text"), "text", owns=True))
        self.assertFalse(planner_may_voice(False, pref("voice"), "voice", owns=True))

    def test_planner_can_choose_voice_despite_a_text_request(self):
        self.assertEqual(
            resolve_voice(capability=True, preference=pref("text"), mode="text",
                          plan_delivery="voice", plan_confidence=0.8,
                          text="晚安", owns=True), (True, "planner"))

    def test_suitability_and_confidence_still_apply(self):
        self.assertEqual(
            resolve_voice(capability=True, preference=pref("voice"), mode="voice",
                          plan_delivery="voice", plan_confidence=0.8,
                          text=LINK, owns=True), (False, "voice_unfit"))
        self.assertEqual(
            resolve_voice(capability=True, preference=pref("text"), mode="none",
                          plan_delivery="voice", plan_confidence=0.3,
                          text="晚安", owns=True), (False, "planner_text"))

    def test_note_states_the_wish_without_forbidding(self):
        note = planner_delivery_note(True, pref("text"), "none", owns=True)
        self.assertIn("用户本轮说过想要文字", note)
        self.assertNotIn("禁止", note)
        self.assertIn("由你判断", note)


class PlannerNoteTests(unittest.TestCase):
    def test_note_states_the_host_constraint(self):
        self.assertIn("禁止语音", planner_delivery_note(True, pref("text"), "none"))
        self.assertIn("明确要求语音", planner_delivery_note(True, pref("voice"), "none"))
        self.assertIn("以后都用文字", planner_delivery_note(True, pref("none"), "text"))
        self.assertIn("不等于", planner_delivery_note(True, pref("none"), "none"))
        self.assertIn("没有可用的语音", planner_delivery_note(False, pref("none"), "none"))


if __name__ == "__main__":
    unittest.main()
