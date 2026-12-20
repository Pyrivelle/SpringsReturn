<img src="resources/images/zhuangfy.png" alt="ZhuangFY 图标" width="100" align="left">

# SpringsReturn v0.5.0

以所念为种，待理想成花。

<br clear="left">

---

SpringsReturn 是以庄方宜为角色的本地对话程序。桌面文字、语音和 QQ 共用对话骨架。Windows 默认启动 Qt 控制台，基础文字会话可以单独运行。Python 包名继续使用 `zhuangfy`。

## 快速开始

本机已经建好环境时，双击根目录的 `SpringsReturn.cmd`。先在“模型管理”里配置回复模型。初次验证不需要模型、密钥、语音设备或 QQ 账号。

```powershell
.\SpringsReturn.cmd --version
.\SpringsReturn.cmd check
.\SpringsReturn.cmd desktop
```

配置好模型后，`.\SpringsReturn.cmd chat` 可在终端打开临时文字会话。输入 `/quit` 结束。工具插件、群聊、联网搜索和长期记忆各有独立的授权条件。

已有引擎和模型时，可用本机 `config/local_paths.json` [直接关联已有资源](docs/architecture/v0.5.0.md#沿用现有安装)。修改关联后从系统托盘完整退出，再启动程序。

### 从源码建立 Windows 环境

默认分支 `main` 已包含 v0.5.0。首次获取源码时，在目标目录的上一级打开 PowerShell。已有源码的用户可直接进入仓库根目录。

```powershell
git clone https://github.com/Pyrivelle/SpringsReturn.git
Set-Location .\SpringsReturn
```

使用 Python 3.12。先安装同仓库的独立记忆包，再以可编辑模式安装桌面程序。

```powershell
py -3.12 -m venv SenseVoice\.venv
$py = '.\SenseVoice\.venv\Scripts\python.exe'
& $py -m pip install -e .\packages\memory-service
& $py -m pip install -e ".[desktop,memory-vector]" pytest pillow
& $py -m pip check
.\SpringsReturn.cmd check
```

只使用基础文字核心时，在独立环境中运行 `python -m pip install .` 和 `python -m zhuangfy check` 即可。核心安装包包含默认角色资源。Qt 控制台、QQ 桥接和示例工具插件随源码提供。

### 源码范围

仓库包含对话核心、Qt 桌面、QQ 桥接、[独立记忆服务](packages/memory-service/README.md)、示例插件和测试。SnowLuma、GPT-SoVITS、SenseVoice 模型以及角色音频需要自行准备。密钥、本机路径配置、账号、聊天记录和记忆库都留在本地。

目前可以从 [plugins/skills](plugins/skills) 加载文字统计、联网搜索等 QQ 工具。语音合成、识别、记忆和平台接入的集成方式见[能力与插件边界](docs/architecture/v0.5.0.md#能力与插件边界)。

## 从哪里开始读

- 从 [v0.5.0 架构与运行说明](docs/architecture/v0.5.0.md) 查看模块归属、插件接入、数据目录和 WebViewer 后续计划。
- 需要了解项目背景时，先读 [从零理解 SpringsReturn](docs/SPRINGSRETURN-START-HERE.md)。
- 学习技术栈与源码：读 [技术地图与代码阅读手册](docs/learning/TECHNICAL-MAP.md)。
- 查看当前实现：读 [架构](docs/ARCHITECTURE.md)和[交接](docs/HANDOFF.md)，注意交接中的历史日期。
- 实际使用：读 [用户指南](docs/user-guide/README.md)。
- 修改项目：先读 [AGENTS.md](AGENTS.md)；角色规则见 [PROMPTS.md](docs/PROMPTS.md)。

旧入口 `SenseVoice/启动界面.cmd` 仍可使用。[PR #54](https://github.com/Pyrivelle/SpringsReturn/pull/54) 记录了原生 Maisaka Hybrid 实验，v0.5.0 未合入该引擎。本版本不自动迁移账号、历史数据或模型，也不接管正在运行的 QQ 桥接。

## 贡献与许可证

本项目由作者有权授权的代码以 **GNU GPL v3.0** 发布，详见 [LICENSE](LICENSE)。复用的第三方代码及独立资源分别保留原作者声明与许可；详见 [第三方来源与发布边界](docs/development/third-party.md)。如需再分发，请按 GPLv3 保留相应版权和许可证声明、提供对应源码；外部模型权重、素材以及独立程序不因本项目许可证自动获得授权。
