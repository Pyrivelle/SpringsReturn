# Spring Memory

日卡、事实、事件和 MasterTools 管理窗口见 [类型记忆说明](TYPED-KNOWLEDGE.md)。

2026-11-22 设计调查：[统一服务、签名隔离与 ZhuangFY 替换实施方案](../../docs/architecture/unified-memory-signature-plan.md)。该方案尚待实施，包含客户端能力分配、统一检索、兼容迁移及验收要求。

从 SpringsReturn 当前工作树抽离的独立 Python 包。目录可以单独复制、构建和安装；不依赖 `zhuangfy`、Qt、QQ 连接或项目 `Paths`。

## 目录与边界

- `src/spring_memory/`：SQLite、身份与授权、Timeline、Curator、提炼记忆混合检索、原始对话索引、HTTP 服务与客户端。
- `tests/test_standalone.py`：独立包、HTTP Embedding、来源追溯、隔离和恢复测试。
- `scripts/validate_existing.py`：只读打开已有数据库，SQLite backup 到临时目录，用本地缓存模型经临时 HTTP 端点生成真实 512 维向量，验证隔离副本。报告只包含计数。
- SpringsReturn 的 `src/zhuangfy/memory/`：兼容入口。旧模块名称仍可用；关系扩展留在兼容 `coordinator.py`；项目路径只由兼容 `http_server.py` 解析。

当前仍保留原有 QQ 建档、任务证据和用户档案 API，以保证渐进迁移；这些是兼容能力，不代表已经完成多应用租户权限系统或 DSH Adapter。

2026-11-21 补充：[DSH Memory Adapter](adapters/dsh/README.md) 已实现独立 outbox、六个 v3 统一接口、三个工具和影子上下文查询。v3 使用绑定 app/agent/已核验 Person 的专用令牌，v1/v2 继续兼容；跨应用自动共享尚未启用。验收边界见 [Adapter 验收报告](adapters/dsh/ACCEPTANCE.md)。

## 安装

Python 3.12+。在本目录执行：

```powershell
python -m pip install -e ".[vector]"
```

使用 HTTP Embedding 时不需要 FastEmbed，但默认向量后端仍需要 `qdrant-client`。`vector` extra 同时安装二者，兼容原来的本地模型路径。SQLite 必须支持 FTS5 和 trigram tokenizer。

SpringsReturn 的源码检出有本地包加载兼容；安装发行版时应先安装本包，或一次执行 `pip install -e ./packages/memory-service -e .`。不得只发布 SpringsReturn 的兼容文件而遗漏本包依赖。

## 启动与兼容

独立服务：`python -m spring_memory.http_server` 或 `spring-memory`。

旧入口：`python -m zhuangfy.memory.http_server`。它仍使用 SpringsReturn 的数据路径、关系扩展和原 v1 路由。不要同时启动两个服务访问同一 Qdrant Local 目录。

保留原有 `ZHUANGFY_MEMORY_*` 环境变量，避免现有启动脚本失效：

| 配置 | 含义 |
| --- | --- |
| `ZHUANGFY_MEMORY_DIR` | 显式数据目录；独立入口未设置时为用户目录下 `.spring-memory`，兼容入口仍使用项目 Paths |
| `ZHUANGFY_MEMORY_PORT` | 默认 8769，只监听 IPv4 回环 |
| `ZHUANGFY_MEMORY_TOKEN` | 可信客户端令牌，至少 32 字符 |
| `ZHUANGFY_MEMORY_ADMIN_TOKEN` | 不同的管理员令牌，至少 32 字符 |
| `MEMORY_AGENT_ID` | 服务的 Agent 范围，兼容默认 `zhuangfy-main` |
| `MEMORY_EMBEDDING_URL` | 完整本地 HTTP embeddings 地址，例如 `http://127.0.0.1:端口/v1/embeddings` |
| `MEMORY_EMBEDDING_MODEL` | Embedding 服务接受的模型 ID |
| `MEMORY_EMBEDDING_DIMENSION` | 默认 512，响应严格检查维数、有限数值及非零向量 |
| `MEMORY_EMBEDDING_REVISION` | 默认 1；模型权重或预处理变化时必须更换 |
| `MEMORY_EMBEDDING_QUERY_PREFIX` | 模型需要的查询前缀；文档与查询处理可以不同 |

HTTP 请求格式为 `{"model":"模型名","input":"文字"}`，响应读取 `data[0].embedding`。禁止非回环地址、重定向到外部地址；错误不向调用者泄露原文。未设置 HTTP 地址时保留原 FastEmbed 路径。

Curator 继续使用既有独立模型配置和授权流程。Embedding 不负责提炼记忆。本轮不会自动启用外部整理，也不会把旧库迁到新路径。

## API

v1 请求/响应及客户端/管理员令牌分权保持兼容。新增 API 使用相同的 `{"result": ...}` 外层响应：

- `POST /v2/query`：`{identity, query, limit?: 5, sources?: "all"}`，sources 为 `all | history | memories`。
- `POST /v2/source`：`{identity, entry_id}`，返回授权范围内原话和关联的活跃记忆 ID。
- `POST /v2/admin/retry-index`：`{}`，将当前版本失败的原始对话索引任务重新入队。
- `POST /v1/admin/sync-index`：继续同步提炼记忆索引，并附带 `history` 同步结果；每次有处理上限，后台继续推进。

统一查询返回 `api_version: 2` 和带 `type` 的结果。`source` 包含原始消息 ID、会话、角色、时间、分块偏移和关联记忆 ID；`memory` 包含记忆类型、事件状态、来源消息 ID 和替代版本引用。两类结果均包含排名分数和召回路径；这些分数不是事实置信度。

查询只搜索已建立的索引，不同步阻塞等待全部历史建索引。结果总数受 limit 限制；可分别查询 history/memories，避免一种结果占满预算。

## 持久化与版本

SQLite 是权威源，Qdrant 是派生索引。原始用户消息 `received` 和已送达助手消息 `delivered` 才参与检索；草稿及丢弃回复不参与。

原始消息按 800 字符分块、100 字符重叠，保留 entry ID、偏移、原文摘要和分块版本。FTS5 随分块事务更新，长中文查询拆成 trigram OR 查询。索引发现过程会扫描既有 Timeline，适合本机规模；大规模增量扫描优化留待后续。

`history_index_jobs` 保存模型/分块版本、待处理/执行/失败/完成状态、尝试次数和 180 秒租约。网络与 Embedding 在事务外执行；失败最多自动尝试 3 次，管理员可重新入队。模型 ID、revision、查询前缀及维数参与投影版本，原始记录使用稳定 UUID；旧模型 collection 不静默删除。

每次语义命中都回查 SQLite 的当前人物、Agent、授权、来源摘要和当前投影版本。来源删除或授权撤回后，即便向量清理暂时失败也不返回旧文本。队列保留无正文的删除墓碑，供后续重试。提炼记忆继续沿用原版本、证据及投影机制。

服务仍是本地可信 Adapter 协议，客户端令牌不代表终端用户认证。DSH 与 SpringsReturn 的身份关联、数据共享范围和各自 Adapter 尚未接入，不能把共享一个端口理解为所有数据自动互通。

## 验证

从仓库根设置 `PYTHONPATH=packages/memory-service/src` 后运行：

```powershell
python -m unittest discover -s packages/memory-service/tests -v
```

已有 SpringsReturn 测试继续从原路径导入。`validation-existing.json` 是既有记录隔离副本的聚合验证结果，不含正文、人物 ID 或凭据。

本次仅写入源码及隔离测试数据；真实服务需另行安排切换，尚未重启，也未接入 DSH。
