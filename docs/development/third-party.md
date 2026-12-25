# 第三方来源与发布边界

本仓库保存 ZhuangFY 源码与说明，不提交本地模型权重、词表和音频样本。引用或参考的第三方资源如下；对应许可文本保留在 `third_party/licenses/`。

| 项目或资源 | 在本项目中的用途 | 来源和许可线索 |
| --- | --- | --- |
| MaiBot 1.5.0 人物证据 | 2026-12-22 改写 `PersonFactWritebackService` 的分人取证与上下文分离流程，见 `src/zhuangfy/channels/qq/profile_evidence.py`。本地使用同群快照，依照群设置核对公开自述，复用首选模型的 Planner 请求。分项保存和筛选由本地 `people/` 实现。 | MaiBot contributors，[上游文件与固定提交](https://github.com/Mai-with-u/MaiBot/blob/63208b6c22e29d8a2918e9624ab1ee3222bbcee7/src/services/memory_flow_service.py#L231-L378)，[上游 GPL v3](https://github.com/Mai-with-u/MaiBot/blob/63208b6c22e29d8a2918e9624ab1ee3222bbcee7/LICENSE)，本仓库根目录保留 GPL v3 文本。[A_memorix](https://github.com/Mai-with-u/MaiBot/blob/63208b6c22e29d8a2918e9624ab1ee3222bbcee7/src/A_memorix/LICENSE) 仅作架构对照，未复制其源码或运行时。 |
| MengPaul 的庄方宜 Skill | 角色卡参考及用户另行安装的只读知识资料 | [zhuang-fangyi-skill](https://github.com/MengPaul07/zhuang-fangyi-skill)，MIT；许可文本保留于 `third_party/licenses/Zhuang-Fangyi-Skill-LICENSE.txt`。本项目重新编写日常助手提示词，未复制原仓库的剧情对白与 Wiki 整理。 |
| sherpa-onnx | SenseVoice、Silero VAD 的本地推理运行时 | [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)，Apache-2.0 |
| SenseVoiceSmall INT8 与 `tokens.txt` | 本地语音识别模型 | [固定版本的 ONNX 转换文件](https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/tree/2365baeacb507f821a0c8120fcee3d484dba7a07)；模型权重另受 [FunASR 模型许可](https://github.com/modelscope/FunASR/blob/main/MODEL_LICENSE) 约束 |
| Silero VAD | 检测语音片段 | [Silero VAD](https://github.com/snakers4/silero-vad)，MIT；ONNX 文件由 [sherpa-onnx release](https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx) 提供 |
| `zh.wav` 示例 | 可选的本地识别测试音频 | [固定版本的测试音频目录](https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/tree/2365baeacb507f821a0c8120fcee3d484dba7a07/test_wavs)；不随仓库发布 |
| MaiBot / Maisaka (direct source reuse) | 旧版群聊概率与频率组件，本版未装载 | [MaiBot](https://github.com/Mai-with-u/MaiBot)，GNU GPL v3.0；源提交 [c602a278](https://github.com/Mai-with-u/MaiBot/commit/c602a2780f4f4dda4a6be46d67abc1cfb1ad420c)；原文件 [reply_likelihood.py](https://github.com/Mai-with-u/MaiBot/blob/c602a2780f4f4dda4a6be46d67abc1cfb1ad420c/src/maisaka/turn_trigger/reply_likelihood.py)、[dynamic_gate.py](https://github.com/Mai-with-u/MaiBot/blob/c602a2780f4f4dda4a6be46d67abc1cfb1ad420c/src/maisaka/turn_trigger/dynamic_gate.py)。旧版曾移植到 `src/zhuangfy/agent_v2/maisaka_port/`，只增加来源头并重定位，保留原许可及作者归属；此处没有移植 MaiBot 完整运行时。 |
| Mem0 OSS | 旧版长期记忆，本版未安装 | [Mem0 仓库](https://github.com/mem0ai/mem0)，Apache-2.0；通过 PyPI 安装，不复制其源码 |
| Qdrant Client | 旧版 Mem0 的本地向量存储 | [Qdrant Python 客户端](https://github.com/qdrant/qdrant-client)，Apache-2.0；作为 Mem0 依赖安装 |
| SnowLuma | 本机 QQ / OneBot v11 协议层，独立部署，不放入仓库 | [SnowLuma 仓库与发行包](https://github.com/SnowLuma/SnowLuma)；源码可见、非商业许可及发行包 EULA，使用前核对其条款 |
| websockets | ZhuangFY 的 OneBot WebSocket 客户端 | [websockets](https://pypi.org/project/websockets/)，BSD-3-Clause；通过 PyPI 安装 |

运行依赖版本见 `requirements-direct.txt`。这些软件和资源各有自己的许可；此处保留来源供协作者核对，尤其是在打包分发模型文件之前。


## 项目许可证和 Maisaka 来源变更（2026-10-23）

ZhuangFY 的作者可授权部分采用根目录的 GNU GPL v3.0 许可证；此举不意味着第三方模型、角色立绘、声音、独立程序或其他独立资源也自动按 GPL 获得使用权。包含 MaiBot GPLv3 源码的衍生程序再分发时，应满足 GPLv3 的源码提供、版权保留和许可文本等要求。

旧版移植的 Maisaka 原始组件固定于上述上游提交，原代码置于 `agent_v2/maisaka_port/`，ZhuangFY 适配逻辑放在 `agent_v2/turn_trigger.py`，以便持续审查差异。MaiBot 的 `EULA.md` 另有针对其应用使用的说明，并不作为本项目新代码的许可证文本复制。后续如果移植其它文件，应继续登记来源提交、路径、文件级许可证和本地修改。
