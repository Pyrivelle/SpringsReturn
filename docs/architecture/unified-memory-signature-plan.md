# 统一记忆服务：签名隔离、能力分配与 ZhuangFY 替换实施方案

日期：2026-11-22（Asia/Hong_Kong）。状态：调查完成、待实施。本文依据当前工作树源码；涉及的目标模型、API 和验收指标均为拟议设计，不表示已经实现。

本轮只调查并写文档，不切换端口、不重启程序、不迁移数据库、不修改凭据及授权，也不提交现有改动。

## 1. 最终目标与明确边界

建设**一个独立 Memory Service**，统一提供原始事件、事实/事件、Curator、日卡可选索引、混合检索、来源回查、版本与删除。DSH 和 ZhuangFY 各自通过 Adapter 调用同一个服务入口；不再为每个应用维护一套记忆后端或各自拥有 Qdrant 的进程。

每个调用方使用不同的签名凭据。管理员可以手动分配这个身份：

1. 能访问哪些记忆空间。
2. 能操作哪些记忆类型及动作。
3. 能使用哪些可选功能，如日卡、Curator、远程整理、自动上下文。
4. 返回哪些信息及允许多大的上下文预算。

ZhuangFY 不需要日卡：其策略关闭 diary，长期记忆按 fact/event 进入同一套检索。DSH 可配置 diary、fact、event 和 conversation。默认相互隔离；**使用同一后端不等于共享彼此的数据**。跨空间共享暂不作为首版功能。

```mermaid
flowchart TD
    D[DSH Adapter / DSH 凭据] --> A[认证与请求上下文]
    Z[ZhuangFY Adapter / ZhuangFY 凭据] --> A
    M[MasterTools 管理凭据] --> P[签名、空间与能力管理]
    P --> A
    A --> C[策略检查：空间、人物、类型、动作、字段]
    C --> K[统一记忆内核]
    K --> S[SQLite：权威记录、来源、版本、作业]
    K --> R[统一检索：FTS / 短词 / 向量 / 融合]
    S --> I[可重建索引与后台任务]
    I --> R
    R --> O[来源核验、过滤、覆盖去重与返回裁剪]
```

## 2. 调查结果：已有基础与实际缺口

### 2.1 代码证据

相对路径以仓库根目录为基准。

| 证据位置 | 已核实的实现 | 对目标的意义 |
| --- | --- | --- |
| `packages/memory-service/src/spring_memory/http_server.py` | v3 根据 Bearer token 取得配置中的 app、agent、identity、permissions，校验 X-Memory-Scope；v1/v2 仍用旧共享客户端/管理员令牌 | 已有客户端身份基础，但还没有完整策略中心；旧路由不能直接暴露给所有新客户端 |
| `packages/memory-service/src/spring_memory/adapter_api.py` | v3 scope 为 app/agent/Person；权限为 read/record/update/manage；查询 type 是过滤参数 | 当前没有按签名分配类型、字段、Curator 等能力的统一检查 |
| 同文件 `_search_existing()` | 原始/Curator 检索先按 agent/person 取候选，再用 adapter_events 回查 app 归属 | app 限制没有贯穿候选生成；迁入的旧记录如果没有对应 adapter_events，还可能被过滤掉 |
| `timeline.py`、`curator_store.py` | Timeline/Curator 主要按 agent、person、conversation 定位；同意保存在人物级；提炼按 sequence 截取批次 | 需要统一空间字段、范围化授权和可靠的原始顺序 |
| `projector.py`、`retrieval.py`、`vector.py` | Curator 记忆有 FTS5/向量投影与 RRF；向量过滤主要使用 agent/person，回查 SQLite 权威记录 | 可复用算法，但必须加入空间限制、统一版本和更早的过滤 |
| `history.py` | 原始对话分块、来源摘要、FTS/向量、持久化任务和重试 | 可作为统一投影任务的基础 |
| `knowledge.py` | 日卡目录按 scope 配置；日卡及显式事实主要是文字检索；事实/事件有来源、状态和版本 | 功能已经存在，但并未完全进入同一条向量检索链 |
| `src/zhuangfy/memory/coordinator.py` | ZhuangFY MemoryCore 继承独立内核，额外持有 RelationshipCore | 核心抽离已完成一部分，关系仍需宿主兼容 |
| `src/zhuangfy/memory/http_server.py` | 为原 v1 增加关系扩展路由，启动时解析项目 Paths | 这是迁移兼容入口，不应成为新的通用后端依赖 |
| `SenseVoice/chat_worker.py`、`qq_bridge.py`、`src/zhuangfy/agent_v2/memory_skill.py` | 实际调用记录、recall、送达确认、人物档案、关系快照和任务记忆 | 替换范围不只是修改一个 URL，必须逐项处理这些消费端 |
| `adapters/dsh/adapter.js`、`index.js` | 原生事件适配、稳定 ID、离线 outbox、连续水位、影子上下文、三个工具 | 保留 Adapter，升级其授权协议及服务端契约即可 |

只读监听检查确认当前仍有 8769 与 8779 两个记忆服务入口。前者是原 ZhuangFY 入口，后者用于 DSH；本次没有检查所有进程的已加载模块版本，不能仅凭磁盘文件认定运行进程已使用最新代码。

### 2.2 必须正视的缺口

1. **签名功能分配未实现**：read 权限当前可请求多种类型，没有 diary.read、fact.write、evidence.read 等独立授权。
2. **ZhuangFY 多人物接入不兼容固定 Person 绑定**：当前 DSH 签名绑定一个人物；QQ 私聊/群成员、桌面绑定需要独立的可信身份解析流程。
3. **新旧路由存在权限边界差异**：v1/v2 的旧令牌与 core 固定 agent 模式，不能直接作为多客户端统一入口。
4. **底层空间字段不统一**：部分表具有 app_id，部分只有 agent/person；人物同意与擦除仍可能影响同一 Person 的多个应用。
5. **检索尚未统一**：日卡、显式事实没有完整向量投影；结构化查询还可能先执行不必要的原文检索。
6. **原始顺序与到达顺序不同**：DSH 为及时同步优先发送新消息；Timeline.sequence 是入库顺序，不能直接当成原生对话顺序交给 Curator。ZhuangFY 补录也必须处理乱序。
7. **“字段裁剪”不等于能力隔离**：不返回某类信息，仍可能在内部先召回它或交给模型。策略必须在检索和模型调用前执行。
8. **稳定性还有未闭环记录**：历史有索引 OperationalError、并发请求超时记录。此前库检查正常、请求可响应，不代表已定位根因。

## 3. “签名”的工程定义

本方案把用户所说的“签名”定义为**注册的客户端身份及其凭据**。应区分三个概念：

- `client_id`：稳定标识，例如 dsh-client、zhuangfy-client，不是秘密。
- `credential`：证明该客户端身份的秘密凭据。首版继续使用本机回环 HTTP + 独立随机 Bearer token 即可。
- `policy`：管理员分配给该 client 的空间、功能、类型、字段和预算，保存在服务端。

当前 X-Memory-Scope 是 app/agent/Person 的公开可计算摘要，作用是防配置串用，**不是密码学签名，也不能取代认证和授权**。

无需为了命名“签名”立即增加逐请求 HMAC。以后若有跨设备或代理转发需求，再另行设计 TLS、请求签名、时间戳、nonce 与重放防护；不能只加一个 hash 就声称完成安全升级。

凭据轮换只更换 credential，不更换 client_id、namespace_id、事件 ID 或 outbox 归属。禁用、撤销和权限修改应在下一次请求生效；已领取的后台作业在执行前及提交前也要重验策略。

建议持久化注册信息：

```text
clients(client_id, display_name, app_id, enabled)
client_credentials(credential_id, client_id, secret_digest, revoked_at)
client_policies(client_id, policy_version, policy_json, updated_at)
namespaces(namespace_id, owner_app_id, owner_agent_id, label)
client_namespace_grants(client_id, namespace_id, rights)
```

服务端不保存可直接回显的明文 token；签发时仅展示一次。配置文件、密钥存储与日志分离。读取策略、更新策略及查看审计使用独立管理身份，DSH/ZhuangFY 普通凭据不能给自己扩权。

## 4. 身份与数据范围：不能只看应用签名

统一请求上下文由服务端构建：

```text
RequestContext = client_id + namespace_id + agent_id + verified_person_id
               + channel_scope + conversation_scope + policy_version
```

`namespace_id` 是稳定的数据空间；credential 是访问钥匙，两者不可混为一谈。同一个人物可以在不同 Agent 空间中有不同经历。

### DSH

继续支持本机已确认人物的固定绑定。模型工具参数不接受任意 app/agent/Person；同一个已授权空间下的多个窗口共享记忆，其他签名默认不可见。

### ZhuangFY

使用“可信渠道 Adapter”模式，而不是把所有 QQ 用户绑定成签名中的同一个 Person：

1. 签名先证明请求来自注册的 ZhuangFY 宿主。
2. 宿主在可信 OneBot/桌面绑定流程核验账号，提交受限的渠道身份引用。
3. 服务检查该 client 获准声明的渠道、账号、准入及建档策略，再解析人物映射和同意。
4. 可签发短期、不透明的会话上下文句柄，绑定 client、空间、人物、渠道、会话和权限；工具调用使用该句柄，不允许模型自行指定人物。

应用签名不等于终端用户认证。昵称、用户自称、模型输出及图片内容不能证明身份。QQ 群与私聊维持各自可见性规则；同意撤销或 forget 操作不能被下一条自动建档消息静默恢复。

## 5. 手动功能分配模型

策略采用拒绝默认值。有效权限取以下交集：

```text
客户端启用状态 ∩ 空间授权 ∩ 操作能力 ∩ 类型能力
∩ 可信渠道/人物同意 ∩ 会话可见性 ∩ 返回字段与预算
```

示例分配如下，表示迁移初始策略，不是现有开关已经具备这些名称：

| 能力 | DSH | ZhuangFY | 管理端 |
| --- | --- | --- | --- |
| conversation.record/read | 开 | 开，受渠道认证与送达确认约束 | 按选定空间 |
| fact.read/write | 开，可无原话但标为 unlinked | 开，默认保留提炼证据 | 可人工确认 |
| event.read/write | 开 | 开 | 可人工纠正 |
| diary.read | 开 | 关 | 按空间开启 |
| diary.configure | 关 | 关 | 可分配配置目录 |
| evidence.read | 开，限定本空间及人物 | 开，限定当前可信会话人物 | 可查看所管理空间 |
| curation.run | 初始关 | 保留旧系统逐人物批准的状态 | 可配置模型及许可 |
| curation.remote | 初始关 | 必须额外许可和供应商约束 | 独立分配 |
| context.auto | shadow | 先 shadow，比对后切换 | 可配置模式 |
| memory.invalidate/delete | 本空间内按授权 | 本空间内按授权 | 范围化管理 |
| identity.attest/onboard | 固定人物模式，不授予任意声明 | 仅可信渠道 Adapter | 可核验绑定 |
| policy.manage / erase.person_all | 关 | 关 | 独立高权限操作 |

策略示例不包含凭据：

```json
{
  "client_id": "zhuangfy-client",
  "policy_version": 1,
  "namespaces": ["zhuangfy-private"],
  "identity_mode": "trusted_channel",
  "types": {
    "conversation": ["record", "read"],
    "fact": ["read", "write", "invalidate", "delete"],
    "event": ["read", "write", "invalidate", "delete"],
    "diary": []
  },
  "features": {
    "curation": "per_person_consent",
    "remote_curation": false,
    "context_mode": "shadow",
    "allow_unlinked_write": false
  },
  "response": {
    "source_excerpt": true,
    "full_evidence": false,
    "versions": false,
    "max_results": 5,
    "max_chars": 1800
  }
}
```

DSH 的 allow_unlinked_write 保持开启，符合用户已确认的无原话添加需求；ZhuangFY 初始默认关闭，仅为保留旧证据要求，可由管理员明确修改。

请求显式指定禁用类型，如 ZhuangFY 查询 diary，应返回明确的功能未授权错误；`type=all` 则只在获准类型中检索。字段配置可以关闭路径、原文摘要、完整证据、版本细节等；存在数据但不允许返回时不能用内部提示词偷偷把它传给模型。

`get_context` 的自动返回字段、主动 search 的字段和 evidence.read 的完整证据权限分别控制，避免“上下文不带原话”意外变成“没有任何证据回查能力”。

## 6. 数据与统一检索改造

### 6.1 权威数据的空间归属

为 Timeline、Curator 作业/记忆/证据、显式记忆、日卡、版本、投影、任务及审计补齐 namespace_id，建立一致的复合约束与索引。人物身份可以全局定位同一个人，但同意、记忆与访问授权必须能按空间区分。

增设规范化 document 投影层，统一描述：

```text
document_id / namespace_id / agent_id / person_id / conversation_id
type(conversation|fact|event|diary) / subtype / authority_ref
active_state / source_refs / source_kind / content_version / digest
event_time / source_order / recorded_at / model_version
```

document 是可重建索引输入，不再保存第二份互相竞争的权威正文。事实来自显式记忆或 Curator 权威表，日卡来自允许目录中的文件；读取命中时仍回查原记录或文件摘要。

旧 Curator 类型保持细分：semantic → fact/semantic，procedural → fact/procedural，episodic → event/episodic。已有事件进展和 supersede 链、原话证据都保留，不只转换一段正文。

### 6.2 同一条检索流水线

1. 认证并计算有效 namespace、人物、会话、类型和状态过滤条件。
2. 在上述范围内生成全文/短词候选及向量候选；不能先跨应用取 top-k 再删掉不属于本应用的结果。
3. 所有类型复用本地 Embedding Provider，验证模型 ID、revision、预处理及512维输出；同维数的不同模型不能混用。
4. Qdrant payload 与过滤同时包含 namespace、agent、person、type、版本；collection 是否共享是存储实现选择，不替代授权。
5. SQLite 回查权威状态、摘要、版本、来源授权和删除标记。
6. RRF/类型预算融合、去重和上下文覆盖排除。
7. 按签名策略裁剪字段与字符预算后返回；排序分数不是事实置信度。

保留两字中文、多关键词匹配，避免“考研 数学”退回整段精确匹配。显式 fact/event 与 diary 也接入向量投影；日卡并非 ZhuangFY 的必要依赖。

### 6.3 作业、顺序与删除

- 统一投影任务按空间保存、幂等、带租约/重试、模型版本和删除墓碑；按空间公平调度。
- API 调用、后台 Curator、索引、缓存、证据读取和管理列表全部执行范围检查。
- 原生 source_order 与 event_time 独立保存；Curator 只能消费有序且完整的确认片段，不使用网络到达顺序冒充原始对话顺序。
- 保留 generated / delivered / discarded。ZhuangFY 的 ACK 前回复不能被 v3 批量记录接口直接当作 delivered。
- 分开“撤销某凭据”“删除某空间的人物记忆”“删除某人物在所有空间的数据”。普通应用只获得前述已授权范围内的动作；不得通过全局 PersonID 意外删除另一个应用的数据。
- 同一事务内撤销范围化留存并删除权威数据，派生索引异步清除但立即不能被查询返回；本地 outbox、原生日志和备份明确列为不同副本，不虚报已全部擦除。

## 7. 接口与兼容方案

已有六个统一接口继续保留语义，先形成版本化契约，再决定是扩展 v3 还是发布 v4；不得仅靠服务器默认值悄悄改变旧调用含义。

| 接口 | 目标改动 |
| --- | --- |
| record_events | 绑定 RequestContext，规范消息/工具/状态事件，稳定 ID 与源顺序；重放冲突拒绝 |
| get_context | 按策略选来源和返回信息；空间/策略 revision 纳入缓存键，默认保留 DSH shadow |
| search_memory | type 与功能授权联动，所有授权类型走统一混合检索 |
| read_evidence | 证据权限独立检查，支持原话/文件/版本来源，不能凭 ID 越界 |
| update_memory | 类型/动作权限，独立 allow_unlinked_write；manual 仍要求管理身份；乐观版本与写入来源标签 |
| sync_status | 范围内接收水位、索引水位、知识 revision、policy_version；不能混为“已完成索引” |

新增协议能力：可信渠道身份解析/会话上下文、送达确认、签名策略与空间管理、能力发现、健康/就绪状态。Adapter 启动时读取已授权能力，避免向模型注册永远无权使用的工具。

### v1/v2 的处理

1. 盘点 ZhuangFY 每个旧方法的实际消费方，不只迁移 recall。
2. 兼容门面把旧调用映射到固定的 ZhuangFY namespace 和可信 RequestContext，不把普通客户端参数直接当授权范围。
3. 旧全权客户端令牌只用于迁移门面，不继续成为统一服务的通用入口；逐步撤销。
4. 新凭据不得通过调用旧路由绕过类型/字段限制；外部可达的旧路由也必须经过同一策略检查。

### 关系、档案和任务

人格、关系裁决、渠道认证、Planner、投递和任务执行留在 ZhuangFY。当前关系仍依赖同一个数据库事务及旧接口，因此迁移时**先保留旧宿主关系存储和兼容门面**，不要假设移动记忆库后关系自动正常。

用户档案与任务证据接口逐项决定归属：可通用的来源/证据留在 Memory Service；ZhuangFY 的行为规则和任务执行留宿主。先实现兼容调用与擦除协调，再考虑进一步抽离。长期记忆切换完成不能以关系资料悄悄消失或默认变成陌生人作为代价。

## 8. MasterTools 中的手动分配窗口

沿用现有主题，在管理端增加“客户端与能力”区域：

- 查看客户端名称、启用状态、关联空间、凭据指纹及 policy_version；不展示明文密钥。
- 新建/禁用客户端、签发/轮换凭据；轮换不新建记忆空间。
- 按类型勾选读、写、失效、删除；分别设置 diary、Curator、远程整理和自动上下文。
- 配置原文摘要/完整证据/路径/版本等返回信息及结果预算。
- 预览签名最终可见范围与工具能力，保存前检查冲突配置。
- 查看仅包含客户端、动作、范围、策略版本和结果的审计，默认不记录私聊正文或令牌。

使用分层管理身份：空间管理员只能管理自己的空间；全局管理员才可签发跨空间授权。现有 manage 权限只够管理当前范围的记忆和日卡，不能直接视为全局 policy.manage。

## 9. 分阶段实施清单与完成条件

| 阶段 | 主要任务 | 完成条件 |
| --- | --- | --- |
| P0 协议与基线 | 固定现有接口测试、身份/送达规则；补充错误码、耗时和索引阶段观测；定位已有 OperationalError/超时 | 有可复现诊断或明确处理记录，区分存储健康、查询就绪和索引积压 |
| P1 签名与策略 | 客户端注册、凭据散列、空间授权、功能/类型/字段策略、统一 RequestContext 与 capability discovery | DSH/ZhuangFY 测试签名不能越界；禁用功能直接请求也被拒绝；轮换保留数据 |
| P2 范围化存储 | 全表空间归属、范围化同意/擦除、原始顺序、版本及来源；索引任务迁移 | 原始记录/证据/版本/后台作业都不能跨空间，撤销和删除不会回流 |
| P3 统一检索 | fact/event/diary/conversation 共用投影、Embedding、全文/短词及向量融合；范围下推 | 多类型语义召回、短词检索、陈旧索引验证和权限撤销均通过 |
| P4 管理窗口 | MasterTools 签名/能力/预算管理，策略预览与审计 | 管理员可手动给 DSH 开日卡、给 ZhuangFY 关日卡；普通应用不能自行改权限 |
| P5 ZhuangFY Adapter | QQ/桌面可信身份、送达确认、上下文和旧方法门面；关系/档案/任务兼容 | 离线契约与真实入口受控验收通过，不把草稿当经历，不丢关系状态 |
| P6 数据迁移及切换 | 隔离副本预演、计数/证据校验、统一服务部署、单写者切换与回滚演练 | 两个应用调用同一目标服务，原独立记忆进程不再承担长期存储，具备可执行回滚记录 |

P1/P2 是 P3 的前置条件。MasterTools 可在策略接口稳定后与检索并行开发，但不以 UI 勾选框代替后端权限执行。

### 主要落点

- 独立包新增客户端策略/RequestContext 模块、namespace 仓储、统一 document projector/retriever、能力管理及健康检查。
- `http_server.py` 收敛认证与错误映射，业务函数不再各自猜测范围。
- `adapter_api.py` 从固定单人物请求改为固定绑定/可信渠道两种受控模式。
- `timeline.py`、`curator_store.py`、`identity.py`、`history.py`、`projector.py`、`retrieval.py`、`vector.py` 贯穿 namespace、原始顺序与策略版本。
- DSH Adapter 保留 outbox/原生 Session；ZhuangFY 新增独立 Adapter，并逐步替换 chat_worker、qq_bridge、memory_skill 的旧客户端调用。
- MasterTools 增加策略页，复用服务端能力发现；不直接读写注册表或数据库。

## 10. 数据迁移、切换与回滚

### 10.1 副本预演

1. 记录源数据库/索引/配置版本；用 SQLite backup 创建一致副本，保护运行中的未提交修改与本地数据。
2. 为两套来源分配 namespace；保留各自 Person、渠道和关系范围，不凭同名人物合并。
3. 优先保留原 UUID。遇到跨库冲突时使用确定性 ID 映射，并重写所有证据、回复关联、作业、版本、任务链接和同步游标；保存来源库到目标 ID 的迁移清单。
4. 迁移权威表及原始时间、顺序、送达状态和授权。为旧数据补齐统一可见性归属，不伪造曾发生过的 adapter_events 或新的用户发言。
5. 根据 SQLite/允许文件重建新投影，不让两个进程同时打开原 Qdrant Local 目录，不把旧向量 payload 当权威数据直接拼库。
6. 验证人数、会话、有效消息、记忆、证据、版本、授权及删除墓碑；用受控历史样本检查原话↔事实双向关联与跨签名隔离。

### 10.2 实际切换

目标端口和数据目录是部署配置，不在源码写死。沿用8779作为候选统一入口可减少 DSH 改动，但最终值在切换时确认，不能因端口选择误启动第三套 DSH。

- 先停止旧记忆写入入口并持久化待提交事件，停止该源的 Curator；允许现有对话继续时，应由 Adapter 缓冲记忆事件。
- 执行最终增量迁移与验证，再切换 Adapter 地址/签名。每个应用同一阶段只有一个权威写入后端，不双写制造冲突。
- 逐步检查 DSH、QQ私聊、桌面文字、桌面语音、已授权群聊路径；关系扩展继续由宿主管理。
- 通过稳定性与完整性门槛后，停用旧独立记忆监听进程和旧通用凭据。保留受控备份及迁移清单，不立即物理删除。

### 10.3 回滚

切换后的新写入先进入带稳定 ID 的日志/outbox。回滚时冻结新写入，导出新旧水位之间的增量并明确导入策略，再恢复旧端点与授权；不能直接恢复旧备份后声称没有数据丢失。

新类型记录若旧后端无法表示，应保留在新库受控归档，并让旧端暂不可读，而不是强行写成旧语义事实。撤销/删除事件必须同步回滚路径，禁止恢复备份复活已删除内容。

## 11. 必须通过的验收

1. **隔离**：相同昵称、相同人物、相同查询，DSH 签名拿不到 ZhuangFY 独享记忆，反向同样成立；已知 ID、FTS、向量、缓存、证据和版本接口都不能绕过。
2. **能力分配**：ZhuangFY 禁用 diary 后，显式 diary 查询被拒绝，all 不执行日卡检索；后台也不读取日卡文件。修改策略无需换记忆空间，撤销后在途作业不能继续提交。
3. **字段分配**：关闭源路径/原文/完整证据后，响应与模型上下文均不包含这些信息；错误信息不泄露正文。
4. **身份**：一个 ZhuangFY 签名处理多个经核验人物，彼此隔离；桌面绑定、QQ群与私聊边界保持不变。
5. **检索**：四类记录都通过文字和语义改写样本；“考研 数学”等短词多关键词可命中；旧版本、失效、删除记录和陈旧向量不被当作当前事实。
6. **来源**：允许 unlinked 的 DSH 可以无原话写入，但不能伪装管理员；ZhuangFY 默认保留证据要求。更新和回查保留版本及真实来源。
7. **送达与顺序**：QQ ACK 前、失败或打断草稿不成为共同经历；乱序补录后 Curator 仍按原始顺序提炼，幂等和缺口水位正确。
8. **删除**：范围擦除不误伤别的空间；全人物擦除只对授权管理员开放；索引离线及旧 outbox 重放不会复活数据。
9. **运行**：离线不阻塞宿主，补录公平推进；查询与批量索引并发时不会因大锁长期互相阻塞。查询路径不触发全库重建。
10. **迁移回滚**：副本及切换增量计数一致；关系、档案、任务证据与撤销状态保留；回滚演练不丢失切换后的已确认事件。

拟议性能门槛：以实际本机语料在持续索引和两个客户端并发下测量，查询 p95 小于2秒，正常响应落在 Adapter 超时预算内；若硬件或模型达不到，先给出实测与调整方案，不能只放大超时掩盖阻塞。迁移验收须包含新服务单进程冷启动、重启、模型不可用和索引恢复。

## 12. 实施决策

本方案采用：**一个后端、不同客户端签名、独立数据空间、管理员手动能力分配、统一检索、应用各自保留短期上下文与业务逻辑**。

完成 P1–P6 后，可以替代 ZhuangFY 的长期记忆存储/整理/检索后端。它不替代 ZhuangFY 的人格、关系裁决、QQ通道和投递机制。当前版本具备可复用内核和部分隔离基础，尚不能仅靠更换签名或端口完成替换。
