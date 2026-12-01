# 给首次接手 BlindChess 的 agent 的指南

你正在阅读**开发与评审仓库**。如果你被指定为参评者，请停止读取本仓库；只能接收控制端发来的公开题面。此仓库的题库、裁判、结果和设计文档会暴露答案及出题机制，读过它们的会话不能再作为干净参评会话。

## 1. 先用两分钟理解项目

用户最初希望用看不到当前棋盘的盲棋对话考察 agent 的 context、planning、orchestration：从长历史重建当前状态，预判防守并实际执行，管理协作者和交接。路线是先排查裸模型基础能力，再用同底座对照 reference 与两个已有框架，最终兼顾自己对自己、不同系统间对弈。

现有实现比单次问答多了持续会话、逐轮事件、私有记忆、独立交接、分支快照、共享预算和真实回执审计。当前参评赛道仍禁止代码。裁判侧的 `python-chess` 负责核验，不是参评工具。

截至 2026-12-02：旧 150 实例开发集已构建并有小范围 Codex 真实验证；新 48 实例加重上下文与证据依赖，但没有棋题模型实测。reference、smolagents、AutoGen 都已有持续接入，历史弱底座结果不能用作当前框架排名。自动运输通过 7 项无棋真实检查。现在发布文档和代码，棋题实测继续暂停。

## 2. 推荐阅读顺序

| 顺序 | 文件 | 读完应回答的问题 |
|---|---|---|
| 1 | [00 项目总报告](guides/00_project_report.md) | 初始设想如何变成当前方案？哪些是结果，哪些仍是假设？ |
| 2 | [01 能力与实验设计](guides/01_research_design.md) | 三项能力怎样变成可观察选择？对照能排除什么混杂？ |
| 3 | [02 任务与评分协议](guides/02_tasks_and_metrics.md) | 正式落子、提案、交接、协作、条件计划分别如何判定？ |
| 4 | [03 Harness 与 agent](guides/03_architecture.md) | 公开/私有边界、持久会话、快照、reference 和两框架如何接线？ |
| 5 | [04 题库与来源](guides/04_datasets.md) | 默认使用哪份题库？150/48/134分别是什么意思？ |
| 6 | [05 实验与解释](guides/05_results.md) | 格式修复了什么？哪些错误暴露了棋力、规划或题目问题？ |
| 7 | [06 Related work](guides/06_related_work.md) | 与 ChessArena、状态追踪和 agent memory 工作的冲突在哪里？ |
| 8 | [07 复现与预算](guides/07_reproducibility.md) | 如何离线检查、配置实验、保留回执与费用？ |
| 9 | [08 路线与问题登记](guides/08_roadmap.md) | 下一步优先做什么，什么状态不能宣称已完成？ |
| 10 | [09 逐文件代码地图](guides/09_code_map.md)、[10 发布范围](guides/10_release_scope.md) | 所有模块怎样互相依赖？公开副本与原研究目录有什么变化？ |

`guides/history/` 用于追溯某次决定，不作为当前操作入口。历史 README 的旧路径和 Qwen 默认值保留其时代含义。新文档与历史冲突时，以新文档和具体版本源码/证据为准，登记冲突而非默默覆盖历史。

## 3. 代码阅读路线：跟随一条真实数据流

从 `harness/blindchess_v5/relay.py` 的 `initialize → state → submit` 开始，理解怎样冻结数据/源码/配置、只导出公开包、记录逐轮回答。然后：

1. 读 `harness/blindchess_v5/tasks.py`：事件转换、公开消息、schema、逐轮推进、结束评分。读 `curriculum.py` 了解生成机制；这一步属于开发者工作，会见到私有真值。
2. 读 `cooperation.py`：角色目录、私有档案、登记信息、send/review/handoff/submit、通信预算、证据引用评分。
3. 读 `native.py`：相同任务怎样通过 `persistent_group` 接四种系统；调用数预检在模型请求前发生。
4. 跳到 `harness/blindchess_v3/sessions.py` 和 `session_agents.py`：会话生命周期、增量观察、四阶段 reference、smolagents 原生记忆、AutoGen 团队状态、快照与重置。
5. 读 `harness/blindchess_v2/budget.py` 和 `harness/blindchess_v3/contract.py`：每次内部调用如何计账、预留 token、约束输出；schema 不会自动给正确答案。
6. 回到 v5 的 `transport.py → codex_backend.py → cli.py`：公网/本地服务适配之外的运输职责，实际消息回显、会话恢复、失败隔离。该链路与原生四系统是两种接入方式，不能自动视作相同计算配置。
7. 规划读 v4 `plans.py` 再读 v3 `plans.py`；持续对弈读 v4 `arena.py`。这些能力不是 v5 新 48 题新增的。

源码包名保留 `blindchess_v2` 等，因为新版本复用旧实现。它们不是五个互不依赖的框架。发布时只做路径/导入适配和资源分离；没有借整理目录改写旧题答案或评分。

## 4. 从哪里找到题目和证据

当前 v4 开发集：`datasets/v4/expanded150/cases.jsonl`。当前 v5 默认诊断集：`datasets/v5/effective48_r3/cases.json`。后者是 JSON 数组，前者每行一个 JSON。不要把 `effective48`、`effective48_r2` 当作额外测试集；它们是保留草稿。

主要真实结果：`results/v4/hard_codex_20261130/analysis_v2.json` 及其 `episodes/`；文字解释在 `guides/history/evidence/v4/hard_codex_20261130/results.md`。原生三框架先导在 `results/v3/agent_representative/`。运输证据在 `results/v5/transport_smoke_20261201/audit.json`，其中棋题数是零。

每个核心总结都链接了对应结果。`release/source_map.json` 记录原路径和公开路径及两端 SHA256；`release/manifest.json` 记录本次公开内容指纹。历史实验的冻结哈希属于当时源码，不能把当前发布代码冒充当时逐字相同的运行快照。

## 5. 接手开发的工作约定

- 先读 [路线](guides/08_roadmap.md)，确定任务属于代码实现、离线核验、真实实验或研究解释；不得混报。
- 用新数据版本/新运行目录。不要编辑历史结果，使旧实验看起来在新协议下成功。
- 修格式时只处理公开协议及 schema；禁止读取真值后自动修正参评答案。
- 如加入新策略，所有模型调用经过统一 ledger，包括总结、内部复核、协作者和重试。分叉不能回滚预算。
- 维护来源族、反事实组、世界、镜像与条件的关系。统计时以母题/来源聚类，不能把 703 轮回答当 703 道独立题。
- 当前用户暂停棋题模型实测。离线安装检查不需要选择模型；实际实验前要有明确的新授权、非 Qwen 底座、配置和预算。
- 新鲜参评会话不能继承开发者对话。公开整个仓库后，这些资产只作开发诊断；未来正式测试需要新来源、暴露登记和保留方案。

从零开始完成以上阅读，应能说明：每种条件给了 agent 什么信息和行动选择；哪个模块维护真值；哪条证据支持哪个结论；当前缺口为什么尚未被实验解决。
