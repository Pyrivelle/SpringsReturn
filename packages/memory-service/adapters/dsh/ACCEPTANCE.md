# DSH Memory Adapter 验收报告

## 2026-11-22 写入结果确认修复

本轮针对性验证 54 项通过：独立服务 Python 28、Node Adapter 7、旧 Memory HTTP 集成 19。使用 unittest 执行 Python 测试；当前环境没有 pytest，未安装额外依赖。

- 并发相同请求 ID 只写一次；服务重新初始化后仍返回原回执；不同参数复用 ID 返回 409。
- 模拟真实服务提交成功后丢失响应，重启 Adapter 后只查询回执，不再次 add，事实和版本均不重复。
- 服务事务在提交前异常时，事实和回执一起回滚，不留半成功记录。
- 工具在前台等待预算内返回 pending，后台完成后 action=status 返回 saved；相同原生 ToolRunContext.callId 重入返回同一结果。
- 离线请求持久恢复；明确权限拒绝停止重放并删除待发送正文；超期不确定结果不会声称成功或失败。
- 401/403/409、网络错误与读失败分类返回；上游任意错误文本、正文和凭据不进入工具错误/诊断日志。
- scope、Curation、乐观版本、原生 Session、影子上下文、原有 v1/v2 HTTP 兼容仍通过；整个人物擦除清除回执。

测试只使用隔离数据。正式 DSH 侧先备份记忆库及 outbox，再增加回执表，使用只读接口检查加载；未重放此前不确定的 add，也未切换 SpringsReturn 正式服务。

日期：2026-11-21。范围：独立 Adapter、服务端 v3 API、原生 Session 与持久化兼容验证。未切换正式服务，未读取或改写原记忆数据库，未装载到日常 DSH profile，未提交代码。

## 实际接口依据

验收使用 `DSH_ROOT` 指向的 deepseek-harness 构建产物和类型定义。

- `@deepseek-ai/dsh-session`：0.2.1-rc.3，`lib/index.js` 及 `lib/types/index.d.ts`。
- `@deepseek-ai/dsh-agent`：同版本，`lib/types/runtime-types.d.ts` 的 `agent/pre-step`。
- `@deepseek-ai/dsh-session-persistence`：`open(id,'read') → read(offset,length) → close()`。
- JSONL 实现：同一安装树的 `session-persistence-jsonl/lib/index.js`，测试使用其真实校验与磁盘读写。
- `@deepseek-ai/cordis` 4.0.5，使用实际 `ctx.effect` 管理卸载清理。
- Node 24.16.0，使用原生 `node:sqlite`。

Adapter 不调用已弃用的 Session 同步快照接口；测试为了断言原生历史数量和模拟来源扫描使用快照。生产补录使用异步只读持久化句柄。

## 接口映射

| 要求 | 实现 |
| --- | --- |
| record_events | v3 原子批次；应用/Agent/Person 范围；稳定 event_id；冲突拒绝；连续 seq 水位 |
| get_context | 复用原始对话和记忆检索；按当前 surface 来源去重；仅 shadow 本地记录引用 |
| search_memory | 历史分块混合检索 + Curator 混合检索 + 显式记忆 FTS5；状态、范围和授权过滤 |
| read_evidence | event_id 回查原文或工具元数据；memory_id 回查来源；隐藏失效记忆 |
| update_memory | 显式用户来源 + update 权限 + Curation + 乐观版本检查；支持 Curator 记忆转入显式管理 |
| sync_status | 原生连续水位、已接收计数、范围内共享修订版本；后台 Curator 内容变化也反映为新 revision |
| 工具 | memory_search / memory_read / memory_update，经服务权限检查执行 |

## 自动验收

最终通过共 480 项：现有单测 347、Memory HTTP／桌面／QQ 兼容回归 114、独立服务 16、Node Adapter 3。独立 Python wheel 已重新构建。首次组合回归有 1 项旧 `test_tokens_and_loopback_safeguards` 出现预期 401、实际 503 的偶发失败；单项、HTTP 全组和最终 114 项组合复跑均通过。该环境偶发问题曾在此前交接中记录，本轮未据此宣称已修复其根因。

Node 测试 3 项：

1. **两个原生会话及真实 JSONL 后端**：创建 window-a/window-b；A 写入的记录可在 B 查询；重复补录不增加接收数或 revision；事件 ID 回查原话；A 当前上下文中的内容会被排除；用原生 surface replace 模拟压缩后，原话仍可召回；get_context 不增添原生消息。服务临时不可用时消息留在 SQLite outbox，重建 Adapter 后重新投递并回查一致。验证失效过滤、错误令牌、错误 Person、不同身份不能复用 outbox。
2. **影子钩子与工具**：返回原 decision 对象，注册三个工具；服务失败时工具返回 unavailable，不虚报成功。
3. **真实 Cordis 组合**：挂载实际 SystemPrompt、ToolsService、SessionStore 和 Adapter；验证三个工具被宿主接收，离线情况下原生用户消息仍可正常追加；卸载后数据库释放。

Python 独立包测试 16 项，其中 Adapter 专项 5 项：批次幂等/冲突/空洞水位、跨窗口与覆盖检测、显式记忆版本生命周期、权限/跨应用隔离/人物擦除、工具元数据限制与原子回滚、Curator 记忆纠正删除及后台共享修订变化。部分验证组合在同一测试方法中。

复现：

```powershell
$env:PYTHONPATH='packages/memory-service/src'
python -m unittest discover -s packages/memory-service/tests -v
node --test packages/memory-service/adapters/dsh/tests/adapter.test.js
```

Node 测试可通过 `DSH_ROOT` 指向安装树，`MEMORY_TEST_PYTHON` 指向已安装 Spring Memory 测试依赖的 Python。测试服务使用临时库及确定性的假 Embedding/索引，没有调用在线 LLM。

## 验收边界与后续

- 已验证的是两个真正的原生 Session 与原生 JSONL 持久化，不是两个浏览器 UI 窗口或真实模型端到端对话。浏览器双窗口和在线模型工具选择行为尚未实测。
- 不扫描全部已有真实会话；历史导入须显式指定 sessionIds。默认持续补录已跟踪会话。
- 显式记忆当前使用 FTS5；原始对话和 Curator 记忆继续使用 FTS5/向量混合检索。
- 专用 Adapter token 不能使用管理员 v1 路由，也不能读取未关联应用的数据；DSH 与 SpringsReturn 跨应用共享策略仍需单独配置设计。
- 服务擦除不等于删除宿主原生 Session 或本地离线 outbox。服务撤销 Timeline 后禁止继续同步，防止旧队列自动重建记忆；本地副本需按用户要求另行清除。
- 超限原文不会静默截短；单条超过 100,000 字符的记录需要分段方案，目前会记录通用延迟告警并保留原生来源。
- 持久化句柄读不到尚未写入的事件时，后续重试补齐；连续水位不会跳过空洞。原生历史已被物理删除且事件从未进入 outbox 的内容无法凭空恢复。
