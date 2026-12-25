"""Offline fixtures for real role-card matching and bounded local Skill lookup."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from zhuangfy.persona import skill_reference as reference
from zhuangfy.persona.packs import ZHUANG_FANGYI_V1
from zhuangfy.persona.skill import availability, fangyi_card, lookup


class CharacterReferences(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.knowledge = self.root / "references/knowledge"
        self.knowledge.mkdir(parents=True)
        self.manifest = self.root / "SKILL.md"
        self.manifest.write_text("---\nname: zhuang-fangyi-agent\n---\n# Skill\n", encoding="utf-8")
        for key, (name, _) in reference.DOCUMENTS.items():
            (self.knowledge / name).write_text(f"first line\n{key} source\nlast line", encoding="utf-8")
        self.prompt = ZHUANG_FANGYI_V1.prompt()
        self.enterContext(patch.object(reference, "skill_root", return_value=self.root))

    def test_identity_prompt_upgrades_unchanged_cards_and_preserves_personal_edits(self):
        from zhuangfy.llm.direct import role_prompt
        from zhuangfy.llm.providers import LlmSettings
        from zhuangfy.persona.defaults import migrate_legacy_prompt

        self.assertIn("不自称 AI", self.prompt)
        self.assertIn("武陵", self.prompt)
        self.assertIn("《明日方舟：终末地》中的庄方宜", self.prompt)
        self.assertLess(len(self.prompt), 300)
        import hashlib
        previous = "旧版角色卡\n第二行"
        digest = hashlib.sha256(previous.encode()).hexdigest()
        with patch("zhuangfy.persona.defaults.PREVIOUS_LONG_CARD_SHA256", digest):
            for saved in (previous, previous + "\n", (previous + "\n").replace("\n", "\r\n")):
                self.assertEqual(migrate_legacy_prompt(saved), self.prompt)
            self.assertEqual(migrate_legacy_prompt(previous + "!"), previous + "!")
            settings = LlmSettings(system_prompt=migrate_legacy_prompt(previous))
        edited = previous + "\n我的其他设定"
        self.assertEqual(migrate_legacy_prompt(edited), edited)
        self.assertEqual(role_prompt(settings, {"card": "configured"}), self.prompt)
        custom = {"card": "custom", "custom_prompt": edited}
        self.assertEqual(role_prompt(settings, custom), edited)
        self.assertEqual(role_prompt(settings, custom, personal=False), self.prompt)
        self.assertEqual(lookup("你是谁", self.prompt, [], enabled=True).marker, "zhuang-fangyi")

    def test_auto_reads_one_complete_source_and_does_not_cache_it(self):
        with patch.object(reference, "read_skill_document", wraps=reference.read_skill_document) as read:
            self.assertEqual(availability(), (True, 7))
            for text in ("晚上好", "帮我改代码", "事故模型", "不用查角色资料，说说武陵"):
                self.assertFalse(lookup(text, self.prompt, [], enabled=True).document)
            read.assert_not_called()
            for question, key in [
                ("武陵的街上是什么样的", "wuling"), ("弭弗是谁", "relationships"),
                ("科考站发生过什么", "trauma-duty"), ("战后重建呢", "progress"),
                ("你是谁", "zhuang-fangyi"), ("武陵的息壤", "silt-systems"),
                ("宏山科学院是什么", "hongshan-yan")
            ]:
                result = lookup(question, self.prompt, [], enabled=True)
                self.assertEqual(result.marker, key)
                self.assertEqual(result.text, question)
                self.assertIn(f"first line\n{key} source\nlast line", result.context)
                self.assertEqual(result.context.count("references/knowledge/"), 1)
            self.assertEqual(read.call_count, 7)

    def test_explicit_selection_short_follow_up_and_other_card(self):
        query = "/资料 relationships 说说武陵的同事"
        result = lookup(query, self.prompt, [], enabled=True)
        self.assertEqual((result.text, result.marker), ("说说武陵的同事", "relationships"))
        history = [{"role": "user", "content": query}, {"role": "assistant", "content": "提起了息壤"}]
        self.assertEqual(lookup("继续讲", self.prompt, history, enabled=True).marker, "relationships")
        self.assertFalse(lookup("继续讲", self.prompt, [], enabled=True).document)
        self.assertFalse(lookup("/skill wuling", self.prompt, [], enabled=False).document)
        self.assertTrue(fangyi_card("你是庄方宜。自定义风格"))
        self.assertFalse(fangyi_card("你是小明。引用示例：你是庄方宜。"))
        self.assertFalse(lookup("武陵", "你是另一位角色。", [], enabled=True).document)
        self.assertFalse(lookup("/skill ../../wuling", self.prompt, [], enabled=True).document)
        self.assertFalse(lookup("/skill unknown 武陵", self.prompt, [], enabled=True).document)
        with self.assertRaises(ValueError):
            reference.read_skill_document("../wuling")

    def test_wrong_manifest_or_missing_or_incomplete_document_never_appears_successful(self):
        file = self.knowledge / "wuling.md"
        for value in ("", " " * 30, "x" * reference.MAX_FILE_BYTES,
                      "x" * (reference.MAX_FILE_BYTES + 1)):
            file.write_text(value, encoding="utf-8")
            result = lookup("/skill wuling", self.prompt, [], enabled=True)
            self.assertEqual((result.marker, result.context), ("unavailable", ""))
        file.unlink()
        self.assertEqual(availability(), (True, 6))
        self.assertEqual(lookup("武陵", self.prompt, [], enabled=True).marker, "unavailable")
        for header in ("---\nname: zhuang-fangyi-agent-test\n---\n",
                       "name: zhuang-fangyi-agent\n",
                       "---\nname: other\n---\nname: zhuang-fangyi-agent\n"):
            self.manifest.write_text(header, encoding="utf-8")
            self.assertEqual(availability(), (False, 0))
            self.assertEqual(lookup("息壤", self.prompt, [], enabled=True).marker, "unavailable")
