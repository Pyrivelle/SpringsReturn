# SpringsReturn v0.5.0

SpringsReturn 是一个桌面 AI 角色助手。默认角色为庄方宜。文字、语音和已绑定的主人 QQ 私聊共用一条主会话。它可以只用角色卡、模型和最近几轮对话运行。

## 打开程序

已设置好本机环境时，双击根目录的 [SpringsReturn.cmd](SpringsReturn.cmd) 或已指向本项目的桌面图标。点击主窗口右上角 × 收起到系统托盘，已连接的 QQ 和已开启的监听继续运行。点击托盘图标可恢复窗口。要结束程序，请在托盘右键菜单或「系统设置」选择「退出 SpringsReturn」。无可用托盘时关闭窗口会退出。

1. 进入「模型管理」→「添加连接」，选择供应商并填写 API Key。点击「获取列表」选模型，或直接输入模型 ID，然后点「保存并用于回复」。发图时优先使用能看图的首选和备用回复模型。可在「供应商与账号 → 编辑 → 测试识图」用随机色块验证图片能力。
2. 在「角色设置」查看提示词和上下文轮数。默认保留最近 6 轮已确认的问答，可以改为 0–32 轮。
3. 在「聊天」发送文字或图片。「聊天流」可以按入口和会话筛选，查看每轮的模型通道、输入、输出、缓存命中与写入、命中率、角色资料和投递状态。打开「用量明细」可[按日期、阶段和供应商查看用量](docs/architecture/direct-chat.md#在聊天流查看-token-用量)。
4. 「平台连接」管理 SnowLuma 与 QQ。白名单群默认只响应 @，也可以[按群设置自然参与](docs/architecture/group-chat.md)，让庄方宜在安静、均衡或活跃档下选择何时接话。「语音交互」管理 SenseVoice、唤醒和朗读。启动窗口不会自动发送消息或录音。
5. 「记忆中心」可填写「我的名字」，选择是否在聊天时使用。这里还可分别控制本地记忆和主模型后台整理，逐条核对、编辑和忘记。新资料目录默认关闭记忆。详见[使用和隐私范围](docs/architecture/memory.md)。主会话可用的只读工具显示在「插件管理」。
6. 在「插件管理 → 启用设置」打开[原生联网搜索](docs/architecture/direct-chat.md#原生联网搜索)，保存后从下一轮生效。桌面和绑定主人 QQ 私聊可由支持搜索的 ChatGPT 订阅或 OpenAI 官方 API 模型按需查阅公开资料。点击回复里的来源可打开原网页。

「聊天流」可展开本轮群消息、核对模型为何选择旁听。「群聊行为与回放」可以查看未抽中的批次或用虚构样例试跑。群话题、群内梗及表情审核在「平台连接」按群管理。跟进和角色经历在「记忆中心」查看。详见[本轮功能与验收](docs/development/p0-p2.md)。

[详细操作和绑定规则](docs/architecture/direct-chat.md) · [与旧版启动器的功能对照](docs/development/launcher-migration.md)

## 更换模型或账号

- 一个账号添加一次连接，同一连接下所有模型共用地址和密钥。同一供应商的不同账号可分别添加，连接名称可留空。
- 在「任务分配」里直接选连接、搜索或输入模型 ID，再保存当前任务。也可以在「供应商与账号」里选中连接，直接将模型用于回复或识图。替换首选时会保留原有备用顺序。
- 「获取列表」只读取目录。只有选中的模型会保存。接口未提供模型列表时仍可直接填 ID。「测试」会向选定模型发送一条短请求。
- 「OpenAI 官方 API」使用独立的 API Key。普通对话使用 [Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create/)，带有工具定义时使用 [Responses](https://developers.openai.com/api/docs/guides/reasoning/)。ChatGPT 订阅在单独的账号页连接。
- 其他服务选择「自定义 OpenAI 兼容接口」，填写基础地址或完整的 `/chat/completions` 地址。无需密钥的本地服务可以留空。

## 从源码运行

Windows 使用 Python 3.12。已有可用环境时可以跳过安装。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[desktop]"
.\SpringsReturn.cmd check
.\SpringsReturn.cmd --smoke-test
.\SpringsReturn.cmd
```

`check` 只运行文字核心和角色卡检查。`--smoke-test` 在临时目录打开全部 11 个页面、检查默认的六个插件并退出。两项检查均可离线执行。安装 wheel 后可用 `springsreturn` 代替启动脚本。只有核心的环境可运行 `check`、`chat` 与独立宿主命令，`chat` 使用临时会话，发送输入时会调用配置的模型。启用本地语义检索时可将安装项改为 `.[desktop,memory]`，另需本地模型文件。

重建桌面图标可运行 [build-launcher.ps1](scripts/windows/build-launcher.ps1)。生成的 `build/launcher/SpringsReturn.exe` 指向构建时的项目根目录，移动项目后需要重新构建。脚本不会覆盖桌面文件。

## 源码和本机资料

- [应用与会话](src/zhuangfy/application/direct.py) 把桌面、QQ 和语音接到同一宿主。[core](src/zhuangfy/core) 管理对话记录、确认和投递偏好。[desktop](src/zhuangfy/desktop) 负责窗口与进程生命周期。
- [内置插件](src/zhuangfy/builtin_plugins/catalog) 包含直聊引擎、主会话记忆插件与五个可选适配器。桌面可从[外部扩展目录](plugins/extensions/README.md)按本机授权清单加载只读工具。
- [persona](src/zhuangfy/persona) 负责角色卡和本地资料查阅。[llm](src/zhuangfy/llm) 复用模型配置、请求和故障切换。[memory](src/zhuangfy/memory) 单独负责记忆形成、核对与召回。桌面与私聊不运行 Planner 或二次润色。白名单群可单独开启[话题判断与群友画像](docs/architecture/group-chat.md)。
- 本机设置和记录默认存于 `data/`。`config/local_paths.json` 可指向已有资源，见[路径说明](config/examples/paths.example.txt)。外部服务、模型、音频和完整角色 Skill 单独提供。不要提交真实账号、授权文件、对话或音频。
- `.\SpringsReturn.cmd --data-dir <独立目录>` 使用独立的绑定、会话、模型配置和订阅。外部模型文件等资源仍可共用。

## 开发与验证

先阅读 [开发约定](AGENTS.md)、[架构](docs/ARCHITECTURE.md) 和 [当前交接](docs/HANDOFF.md)。插件开发见 [宿主](docs/architecture/host-and-plugins.md) 与 [SDK v1](docs/development/plugin-sdk-v1.md)。

```powershell
.\SpringsReturn.cmd host check --profile empty
.\SpringsReturn.cmd host check --profile demo
.\SpringsReturn.cmd plugins list --profile demo --json
.\.venv\Scripts\python.exe -m pip install pytest
.\.venv\Scripts\python.exe -m pytest -q
```

作者有权授权的代码适用根目录 [GNU GPL v3.0](LICENSE)。第三方资源、角色、模型和独立程序的来源及使用边界见[第三方说明](docs/development/third-party.md)。
