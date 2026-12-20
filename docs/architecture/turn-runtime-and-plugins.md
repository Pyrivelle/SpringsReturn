# SpringsReturn 对话骨架与插件拆分方案

> 这是重构前的分析与计划，文件行号和测试数对应旧工作树。已实施范围、当前接口及未迁移职责见 [v0.5.0 架构与运行说明](v0.5.0.md)。

2026-12-15 · 依据 main 工作树（HEAD `f387b80` 加本地改动）。本文补充[十月盘点](modular-skeleton-assessment.md)，描述源码可达路径和迁移建议。PR #54 的 Hybrid、正在运行的服务版本、本机开关取值均不作为当前实现的依据。

**建议先做一件事：让桌面文字和 QQ 私聊共用一次决策过程。** 保留两个进程，各自装配同一个 Python 包。第一步只返回决策和工具回执，既不发送消息，也不写回复记忆。这样能在碰到 Qt 线程、OneBot 重试和数据库之前，先验证两端的差异是否都可以明确表达。

## 1. 当前谁在运行什么

```mermaid
flowchart TD
    B["bootstrap / 启动脚本"] --> D["Qt Dashboard"]
    D --> C["ChatPage 文字"]
    D --> V["语音窗口"]
    C --> W["ChatWorker.run"]
    V --> W
    D -->|QProcess| Q["QQ 桥接进程"]
    Q <-->|OneBot| S["SnowLuma"]
    Q --> P["QqBridge.process"]
    W --> A["Planner / 工具循环 / 模型路由"]
    P --> A
    W --> M["MemoryClient → 记忆服务"]
    P --> M
    C -->|到期生成| T[("定时任务 SQLite")]
    T -->|ready| Q
    V --> G["GPT-SoVITS 等语音引擎"]
    Q --> G
```

[bootstrap](../../src/zhuangfy/bootstrap.py) 将 SenseVoice 加入导入路径。[Dashboard](../../SenseVoice/dashboard.py#L1548) 启动独立 QQ 进程。两边复用代码，内存里的注册表、事件循环和会话锁各自独立。Qt 的「插件管理」目前显示状态，不能决定某一轮的权限。

### 桌面文字与语音

| 位置 | 现在发生的事 | 拆分时保留的边界 |
| --- | --- | --- |
| [文字 send](../../SenseVoice/chat_page.py#L333)、[语音 begin_chat_turn](../../SenseVoice/gui.py#L1015) | 先识别定时请求，普通消息交给 ChatWorker | 会话选择、麦克风、打断和过期轮次检查归入口 |
| [ChatWorker.run](../../SenseVoice/chat_worker.py#L69) | 处理记忆命令和新旧路由，新服务路径按条件 receive、读关系与本人资料、主动 recall，再准备视觉等资料 | 命令单独处理。记忆不可用时不能悄悄读旧库 |
| [决策段](../../SenseVoice/chat_worker.py#L239) | 建内置工具表，按轮增加记忆和角色工具，按配置走旧 Planner、V2、V3 或工具循环。直接消息将非 reply 调整为 reply | 记录原始提议和执行结果。保留桌面必须回应的策略 |
| [生成段](../../SenseVoice/chat_worker.py#L318) | 拼装角色、关系、视觉、工具资料，调用 invoke_stage("reply")，通过 Qt 信号返回 | 生成器返回草稿。界面决定本轮是否仍有效 |
| [文字 _reply](../../SenseVoice/chat_page.py#L540)、[语音 chat_replied](../../SenseVoice/gui.py#L1109) | 文字先更新会话与存储，再添加界面消息、提交证据和启动远端写回。语音接受回复并启动写回后才尝试播报 | 普通文字的 UI 接受、定时窗口可见、语音播放完毕是三种不同的事实 |

### QQ 私聊与群聊

| 位置 | 现在发生的事 | 拆分时保留的边界 |
| --- | --- | --- |
| [receive / accept](../../SenseVoice/qq_bridge.py#L711) | 处理 WebSocket 回包和事件，准入、群记录、分会话排队。获准私聊可逐条异步采集 | 入口负责可信来源和账号范围。群消息可仅作背景，不必启动生成 |
| [process 前半](../../SenseVoice/qq_bridge.py#L972) | 合并续发、群参与判断、限流、处理提醒和补发等命令；从本批倒序找可用的采集回执 | 一轮可对应多条消息。保留原消息 ID 列表、说话人及回复锚点，禁止共享全局当前用户 |
| [本轮工具与决策](../../SenseVoice/qq_bridge.py#L1513) | 过滤联网权限、绑定私人记忆、按需发现工具，执行规划。wait 可延续会话，stop 可结束本轮 | 群准入在前，是否允许沉默、是否已经等待过由策略传入 |
| [生成和分段](../../SenseVoice/qq_bridge.py#L1918)、[实际发送](../../SenseVoice/qq_bridge.py#L2222) | 生成正文、选择媒体、清理和分段、逐段发 OneBot。私聊语音合成失败可转文字，群语音合成失败不自动发文字 | 计划媒体和实际媒体分别记录。合成与传输分开 |
| [分段与收尾](../../SenseVoice/qq_bridge.py#L2035) | 全部 ACK 后才提交完整上下文、证据与可用的记忆回执。关系复核还受私人范围、写回成功和开关约束 | 部分成功保留进度，/continue 复用原轮。当前 PartialReply 只在进程内，包含凭据，禁止直接序列化或透传给插件 |

### 三处容易在合并时改变行为的差异

1. **工具来源不同。** QQ 启动时调用 [build_skill_runtime](../../src/zhuangfy/agent_v2/skills.py#L238)，桌面每轮调用 build_builtin_registry。直接共用 QQ 初始化会让原先仅在桥接中加载的 Python 进入桌面进程。首先共享装配规则，分别传入允许的工具来源。
2. **召回时机不同。** 桌面新记忆路径在 Planner 前就可能 recall。QQ V3 仍可读取授权的人物快照，但普通历史检索由工具触发，[直接召回分支](../../SenseVoice/qq_bridge.py#L1832)受非 V3 条件限制。把“读取本人确认资料”和“搜索历史”拆成两项策略，第一版保留差异。
3. **提醒依赖桌面事件循环。** [ChatPage._check_scheduled](../../SenseVoice/chat_page.py#L417) 在普通 worker 忙时跳过，先查桌面、再查 QQ。QQ 到期内容生成后写 ready，[桥接](../../SenseVoice/qq_bridge.py#L2410) 只认领并发送。单独启动桥接不能替代到期生成。先把检查逻辑移到应用层，仍由原 Qt 定时器驱动，避免新增第二个生成者。

## 2. 目标边界

| 归属 | 负责什么 | 禁止承担什么 |
| --- | --- | --- |
| 宿主骨架 | 核验结果与会话范围、人格与关系事实的来源、授权、轮次及取消、预算、执行顺序、回执归并与提交条件 | 解析 OneBot、操作控件、打开向量库、调用具体音频设备 |
| 默认推理实现 | 复用 Planner、AgentCycleEngine、Replyer 指导与模型路由。允许以后替换规划或生成实现 | 自行放宽权限、把工具意图当执行成功、决定已投递 |
| 通道适配器 | 桌面文字、桌面语音、QQ。负责来源验证、群门控、媒体接入、发送和回执翻译 | 重写通用工具循环或跨身份合并历史 |
| 能力实现 | STT、TTS、视觉、记忆检索、模型供应商。按接口提供结果和失败状态 | 借一次调用获得整份配置、联系人档案或任意发送权 |
| 工具插件 | 计算、查询、角色资料、搜索等模型可选动作，沿用 SkillManager 和 ToolBinding | 自行注册身份、改变宿主授权、绕过渠道发送 |
| 应用服务 | 定时、主动任务、服务监督、日志投影。到期任务仍需重新校验目标和当前权限 | 依靠某个聊天页面存在，或把 wait 当持久提醒 |

长期记忆的实现已在 [spring_memory](../../packages/memory-service/README.md)，[宿主 MemoryCore](../../src/zhuangfy/memory/coordinator.py) 扩展关系和擦除逻辑。将核验、授权检索、回复写回分别暴露给需要它们的阶段，底层先共用原客户端。关闭历史检索不应撤销宿主的身份约束。没有核验结果时保留渠道内基础对话，禁止授权依赖的能力。打包仍声明 spring-memory 依赖，运行时停用与可卸载需分两步验收。

### 骨架只需要三组新增契约

复用 [context_protocol](../../src/zhuangfy/context_protocol.py) 的 ConversationMessage、Observation、AgentDecision，以及 [runtime](../../src/zhuangfy/agent_v2/runtime.py) 的 ToolReceipt、CycleResult。以下为建议字段，尚未实现。

| 契约 | 最小内容 | 生命周期 |
| --- | --- | --- |
| TurnInput | turn_id、会话键、按序消息、已核验渠道主体、可选 PersonID、采集锚点、取消代次 | 入口构造；消息和模型不能填写可信主体 |
| TurnContext | 近期会话快照、确认资料与来源、观察、策略、可见工具、预算 | 每轮独立。Planner 与回复阶段使用同一基础快照，工具回执单独追加 |
| DeliveryReceipt | turn_id、目标会话、分段序号与总数、实际媒体、状态、可选外部回执标识 | 由受信通道产生。宿主验证所属轮次和目标，去重后归并 |

消息 ID 用于入站去重，turn_id 标识一次逻辑回复，分段序号标识物理投递。每条入站消息可有独立采集记录。取消生成不能删除已经真实收到的消息。

| 事件 | 宿主动作 | 是否提交完整助手回复 |
| --- | --- | --- |
| wait / stop / 旧轮被替代 | 保留等待上下文、结束或丢弃过期结果 | 否 |
| 生成完成 | 将草稿交给原通道 | 否 |
| QQ 部分 ACK，下一段明确拒绝 | 保存已确认前缀，可从缺失段显式继续 | 否 |
| QQ 回包丢失 | 标为不确定，不自动重发。人工补发前提示重复风险 | 否 |
| 全段 ACK 或桌面有效回复被接受 | 按原入口语义收尾；同一轮重复回执不重复提交 | 是 |
| 播放中断或记忆写回失败 | 单独记录播放或写回结果，禁止重新发送已确认正文 | 不再提交第二次 |

目标是让各写入方按轮次幂等。当前跨 UI、SQLite、HTTP 没有统一事务，不承诺跨进程崩溃后恰好一次。

## 3. 插件如何接进来

**按启动、每轮、每次调用分层。** 启动时由各进程显式装配可信实现，检测依赖和健康状态。每轮按入口、主体、授权和配置生成独立能力清单。调用时复查权限、参数、预算和取消状态。管理页分别显示已配置、已启用、运行就绪和不可用原因，单轮授权留在决策记录。

- 工具沿用现有 skill.json → 显式启用 → setup → 原子注册 → 按轮过滤 → 发现 → 执行回执。发现只选候选，不能代替授权。现有 Python Skill 与宿主同权限，第一版只加载可信代码。
- TTS 适合成为第一个非工具插件。宿主选媒体，合成接口只接收待播文本与必要音色设置，返回音频引用或错误。桌面负责播放和打断，QQ 负责 record 和 ACK。替换合成器不应改 Planner 或赋予合成器发送权。
- 保留工具循环的通用限额、重复调用检查和超时。当前 [runtime](../../src/zhuangfy/agent_v2/runtime.py#L322) 还直接识别 web_search.search，后续把重复搜索和偏题判断提取为搜索专属策略，单独验证原有限制。
- 第一版使用显式工厂和构造参数，按进程启动加载。无需新增通用事件总线、插件市场、热重载或独立对话服务器。若以后接入不可信代码，再单独设计受限进程和协议。

## 4. 建议的实施顺序

当前 [QqBridge.process](../../SenseVoice/qq_bridge.py#L972) 跨 1,062 行，[ChatWorker.run](../../SenseVoice/chat_worker.py#L69) 跨 303 行（按 Python AST 起止行统计）。优先拆它们重叠的决策段，不搬整份文件。

| 批次 | 最小变更 | 合入条件 |
| --- | --- | --- |
| 0 解除导入依赖 | 让默认 Planner 通过包内路由或注入的 invoke_stage 工作，旧别名继续兼容。另查 scheduled_generation、initiative_policy、character_delivery 的同类导入 | 只给 src 路径，替身模型能跑 V3。原桌面及 QQ 测试仍通过 |
| 1 提取决策 | 在 src/zhuangfy/application/decision.py 增加异步决策函数。先接桌面 V3 普通文字，再接 QQ 私聊 V3。工具来源、生成、投递暂留原处 | 同一假 Planner 和相同策略得到相同动作与回执。不同策略通过下表。两端各只有一次有效工具调用 |
| 2 统一上下文与生成 | 提取本轮能力装配和资料快照，再组合成 TurnCoordinator。先迁普通回复，再接图片、语音与群聊 | 无长期记忆、视觉、语音、外部 Skill 时仍能走基础文字。两人并发不串资料，群聊没有私聊工具 |
| 3 统一回执 | 先将原有 UI 回调和 QQ 分段结果转换为回执，纯函数归并后再逐项迁入提交逻辑 | 2/3 段成功不完整提交。继续发送只补缺段，重复 ACK 不重复写，写回失败不重发 |
| 4 验证插件边界 | 以 TTS 替换实验验证非工具接口，复用现有工具插件验证按轮授权。管理页读实际装配状态 | 假合成器可替换真实引擎。群合成失败不发文字，私聊保留原回退，关闭插件不影响普通文字 |
| 5 解开定时依赖 | 将轮询与生成移出 ChatPage，保留 Qt 驱动、同一数据库和 QQ ready 认领。后续再决定是否独立常驻 | 断线时能生成，重连后只认领一次。桌面隐藏不误报，发送不确定不自动重试，旧任务仍可读 |

### 第一批决策函数的具体边界

建议签名为 `async decide_turn(plan, registry, policy, on_event) -> CycleResult`。plan 是已绑定本轮模型与快照的异步回调。policy 明确 scope、允许沉默、已等待、工具及写权限、调用上限和超时。复用 AgentCycleEngine.run，保留无工具时单次规划和原来的异常策略。QQ 继续在已有事件循环 await，桌面复用工作线程内的异步入口，Qt 主线程不等待模型。

| 同一模拟输入 | 桌面直接消息 | QQ |
| --- | --- | --- |
| Planner 请求 wait | 执行 reply，记录原请求 | 符合条件的私聊可等待一次，已等待则回复 |
| Planner 请求 stop | 执行 reply | 允许静默时结束，禁止静默时回复 |
| Planner 请求无权工具 | 不调用，不声称成功 | 同左，额外检查联网账号授权 |
| 记忆服务离线 | 不读旧库，不声称已保存 | 不绑定未核验的私人记忆工具 |
| 新消息先于旧结果到达 | 语音丢弃已被替代的结果 | 保留会话队列、续发批次和采集锚点 |

首次接入用测试替身比较新旧动作、工具调用次数和提交次数。每个入口独立切换，出错时下一轮回到原路径。已经执行工具或开始发送的本轮禁止重新跑旧链。避免双跑真实模型、工具、记忆写入或投递。

## 5. 本次验证与未验证范围

Python 3.12.8，四组共 **144 项通过**，另有 34 个子测试通过。上述结果是现状基线，拟议的新契约和迁移尚未实现。以下命令在仓库根目录执行。

```powershell
$py = '.\SenseVoice\.venv\Scripts\python.exe'
$env:QT_QPA_PLATFORM = 'offscreen'
& $py -m pytest -q -p no:cacheprovider tests/unit/test_agent_v2_skills.py tests/unit/test_agent_v2_memory_skill.py tests/unit/test_agent_v2_cycle_gate.py tests/unit/test_agent_v2_planner_replyer.py tests/unit/test_delivery_decision.py tests/unit/test_scheduled_tasks.py tests/unit/test_decision_log.py
& $py -m pytest -q -p no:cacheprovider SenseVoice/test_qq_bridge.py -k "each_private_text or unconsented_private or failed_second_bubble or nonkeyword_group or multi_round_tools or v3_calls_memory or v3_social_reply or agent_v2_planner_wait or one_minute_request or reminder_due or reminder_ambiguous or group_planner or two_group_mentions or group_voice_synthesis_failure or voice_synthesis_failure_falls_back"
& $py -m pytest -q -p no:cacheprovider SenseVoice/test_chat_sessions.py SenseVoice/test_desktop_scheduled.py SenseVoice/test_memory_cutover.py SenseVoice/test_voice_loop.py
& $py -m pytest -q -p no:cacheprovider tests/unit/test_context_protocol.py tests/unit/test_agent_v2_web_search.py tests/unit/test_turn_evidence.py tests/unit/test_turn_brief.py tests/unit/test_evidence_store.py
```

额外隔离检查使用 Python -I，仅追加 src。AgentCycleEngine、SkillManager、消息契约和 zhuangfy.llm.routes 均可导入。调用 plan_turn_v3 时在 [planner.py 的局部导入](../../src/zhuangfy/agent_v2/planner.py#L212) 复现 `No module named 'model_routes'`，尚未进入模型调用。常规 pytest 配置同时加入 SenseVoice，因而不能覆盖这一部署边界。

未验证真实账号收发、设备播报、在线模型、运行服务版本、跨进程崩溃恢复和数据库迁移。正式切换前应单独做实机验证。当前工作树含未跟踪的独立记忆包及相关模块，做可复现基线时需逐项纳入源码和测试，排除私有配置、备份和运行数据。
