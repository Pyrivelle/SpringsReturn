# SpringsReturn 技术地图与代码阅读手册

本页接续[入门路线](../SPRINGSRETURN-START-HERE.md)。本文基于 2026-10-28 的 `main` 工作树整理。v0.5.0 的入口、共享对话流程和插件边界见[新版架构说明](../architecture/v0.5.0.md)。路径都从仓库根目录计算。`main`、PR #54 与本机运行配置要分别判断。

## 1. 为什么目录看起来有两套代码

项目从 `SenseVoice/` 中的可运行桌面原型逐步迁移到 `src/zhuangfy/` Python 包。迁移没有结束：`SenseVoice/dashboard.py`、`chat_worker.py`、`qq_bridge.py` 仍是运行路径上的正式代码；一些旧文件只是兼容入口，例如 `SenseVoice/model_routes.py` 将导入转发至 `zhuangfy.llm.routes`。不要仅凭目录名判断“新/旧”或删除 `SenseVoice/`。

| 目录 | 用途 | 重要入口 |
| --- | --- | --- |
| `SenseVoice/` | Qt 控制台、文字和语音窗口、QQ 桥接、本机配置与兼容模块 | `dashboard.py`, `chat_worker.py`, `gui.py`, `qq_bridge.py` |
| `src/zhuangfy/agent_v2/` | Planner V2/V3、Replyer 指导、工具注册、群聊门控、定时任务与后台互动 | `planner.py`, `planner_v3.py`, `runtime.py`, `scheduled_tasks.py` |
| `packages/memory-service/src/spring_memory/` | 本机 HTTP 记忆服务、身份、Timeline、整理、向量与全文检索。`src/zhuangfy/memory/` 保留兼容入口 | `http_server.py`, `coordinator.py`, `identity.py`, `timeline.py` |
| `src/zhuangfy/persona/` | 人格包与每轮表达规则，区分背景事实和关系建议 | `packs.py`, `character_core_v2.py`, `turn_brief.py` |
| `src/zhuangfy/relationship/` | 可审计的关系层级、证据与授权 | `core.py` |
| `src/zhuangfy/llm/` | 模型供应商、候选路由和模型目录 | `routes.py`, `providers.py`, `model_registry.py` |
| `src/zhuangfy/speech/` | 本地识别、VAD、唤醒、语音交互状态和合成适配 | `sensevoice.py`, `vad.py`, `interaction.py`, `gpt_sovits.py` |
| `src/zhuangfy/observability/` | 运行事件、聊天流、决策日志 | `activity_log.py`, `chat_journal.py`, `decision_log.py` |
| `resources/personas/` | 随代码发布的角色内容 | `zhuang_fangyi_v1/prompt.md` |
| `scripts/` | 启动、检查和管理脚本 | `windows/start-memory-enabled.ps1`, `chat_engine.py` |
| `tests/` 与 `SenseVoice/test_*.py` | 单元、集成和 UI 合约测试 | `tests/unit/`, `tests/integration/` |

`zhuangfy.paths.Paths` 负责统一确定项目目录、资源、本机数据和外部引擎位置。默认新数据位于 `data/`，部分兼容数据位于 `SenseVoice/`；`storage_location.json` 可改变位置，但改路径本身不会迁移数据库。

## 2. 技术栈：什么组件解决什么问题

| 层 | 采用的技术 | 本项目中的作用与边界 |
| --- | --- | --- |
| 语言与打包 | Python 3.12+、setuptools | `pyproject.toml` 定义包和 `zhuangfy` 入口；Qt 代码仍经 `SenseVoice` 导入 |
| 桌面 UI | PySide6 / Qt Widgets、`QThread`、`QProcess`、`QTimer` | 控制台和聊天窗口；模型/网络/音频工作不应阻塞 UI 线程 |
| QQ 连接 | SnowLuma 独立程序、OneBot v11、Python `websockets` | SnowLuma 登录和提供本机 WebSocket；`qq_bridge.py` 负责准入、对话和发送 |
| LLM | 兼容聊天补全接口的供应商、候选模型路由 | Planner、Replyer、视觉、Curator 可有不同候选；密钥留在本机配置 |
| 语音输入 | `sherpa-onnx`、SenseVoiceSmall ONNX、Silero VAD、`sounddevice` | 本地麦克风流、语音段检测与识别；模型文件不在 Git 中 |
| 语音输出 | 独立 GPT-SoVITS 本机服务 | 合成后桌面播放或 QQ 发送 OneBot `record`；TTS 不由 LLM 直接控制 |
| 持久化 | SQLite | 人物、Timeline、Curator 作业、会话/群消息、定时任务等各有存储边界 |
| 长期检索 | FastEmbed、Qdrant Local、SQLite 全文索引 | 新记忆服务的混合检索；文本权威仍在 SQLite，向量索引可重建 |
| 旧记忆 | Mem0 OSS | 旧路径仍保留兼容与管理界面，新服务接管时不自动混合旧库 |

依赖版本以 `SenseVoice/requirements.txt` 和 `pyproject.toml` 为准。FastEmbed/Qdrant 在 `memory-vector` 可选依赖和实际记忆运行环境中使用；不要仅看到源码导入就推断任何一台机器已经下载模型。第三方来源及许可见 [`development/third-party.md`](../development/third-party.md)。

## 3. 启动顺序与进程

v0.5.0 从根目录 `SpringsReturn.cmd` 进入 `src/zhuangfy/__main__.py`。旧入口 `SenseVoice/启动界面.cmd` 继续可用。发现本地记忆运行配置时调用 `scripts/windows/start-memory-enabled.ps1`，脚本检查本地配置、准备客户端环境、启动并认证 Memory Service，再启动 Dashboard。直接运行 `dashboard.py` 时，`SenseVoice/memory_startup.py` 会补做 `-ServiceOnly` 初始化。

Dashboard 运行后以 `QProcess` 管理 SnowLuma、QQ 桥接和 GPT-SoVITS，并有托盘驻留与状态显示。QQ 桥接不是 SnowLuma：前者处理角色逻辑，后者维护 QQ 协议连接。Memory Service 也是独立进程，默认只监听 `127.0.0.1:8769`，桌面和 QQ 都是其客户端。SenseVoice 模型目录“就绪”表示资源可供语音窗口按需加载，并不表示某个独立识别服务已经常驻。

阅读顺序：`启动界面.cmd` → `start-memory-enabled.ps1` → `dashboard.py:main()` → `Dashboard.__init__()` → `_start_bridge()` / `start_tts_service()` → `memory/http_server.py`。本机“端口可连接”只能证明存在监听，不能替代带令牌的身份验证或 QQ 登录检查。

## 4. 跟踪一轮 QQ 对话

1. SnowLuma 将 OneBot 事件送到本机 WebSocket。`qq_bridge.parse_message()` 检查消息类型、机器人自身、私聊/群白名单，并构造可信 `Incoming`。群昵称仅是展示资料，不能证明身份。
2. `QqBridge.accept()` 接收并记录事件。群聊还先保存可解析消息与成员索引；是否进入回复流程由 @、指定关键词和启用的自然参与策略决定。群内短期上下文保留说话者昵称和 QQ 号，不能因此读出其私聊记忆。
3. `QqBridge.process()` 合并短时间内的消息、取得群上下文/图片解释/已核验身份资料，再调用 Planner。`Planner V3` 返回完整 JSON：行为 `reply/wait/stop/tool`、语气、注意点、`delivery` 等。`wait` 是短暂等待用户续发；提醒属于定时任务工具。
4. 若 Planner 请求工具，宿主先检查本轮白名单及参数，再执行受限工具，并可能让 Planner 读回执后再次决定。`character_skill.read` 仅可读取列明的本地知识文档；模型不能自己打开任意文件。
5. Replyer 根据角色提示、可信关系/记忆、工具结果和 Planner 建议生成对白。宿主做动作旁白清理、长度与语音适配，然后调用 `send_reply()`。QQ 只有 OneBot ACK 后才提交 delivered、长期记忆证据和后续关系处理。

源码入口：`SenseVoice/qq_bridge.py` 的 `QqSettings`、`Incoming`、`QqBridge`；`agent_v2/planner_v3.py`、`planner.py`、`runtime.py`、`replyer.py`；[`qq-voice-delivery.md`](../qq-voice-delivery.md)解释当前工作区的文字/语音裁决实验。群聊触发详见[`group-participation-plan.md`](../group-participation-plan.md)。

## 5. 跟踪一轮桌面对话

文字窗口从 `SenseVoice/chat_page.py` 到 `ChatWorker`；语音窗口从麦克风、VAD、SenseVoice STT 到同一个聊天处理链，再把回复送到 GPT-SoVITS 播放。`ChatWorker` 已能使用 Planner V3 和受限工具；桌面入口有自己的可信身份与权限范围。桌面图片解释复用视觉缓存和证据摘要。桌面定时任务由托盘后台的 Qt 循环检查，投递到创建任务的入口；实际显示或播放后才记为送达。

桌面语音的“说出来”与 Planner JSON 中 QQ 的 `delivery` 字段不是同一层。当前桌面 Planner 调用可将 `allow_voice=False`，语音窗口仍能在自身播放链路中播报；不要仅凭 `delivery=text` 断言桌面 TTS 失效。

## 6. 身份、记忆与关系

Memory Service 的 `MemoryCore` 组合 `IdentityRepository`、`TimelineRepository`、`CuratorStore`、检索器与关系模块。`PersonID` 是人物主键；同名昵称绝不能自动合并。已验证的桌面与 QQ 身份在获得 `timeline` 许可后可关联同一人物，但每个入口仍保留自己的原始会话范围。

Timeline 保存 `received`、`generated`、`delivered` 等事件状态。Curator 要求另行授权 `curation`，按消息量、估算 Token 或最长等待时间生成作业，并在有模型路由时提炼长期记忆；作业失败不会伪装成成功。当前工作区新增作业阶段与管理页详情，阶段可区分读取来源、等待模型、验证、修正、保存和向量索引。`memory/ui/memory_manager.py` 是管理员 UI，不能代替服务端授权检查。

长期记忆搜索结合 SQLite 全文和可重建的向量索引。群成员按 QQ 号在群范围独立建档；默认不自动批准 Curator，群上下文与私聊资料不自动互通。R1 关系层级是表达参考，不等于已确认的恋人/朋友定义；关系事实须来自对应 PersonID 的确认记录。参阅 [`memory-service.md`](../architecture/memory-service.md)、[`memory-identity-timeline.md`](../architecture/memory-identity-timeline.md)、[`relationship-core-r1b.md`](../architecture/relationship-core-r1b.md)。

## 7. 人格、知识与提示词在哪里

基础角色文本在 `resources/personas/zhuang_fangyi_v1/prompt.md`，加载和选择在 `persona/packs.py` 及桌面配置。`persona/character_core_v2.py`、`relationship_behavior_r1.py`、`turn_brief.py` 给每轮提供有界表达建议；`agent_v2/replyer.py` 定义回复生成规则。Planner 模板在 `planner.py` / `planner_v3.py`。完整提示词索引见 [`PROMPTS.md`](../PROMPTS.md)。

角色 Skill 是另一类资料：在武陵经历、共事者、原作技术等问题上，Planner 可以请求 `character_skill.read`。宿主按允许的文档 ID 读取外部本地克隆的原始 Markdown，再把有来源的资料交回 Planner/Replyer。外部仓库的 `SKILL.md` 不作为任意可执行指令。没有可靠资料时不应编造具名人物或共同经历。角色背景、用户真实关系与模型临时推断属于三个不同来源。

## 8. 配置与“启用”怎样判断

建议按三层核对：**代码有实现 → 本机配置开启 → 正在运行的进程加载了该配置**。`.example.json` 说明字段和保守默认值；本机实际配置通常被 Git 忽略，不应复制账号、令牌或私人对话到文档。许多设置只在进程启动时读取，保存后需要重启对应进程。

| 功能 | 配置或条件 | 核对方式 |
| --- | --- | --- |
| Planner V3、工具和定时任务 | `SenseVoice/cognition_settings.json` | 检查总开关、工具白名单和 `scheduled_tasks_enabled` |
| 角色知识和关系表达 | `character_knowledge_v1_enabled`、`character_core_v2_enabled`、`relationship_behavior_r1_enabled` | 验证本机资料可读，并核对身份和授权 |
| QQ 语音 | `qq_settings.json` 的通道开关、准入名单、TTS 服务 | 先验证本机合成，再核对目标通道 |
| 群自然参与 | `group_ambient_ids`、`passive_group_ids` 和频率 | 示例文件中群名单为空 |
| 长期记忆 | `data/memory_runtime.json`、服务进程和逐人授权 | 分开核对 `timeline` 和 `curation` |
| 后台自主互动 | `autonomy_settings.json` 和独立 Worker | 检查范围、审批和送达策略 |
| 网络搜索 | `skills_settings.json` 和供应商凭据 | 同时核对插件授权和本轮权限 |
| Planner 主导语音实验 | `planner_owns_delivery` | 见[投递对照](../qq-voice-delivery.md) |

## 9. Git 分支与实验范围

| 位置/分支 | 当前职责 | 阅读时注意 |
| --- | --- | --- |
| `refactor/springsreturn-v0.5.0` | 重构版桌面、QQ 与独立文字入口 | 共享流程在 `src/zhuangfy/application/` |
| `main` | 常规桌面和自有 QQ 引擎 | v0.5.0 从 `f387b80` 分出 |
| 独立工作树的 `test/pr54-hybrid` | PR #54 的原生 Maisaka Hybrid 预览 | 含上游固定子模块；不在当前 `main` 默认运行链 |
| 其他本地/远端分支 | 历史功能或实验分支 | 名称只是 Git 引用，不能据此判断服务正在运行 |

PR #54 通过独立 Worker 运行 MaiBot/Maisaka 的原生 Planner/Replyer，但 ZhuangFY 宿主仍掌握身份、记忆、权限、OneBot 投递和确认。它需要独占 QQ 通道与显式授权的预览对象，不能与主 QQ 桥接并行连接同一账号。主分支虽有 `maisaka_port/` 两个门控组件的移植，**不等于** PR #54 的完整 Hybrid 已合并。更多背景见 `ARCHITECTURE.md` 和 `HANDOFF.md`，读旧快照时留意日期。

## 10. 开发与排错习惯

- 修改对话链路时按“入站事件 → 身份/权限 → Planner 输入与原始 JSON → 工具回执 → Replyer 输入/输出 → 发送 API → ACK/Timeline”逐段核查；只看最终回复很难定位错误。
- 聊天流与运行监控用途不同：前者聚焦跨重启的对话阶段，后者显示本次进程事件；模型没有返回独立 reasoning 时不能伪造“思考”。
- 做离线测试时设置 `ZHUANGFY_TEST_ISOLATION=1`，避免模拟消息进入真实用户的聊天流或记忆服务。先运行相关测试，再扩大测试范围。
- 记忆 HTTP、Curator 状态结构或 SQLite 表变化，应检查旧数据库迁移、管理员 API 和授权测试；不要用开发测试身份向真实 QQ 发送消息。
- 任何涉及 QQ 账号、群号、PersonID、令牌、声音样本和聊天正文的本机配置或日志，都不要复制到公开仓库文档。

下一步可按兴趣选择专题：群聊读 [`group-chat-policy.md`](../architecture/group-chat-policy.md)；语音读 [`agent-v2-voice-v1.md`](../architecture/agent-v2-voice-v1.md)；模型与供应商读 [`user-guide/model-management.md`](../user-guide/model-management.md)；工具读 [`agent-v2-skill-runtime.md`](../architecture/agent-v2-skill-runtime.md)；记忆读 [`memory-service.md`](../architecture/memory-service.md)。
