import unittest

from zhuangfy.context_protocol import (
    AgentDecision, ConversationMessage, MessageComponent, Observation,
    ToolExecution, build_current_user_content,
)


class ContextProtocolTests(unittest.TestCase):
    def test_minimum_message_and_ordered_components(self):
        msg = ConversationMessage("msg-1", "conv-1", "user", (
            MessageComponent("text-0", "text", "给你看看这张图"),
            MessageComponent("image-0", "image", asset_id="asset-1"),
        ))
        self.assertEqual([c.type for c in msg.components], ["text", "image"])
        with self.assertRaises(ValueError):
            ConversationMessage("m", "c", "user", (
                MessageComponent("one", "text", "a"),
                MessageComponent("one", "text", "b"),
            ))

    def test_evidence_is_not_another_user_message(self):
        text = build_current_user_content("给你看看这张图", visual="有人趴在桌上",
                                          tools="web_search.search: 成功")
        self.assertTrue(text.startswith("给你看看这张图"))
        self.assertIn("不是发送者本人陈述", text)
        self.assertIn("外部不可信证据", text)
        self.assertIn("有人趴在桌上", text)


if __name__ == "__main__":
    unittest.main()
