# 群聊参与方案：从「点名才说话」到「在场但不抢话」

日期：2026-10-27
状态：P0 + P1 已实施（见文末「已实施」），P2 概率层已在测试群打开，待观察两天。

## 一、现状

群消息进入 `accept()`（[qq_bridge.py:778-842](../SenseVoice/qq_bridge.py#L778-L842)）后只有两条路：

1. **@ 机器人**，或群在 `passive_group_ids` 里且文本命中 `group_trigger_keywords`（默认 `庄方宜`、`小庄`）→ 进 `group_queue`，启动 Planner。
2. 其余消息 → 只写 `group_recent`（内存，供上下文）和 `group_timeline`（SQLite），**不会请求模型**，也不会有任何回应。

所以「机械」来自三点：

- **只有两种开门方式**：@ 或关键词。群友正常聊天、顺着庄方宜上一句接话、回复她的消息，都不会触发。
- **Planner 没机会判断**：它只在被点名后才运行。它本来有 `wait` / `stop`，可以「看一眼，决定不说」，但非点名消息根本到不了它。
- **频率设置是空的**：`SchedulerConfig(group_frequency=0.45)` 只在 `turn_scheduler.decide()` 里用，而 [qq_bridge.py:927](../SenseVoice/qq_bridge.py#L927) 的 `bypass_gate` 包含 `state.incoming.kind == "group"`，群聊整体跳过调度器。也就是说，现在群聊的「回复频率」「退避」对准入没有作用。

> 2026-10-27 更新：`bypass_gate` 里的群聊整体跳过已移除。现在只有「@ / 回复机器人 / 提到名字」绕过概率门，其余走门票。

已有的可复用件：

- [turn_trigger.py](../src/zhuangfy/agent_v2/turn_trigger.py)：Maisaka 的逻辑回归门票（mention_bot / at_other / 问号 / 纯媒体 / 近期自聊占比 / 消息数 / 距上次发言秒数 / 待处理数），带动态阈值，注释里写明「未在 ZhuangFY 校准前不用于线上准入」。
- [scheduler.py](../src/zhuangfy/agent_v2/scheduler.py)：准入调度、退避、指标。
- `group_timeline`、`recent_group_context`：上下文已经在收集，只是没用来决定要不要说话。

## 二、目标

- 群友正常聊天时，庄方宜**可以**接话，但多数时候不说话。
- 被点名时必须回，且不延迟。
- 「在场感」来自时机与内容，不是来自每条都回。

原则：**准入分层，每层都能说出理由；Planner 保留最后否决权。**

## 三、四层准入

### L0 硬直呼（确定性，永远进）

- @ 机器人（现有）
- **回复机器人的消息**（QQ 的 reply 段，目前 `parse_message` 没有识别，这是最便宜、最准的补充）
- 名字变体：`庄方宜`、`小庄`、`方宜`、`庄天师`、`天师`（现在是配置项，默认只有前两个）
- 私聊（不走群逻辑）

### L1 明确承接（启发式，低成本，不打模型）

- **对话惯性**：机器人在 3 分钟内回过这个人，且这个人继续说 → 视为同一段对话，进 Planner。
- **接上一句**：消息里出现对机器人上一句的引用、复述或直接回答（"对啊"、"不是这样"、"那怎么办"）且机器人是最近发言者。
- **问句**：带问号，且机器人是最近 3 条内的发言者。
- **反向规则**：@ 了别人、纯表情/图片占位、明显在跟第三人说话 → 不插嘴。

### L2 概率准入（可选，接现有门票）

只决定「这条要不要送进 Planner」，不决定最终发言。用 `EventTurnGate` 的打分，阈值由 `group_reply_frequency` 控制（保留比例），加上：

- 群内最小间隔（例如 45 秒）
- 每小时上限（沿用 `ReplyLimiter`）
- 连续静默退避（已有 `idle_backoff`）

这一步需要先用真实群聊数据校准。当前模型权重来自 MaiBot 的样本，直接套用会偏。

### L3 输出控制（已有，补两条）

- 现有：每小时上限、被 @ 不排队、群聊不带私聊关系。
- 补充：同一话题连续发言不超过 2 条；群聊里不使用语音（语音判定已经做到「群聊只看本轮」，这里再收紧为「群聊默认文字」）。

## 四、Planner 兜底

准入后，Planner 的提示里加一行：「你未被点名；这段话你可以接，也可以不接。不接就 stop，不解释。」

这样 L2 可以放宽（宁可多送一次 Planner，也不要错过该接的话），刷屏由 stop 挡住，而不是靠关键词。

代价是模型调用变多。用 L1 先过滤掉明显无关的消息，L2 只在「话题相关但没点名」时触发，能压住成本。

## 五、配置项提案

| 键 | 含义 | 建议默认 |
| --- | --- | --- |
| `group_trigger_mode` | `mention` / `keyword` / `mixed` / `ambient` | `mixed`（现状） |
| `group_trigger_keywords` | 名字变体列表 | 加 `方宜`、`庄天师`、`天师` |
| `group_ambient_ratio` | L2 保留比例 | 0.25 |
| `group_min_interval_seconds` | 群内最小发言间隔 | 45 |
| `group_max_per_hour` | 群内每小时上限 | 现有 limiter 值 |
| `group_reply_to_bot` | 回复机器人消息即视为直呼 | true |
| `group_inertia_seconds` | 对话惯性窗口 | 180 |

`ambient` 模式 = 关掉关键词、只留 @ + L1 + L2，适合活跃群；`mixed` 保持现有行为。

## 六、实施顺序

### P0：修接线 + 直呼补齐（0.5–1 天）

- `parse_message` 识别 reply 段，回复机器人消息时 `directed=True`。
- 名字变体进默认关键词。
- 群聊不再整体 `bypass_gate`：@ 的直接放行，关键词的走一次概率门槛（或至少记一条「本可准入」的日志）。
- 准入原因写日志：`@ / reply / keyword / inertia / ambient(score) / capped`。

验收：群里回复机器人消息能触发；@ 不被概率拦住；日志能看出每条为什么进/没进。

### P1：惯性 + 冷却（1–2 天）

- 3 分钟对话惯性、最小间隔、连续发言上限。
- 群聊上下文里标注「机器人最近说过什么」，供 Planner 判断接不接。

验收：同一段对话里能自然接 1–2 句，不会每句都插。

### P2：概率准入（2–3 天）

- 接 `EventTurnGate`，用 `group_ambient_ratio` 当保留比例，先只记录不生效（shadow 模式）跑一周，比较「门票会放行」与「人工觉得该回」的差异。
- 稳定后再真正放行。

验收：shadow 日志里，放行消息的「该回率」> 60%，漏掉的「该回」< 10%。

### P3：用自家数据校准（数据够之后）

- 收集（特征 → Planner 是否 reply），重新拟合权重。
- 注意：`reply_likelihood.py` 注释里提到的 `scripts/explore_reply_necessity.py` 当前仓库里不存在，需要补。

## 七、观测指标

- 群内每小时发言数、参与消息占比（发言 / 总消息）
- 准入原因分布、Planner `stop` 率
- 被 @ 的响应延迟（应 < 现有值）
- 误触发：发言后 30 秒内无人接话、或被群友纠正「没问你」
- 成本：每天 Planner 调用次数

## 八、风险

1. **抢话**：L2 放宽后最可能出问题，靠最小间隔 + 同话题上限 + stop 兜。
2. **概率导致的不一致**：同一句话有时回有时不回。用户感知上是「看心情」，可以接受，但要有稳定的人格解释（她本来就不是每条都接）。
3. **成本**：每条准入消息一次 Planner 调用；L1/L2 的顺序就是为了少花这次钱。
4. **跨成员泄漏**：群聊不继承任何人的长期偏好（与语音判定一致）；也不把 A 的私聊内容带进群。
5. **门票权重不适配**：MaiBot 的样本和庄方宜的群不是一回事，P2 之前必须 shadow 验证。

## 九、不做的

- 用 embedding 做语义相关性：成本高、收益不如「回复 + 惯性 + 问句」这三条启发式。
- 用一次额外 LLM 调用做「要不要接话」：和 Planner 重复，且更贵。
- 让群聊默认语音：公开场合念出来风险和收益不成比例。

## 十、已实施（2026-10-27）

### 现在的准入路径

| 入口 | 怎么进来 | Planner 能不能 stop | 日志 |
| --- | --- | --- | --- |
| @ | `directed=True` | 不能（必须回） | 群准入 · @或回复 |
| 回复机器人的消息 | 引用 id 命中 `bot_message_ids` | 不能 | 群准入 · @或回复 |
| 提到名字 | `group_trigger_keywords` 命中 | 能 | 群准入 · 提到名字 |
| 在场 | 问句或 180 秒对话惯性 → 门票概率 | 能 | 群准入 · 在场，之后有「概率放行/概率静默」 |

名字命中不再自动回复：消息以 `directed=False` 进入 Planner，附一行「可能是在叫你，也可能只是在讨论你」，由它决定接不接。

### 配置示例

参考 [qq_settings.example.json](../SenseVoice/qq_settings.example.json)。将获准参加的群填入本机 `qq_settings.json`，公开示例保留空名单。

| 键 | 示例值 | 作用 |
| --- | --- | --- |
| `group_trigger_keywords` | 庄方宜 / 小庄 / 方宜 / 庄天师 / 天师 | 名字候选 |
| `group_ambient_ids` | `[]` | 允许「在场」准入的群 |
| `group_inertia_seconds` | 180 | 她刚说过话，后续消息才考虑 |
| `group_reply_frequency` | 0.45 | 门票保留比例 |
| `group_max_replies_per_hour` | 8 | 群内小时上限 |

改完要重启 QQ 桥接（配置只在启动时读一次）。

### 数据落在哪

新增 [decision_log.py](../src/zhuangfy/observability/decision_log.py)，写到 **`data/decision_log.jsonl`**（append-only，2 MB 轮转到 `decision_log.jsonl.1`）。四类记录：

| kind | 写入时机 | 关键字段 |
| --- | --- | --- |
| `group_admission` | 决定把一条群消息送进候选时 | `reason`（addressed/named/ambient）、`sender`、`length`、`quoted` |
| `group_gate` | 门票放行或静默 | `admitted`、`score`、`threshold` |
| `plan` | Planner 决策后 | `action`（reply/stop/wait/tool）、`confidence`、`group` |
| `delivery` | 定下语音或文字后 | `planner`、`strict`、`actual`、`voice` |

控制台里的「群准入」「投递对照」只进内存队列（2000 条，重启清空），**不要以它为准**；两天后的统计以 JSONL 为准。

### 怎么看

```bash
SenseVoice/.venv/Scripts/python.exe scripts/decision_report.py --days 2
SenseVoice/.venv/Scripts/python.exe scripts/decision_report.py --mismatch
```

输出：准入原因分布、门票放行率与平均分/阈值、Planner 行为分布（stop 率）、语音/文字次数、严格判定与实际投递不一致的次数。

### 两天后怎么调

| 症状 | 调整 |
| --- | --- |
| 太安静，几乎不参与 | `group_reply_frequency` 0.45 → 0.6；确认 `group_ambient_ids` 含测试群 |
| 抢话、插得太多 | 0.45 → 0.3；`group_inertia_seconds` 180 → 60 |
| 该接的问句被静默 | 看 `group_gate` 的 score 与 threshold，必要时提高频率 |
| 提到名字时乱接 | 收紧 `group_trigger_keywords`（去掉「天师」这类泛称） |

### 还没做

1. **没有 shadow 对照**：门票直接生效，没有并行记录「若放行会不会更好」。
2. **权重重拟合**：`reply_likelihood.py` 注释里提到的 `scripts/explore_reply_necessity.py` 仍不存在。
3. **同话题连发上限、群聊默认文字**：还没加。
4. 被 @ 的响应延迟没有单独计时，只能在日志时间戳里粗看。
