# SpringsReturn 骨架与模块耦合盘点

> 核对日期：2026-10-28。依据当前 `main` 工作树的源码、`docs/ARCHITECTURE.md` 和 `docs/HANDOFF.md`。本页是重构方案，不表示这些边界已经实现；PR #54 的 Hybrid/MaiBot 代码不计入 `main` 的现状。现有工作树含大量未提交变更，本次只新增本文档。

## 一句话结论

项目已经有可复用的 **Planner V3 决策协议、受权工具循环、模型路由、记忆服务、定时任务存储**，但缺少一个同时服务桌面文字、桌面语音、QQ 私聊、QQ 群聊的**对话轮编排层**。QQ 桥接与桌面 `ChatWorker` 分别完成“取上下文 → 规划 → 调工具 → 生成 → 处理投递/记忆”的组合。重构的第一目标应是抽出这一条共享链路，让 TTS、STT、图片、QQ、记忆成为受权限控制的入口或能力适配器，而非把每个文件做成可热加载插件。

## 1. 哪些属于基本骨架

一轮对话的最小闭环可以定义为：

```text
入口收到消息 → 验证入口与身份 → 归一化事件 → 读取本会话上下文
→ 组装可信人物/关系资料和获授权资料 → Planner 决策
→ 按白名单执行工具并可能重规划 → Replyer 生成正文
→ 渠道适配器实际投递 → 根据送达凭据提交状态、记忆和观测事件
```

这里“最小”指即使未启用长期记忆、TTS、STT、图片理解、联网搜索，也能完成一轮文字对话。身份与会话范围、投递回执、可观测事件不能省略：它们决定资料是否可读、工具是否可用、生成内容是否真的说出去了。`wait` 是本轮等待用户续发；定时任务是持久化的未来事件。两者应走不同入口，任务到期后可以重新进入同一个对话轮骨架。

建议把事件和结果显式建模，以下名称是**拟定接口**，不是现有类名：

| 对象 | 最少包含 | 为什么需要 |
| --- | --- | --- |
| `InboundEvent` | 入口、外部消息 ID、会话引用、消息文本/附件引用、时间、被点名信息 | 各渠道输入统一，附件保留来源与信任级别 |
| `VerifiedPrincipal` | 已核验渠道身份、可选 PersonID、授权范围 | 昵称、消息文本、模型回答均不能当作身份凭据 |
| `TurnContext` | 本会话近期消息、受限记忆摘录、关系快照、资料来源 | Planner 与 Replyer 看到同一份可信快照 |
| `PlanResult` / `ToolReceipt` | `reply`/`wait`/`stop`/`tool`、投递建议、执行结果 | 模型意图与宿主已执行事实分开 |
| `DeliveryRequest` / `DeliveryReceipt` | 正文、媒体形式、目标渠道、成功/失败/未知、外部回执 ID | 只有渠道确认后才能记为送达并提交对应记忆 |

`TurnCoordinator` 负责上述阶段顺序、预算、超时、错误分类和状态转移。它依赖端口接口，不依赖 PySide6、OneBot、具体语音模型或数据库。入口在进入它之前做准入与归一化；出口在它之后做真实发送并返回回执。群聊“是否值得进入 Planner”的门控属于 QQ 入口策略，但一旦进入，使用同一 Planner/Replyer/工具循环。

## 2. 当前模块清单及建议边界

| 能力 | 当前主要位置 | 现状与未来边界 |
| --- | --- | --- |
| 桌面界面与进程控制 | `SenseVoice/dashboard.py`、`gui.py`、`chat_page.py` | Qt 窗口、托盘、设置、服务启停、文字/语音投递；保留为桌面适配器和运行控制台 |
| QQ 连接与群规则 | `SenseVoice/qq_bridge.py`、`src/zhuangfy/channels/qq/`、`group_timeline.py` | OneBot 接收/ACK、准入、群档与群参与规则；只让 QQ 适配器知道 OneBot 格式 |
| 对话决策与工具 | `src/zhuangfy/agent_v2/planner*.py`、`runtime.py`、`tools.py`、`discovery.py` | V3 JSON 与有限工具循环已有复用价值；宿主统一按入口、身份、scope 发放工具 |
| 回复生成与模型 | `agent_v2/replyer.py`、`src/zhuangfy/llm/`、`SenseVoice/model_routes.py` | 模型供应商/路由可作基础设施；人格与本轮指导由上下文组装器提供 |
| 人格与角色资料 | `resources/personas/`、`src/zhuangfy/persona/`、`agent_v2/character_skill_tool.py` | 角色提示词与原始 Skill 文档读取分开；有来源资料是内容，不是执行权限 |
| 身份、关系、记忆 | `src/zhuangfy/memory/`、`relationship/`；旧 `SenseVoice/memory.py` | 独立 Memory Service 已存在；对话核心只调用核验/检索/回执端口，不持有数据库细节 |
| 定时任务 | `agent_v2/scheduled_tasks.py`、`scheduled_generation.py`、`SenseVoice/desktop_scheduled.py` | 存储已跨渠道，但调度与生成/投递仍由 Qt 和 QQ 分担；抽成应用级调度器及渠道投递适配器 |
| STT、TTS 与语音交互 | `src/zhuangfy/speech/`、`SenseVoice/gui.py`、`qq_bridge.py` | STT 是入口变换，TTS 是投递前媒体变换；语音录制/播放仍由设备或 QQ 适配器管理 |
| 图片理解与证据 | `vision_context.py`、`image_meaning.py`、`turn_evidence.py`、各入口调用处 | 图片描述属于有来源、低信任的本轮资料；缓存/澄清/送达后证据提交应由统一阶段调用 |
| 日志与聊天流 | `src/zhuangfy/observability/`、`SenseVoice/chat_stream.py` | 统一事件名和 `turn_id`，由聊天流投影；区分输入、模型输出、工具回执、送达状态 |
| 配置与路径 | `src/zhuangfy/paths.py`、各 `*.example.json` 与运行设置加载器 | 路径已集中；开关仍分布在入口和模块中，适合聚合为能力配置快照 |

“模块”应先指可替换的代码边界。现有 Skill 工具登记可作为**受控能力注册表**，不等于允许第三方 Python 在内核内任意执行。安装外部代码涉及单独的信任与进程隔离设计。

## 3. 耦合程度：按改动影响评估

评分是维护风险的定性判断，**不是自动计算出的依赖图或代码质量分数**。行数仅用于显示审阅规模，不能单独证明耦合。

| 位置/边界 | 程度 | 直接证据 | 典型改动影响 |
| --- | --- | --- | --- |
| `SenseVoice/qq_bridge.py` | **很高** | 约 2,500 行；`QqBridge.accept/process` 同时处理群门控、限流、历史、图片、记忆、Planner/工具、生成；`send_reply/_finish_reply` 处理 ACK、证据、Timeline、关系复核；另有主动问候和定时循环 | 语音发送、定时、人物资料或群策略的修改都可能碰同一大类与生命周期 |
| 桌面 `chat_worker.py` ↔ `chat_page.py/gui.py` | **高** | `ChatWorker.run` 内直接访问 MemoryClient、图片缓存、人物资料、Planner/工具/Replyer；页面与语音窗分别处理定时任务和投递状态 | 同一功能常需同时修改桌面线程、Qt 页和 QQ 桥接；桌面当前将 Planner 的 `wait/stop` 转成 `reply` |
| Qt 控制台 `dashboard.py` | **高** | 约 1,700 行；同类中同时创建设置页、持有子进程、启动 SnowLuma/TTS/桥接、刷新状态与托盘 | 新服务接入需要触碰 UI 代码，进程状态展示与启动条件容易分叉 |
| 定时任务跨渠道 | **中高** | `scheduled_tasks.py` 已保存渠道与会话引用；`desktop_scheduled.py`、`chat_page.py`、`gui.py` 和 `qq_bridge.py` 分别生成、领取、投递或确认 | 存储已共享，但调度所有权和送达语义散落在多个入口；完全退出应用时任务要等下次启动 |
| 记忆服务内部 | **中** | `MemoryCore` 组装身份、Timeline、Curator、关系、向量/全文检索；HTTP Client/Service 是现成进程边界 | 对外协议变更需保持客户端、服务和旧数据兼容；内部集中编排本身是合理职责 |
| Planner V3 工具循环 | **低到中** | `agent_v2/runtime.py` 不导入渠道 I/O 或 Qt；V3 schema 与宿主工具校验可复用；但各入口各自组装工具目录和上下文 | 复用的是“循环执行器”，尚不是整轮对话编排器 |
| 配置与可观测性 | **中** | `PlannerSettings` 含众多独立开关；聊天流以多来源字符串事件筛选 | 新增能力需要同步改配置、调用点、日志事件和显示规则 |

值得特别留意的反向依赖：`agent_v2/scheduled_generation.py` 虽声明“channel-neutral”，实际在函数内 `from model_routes import invoke_stage`，即包内共享代码依赖 `SenseVoice/` 兼容入口。重构时应通过模型端口注入，避免新的“核心包 → 旧运行目录”依赖。类似的包装导入要逐个查，不宜依据目录名直接判定已经解耦。

## 4. 目标依赖方向与能力插槽

```text
                    桌面文字/语音适配器     QQ 私聊/群聊适配器
                             \             /
                              归一化事件 + 已核验身份
                                        ↓
                         应用层 TurnCoordinator
                    上下文 → Planner/工具 → Replyer → 投递请求
                           ↙       ↓       ↘
                     人格/关系策略   状态机    事件契约
                           ↘       ↓       ↙
                    端口：模型、记忆、工具、视觉、媒体、时钟、投递、事件
                                        ↑
                    现有 LLM/Memory/Speech/Qt/OneBot/SQLite 实现
```

建议的插槽及使用时机：

1. **入口适配器**：QQ 解析 OneBot、验证白名单与群规则；桌面从 Qt 事件取得可信本地身份。STT 把音频转为带来源的文字/附件；不在核心里接触麦克风或 WebSocket。
2. **上下文提供者**：近期会话、身份/关系、长期记忆、图片描述各自返回有限长度和来源标签。不可用时明确标为 unavailable；不把群消息、私聊资料、桌面历史无条件混合。
3. **规划和工具注册表**：Planner 看见本轮可调用的工具及 schema。`character_skill.read` 是读取资料工具；定时提醒是持久化的 `timer.schedule`；工具执行仍做身份、scope、参数和副作用核验。
4. **输出媒体适配器**：正文生成后由渠道能力判断 text/voice 是否可用，TTS 仅在确需语音时合成；合成成功不等于渠道发送成功。
5. **投递适配器**：QQ 的 OneBot ACK、桌面实际显示或播放分别形成 `DeliveryReceipt`。失败/未知需要重试或人工处理，不能由生成阶段提前写成 delivered。
6. **后台事件入口**：到期定时任务、主动问候等应生成带来源与授权的事件，再进入共享核心。当前不要求把主动问候接入桌面；调度器应随应用服务运行，而非依赖 QQ WebSocket 存活。

能力配置可在启动时形成只读快照：模块是否安装、服务是否就绪、此入口是否支持、此身份是否获权、此轮是否被 Planner 选择。这五件事不能合并成一个“开/关”。UI 可按这五种状态展示；已有“插件管理”占位开关不能当作运行授权。

## 5. 建议目录形态（目标，不是迁移命令）

```text
src/zhuangfy/
  domain/            事件、身份、会话、规划/送达状态与纯策略
  application/       TurnCoordinator、上下文组装、工具授权、任务调度
  ports/             Model、Memory、Vision、Speech、Transport、Clock、EventSink 协议
  adapters/
    desktop/         Qt 输入/显示/播放、桌面身份
    qq/              OneBot 收发/ACK、群规则、QQ 身份
    memory/          MemoryClient 调用与服务错误映射
    speech/          SenseVoice、GPT-SoVITS 实现
  llm/ persona/ memory/ relationship/ observability/  现有可复用实现，分步归位
```

不建议先整体搬动 `SenseVoice/`：它仍是实际运行入口。先让旧文件调用新边界，逐轮迁移，再减少旧编排代码；现有本地库、模型、外部 SnowLuma/GPT-SoVITS 路径不因包重排而自动移动。

## 6. 分期整理顺序与验收

| 阶段 | 最小改动 | 验收证据 |
| --- | --- | --- |
| 0. 固定基线 | 列出四类入口和现有开关；保存正常文字、语音、图片、工具、提醒、群聊的状态样例与测试入口 | 能区分 `main` 已实现、当前配置已启用、实机已验证三层状态 |
| 1. 事件/回执契约 | 引入归一化事件、可信身份、会话引用、投递回执；旧入口先用转换器 | 原有 QQ ACK 与桌面显示/播放语义不变；未知送达不记成功 |
| 2. 共享对话轮 | 从两入口抽取上下文组装和 Planner/工具/Replyer 顺序，先接桌面文字或 QQ 私聊一个入口，再接第二个 | 相同身份/上下文/模型配置得到同一可见资料与可用工具；仍允许各渠道独有准入规则 |
| 3. 能力端口 | 视觉、记忆、TTS/STT、角色 Skill 改为明确的输入/输出端口 | 不配置某能力时基础文字闭环可运行；失败时有阶段化错误和观测事件 |
| 4. 后台任务和投递 | 应用级调度、到期再调用模型、按创建入口投递；状态与重试统一 | QQ 断线可保持待投递；桌面窗口隐藏时实际显示/播放后才标送达；旧任务 ID/状态保留 |
| 5. 瘦身旧入口 | 把 Qt 页、QQ 桥接里的重复编排改成适配器调用；集中服务监督与健康状态 | `SenseVoice/` 文件变薄，路径/数据兼容与原有行为通过定向测试及实机复核 |

每一步都应先保留旧接口的兼容层。不要把重构与 PR #54 Hybrid 合并、历史数据迁移、关系自动演进一起做成一个大提交。测试要覆盖授权、群/私聊隔离、Planner 工具调用、wait 与 timer 的区别、投递失败/未知及重试；仅检查“模型输出一段文字”不足以证明整轮成功。

## 7. 需要确定的产品和技术取舍

1. **模块化程度**：近期建议“内置模块 + 稳定端口 + 配置注册”，而不是动态加载任意第三方 Python。若以后要开放第三方模块，需要另定隔离与权限协议。
2. **桌面后台服务的生命周期**：现状是托盘后台运行，完全退出后到期任务等待下次启动。若要求退出后仍准点提醒，要新增独立常驻服务/系统任务；这是产品行为和部署选择。
3. **跨入口上下文规则**：同一已核验 PersonID 可共享授权的长期记忆和任务查询；原始近期消息是否融合、融合多少、是否把 QQ 群聊纳入，仍应分别确定。默认保持群/私聊隔离。
4. **群友档案保留与删除**：群档已能按 QQ 身份独立记录、Curator 默认不批准；保留期限、删除入口和跨群关联规则还需产品决定。
5. **PR #54 的去向**：Hybrid 是独立实验工作树。若未来接入，它应作为另一种推理实现/入口适配器参加同一宿主契约，而不是成为第二套身份、记忆和投递权威。

### 建议下一步

先为一轮**桌面文字**与一轮**QQ 私聊**绘制逐函数调用图和事件状态表，锁定 `InboundEvent`、`TurnContext`、`DeliveryReceipt` 三个契约，再抽 `TurnCoordinator`。这样首个代码阶段可以小范围验证，而不需要先重写 UI、记忆服务或外部语音引擎。
