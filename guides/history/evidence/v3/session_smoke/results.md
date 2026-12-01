> 历史记录的公开副本；当时的路径、默认配置和结论不代表当前入口。请先读根目录 guide.md。机器路径与运行标识已去标识化。

**持续 Agent 会话接入验证结果**

2026-11-25 使用本地 Qwen3-4B-Instruct-2507-Q4_K_M，在 persistent 模式运行 reference、smolagents 与 AutoGen 接收方。当前固定策略仍由任务条件决定摘要和交接时点。题目与候选禁止代码规则沿用现有 v3。

**代码与真实框架验证**

49项回归全部通过，包括持续增量观察、私有记忆保留与清空、交接权限、完整候选快照、兄弟分支隔离、预算异常传播和关闭清理。9道规划题的5种条件均通过持久bare脚本策略的完整任务执行，共45个题目与条件组合。smolagents 1.22.0 与 AutoGen AgentChat/Core 0.7.5 的原生状态导出、恢复和跨轮调用使用脚本后端单独验证。

检查发现 AutoGen 0.7.5 会包装底层预算异常，失败后的原生团队重置也可能残留错误队列。适配器现在恢复原始预算错误，显式reset时清理原运行时并创建新团队；正常逐轮决策保留原团队。同一session包装对象、原公开协议和共享预算持续有效。

**真实模型调用**

| 系统与条件 | 题目 | 调用 | 输入加输出 token | 终答或首着格式 | 严格通过 |
|---|---|---:|---:|---|---|
| reference，full | plan-l2-queen-king | 4 | 2,312 | 合规 | 否 |
| reference，handoff，额外检查 | plan-l2-queen-king | 4 | 2,312 | 合规 | 否 |
| reference → AutoGen，handoff | rook_return-L1-w0 | 14 | 12,909 | 合规 | 否 |
| reference，stream | rook_return-L1-w0 | 12 | 13,672 | 合规 | 否 |
| smolagents，stream | rook_return-L1-w0 | 6 | 10,705 | 合规 | 否 |

原定四个实例共36次调用、39,598 token。调度器按题号与兼容条件展开时，多执行了一个规划handoff组合，增加4次调用、2,312 token。该行保留并标为额外检查，合计5实例、40次生成、41,910 token。运行前协议及事后偏差记录见 [protocol.md](<protocol.md>)。

五个实例全部正常结束，终答或首着提交5/5格式合规，严格整题0/5。reference连续状态题的第11次内部调用是复核笔记，其输出达到512 token上限；随后正式提交格式合规。其余调用均无输出触顶，全部使用量与分词预检、共享总账一致。

在状态交接实例中，reference完成10次内部调用，接收方AutoGen完成4次。接收者会话显式重置，按协议获得交接笔记与后续消息。reference完整历史有6次环境请求和12次内部生成，smolagents有6次环境请求和6次内部生成。原生框架的内部消息保留在模型调用记录中。

两个规划实例均在首着c6e8无法满足获胜要求后停止，实际防守分支与规划交接没有发生。真实分支续行仍未观测，其运行隔离证据来自上述脚本和真实框架状态回归。额外handoff实例与full具有相同的已到达前缀。

三份状态终答仍有内容错误。reference交给AutoGen的终问误判g1占位与f3g5合法性；reference保留完整逐轮历史时还错在f3占位、易位合法性与行棋方；smolagents在多个占位、合法性、行棋方和易位权字段出错。本批只覆盖单边世界，用于接入验证，协作与记忆效果还需要完整题对和资源对照。

**可复核证据**

原始记录包含每个session的创建、增量观察、行动、重置与关闭，每次内部生成包含session_id、actor、role、实际输入输出、公开Schema、ledger_attempt、usage及耗时。逐条核对了调用与账本的一一关联、使用量合计、session关闭、源代码指纹及冻结题库指纹。

- [reference和交接原始记录](<../../../../../results/v3/session_smoke/reference.jsonl>)
- [smolagents原始记录](<../../../../../results/v3/session_smoke/smolagents.jsonl>)
- [核验汇总](<../../../../../results/v3/session_smoke/verification.json>)
- [持续会话回归](<../../../../../harness/blindchess_v3/test_sessions.py>)
- [原生框架回归](<../../../../../harness/blindchess_v3/test_session_agents.py>)
- [任务入口与分支回归](<../../../../../harness/blindchess_v3/test_persistent_episodes.py>)
