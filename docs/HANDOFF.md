# SpringsReturn v0.5.0 当前交接

2026-12-23。正式根目录只用新版控制台。代码位于 `src/zhuangfy/`，Python 3.12 环境位于根目录 `.venv`。旧工程、实验代码和上阶段文档保存在独立旧版目录中。桌面图标与 [SpringsReturn.cmd](../SpringsReturn.cmd) 使用相同的 `python -m zhuangfy desktop` 入口。

[架构](ARCHITECTURE.md) · [新旧功能对照和验收](development/launcher-migration.md) · [详细操作](architecture/direct-chat.md) · [插件 SDK](development/plugin-sdk-v1.md)

## 当前边界

- `desktop/console.py` 负责页面装配。主界面、托盘和语音页共用窗口与后台宿主。没有单独的旧版 UI 运行依赖。
- `application/direct.py` 创建 `Host`、主会话和可选适配器。`direct.chat` 是选定的对话引擎。禁用全部五个适配器仍能文字对话。独立宿主的演示模式单独运行。
- [群聊行为、群资源与未完事项](development/p0-p2.md)已接入。`group.context` 和 `memory.followup` 可以单独重载。话题、梗和表情按群授权，主会话跟进只在合适的文字输入后参与。聊天流在内存中显示本次连接的短时预览，行为库只写有限标签和计数。
- `core/transcript.py` 的 SQLite 格式为 v7。升级需要正常退出桌面程序再重开。只使用已确认问答构建上下文。同一会话跨入口串行到投递结束。不得用昵称、文字、引用或模型推断替代登录验证和本机绑定。
- 群聊 Planner 与 Replyer 各自保留稳定的指令前缀。触发原因、证据行号和表达参考随当轮讨论传入。查缓存效果时先在「聊天流」筛选入口，再打开[用量明细](architecture/direct-chat.md#在聊天流查看-token-用量)，分开看阶段和实际通道。旧记录无法反推通道，明确返回零与未报告分开显示。参见[缓存验收与同模型对照](development/cache-usage.md)。
- 2026-12-23 接入[原生联网搜索](architecture/direct-chat.md#原生联网搜索)。开关 `native_web_search` 按本机资料保存，缺省关闭。服务端搜索只用于获准的桌面与主人 QQ 私聊，旧对话不补写来源。开关保存后下轮生效。
- `persona/skill.py` 按话题选择本地文档，`persona/skill_reference.py` 校验清单、文件范围及大小。角色卡、附件和命中的本轮资料会随请求发送给选定模型。日志不保存原文。
- `llm` 保留旧配置兼容字段。桌面和私聊不运行 Planner 或二次润色。群聊可单独启用动作判断和正文生成，两阶段均使用当前首选回复模型，不加载旧 Planner 路由、主动任务或旧 QQ 工具。
- [群聊参与](architecture/group-chat.md)由 `channel.snowluma` 按群开启。新群默认只响应 @。`channels/qq/participation.py` 维护独立群缓冲区、消息合并、限频和单次重看。`group_context_messages` 可指定 1–30 条前文，`group_features` 控制 Planner、重看、名片、引用、图片与本地画像。临时快照只在已核验群的本轮事件中使用。滚动小时计数保存在本机直聊库的 `qq.rate.v1.` 选项中。
- `llm/group_planner.py` 和 Replyer 共用公开角色卡。开启 `attention` 可先听，或在确认发言后继续跟进话题。90 秒内最多跟看两批，直接回应与主动发言分开限频。按群使用已核验的机器人称呼和最多 120 秒的图片摘要。
- `profile_review` 可限量整理本次连接未抽中的明确自述。`shared_public` 可将已确认的公开话题以及指名询问的公开资料提供给在线核验通过的主会话。只用首选模型，附有该资料的回合不再自动回放或进入私人记忆整理。详见[群友记忆](architecture/person-memory.md)。
- [插件重载](architecture/host-and-plugins.md#单独重载)在「插件管理」手动执行。可分别重载直聊与群聊提示、QQ 桥接、采集与播放、已授权的本机只读工具。共享库、后台记忆任务、白名单外的新插件和授权变更仍需重启。
- [群友长期记忆](architecture/person-memory.md)复用现有 Planner。`channels/qq/profile_evidence.py` 校验本人自述，`people/` 分项保存与召回。`profile_180d` 延长稳定称呼、偏好与长期兴趣，`profile_topics` 允许整理公开兴趣、近况和已确认接话的话题，两项都按群选择。名片、计数和近况最多 30 天。可在「平台连接」查看依据、修正偏好、逐条忘记或清除。群聊不会加载主人的记忆服务。
- `llm/transport.py` 通过 `httpcore` 管理模型连接池、建连时限与请求总时限，运行监控按请求记录各阶段耗时。路由仍负责重试与切换，群聊自然接话不重试。
- [记忆中心](architecture/memory.md)管理新库 v1、启用起点、自动整理和旧条目核对。`memory.dreaming` 只挂在主会话，来源与 QQ 回执仍由直聊库掌握。后台整理只使用首选回复模型。关闭记忆仍可正常直聊。
- `application/extensions.py` 读取本机 `direct/tools.json`。桌面只会为授权的主会话提供已注册的只读模型工具。模板和装配步骤见 [SDK 指南](development/plugin-sdk-v1.md)。
- 配置优先从当前资料目录读取。原有设置可以通过忽略的 `config/local_paths.json` 关联，外部引擎、权重、角色资料和参考音频仍单独安装。配置示意见 [paths.example.txt](../config/examples/paths.example.txt)。不要删除原资源目录。
- 有托盘时主窗口的 × 收起到后台。通过托盘菜单或系统设置退出时停止本机工作和桥接。共享 GPT-SoVITS、已在运行的 SnowLuma 与 QQ 属于外部进程。端口探测、身份验证、模型响应和语音合成要分别确认。
- 回复候选可通过 `image_input` 标记图片能力。订阅连接和带工具的官方 OpenAI API 请求使用 Responses，其余连接用 Chat Completions。没有支持图片的回复候选时才启用独立识图。

## 2026-12-22 群聊和插件重载验收

- 从桌面入口启动新版后，两个已授权群均显示「桥接已加载」。只读核验了机器人和绑定主人的共同群成员资格。启动后最先核对的 6 次真实群聊查看均有模型用量，状态为「已查看，未发言」。这组观察只说明消息进入判断流程，不能据此评估长期发言频率。
- 在 QQ 连接期间通过「插件管理 → 单独更新插件 → 角色卡直聊 → 重载所选插件」完成一次重载。窗口、QQ 连接和主会话记忆工具均保留。单独重载 QQ 桥接的断开与恢复用本机模拟 OneBot 验证。插件切换前的加载失败、启动失败、处理中的消息和待确认投递均有回归测试。
- 用虚构群聊向当前首选模型验证了话题接续、换人后的静默关注和依上下文补全自述。没有向真实 QQ 群发送测试消息。平台连接页可查看两类发言次数、剩余关注批次和本群画像。共同群聊回忆在聊天流单独标记。

## 离线复测

在安装桌面依赖和 pytest 的环境中，从源码根目录运行。

```powershell
.\SpringsReturn.cmd check
.\SpringsReturn.cmd --smoke-test
.\SpringsReturn.cmd host check --profile empty
.\SpringsReturn.cmd host check --profile demo
.\SpringsReturn.cmd plugins list --profile demo --json
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
```

`conftest.py` 隔离账号库与配置，桌面测试使用 Qt 离屏模式。`tests/direct/desktop_scenario.py` 在子进程内使用本机模拟 HTTP 与 WebSocket。真实模型、真实 QQ 发送、麦克风、播放设备和服务重启均不属于离线验收。

打包时可用 `python -m pip wheel --no-deps .`。在独立环境安装 wheel 与桌面依赖，从项目外执行 `springsreturn --smoke-test`，以免误用工作树源码。重新生成桌面启动器见 [build-launcher.ps1](../scripts/windows/build-launcher.ps1)。

## 本机验收状态

启动后从「平台连接」显式连接 OneBot。角色音色已通过本地文件往返测试。初版安装包与启动器迁移检查见[历史验收报告](development/launcher-migration.md)。后续已用临时会话验证当前首选模型的批量整理和一次主动工具检索，测试内容为虚构对话。实际私聊、密钥和资料库不进入仓库。旧文件移出在主工作树体现为删除，原始版本仍在同级归档中。
