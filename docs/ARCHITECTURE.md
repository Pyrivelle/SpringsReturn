# SpringsReturn v0.5.0 架构

当前交付只有一套桌面控制台。桌面负责这个应用进程的生命周期，文字请求可以独立于 Qt 运行。原有 Python 导入名 `zhuangfy` 保留。入口为 [__main__.py](../src/zhuangfy/__main__.py)，无参数进入 [desktop](../src/zhuangfy/desktop/__init__.py)。

```text
桌面窗口（11 个页面）                     临时文字终端
  │ 信号与后台事件循环                         │
  └───────────── application.DirectRuntime ───┘
                          │
               host.Host + sdk + 会话队列
                   ├── direct.chat           选定的对话引擎，含可选原生联网搜索
                   ├── memory.dreaming       授权主会话记忆和后台整理
                   ├── memory.followup       主会话下次闲聊时筛选未结事项
                   ├── group.context         单群话题、用语、表情审核与取用
                   ├── 本机授权的只读工具     每轮最多一次模型调用工具
                   ├── channel.snowluma      QQ 连接与回执
                   ├── voice.sensevoice      录音、监听、文件转写
                   └── voice.tts             桌面朗读、QQ 语音合成
                          │
               core.Transcript · 同一资料目录
```

## 组件边界

| 位置 | 负责的事 |
| --- | --- |
| [application](../src/zhuangfy/application) | 校验本机绑定、选择主会话、串行处理同一会话、把结果交给正确的出口 |
| [core](../src/zhuangfy/core) | SQLite 会话与投递状态、去重、最近 N 轮、语音投递偏好 |
| [memory](../src/zhuangfy/memory) | 本地记忆库 v1、授权边界、旧条目核对、文字与语义召回、整理和证据校验 |
| [people](../src/zhuangfy/people) | 群友公开记忆的分项存储、到期和按话题选取。QQ 适配器负责核验来源和群成员身份。与主人记忆只共用纯文本匹配和敏感内容检查 |
| [host](../src/zhuangfy/host) 和 [sdk](../src/zhuangfy/sdk) | 事件签发、队列、注册、授权、生命周期与回执。宿主可空载 |
| [builtin_plugins/catalog](../src/zhuangfy/builtin_plugins/catalog) | 每个内置插件各有清单和入口，桌面选择一个行为引擎和零至五个适配器 |
| [community](../src/zhuangfy/community) | 本群短摘要、用例核对、表情审核与发送前复核，复用本群资料库事务 |
| [observability](../src/zhuangfy/observability) | 群行为记录和有时限的本机消息预览，与模型记忆分开 |
| [persona](../src/zhuangfy/persona) 和 [resources](../resources) | 角色卡、人设识别、七个主题的本地只读资料选择 |
| [llm](../src/zhuangfy/llm) | 模型注册表、供应商、订阅和回复路由。带图按回复候选的图片能力筛选，保留可选的独立识图 |
| [channels/qq](../src/zhuangfy/channels/qq) | 本机 OneBot 认证、白名单、消息解析、分段、限频、重连和 ACK |
| [speech](../src/zhuangfy/speech) | SenseVoice、VAD、唤醒、打断、合成及播放。音频设备由显式操作打开 |
| [desktop](../src/zhuangfy/desktop) | 唯一窗口与导航、后台工作线程、设置、托盘和本机服务管理。其他层不调用 Qt 窗口 |
| [paths.py](../src/zhuangfy/paths.py) 和 [storage.py](../src/zhuangfy/storage.py) | 解析资源与资料目录，在用户确认后复制、校验并切换存储指针 |

「插件管理」区分外部 SnowLuma、庄方宜 Skill、直聊引擎、五个适配器和可选的[主会话记忆](architecture/memory.md)。关闭所有适配器和记忆后，桌面聊天、角色卡、模型和记录仍可用。桌面可通过 [Extensions](../src/zhuangfy/application/extensions.py) 在启动时按本机清单授权只读工具，独立宿主继续使用自己的策略。

## 一轮对话

1. 桌面文本、转写结果或 OneBot 已核验消息通过 [DirectRuntime](../src/zhuangfy/application/direct.py) 选择会话。主人私聊必须同时匹配机器人和主人。独立本地会话、其他私聊与群内不同发言人分开。
2. 同会话的生成和投递串行。先记录本轮待处理输入，再向宿主提交不可变事件。图片由应用按事件 ID 保存，不塞入插件事件。
3. [direct.chat](../src/zhuangfy/builtin_plugins/catalog/direct.chat/plugin.py) 核对输入，读取角色卡和最近 N 轮已确认问答。自定义卡只用于本机和已绑定的主人私聊。符合条件时附一份本地 Skill 原文，只作为当轮用户侧资料。模型不能指定文件路径或调用本机程序。
4. [直聊请求](../src/zhuangfy/llm/direct.py) 将本轮问题、角色卡和近期文字对话交给回复候选。带图时只尝试能看图的候选，缺少此类候选时才读取可选的独立识图配置。主会话可附本地联想结果和已授权的工具定义。需要工具时由原模型接收结果并生成最终回复。桌面和 QQ 私聊不启动 Planner 或第二轮改写。群聊按下文的独立设置处理。
5. 桌面接收或 QQ 逐段 ACK 后，结算回执。未确认、取消和失败的记录可查看，但不加入后续模型上下文。只发往原入口，用户可另选把单轮桌面文字副本送至主人私聊。
6. 记忆插件从已确认的文字问答读取新增轮次。自动整理有单独授权、触发条件和用量统计，使用当前主模型，失败不会把整理资料传给备用连接。

## 保存与关闭

[直聊数据库](../src/zhuangfy/core/transcript.py) 格式 v7，升级前检查版本和表集合。旧 v1–v6 保留消息、已确认状态和已有统计，补入缺少的列。v7 增加 `cache_write_tokens`、`usage_calls` 和按接收时间查询的索引。每次调用只记录阶段、实际供应商类别和接口报告的输入、输出、缓存命中与写入量。旧记录保留原合计，不推断通道。[每日用量](architecture/direct-chat.md#在聊天流查看-token-用量)直接按筛选条件汇总，统计不参与上下文。`web_receipt` 随本轮记录保存有限的搜索反馈，旧记录留空。聊天流是查询视图，图片和资料原文不会复制到第二个数据库。目录锁阻止同一资料被两个桌面同时恢复。

[原生搜索](../src/zhuangfy/llm/web_search.py)由 `direct.chat` 在私聊范围内单独授权，走当前回复候选的 Responses 通道。它由服务端执行，和本机 SDK 的一次只读函数调用分别计数。宿主按原规则核验本地函数，回传本地结果时不再提供搜索工具。检测到远端已开始搜索后，中断不再自动重试或切换账号。详细范围见[原生联网搜索](architecture/direct-chat.md#原生联网搜索)。

有系统托盘时主窗口的 × 只隐藏窗口，后台宿主和草稿保留。托盘或「系统设置」中的显式退出、确认迁移后退出，以及托盘不可用时关闭主窗口，都会停止本次监听、播放和 QQ 工作，关闭宿主并释放目录锁。外部独立服务不随桌面停止。临时文字模式、空宿主和带示例插件的独立宿主拥有各自的生命周期。

白名单群默认只响应明确 @。按群打开[自然参与](architecture/group-chat.md)后，`channel.snowluma` 在本机合并公开发言，按活跃度抽样并检查限频。`direct.chat` 默认一次判断，也可以按群启用 [Planner 和 Replyer](../src/zhuangfy/llm/group_planner.py)。前者选择参与话题、等待或旁听，后者仅在发言时生成正文。两阶段只使用首选回复模型。旁听没有投递票据。

[群聊快照](../src/zhuangfy/channels/qq/discussion.py)在本次查看内固定行号。群名片、引用、按需选取的一张图片和本地画像按群授权。[临时绑定](../src/zhuangfy/application/group_turn.py)只在宿主处理该事件时存在，不把这些资料分发给其他插件。原始 QQ 投递地址和引用编号只留在适配器。[群友长期记忆](architecture/person-memory.md)与聊天库及主人记忆分开。默认保存 30 天，可单独把稳定信息延长到 180 天。

继续阅读 [桌面操作](architecture/direct-chat.md) · [宿主与插件](architecture/host-and-plugins.md) · [启动器迁移对照](development/launcher-migration.md)
