# QQ 语音还是文字：谁说了算

日期：2026-10-27
范围：QQ 私聊与群聊的回复投递形式（语音 / 文字）。不涉及桌面端（桌面只有文字回复）。

## 一、旧逻辑的问题

旧实现是两道判定取「或」：

```python
voice_preferred = wants_voice(history, message)        # 私聊读最近 12 条用户消息
use_voice = voice_preferred or (
    voice_allowed and plan.delivery == "voice" and plan.confidence >= 0.5)
```

三个实际后果：

1. **用户明确说「别发语音」也没有否决权。** 它只能把 `voice_preferred` 清成 False，判不了 `allow_voice`；Planner 只要写 `delivery: voice` 且置信度 ≥ 0.5，照样发语音。
2. **一次「用语音说」会一直粘着。** `wants_voice()` 从最新消息往前扫，命中就返回，没有过期时间（注释写「六轮」，代码是 12 条），直到出现一次文字请求才解除。中间任何一条回复都会被念出来，包括「明天录一段就是了，这会儿在忙，别等着」这种明显不该念的话。
3. **反向误判。** `TEXT_REQUEST` 只认 `不要|别|停止 + 语音`，「不用语音」「不需要语音」「不发语音」都不在表里，而这些字符串又包含「用语音 / 发语音」，正好命中 `VOICE_REQUEST`。

## 二、现在的分工

| 问题 | 归属 | 说明 |
| --- | --- | --- |
| 能不能发语音 | 宿主（能力） | 渠道开关、图片轮、白名单、TTS 是否可用 |
| 想不想收语音 | 用户（指令） | 本轮明确要求 > 长期模式 > 什么都没说 |
| 这条适不适合念 | 宿主（适配） | ≤160 字、无代码块、无链接 |
| 提不提议 | Planner | 只在用户没表态时生效，且必须通过上面三道 |

Planner 不接管投递决定，原因很具体：它在生成之前决定，看不到最终文本；它不知道 TTS 会不会失败；用户一句「别发语音」如果只是建议，模型随时可以不听。

判定顺序固定为：能力 → 本轮指令 → 长期模式 → Planner 提议 → 文本适配。

## 三、实验开关：`planner_owns_delivery`

想验证「全权交给 Planner」是否可行，用这个开关，不用改代码：

```json
// SenseVoice/cognition_settings.json
"planner_owns_delivery": true
```

打开后行为变化：

- 保留两道硬约束：渠道能力（开关、图片轮、白名单）和文本适配（>160 字 / 代码 / 链接降级）。
- 用户本轮指令与长期模式**不再否决**，只作为事实写进 Planner 提示：「用户本轮说过想要文字。语音投递可用，由你判断。」
- 每轮多写一条对照日志：

```
投递对照 · Planner=voice/0.82 · 严格=user_text(文字) · 实际=planner(语音)
```

同一份数据也会写入 `data/decision_log.jsonl`（`kind=delivery`，字段 `planner / strict / actual / voice`）。控制台日志只在内存里，两天后请用 `scripts/decision_report.py` 统计，不要翻控制台。

「严格」是按原规则会得到的结论，「实际」是本轮真正发出的形式。两者不一致，就是一次「Planner 压过了用户」。

**一周后怎么判：**

| 观察 | 结论 |
| --- | --- |
| 严格 ≠ 实际 ≥ 5 次，且其中多数用户说过文字 | 否决权该留，实验结论是「Planner 会越界」 |
| 严格 ≠ 实际 = 0 次 | 否决从未生效，可以删掉，少一层复杂度 |
| 1–2 次、用户没有明显反应 | 保留否决：保险很便宜，误发语音很贵 |

关闭就改回 `false`。`PlannerSettings` 在 QQ 桥接启动时加载一次（[qq_bridge.py:595](../SenseVoice/qq_bridge.py#L595)），**改完要重启桥接**才生效。

## 四、决策表

| 情况 | 结果 | 原因码 |
| --- | --- | --- |
| 渠道语音关闭 / 本轮有图片 | 文字 | `channel_disabled` |
| 本轮「别发语音」「用文字」「打字就行」 | 文字（Planner 选语音也无效） | `user_text` |
| 本轮「用语音说」「发条语音」「录一段给我」 | 语音（≤160 字、无代码链接） | `user_voice` |
| 「以后都用语音」 | 语音（Planner 选文字也照样语音） | `mode_voice` |
| 「以后都用文字」 | 文字 | `mode_text` |
| 用户没表态，Planner 选语音且置信度 ≥ 0.5 | 语音 | `planner` |
| 用户没表态，Planner 选文字或置信度不足 | 文字 | `planner_text` |
| 文本超过 160 字、含代码块或链接 | 降级文字 | `voice_unfit` |

群聊：**只读本轮消息**，不继承任何人的长期偏好；某个群友说「以后都用语音」不会影响下一位发言者。私聊：读历史里的长期模式。

## 五、措辞识别

`classify_delivery()` 先查否定，再查文字，然后排除能力问句，最后才认语音：

- 否定优先：`不用语音`、`不发语音`、`别发语音`、`不需要语音`、`先别语音`、`停止语音` → 文字
- 文字请求：`用文字`、`只用文字`、`打字就行`、`换回文字` → 文字
- 语音请求：`用语音说`、`发条语音`、`来段语音`、`录一段语音`、`继续用语音` → 语音
- 能力问句：`你能用语音吗`、`你能录一段语音吗` → 不表态（交 Planner）
- 只是在聊语音：`语音挺好听的`、`听起来像语音` → 不表态

只有带「以后 / 之后 / 接下来 / 一直 / 换回 / 改成」的句子才算长期模式；其余只管本轮。

## 六、Planner 侧的两处配合

1. Planner 模板新增一句：`delivery` 只表示本条回复的发送形式；用户提到语音、录音、想听声音，或话题本身在聊语音，都不等于本轮要用语音发送。
2. 每轮 Planner 会收到一行宿主事实：`【本轮投递方式（宿主事实）】`，内容是「禁止语音」「用户明确要求语音」「已要求以后都用文字」或「可用，由你判断」。

这正是那次事故的根因：对话主题是「录音」，Planner 就把 `delivery` 选成了语音。现在主题不再等于投递形式。

## 七、影响文件

- `src/zhuangfy/core/delivery.py`：`classify_delivery` / `mode_from_history` / `planner_may_voice` / `resolve_voice` / `voice_friendly` / `planner_delivery_note`；三者都接受 `owns` 参数
- `SenseVoice/qq_bridge.py`：删除 `VOICE_REQUEST` / `TEXT_REQUEST` 与 `voice_preferred` 硬触发；改用上面的判定；新增「投递形式」日志（含原因码）与「投递对照」日志；语音清理后重新检查适配性
- `SenseVoice/turn_planner.py`：`PlannerSettings.planner_owns_delivery`（默认 `false`，严格校验布尔值）
- `SenseVoice/cognition_settings.json`：本次已开启实验（`"planner_owns_delivery": true`）
- `src/zhuangfy/agent_v2/planner.py`、`planner_v3.py`：投递说明与提示词
- `wants_voice()` 保留为兼容 shim，内部已改走新逻辑
- 测试：新增 `tests/unit/test_delivery_decision.py`（23 例）；`SenseVoice/test_qq_bridge.py` 增加 4 个端到端用例（文字否决 Planner、一次性语音不粘、长期模式生效、开关打开后信任 Planner）

## 八、验证

- `tests/` 下 375 个用例通过；`SenseVoice/` 下 247 个用例通过。
- 新增用例覆盖：`不用语音` / `不发语音` 不再被当成语音；`以后都用语音` 持续生效；`用语音说` 只管一轮；群聊不继承；超长、代码、链接降级；置信度不足不发语音；开关打开后 Planner 可压过用户的文字请求。

## 九、已知边界

1. **能力问句与命令句的区分靠词表**：`你能用语音吗` 判为不表态；`你能用语音回我吗` 因为带「回我」会判成语音请求。语义相近，属于可接受误差。
2. **「不用语音」按本轮处理**：如果用户想永久关掉，需要说「以后都用文字」。没有从上下文推断长期意图。
3. **适配检查只管硬指标**：长度、代码块、链接。像「我在忙，别等」这种语义上不适合念的句子，交给 Planner 判断，没有规则兜底。
4. **群聊仍允许 Planner 主动选语音**：只要群语音开关打开且没有成员反对。如果希望群里必须有人点名要语音才发，需要在 `planner_may_voice` 里把群聊的 `capability` 收紧为「本轮有明确语音请求」。
5. **实验期间的不一致**：`planner_owns_delivery` 打开时，「别发语音」只是参考，Planner 可能照样发语音。这是有意的观测，不是 bug；一周后按上面的判据决定去留。
