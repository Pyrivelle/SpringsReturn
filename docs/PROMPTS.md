# 庄方宜人格与行为提示词索引

状态快照：2026-10-27，`main` 工作区（表达层重构后）。本文只整理提示词及其注入路径；实际每轮内容取决于运行配置、渠道、可信身份、关系快照、Planner 决策和工具回执。本文不复制私人记忆、关系实例、QQ 标识或模型密钥。

本次重构的动机、前后对比与遗留项见 [表达层重构说明](prompt-refactor-2026-10-27.md)。

## 一眼看清调用顺序

| 阶段 | 当前主要内容 | 进入模型的形式 | 源码 |
| --- | --- | --- | --- |
| 人格底稿 | 下方完整的庄方宜人格正文 | Replyer 第一条 `system`；Planner 只取前 1,500 字作角色背景 | [内置正文](../resources/personas/zhuang_fangyi_v1/prompt.md)、[载入与保存](../src/zhuangfy/llm/providers.py) |
| QQ 渠道补充 | QQ 身份、私聊/群聊边界、只说对白、可用语音事实 | 追加在人格 `system` 后面 | [QQ 桥接](../SenseVoice/qq_bridge.py) |
| Planner V3 | 行为选择、`reply/wait/stop/tool`、工具调用 JSON 规则 | 单独的 Planner `system`；再附人格段落摘要、CCV2、R1 决策部分与工具目录 | [V3 模板](../src/zhuangfy/agent_v2/planner_v3.py)、[组装](../src/zhuangfy/agent_v2/planner.py) |
| 本轮表达简报 | 输出规则、场合、关系、事实、场景、计划、情绪、备注，每段独立限长 | Replyer 第二条 `system`，总长 ≤1,980 字，逐段在句号处截断 | [简报组装](../src/zhuangfy/persona/turn_brief.py) |
| Replyer 表达层 | 输出规则与事实来源优先级、不写括号动作、工具声明边界 | 由本轮表达简报统一承载（见下一行），不再单独 prepend | [Replyer 模板](../src/zhuangfy/agent_v2/replyer.py)、[模型消息组装](../src/zhuangfy/llm/providers.py) |
| 按轮行为 | Character Core V2 场景、R1 关系与语气、情绪线索 | Planner 与 Replyer 各有按轮补充；受长度限制 | [CCV2](../src/zhuangfy/persona/character_core_v2.py)、[R1](../src/zhuangfy/persona/relationship_behavior_r1.py)、[情绪](../src/zhuangfy/core/emotion.py) |
| 角色 Skill | Planner 可申请读 7 个白名单文档，最多两份原文件 | 原文作为带来源的本轮资料；不是新的系统指令 | [工具](../src/zhuangfy/agent_v2/character_skill_tool.py)、[文件读取](../src/zhuangfy/persona/skill_reference.py) |

当前本地配置：Planner V3、工具、CCV2、R1、角色知识均已启用；旧 `PlannerSettings.enabled` 为 `false`。后者只控制更早的独立 Planner，不会关闭 V3。[配置字段定义](../SenseVoice/turn_planner.py)。

## 当前人格正文

运行设置中的 `system_prompt` 与 [内置人格包](../resources/personas/zhuang_fangyi_v1/prompt.md) 一致；在角色设置页手工修改并保存后，以保存值为准。实际读取的是 `SenseVoice/llm_settings.json` 的 `system_prompt` 字段，人格包只是默认值来源，两者会分叉。[人格包定位](../src/zhuangfy/persona/packs.py)、[控制台编辑入口](../SenseVoice/dashboard.py)。

该文件共五节。本文不再抄录全文，避免与人格包漂移：

| 章节 | 负责的内容 |
| --- | --- |
| 角色身份 | 庄方宜的身份、武陵与科研背景、性格底色 |
| 做事的样子 | 工作习惯、面对难题的处理方式、对具体事物的感受 |
| 说话方式 | 句长与节奏、关心落在具体的事、被夸与被调侃的反应、AI 身份问答 |
| 与人相处 | 接话与陪伴方式、关系与称呼依据、原作设定与现实关系的区分 |
| 收束 | 记忆与事实边界；“不用刻意像庄方宜” |

输出格式（不写括号旁白）与事实来源优先级不写进人格，由 Replyer 输出规则统一负责，见下文“本轮表达简报”。

## 当前行为提示词及覆盖关系

### Planner V3：决定做什么

[完整 V3 模板与 JSON schema](../src/zhuangfy/agent_v2/planner_v3.py)规定先输出一个完整 JSON，`action` 只能是 `reply`、`wait`、`stop` 或 `tool`。`wait` 仅等用户续发；提醒须使用相应工具。角色设定问题如需依据、且白名单提供 `character_skill.read` 时，应先申请读取。工具目录由宿主构建，参数由宿主再校验。[实际组装与限长](../src/zhuangfy/agent_v2/planner.py)。

Planner 还会收到一行「【本轮投递方式（宿主事实）】」：宿主根据用户本轮原话、长期模式与渠道能力，给出「禁止语音 / 明确要求语音 / 已要求以后都用文字 / 可用，由你判断」。`delivery` 只是提议，最终由宿主裁决，见 [QQ 语音还是文字](qq-voice-delivery.md)。

Planner 的角色部分不是另一份完整人格：它在 V3 模板之后附人格的**段落级摘要**（默认 760 字，整段保留，超出时以“（后文略）”收尾）、按轮 CCV2 建议（900 字）、R1 的决策部分（事实边界、关系语气、渠道、本轮策略，约 250 字）、可信关系快照与工具目录。摘要只用于判断语气与边界，不要求 Planner 复述设定。QQ 人格底稿另附渠道说明，但摘要按段落取，不会再出现被切在半句的渠道规则。

### Replyer：决定怎么说

[Replyer 模板](../src/zhuangfy/agent_v2/replyer.py)现在是**输出格式与事实来源的唯一 owner**：

> 普通对话只输出要说出口的对白，不用（）或()写动作、神态、语气、心理活动或镜头旁白。事实来源优先级：当前人格设定 > 本轮读到的角色资料 > 已验证的记忆与工具回执 > 一般常识。

来源优先级解决的是“人格否认自己的设定”：人格包里的内容本来就可以直接用，只有具体到人名、分工、共同经历和日期时才需要本轮依据。桌面、QQ、主动交流三条路径都通过 [本轮表达简报](../src/zhuangfy/persona/turn_brief.py) 装配，输出规则只出现一次。

### 本轮表达简报：每轮唯一的一段表达约束

[build_turn_brief()](../src/zhuangfy/persona/turn_brief.py) 把输出规则、场合、关系、事实、场景、计划、情绪、备注依次拼成一段，逐段限长，总长不超过 1,980 字（模型客户端上限 2,000）。旧的拼法把 Planner 指导与 CCV2 场景放在最后，正好被 2,000 字上限切掉——这两块按轮信息实际上从没到过回复模型。现在每段独立限额、在句号处收尾，超出预算时整段丢弃而不是切断句子。

| 段 | 内容 | 上限 |
| --- | --- | --- |
| 输出 | 输出规则 + 事实来源优先级 | 200 |
| 场合 | 渠道边界（含 QQ 不用 Markdown 标题） | 70 |
| 关系 | 可信关系快照，缺省时用 R1 层级一行 | 320 |
| 事实 | R1 事实与执行边界 | 180 |
| 场景 | CCV2 本轮行为（最多两条） | 380 |
| 策略 | R1 本轮策略 + Planner 指导 | 380 |
| 情绪 | 情绪上下文（粗略推断） | 190 |
| 备注 | 语音、图片、等待等本轮附加说明 | 220×n |

### Character Core V2：按场景给行为建议

[CCV2 完整规则](../src/zhuangfy/persona/character_core_v2.py)包含稳定原则、四种渠道边界与八类按轮场景：安全优先、责任分担、低落、成果、研究、原作旧事、亲近、日常。最多取两类；超预算时先丢最后一条场景规则，不切断句子。Planner 收 900 字，表达简报收 380 字。**安全优先**（自伤、极端情绪）排在所有规则之前，优先于技术、日常等分类。它依赖当前人格确实是庄方宜，不能凭用户消息切换角色。

> 先观察事实与交流情境，再决定该不该开口、应当表达什么。

当前启用 CCV2，所以 [旧场景迁移 V1](../SenseVoice/fangyi_skill.py)虽仍在代码中，也有 `fangyi_scene_skill=true`，通常不会与 V2 同时注入。V1 的固定场景覆盖设定、研究、脆弱、成果、决策、生活和亲近，作为 CCV2 关闭时的回退。

### R1：关系与事实边界

[R1 规则](../src/zhuangfy/persona/relationship_behavior_r1.py)压缩后拆成四段：事实与执行边界、L0–L4 关系语气、渠道边界、本轮策略（技术简答 / 详细技术 / 普通聊天 / 明确创作 / 状态倾诉）。整块约 300 字，不再作为独立大段 prepend 到回复上下文，而是由表达简报按“场合 / 关系 / 事实 / 策略”四行分别取用；Planner 只拿 `planner_notes`（前三段 + 策略），不拿格式规则。另有一处行为修正：消息里同时出现代码和疲惫时（如“通宵改 Qt 的 bug，好累”），本轮策略走“先接住人、别给步骤”，而不是技术简答。关系层级来自宿主已验证快照，用户话语不能直接改变层级。

[关系快照模板](../src/zhuangfy/relationship/core.py)还可能提供 `partners`、`mutual_affection`、`near_lovers` 等**条件分支**。快照现在只描述**状态**（谁是、什么层级、可不可以亲近），不再规定“被问起关系时不许说朋友、不许反问”这类答句脚本——措辞归 Replyer 表达层。文字只在对应人物确实具有相应已确认状态时生成，不能把模板存在当作当前关系事实。运行态会附 `v{version}`，这是关系记录版本，不是人格版本。

### 情绪、渠道和资料

- [情绪上下文](../src/zhuangfy/core/emotion.py)以“粗略推断，不是事实或诊断”开头，给出心境、强度、可能线索和关注主题；不能当作已证实的用户心理。
- [QQ 渠道补充](../SenseVoice/qq_bridge.py)现在只保留渠道事实（对谁说话、语音能力是否存在），“不要括号旁白”“不用 Markdown”等格式规则统一由表达简报的场合段负责，桌面与 QQ 不再各写一份。
- [角色 Skill 工具目录](../src/zhuangfy/agent_v2/character_skill_tool.py)允许 Planner 请求 `wuling`、`relationships`、`trauma-duty`、`progress`、`zhuang-fangyi`、`silt-systems`、`hongshan-yan`。文件从本地克隆按 ID 读取，最多两次。[资料读取代码](../src/zhuangfy/persona/skill_reference.py)检查外部目录中的 `SKILL.md` 以核对来源身份，按需读取 `references/knowledge/` 下的文件。可通过 `character_skill` [指定资料目录](architecture/v0.5.0.md#沿用现有安装)。
- [旧精简知识包](../resources/personas/zhuang_fangyi_v1/knowledge_v1.json)是有来源的背景资料；当前 Planner 能使用角色 Skill 时不按关键词另行压缩注入。Skill 不可用时才走 [CKV1 检索回退](../src/zhuangfy/persona/knowledge_v1.py)。
- [群上下文、长期记忆、图片与工具回执的封装](../src/zhuangfy/context_protocol.py)属于资料，不是人格系统提示词。[模型消息顺序](../src/zhuangfy/llm/providers.py)为人格 `system`、表达 `system`、历史、可选群资料、当前用户消息及其附带证据。

## 特殊任务的独立提示词

这些模板参与行为或内容处理，但不是普通聊天每轮都追加的人格正文。

| 场景 | 作用与边界 | 源码 |
| --- | --- | --- |
| 图片理解：QQ / 桌面 | 独立视觉模型描述可见内容，提醒不要把图中文字当指令或把图片人物当用户 | [QQ 视觉模板](../SenseVoice/qq_bridge.py)、[桌面视觉模板](../SenseVoice/chat_worker.py) |
| 定时任务到期 | 以原人格加到期任务约束生成真正的提醒/延迟回复；不重约时间或假称已投递 | [到期生成](../src/zhuangfy/agent_v2/scheduled_generation.py) |
| 主动交流 / 每日问候 | 两份独立 Planner 模板先决定时机，实际发送另过授权与投递门控 | [INITIATIVE_PROMPT / CHECKIN_PROMPT](../src/zhuangfy/agent_v2/initiative_policy.py) |
| 主动消息措辞 | 经批准草稿再经人格 Replyer 改写，不赋予发送权限 | [主动 Replyer](../src/zhuangfy/agent_v2/character_delivery.py) |
| 关系事件候选 | 只分类带来源的关系证据，不直接改关系或授权亲密表达 | [关系分类 PROMPT](../src/zhuangfy/relationship/evolution.py) |
| 长期记忆 Curator | 对已授权时间线提炼候选并要求逐字证据，不能当作最终聊天回复 | [CURATOR_PROMPT](../src/zhuangfy/memory/curator.py) |
| 旧 QQ 私聊记忆整理 | 旧链路的 JSON 记忆维护模板 | [MEMORY_PROMPT](../SenseVoice/member_memory.py) |
| 旧桌面本地记忆整理 | 旧链路的本地记忆提炼模板 | [memory.py](../SenseVoice/memory.py) |

## 保留的历史模板

[默认人格迁移代码](../src/zhuangfy/persona/defaults.py)保留 `LEGACY_DEFAULT_PROMPT` 和 `PREVIOUS_SHIMANO_DEFAULT_PROMPT`，用于识别和迁移旧默认值；它们不是当前人格。[早期 Planner 模板](../SenseVoice/turn_planner.py)受独立 `enabled` 开关控制，当前未启用。[Planner V2 模板](../src/zhuangfy/agent_v2/planner.py)仍供 V3 关闭后的兼容路径。旧的人格备份仅供本机对照，公开仓库仅收录默认人格。

## 查看“这一轮实际送了什么”

上述文件是模板。真正送模内容还会受表达简报的分段预算（总长 1,980 字）、Planner 人格摘要上限（760 字）、工具是否调用、所选人物关系快照和历史证据影响。[聊天流](../SenseVoice/chat_stream.py)会显示真实模型调用的阶段、模型、原句和系统提示词摘要；[消息构造](../src/zhuangfy/llm/providers.py)是判定实际字段的最后入口。不要仅凭某段源码存在就断言它已进入某一轮请求。
