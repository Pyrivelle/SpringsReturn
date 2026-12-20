# 日卡、事实与事件

新增能力保持 v3 接口兼容。`search_memory` 和 `get_context` 接受 `type=all|conversation|diary|fact|event`；`update_memory` 接受 `type=fact|event`。旧调用省略 type 时继续工作，新增显式记忆默认 fact，已有记录沿用原类型。

结果仍保留原 `type=source/memory`，通过 `memory_type=fact/event` 标明结构化类别；日卡结果为 `type=diary`。日卡是历史整理资料，可能包含作者理解，不自动认定为用户事实。

## 来源和版本

- DSH 的 `source_event_id` / `source_event_ids` 可省略或为空；服务将记录标为 `source_kind=unlinked`（无原话关联），不会冒充原话提炼或管理员确认。提供来源 ID 时仍严格校验其身份范围和用户角色。
- 只有独立管理凭据含 `manage` 权限时，才可选择 `source_kind=manual`。必须填写确认理由，不伪造用户消息或原话 ID。
- 事实/事件均保留正文、有效状态、类型、来源条目、修改理由、发生日期、更新时间和版本。
- `action=correct` 纠正描述，`action=progress` 更新事件进展；后者要求 event 类型及明确新状态，不会顺便覆盖描述。
- 进展状态为 unspecified / ongoing / completed / cancelled / outdated。outdated 或标为失效的记录不参与正常召回。
- 管理窗口可关联多条原话，当前来源和每个版本的来源 ID 都可追溯。
- delete 清除该记忆的版本正文；原始对话仍作为原始记录保留，整个人物擦除沿用原有服务机制。

## 日卡目录

管理端通过 `manage_knowledge(operation=configure,directory=...)` 选择绝对目录。当前 DSH 已配置工作区的 `memory/cards`。目录按 app/agent/Person 范围保存，不向普通 Adapter 暴露目录修改权限。

只索引目录下 UTF-8 Markdown 文件，按标题分条，保留文件名、日期、标题、行号、摘要与版本。不跟随目录外的链接。原文件不被修改；源文件改变后旧命中会停止返回，刷新索引后更新版本。删除文件或更换目录会清除对应派生条目。当前本地 DSH 服务每30秒检查文件变化。

日卡查询按空格和标点拆分关键词，补充两字中文及短词匹配；优先返回覆盖更多关键词的条目，相关度相同按日期从新到旧。例如“考研 数学”无需在原文件中连续出现这两个带空格的词。

`read_evidence(diary_id=...)` 回查日卡条目；`memory_read`、`memory_search` 和 `memory_update` 的 DSH 工具描述已同步新参数。

## 每日检查

检查只提出“有效记录正文重复”和“进行中事件超过30天未更新”的待审核建议。已忽略建议不会反复出现，条件消失后待审核项会关闭。当前本地服务按香港日期每日生成一次，也可在窗口手动刷新。没有自动调用外部模型、自动提炼日记或自动覆盖事实。

## 管理窗口与 MasterTools

窗口已集成到工作区 `MasterTools/Archive`，沿用原档案馆主题及卡片组件。通过 `MasterTools/Open-Memory.cmd` 直接进入「记忆」页；原启动器也可在顶栏切换。

界面代码入口是 MasterTools 的 `memory_viewer.py`，公共表单和 HTTP 客户端复用本包 `manager.py`。档案馆使用 PyQt6；独立窗口仍可使用 PySide6，两种绑定不会在同一进程混用。

管理凭据独立于 DSH Adapter，不写入公开源码、profile 或提示词。全部数据操作经过认证 HTTP 接口，窗口不直接改数据库。目录修改也同步给档案馆的原「日记」全文浏览页。

验证覆盖：日卡分条/变更/删除/目录切换、越界路径、权限隔离、管理员手动确认、多原话和事件版本、每日建议与忽略、人物擦除；另有 MasterTools 导航、卡片、日卡/审核及编辑操作的 GUI 测试，并检查1040×760和780×600布局。
