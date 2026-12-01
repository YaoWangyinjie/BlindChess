# 代码地图与阅读顺序

## 1. 布局原则

当前源码集中于 `harness/`，题目集中于 `datasets/`，配置集中于 `configs/`，证据在 `results/`，所有研究与历史 Markdown 在 `guides/`。根目录只保留 README、面向agent的guide和工作指令。所有版本仍用原模块名，以保持明确的继承和复用；不是把各版本拼成无版本的大文件。

`manage.py` 是源码启动器；`harness/blindchess_paths.py` 定位数据和仓库；`pyproject.toml` 支持editable安装。发布期间修改的数据路径/包导入见 `release/source_map.json`，原题库字节不变。`release/manifest.json` 是当前公开资产的完整校验表。

## 2. 当前主线 v5：先看这些文件

| 文件（`harness/blindchess_v5/`） | 责任与阅读重点 |
|---|---|
| `curriculum.py` | 构建48例、历史位与提案链、四世界、预算和私有审计；`DATA`指向r3 |
| `tasks.py` | 状态/提案解释器、可见表示、逐轮schema、summary/handoff、终点与轨迹评分 |
| `cooperation.py` | 角色私有输入、权威候选版本、行动循环、通信/交接、来源链及事实评分 |
| `schema.py` | 小范围严格JSON Schema验证器；遇未知关键字报错 |
| `native.py` | 新任务接四种原生持续agent，调用预检、共享ledger及统一结果 |
| `relay.py` | 冻结spec/题库/源码，保存私有进展，产生当前公开包，接收回答 |
| `transport.py` | 公开白名单、确定性编码、Receipt/Delivery、发送事务、usage差分、pump推进 |
| `codex_backend.py` | JSON-RPC进程、能力关闭、thread创建/恢复、实际item回显收集及异常隔离 |
| `cli.py` | prepare默认零推理；run要求显式execute和绑定模型/预算 |
| `test_revision.py` | TransportTests、BackendTests是假服务；TaskTests是裁判/环境脚本测试，含答案 |
| `__init__.py` | 版本包边界 |

## 3. 完整会话与适配器集中在 v3

| 文件（`harness/blindchess_v3/`） | 责任 |
|---|---|
| `sessions.py` | AgentSession、SessionGroup、SessionResponder；生命周期、增量前缀、隔离fork和审计 |
| `session_agents.py` | TextSession、ReferenceSession、SmolSession、AutoGenSession、SDK状态序列化及factory |
| `run.py` | 数据加载/冻结，model_callback与persistent_group，legacy/persistent执行入口 |
| `contract.py` | 棋子/动作/schema类型、明确输出指令、SchemaEndpoint |
| `calibrate.py` | 同题提示/格式约束复测，历史本地权重配置 |
| `ladder.py` | 49例梯度生成、棋局回放、公开事件表示 |
| `dialogue.py` | 连续状态、多轮提案、笔记压缩/交接任务 |
| `plans.py` | 条件计划、防守执行、given_plan诊断 |
| `representative.py` | 冻结50个历史代表实例调度和运行 |
| `report.py`、`representative_report.py` | 分项汇总、真实失败位置、候选/终答及预算说明 |
| `entry/run.py` | 四道事后设计并先冻结的L0入口；保留源码与历史结果，不是当前入口校准全集 |
| `test_sessions.py`、`test_session_agents.py`、`test_persistent_episodes.py`、`test_model_adapters.py` | 状态/SDK/全episode隔离与接入回归 |
| 其余 `test_contract/dialogue/ladder/plans/report/representative.py` | 相应协议、环境、报表和调度的开发侧测试 |

`entry` 中旧结果不再放在代码目录；公开资产位于 `results/v3/entry/` 与 `guides/history/blindchess_v3/entry/`。旧freeze CLI默认输出仍属于历史研究行为，不作为发布指南推荐操作。

## 4. v4：150题、规划、对弈与外部控制

| 文件（`harness/blindchess_v4/`） | 责任 |
|---|---|
| `curriculum.py` | 150开发实例、来源/世界关系、镜像/延迟和数据审计 |
| `dialogue.py` | v4公开状态协议、历史与记忆条件，复用v3机制 |
| `plans.py` | 明确表示、普通规划不强制笔记；分支条件/执行评分 |
| `orchestration.py` | 固定/自主/集中/禁通信，独立角色send/review/submit循环 |
| `arena.py` | 双方持续session、自对弈与换色交叉对弈、终局/非法/截断/预算 |
| `protocol.py` | v4预算、表示和公开初态规则 |
| `runtime.py` | 显式模型参数、本地运行连接，避免默默沿用旧底座 |
| `run.py` | 四系统统一执行、准确预算、按领域/层级选题、源码import闭包指纹 |
| `report.py` | 核验run manifest与题库指纹，条件/来源/配对/预算汇总；不是自动完整复评器 |
| `relay.py` | 五题外部隔离诊断控制，摘要重启与公开分支重放 |
| `challenge_relay.py` | expanded150外部逐轮控制、分片、恢复与真实原始提交 |
| `test_arena/orchestration/run/report/relay/challenge_relay.py` | 对应运行、路由、报告和公开边界回归 |
| `test_protocol/environments/curriculum.py` | 表示、预算、状态/规划环境和数据构造检查 |

## 5. v2 与 v1：共享底层及历史先导

| 文件 | 责任 |
|---|---|
| `blindchess_v2/core.py` | 基础棋局回放、公开历史/状态、严格JSON、gold_answer与校验 |
| `blindchess_v2/budget.py` | BudgetConfig、BudgetError、LlamaInspector、AuditedBackend |
| `blindchess_v2/harness.py`、`adapters.py` | 早期条件和策略适配；后续持续接口与它们有明确区别 |
| `blindchess_v2/context_tasks.py`、`planning.py`、`build.py` | 复杂题生成、规划种子/证书及划分 |
| `blindchess_v2/foundations_cases.py`、`foundations.py` | 32基础题、事实表示与运行 |
| `blindchess_v2/run.py`、`audit.py` | 本地计量实验、token与容量审计；可选smoke是真实调用，不能误当全离线 |
| `blindchess_v2/analyze_development.py`、`diagnose_development.py` | 复杂题结果诊断与事后小样本澄清/扩预算 |
| `blindchess_v2/analyze_foundations.py`、`normalize_foundations.py`、`report.py` | 基础题/旧结果分析，规范化与原始评分分开 |
| `blindchess_v2/test_*.py` | 上述对应模块的规则、预算、格式与报告回归 |
| `blindchess_pilot/tasks.py` | 原10题dataclass定义与SAN回放；JSON导出不改变其运行器 |
| `blindchess_pilot/judge.py`、`harness.py` | 原状态/规划判分和episode/match流程 |
| `blindchess_pilot/agents.py` | 早期固定策略，不应当成当前持续reference实现 |
| `blindchess_pilot/model.py`、`local_runtime.py` | 共享HTTP端点、消息记录、可选本地llama服务；权重不随仓库分发 |
| `blindchess_pilot/run.py`、`report.py`、`trace_compare.py`、`replay_notes.py` | 早期运行、分析、比较和相同笔记复演 |
| `blindchess_pilot/test_pilot.py` | 小题规则及早期流程回归 |

## 6. 工具、配置和结果如何看

`tools/check_release.py` 只做发布完整性检查。`tools/legacy/` 收录原16个研究脚本：设计校验、v2/foundations/expanded150/v5验收，容量/准备审查、硬题分析、公开规划审计、Codex运行审计、非棋运输校准/审计、冗余分析、接收者复演和外部回答提交。它们中的文件路径指向旧研究目录，且某些要求未公开的日志；不声称全部能从此快照直接重放。新工作优先调用上述包模块并显式选择输入/输出。

`configs/profiles_v2.json` 是历史预算profile；`v5_prepare.spec.json` 是未绑定模型的准备示例。它们不是“推荐所有任务都用”的默认实验配置。

`results/v1–v5` 按实验保存。v4的`episodes/`是去标识化控制端记录，可能含私有答案/逐轮消息，供评审，不给参评者。`analysis_v2.json` 是对旧记录的后验分析，不改原始成绩。v5运输只提供审计摘要和回归文本，不含账户级RPC原始日志。

`guides/history/design/`保存原理论文档；`guides/history/blindchess_v*/`保存各版README/方案；`guides/history/evidence/`保存实验报告。它们的旧命令只解释历史，当前执行方式见 [复现指南](07_reproducibility.md)。
