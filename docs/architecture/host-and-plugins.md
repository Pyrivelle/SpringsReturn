# 独立宿主与插件

v0.5.0 的桌面程序与命令行共用宿主。先在源码根目录试用 `.\SpringsReturn.cmd host check --profile demo`，或在只装了 wheel 的环境中运行 `springsreturn host check --profile demo`。开发新插件见 [SDK v1](../development/plugin-sdk-v1.md)，验收记录见[本地报告](../development/launcher-migration.md)。

## 入口和所有权

| 调用 | 实际路径与边界 |
| --- | --- |
| 启动脚本、无参数、`desktop` 或 `direct` | [控制台](direct-chat.md) → [DirectRuntime](../../src/zhuangfy/application/direct.py) → `Host`。同一窗口持有一个宿主。仅检查本机服务状态，设备、模型调用和消息收发需要用户操作 |
| `--smoke-test` | 临时资料目录，离线检查 11 个页面、默认插件和关窗 |
| `check` | 只启用 `direct.chat`，验证启动、角色包与退出 |
| `chat` | 临时文字会话，输入普通文字后调用配置的模型，`/quit` 退出 |
| `host check --profile empty` | 无内置清单扫描、无模型、无扩展。提交一次普通消息，验证 `unhandled` 并关闭 |
| `host check --profile demo` | 加载 `example.ping` 与 `example.counter`，验证 `pong`、匿名计数 2、普通消息未处理、停止后受管任务归零 |
| `host console --profile demo` | 输入 `/ping`、任意普通消息、`/quit`，观察两条不同结果后退出 |
| `host serve --profile empty` | 进程内等待信号，Ctrl+C 进入清理并返回 130。没有 HTTP 接口或生产定时器 |
| `plugins list --profile demo --json` | 静态检查，不运行 Python 插件。`eligible` 表示可尝试激活，启动时还可能发生冲突或失败 |

`host` 模式只运行一个进程内宿主。桌面不依赖独立宿主进程。桌面选择 `direct.chat` 与已开启的可选适配器，独立宿主使用 `empty`、`demo` 或显式配置文件。

## 依赖方向

```mermaid
flowchart LR
  Entry["DirectRuntime / host_cli"] --> H["host.Host"]
  H --> Q["SessionQueue"]
  H --> P["plugins · 发现和激活"]
  Q --> R["Router"]
  P --> R
  H --> S["sdk v1"]
  R --> S
  P -.按授权导入.-> Ext["内置或本地插件"]
  Ext --> S
  Ext -.受信内置插件.-> App["llm / channels / speech / community / memory"]
```

- [SDK](../../src/zhuangfy/sdk/__init__.py) 只声明类型和协议。导入不会发现插件、读用户配置或创建任务。外部插件只需 SDK 和自己的依赖。
- [Host](../../src/zhuangfy/host/runtime.py) 负责启动、收件、关闭、状态和可信绑定。[事件模块](../../src/zhuangfy/host/events.py) 校验并深度冻结消息。[队列](../../src/zhuangfy/host/queue.py) 管理并发、背压和取消。[路由](../../src/zhuangfy/host/router.py) 区分只读通知、主处理器、工具调用和回执。
- [清单目录](../../src/zhuangfy/host/plugins/catalog.py) 只做数据检查和依赖排序。[插件管理器](../../src/zhuangfy/host/plugins/manager.py) 按所有者暂存注册，在 `start` 成功后发布，停止时撤销并回收任务。宿主不按特定插件 ID 判断业务行为。
- [内置插件](../../src/zhuangfy/builtin_plugins/catalog) 和[配置](../../src/zhuangfy/builtin_plugins/profiles) 随 wheel 安装。`empty` 不读用户目录。独立宿主只有显式传入 `--extensions` 才会检查外部根目录。桌面通过 `direct/tools.json` 显式启用本机工具。不会把旧技能目录或 Qt 配置自动装入宿主。

## 一次消息的生命周期

1. 受信入口先完成准入和身份核验。`Host.event` 生成 `event_id` 和 `trace_id`，把来源、会话、范围、已核验身份和投递目标留在绑定中。会话由这五项共同区分。插件看到只读事件，认知引擎还得到本次宿主内的不透明会话键。身份缺省为空。不要把用户自述、资料、模型输出或历史记录当作认证。
2. 事件必须由本宿主签发且只能提交一次。每条 payload 是深度受限、最多 16 KiB 的 JSON 对象。普通消息用 `kind="message"` 和非空 `text`。只读资料可用 `kind="observation"`，不进入对话或命令。沿用原 `context_protocol` 分离输入和资料的约定。
3. 同一绑定按入队顺序执行。默认同时执行 4 个会话，另可排队 64 条，溢出立即返回 `busy`。某会话等待时，其他可运行会话可继续。每个事件默认执行上限 90 秒，桌面设为 180 秒，单个观察者 0.5 秒，单个启动或停止钩子 5 秒。取消等待者会释放队列位置，取消执行者会释放名额。
4. 路由先通知获准的只读观察者，再精确匹配首个词 `/name`。命中命令且拒绝授权时直接返回 `denied`。其余普通消息最多交给一个已选择的认知引擎。`wait`、`stop` 是已处理的业务动作，无投递票据。无主处理器返回 `unhandled`。
5. [直聊引擎](../../src/zhuangfy/builtin_plugins/catalog/direct.chat/plugin.py) 从受信的待处理记录取得本次输入，读取角色、短期上下文与所需资料，交回草稿和一次性 `Ticket`。
6. 入口用原票据与目标调用 `Host.finish`，拒绝复制、跨宿主、过期或重复回执。QQ 分段确认由 [Transcript](../../src/zhuangfy/core/transcript.py) 再核验。投递失败和取消均不会伪装为确认。`DirectRuntime` 另在宿主外按实际对话键串行，直到上一轮结算才开始构造下一轮输入。
7. `close` 先停止收件，再取消并等待队列、拒绝剩余草稿、按逆依赖顺序停止插件。可重复关闭或重新启动。旧事件、任务、注册及会话不会带到下一次启动。

## 权限与状态

`Host.status()` 提供 `state`、`plugins`、`pending`、`queue_depth`、`active_sessions` 和 `tasks`。插件项包含清单元数据、来源类别、启用状态、失败原因、计数和错误数。状态不输出消息、凭据、私有配置、身份、目标和授权文件路径。`Host.inspect()` 始终返回新的静态清单视图。

`Host.run_adapter` 只向受信的应用代码开放。用户消息、外部插件和模型没有这个调用入口。庄方宜 Skill 仅供查阅文档，不属于外部 Python 插件或模型工具。

`request.tools.definitions` 仅向启用了 `tool.model` 的内置行为引擎列出当前身份、来源、会话、授权均匹配且带 `@model_tool` 的工具。执行时再次校验。`memory_context` 是内部预取入口，模型仅能看到 `memory_search`。具体验证和示例见 [SDK 指南](../development/plugin-sdk-v1.md)。

插件属于**进程内可信代码**。SDK 限制宿主授予的接口，不能阻止 Python 代码直接访问系统资源。只加载经过审阅的本地代码。超时和取消依赖协作式异步行为，正在阻塞的线程、第三方库或不响应取消的任务无法强制停止。会话和任务只存在于进程内，当前没有自动安装依赖、进程隔离或崩溃恢复。

## 单独重载

进入「插件管理 → 单独更新插件」，选择已加载的插件并点重载。只读本机新代码，保留窗口、草稿和其他插件。界面上的「重新读取配置」仍仅刷新设置。

| 更新内容 | 操作与影响 |
| --- | --- |
| `direct.chat` | 更新直聊、群聊风格、Planner 和 Replyer。无需断开 QQ |
| `group.context` | 更新本群话题、梗与表情的筛选和使用逻辑。原群确认、发送、回执仍由 QQ 桥接掌握 |
| `memory.followup` | 更新闲聊时机与未结事项选择。后台整理和记录形成逻辑仍由 `memory.dreaming` 管理 |
| `channel.snowluma` | 更新适配器、消息解析、限频、关注和画像处理。已连接时按钮显示「重载并重连 QQ」。只重连本机桥接，短期群聊缓冲丢弃，外部 QQ 和 SnowLuma 进程保持运行 |
| `voice.sensevoice` 和 `voice.tts` | 空闲时更新采集或播放逻辑。共享识别模型、语音合成后端和服务进程不重载 |
| 已授权的本机只读工具 | 重载插件入口和包内相对导入。工具名、权限和受信目录须与原授权相同 |
| 主会话后台记忆、插件增删、权限或依赖变更、共享库、宿主、Qt、数据结构 | 仍需重启。群聊样式和角色资料等现有即时设置继续按原方式生效 |

`Host.reload_plugin(id)` 仅向本机操作端提供。宿主在生命周期锁内重新检查清单和依赖，给新实例分配独立包名，完成注册和启动，再次确认没有会话、回执或该插件的在途任务，随后一次替换原绑定。新代码加载、注册、启动失败或切换时繁忙，释放候选并保留旧版。旧实例停止失败时会报告清理异常，不能撤销插件自行产生的外部副作用。QQ 恢复连接的最终结果以「平台连接」为准。
