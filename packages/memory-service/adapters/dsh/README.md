# DSH Memory Adapter

独立、默认不启用的 Cordis 插件及 Node Adapter。通过专用 v3 接口接入 Spring Memory，不接管或改写 DSH Session。当前只验证本机已安装的 `@deepseek-ai/dsh-session 0.2.1-rc.3`、Cordis 4.0.5、Node 24.16.0；其他版本须先重新验证。

## 结构

- `adapter.js`：不依赖 DSH 包的 HTTP 客户端、稳定事件 ID、SQLite outbox、只读补录、影子查询结果记录。
- `index.js`：实际 DSH `session/event` / `session/created` / `agent/pre-step` 和 `tools.register` 适配。
- `cli.js`：独立运行查询、证据回查、同步水位和待同步队列重试。
- `tests/adapter.test.js`：加载已安装 DSH 的真实构建产物，创建两个原生 Session，并使用其 JSONL 持久化后端只读补录；外部 Memory Service 是隔离的测试进程。

## 服务侧准备

先在**独立测试数据库**中用原管理接口创建/确认 Person，并将 `platform=dsh` 的本地已核验身份显式绑定。分别授予 Timeline、Curation。不能按昵称合并，更不能将本机其他应用的用户默认认作同一个人。

在不提交到仓库的 JSON 文件中配置专用令牌映射，并用 `MEMORY_ADAPTER_PRINCIPALS_FILE` 指向该文件：

```json
{
  "替换为至少32字符且不同于旧客户端和管理员令牌的随机令牌": {
    "app_id": "dsh",
    "agent_id": "dsh-personal",
    "identity": {
      "platform": "dsh",
      "channel_account_id": "local-verified-account",
      "external_user_id": "confirmed-user"
    },
    "permissions": ["read", "record"]
  }
}
```

显式记忆修改还需要逐个可信 Adapter 配置 `update` 权限及 Curation 授权。插件进程只持有专用令牌，绝不持有管理员令牌。请求体不接受自报 app_id、agent_id、person_id 或 identity；服务从令牌绑定中取得这些字段，并在每次调用重新检查身份与授权。

独立服务使用单独的数据目录和端口启动。不要使用 SpringsReturn 正在占用的数据库/Qdrant 目录；本次没有配置、重启或迁移正式服务。

## 插件配置

复制 `config.example.json` 为本地私有配置，设置 `stateFile` 为稳定的**绝对路径**，填写管理员确认的 `personId`，设置环境变量 `DSH_MEMORY_ADAPTER_TOKEN`，再通过 DSH 现有 profile 的插件装载机制引用本目录 `index.js`。确认身份和服务配置后再将 `enabled` 设为 true。本次没有修改用户现有 profile。

请求头 `X-Memory-Scope` 是 app/agent/已确认 Person 的 SHA-256，服务必须将其与令牌绑定的实际范围匹配。该字段只能检测配置错误，不能扩大令牌权限。outbox 同样绑定这些字段与服务地址，换用户后不能复用旧队列，以免将断线期间的旧用户消息发送给新身份。

默认只处理插件运行期间创建/活跃的会话，以及 outbox 已跟踪的会话。`sessionIds` 可显式指定要补录的旧会话，不会自动遍历并上传全部历史窗口。补录通过 `ctx.get('sessionPersistence').open(id,'read')`、`handle.read(offset,length)` 和 `handle.close()`，不直接读写宿主原始文件，也不取得写所有权。

同一 outbox 应只有一个 Adapter 实例拥有。每个不同的用户、app 或 agent 必须使用不同 outbox。其内容包含待同步私聊，应与原生 Session 一样保护；已确认写入的 outbox 事件会删除，只保留会话同步游标。

独立使用（读取本地配置，令牌仍来自环境变量）：

```powershell
node cli.js 私有配置.json flush
node cli.js 私有配置.json status 会话ID
node cli.js 私有配置.json search 港口项目
node cli.js 私有配置.json read 检索结果中的事件ID
```

其他程序也可以直接导入 `MemoryAdapter`，使用 `capture`、`backfill`、`flush` 和 `request`。不需要运行 DSH 才能重试 outbox 或查询服务。

## 六个统一接口

请求均为 `POST /v3/adapter/<operation>`，使用专用 Bearer 令牌，响应为 `{ "result": ... }`。

| 统一能力 | 请求 | 返回/行为 |
| --- | --- | --- |
| `record_events` | `{session_id, events:[{event_id,seq,kind,content,event_time?}]}` | 原子批量写入、稳定 ID 幂等、冲突拒绝，返回水位及修订号 |
| `get_context` | `{query,session_id,covered_event_ids?,limit?}` | shadow 结果、重复数、修订号，最多 5 项 |
| `search_memory` | `{query,limit?}` | 授权范围内提炼/显式记忆及原始对话索引 |
| `read_evidence` | `{event_id}` 或 `{memory_id}` | 原始消息/工具元数据，或记忆及其证据 |
| `update_memory` | `{action,request_id?,source_event_id?,content?,memory_id?,expected_version?}` | 请求 ID 可选但新 Adapter 始终携带；同一 scope/ID/参数原子幂等；修改权限、Curation、来源及版本仍校验 |
| `update_status`（v3 增补） | `{request_id}` | update + Curation 权限；返回 `committed` 与原始写入回执，或 `unknown`；unknown 不代表不会有在途写入提交 |
| `sync_status` | `{session_id}` | `through_seq` 连续确认水位、接收数、共享 revision |

读接口严格按 app + agent + 已验证 Person 限定。当前跨窗口共享指**同一个已授权 app/agent/Person 的会话**；尚未开放 DSH 与 SpringsReturn 之间自动共享全部数据。

显式记忆单独保存版本和来源，FTS5 参与查询；原始对话与 Curator 记忆复用现有 FTS5/向量检索。显式记忆当前未建立独立向量投影。首次修改已有 Curator 记忆时，服务将其接入显式版本管理并停用原投影。删除清除正文和版本正文；保留无正文的删除标记以防重新返回。删除某条记忆不会删除用户当时说过的原话，整个人物擦除继续使用原有受信删除流程。

工具映射：`memory_search → search_memory`、`memory_read → read_evidence`、`memory_update → update_memory`。工具不可扩大绑定范围，拒绝时不会声称写入成功；不得在没有明确用户请求时调用修改工具。

## 采集与恢复规则

- 真实用户：`user/message`，仅 `source.kind=user`，仅文本块。
- 有效助手：`assistant/message`，仅 `source.kind=model` 且未中断，仅文本块。
- 思考块、`assistant/attempt`、系统/开发者提示、插件注入、表面替换摘要、继承的 fork 前缀：只同步无正文 checkpoint，保证水位连续，不作为用户事实。
- 工具调用/结果只同步 `call_id`、工具名、错误标记；不上传参数、结果正文、工具日志或思考，也不进入 Curator/历史事实索引。
- event ID 为 app/agent/session/原生 seq 的 SHA-256；保留原生事件毫秒时间。消息与工具分类在服务再次校验。
- outbox 使用 SQLite WAL + FULL 同步，网络操作不阻塞 Session 事件通知或 pre-step。服务失败时原生对话继续，定时器重试；进程重建后恢复队列，使用连续水位补录原生持久化日志。
- 单条文本上限 100,000 字符；超限不截断冒充完整记录，保留原生记录并提示补录延迟，需人工决定如何分段。批次按 UTF-8 大小限制。

`get_context` 永远保持影子模式：不调用 Session.append/inject，不改写决策或模型请求。outbox 同库的 `shadow` 表只保存结果引用、命中数、去重数和 revision，最多 1000 条，不保存召回正文。覆盖范围取当前原生 surface 节点的事件 ID；压缩掉的旧节点仍可从服务召回。

## 测试与验收

参见 [ACCEPTANCE.md](ACCEPTANCE.md)。目前通过原生 Session + JSONL 后端及真实 Cordis/ToolsService 装配测试，尚未在用户正在运行的浏览器界面装载插件，也未调用真实在线 LLM。测试不会读取用户真实 Session 正文或修改正式记忆数据库。

2026-11-21 更新：memory_update 的来源 ID 已改为可选，省略或空值记为 unlinked；不会伪造原话或管理员确认。日卡检索已修复多关键词及两字中文匹配。

## 2026-11-22 写入确认与异常处理（Adapter 0.1.1 / 服务 0.2.1）

`memory_update` 先把请求持久化到原 outbox 数据库的 `mutations` 表，再由插件后台发送。工具短暂等待（`updateWaitMs`，默认最多 1500ms，受 timeoutMs 配置影响，上限默认 3000ms），超过等待预算返回 `status=pending` 和 `request_id`，不是写入失败，也不是已保存。后台 HTTP 写入/核对默认至少 15 秒预算（`writeTimeoutMs`）；网络异常按退避重试，插件卸载会等待其拥有的请求结束。

只有 `status=saved` 带 `memory_id/version/revision` 才确认该次修改已提交。用 `memory_update({action:"status",request_id:"返回的ID"})` 查询本地持久状态；不向原生 Session 追加通知，不主动发送聊天消息。后台完成后不会自动宣称成功，后续状态查询可取得回执。

稳定 ID 优先绑定实际 DSH `ToolRunContext.callId` 与原生 session ID；调用方也可显式传入 `request_id` 重试。相同待处理参数复用 pending 请求。同一 ID 携带不同参数返回 `WRITE_CONFLICT`，绝不覆盖旧请求。服务在同一 SQLite 事务中写事实、版本和回执；超时或重启后先 `update_status` 核对，确认 unknown 时也只以原 ID 重发，防止并发在途请求造成重复 add。receipt 是原操作回执，不表示该事实此刻仍为有效状态，当前状态以 `memory_read/search` 为准。

错误结构为 `{status:"error"|"rejected",error:{code,retryable,http_status?,trace_id?}}`。区分 `INVALID_REQUEST`、`AUTHENTICATION_FAILED`、`IDENTITY_UNVERIFIED`、`SCOPE_MISMATCH`、`ACCESS_DENIED`、`WRITE_CONFLICT`、`DATABASE_BUSY`、`SERVICE_ERROR`、`CONNECTION_FAILED`、`REQUEST_TIMEOUT` 和 `INVALID_RESPONSE`。400/401/403/409 等明确拒绝不自动重放；网络/超时/429/5xx 留在队列，不统一伪装成权限拒绝。读取失败直接返回结构化错误；后台日志只记录操作、请求 ID、错误码、HTTP 状态和关联 trace，不包含正文、凭据或任意上游错误文本。

待确认写入默认保留 24 小时（`writeRetentionMs`）；超期不再重发正文，无法确认时返回 `unconfirmed / WRITE_EXPIRED_UNCONFIRMED`，不能解释为“未保存”，需要人工核对。完成、明确拒绝或超期后删除本地待发送正文，仅保留回执与摘要；全人物擦除清除服务端回执，重放仍重新校验当前授权。

升级顺序：先备份 SQLite 并加载服务端（增加回执表及 update_status），再重新加载 Adapter。旧客户端无 request_id 的写入接口保持兼容，但不具备新幂等保证；已有不确定写入必须先核对，不能自动补发旧请求。
