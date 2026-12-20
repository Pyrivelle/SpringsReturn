# 从零理解 SpringsReturn

> v0.5.0 的入口、运行方式及源码阅读顺序见[新版架构说明](architecture/v0.5.0.md)。下文保留较早的项目背景。

> 核对日期：2026-10-28。以此目录的 `main` 工作树和当日文件为依据。仓库仍使用 `zhuangfy` 作为 Python 包名，界面品牌使用 SpringsReturn，角色名是庄方宜。这三个名称分别指项目、代码包和角色，不是三个程序。

## 先建立一个整体印象

SpringsReturn 是一个以桌面程序为主体、同时接入 QQ 的本地角色对话系统。它不是单个大模型调用：桌面窗口和 QQ 桥接负责接收、发送；Planner 决定本轮行为与表达形式；Replyer 生成对白；角色资料、身份、关系和记忆由宿主提供；语音识别与合成由本地模型/服务处理。新记忆服务是独立的本机 HTTP 进程，QQ 与桌面通过它共享经过核验的身份资料。

```mermaid
flowchart LR
  Desktop[桌面文字和语音<br/>PySide6] --> Host[SpringsReturn 宿主]
  QQ[SnowLuma<br/>OneBot WebSocket] --> Bridge[QQ 桥接] --> Host
  Host --> Planner[Planner V3<br/>行为和工具决策]
  Planner --> Tools[受限工具和角色知识]
  Planner --> Replyer[Replyer<br/>生成对白]
  Replyer --> Delivery[格式和投递规则]
  Delivery --> Desktop
  Delivery --> Bridge
  Host <--> Memory[本机 Memory Service<br/>身份·Timeline·Curator·检索]
  Desktop --> STT[SenseVoice + VAD<br/>本地识别]
  Delivery --> TTS[GPT-SoVITS<br/>本地合成]
```

图中箭头表示主要职责，不表示每一轮都会调用全部组件。例如工具与长期记忆需要开关及授权；普通文字对话无需语音模型。

## 建议阅读顺序

| 阶段 | 先读 | 读完应能回答 |
| --- | --- | --- |
| 0. 当前边界 | [`AGENTS.md`](../AGENTS.md)、[`ARCHITECTURE.md`](ARCHITECTURE.md)、[`HANDOFF.md`](HANDOFF.md) | 哪些是项目规则、当前实现、历史快照？ |
| 1. 程序如何启动 | [`pyproject.toml`](../pyproject.toml)、[`启动界面.cmd`](../SenseVoice/启动界面.cmd)、[`start-memory-enabled.ps1`](../scripts/windows/start-memory-enabled.ps1)、[`dashboard.py`](../SenseVoice/dashboard.py) | 桌面、QQ、记忆和 TTS 分别由谁启动？ |
| 2. 一轮对话 | [`chat_worker.py`](../SenseVoice/chat_worker.py)、[`qq_bridge.py`](../SenseVoice/qq_bridge.py)、[`planner.py`](../src/zhuangfy/agent_v2/planner.py)、[`replyer.py`](../src/zhuangfy/agent_v2/replyer.py) | 输入怎样变成规划、工具和回复？ |
| 3. 人格与记忆 | [`PROMPTS.md`](PROMPTS.md)、[`persona/`](../src/zhuangfy/persona/)、[`memory-service.md`](architecture/memory-service.md) | 角色提示词、真实用户资料、剧情知识的边界在哪里？ |
| 4. 观察与验证 | [`chat_stream.py`](../SenseVoice/chat_stream.py)、[`activity_log.py`](../src/zhuangfy/observability/activity_log.py)、[`tests/`](../tests/) | 怎样区分模型输出、宿主决定和投递成功？ |
| 5. 实验历史 | [技术地图](learning/TECHNICAL-MAP.md) 与 [PR #54](https://github.com/Pyrivelle/SpringsReturn/pull/54) | 哪些实验功能未进入 v0.5.0？ |

若只想先运行和使用，读 [用户指南](user-guide/README.md)。若想修改代码，先读 [技术地图](learning/TECHNICAL-MAP.md) 并沿一个具体调用链走。要讨论共享骨架、模块边界与重构顺序，读 [骨架与模块耦合盘点](architecture/modular-skeleton-assessment.md)。其他专题设计稿在 `docs/architecture/`，但早期文档可能仍写着“尚未接入”；遇到冲突以当前代码和配置为准。

## 五个必须区分的词

1. **入口**：桌面文字、桌面语音、QQ 私聊、QQ 群聊。入口决定可信身份、上下文范围和最后如何投递。
2. **Planner**：模型给出结构化 JSON，例如 `reply`、`wait`、`stop`、`tool` 以及 `delivery` 建议。它不直接发消息。
3. **Replyer**：依据已确认资料和 Planner 指导生成实际对白。发送前还要经过宿主格式、权限和投递检查。
4. **Timeline 与 Curator**：Timeline 是获准保存的对话事件；Curator 是单独授权的长期记忆提炼。保存一条消息不等于已经提炼出长期记忆。
5. **送达**：模型生成文本不算送达。QQ 要收到 OneBot ACK；桌面定时消息需要实际显示或播放，才更新送达状态。

## 30 分钟导览路线

1. 看 `SenseVoice/dashboard.py` 的 `main()` 与 `Dashboard.__init__()`，了解控制台和它管理的子进程。
2. 读 `SenseVoice/qq_bridge.py` 的 `QqSettings`、`parse_message()`、`QqBridge.accept()`、`process()`、`send_reply()`，跟一条 QQ 消息。
3. 读 `src/zhuangfy/agent_v2/planner_v3.py` 的 JSON 约束和 `planner.py` 的执行入口，再读 `replyer.py`。注意工具必须经白名单和宿主校验。
4. 读 `packages/memory-service/src/spring_memory/coordinator.py` 与同目录的 `http_server.py`，理解 PersonID、授权和记忆服务为什么独立于 QQ。
5. 回到聊天流和测试，检查每个阶段的实际证据。遇到某个开关，先看 `.example.json`，再看对应 `load()` 实现；不要将本机被忽略的配置写进公开文档。

## 核对工作树

v0.5.0 源码位于默认分支 `main`。在仓库根目录运行以下命令，核对本机版本和改动。已运行的桌面和服务进程可能仍使用启动时的版本。

```powershell
git status --short
git branch --show-current
git diff --stat
git ls-files --others --exclude-standard
```

普通 `git diff` 不显示未跟踪文件。阅读新增文档时要单独打开文件；不要为了“让 diff 显示出来”就随意暂存或提交正在进行的工作。
