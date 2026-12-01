# BlindChess 公开发布前的独立新颖性与相关工作审查

审查日期：2026-12-02（Asia/Shanghai）。审查角色：未参与原始贡献提案的独立研究审查 agent。状态：`mixed / search-incomplete`。本轮仅阅读项目文件、静态抽查实现与既有审计、检索公开来源；没有生成棋题、运行棋题、调用参评模型或复现实验。

**当前适合发布为具有明确协议和可核验资产的开发诊断基准。现有证据不支持“首个盲棋 benchmark”“首个棋类 agent benchmark”“首次把记忆与行动结合”或“已证明能测到通用 agent 能力”。有希望的贡献来自具体可干预的协议及其诊断效度，而非棋类场景、三个能力名称或框架数量。**

## 1. 项目事实与审查基准

先阅读了 [PROJECT_PLAN.md](<history/PROJECT_PLAN_20261201.md>)、[2026-11-23 新颖性复核](<history/design/盲棋Bench_新颖性复核_2026-11-23.md>)、[2026-11-29 实施路线](<history/design/实施路线与Benchmark对照_2026-11-29.md>) 和 [v5 README](<history/blindchess_v5/README.md>)。之后静态核对了 [tasks.py](<../harness/blindchess_v5/tasks.py>)、[cooperation.py](<../harness/blindchess_v5/cooperation.py>)、[r3 数据审计](<../datasets/v5/effective48_r3/audit.json>)、[开发验收](<../results/v5/revision_20261201/verification.json>) 和 [无棋运输审计](<../results/v5/transport_smoke_20261201/audit.json>)。本报告没有重新执行这些检查，以下数字均为仓库既有记录。

| 证据层级 | 当前可以写出的事实 | 仍不能据此写出的结论 |
|---|---|---|
| 代码与协议 | v5 实现逐轮状态/提案任务、摘要重置、独立接收者交接、正确记忆诊断、分布证据路由；协作事实通过与有据通过分开评分 | 这些机制必然提高区分度、足以独立测量记忆/规划/协作 |
| 离线开发核验 | `effective-load-dev-3` 有 48 个诊断实例、两个程序化来源；记录 12 组四世界与 60 次逐位干预核查 | 48 个独立母题，或 L1–L4 已经得到经验难度校准 |
| v4 真实开发观察 | 34 个逻辑 episode 中状态与摘要终答 6/6、逐轮探针 282/282；规划 full 严格 2/4、gold 4/4；这些均限于当次配置 | 新 v5 更难、存在跨模型稳定排名、四个原生系统已完成等资源比较 |
| v5 真实运输 | 无棋联调成功 7 项，另有 1 次调试生成；合计 8 次生成、棋题 0 道，审计工具调用 0 | v5 棋题有效、长上下文可靠，或已有操作系统级权限隔离证明 |

新 48 例不包含新增长期规划任务。旧 150 例是开发实例与 24 个来源分组，不能与新 48 例直接相加后当作 198 个独立样本。初始状态与完整正式历史通常确定真实棋局；“不可见当前棋盘”应写为观察协议，不能自动称为环境本身存在不可消除的不确定性。分片信息、重置与通信限制另行定义信息可得性。

## 2. 首先消歧：ChessArena 与 ChessBench

“四种模式”的明确对应是 Jincheng Liu 等人的 **ChessArena: A Chess Testbed for Evaluating Strategic Reasoning Capabilities of Large Language Models**，arXiv:2509.24239，首发 2025-09-29，本次核对 v4 为 2026-04-23。四模式分别为 Bullet（给棋盘、限制输出推理）、Blitz（给棋盘、可输出推理）、Standard（给棋盘、要求推理）与 Blindfold（双边走子作为多轮历史、内部重建棋盘）。这不是单纯四档棋钟时间。其附录 E.5 还有 100 个样本的棋盘重建实验；同时区分提供/不提供合法走法。因此不能说它只测单步、只看胜负，或不测记忆。[论文 §3.2 / 附录 E.5](https://arxiv.org/html/2509.24239v4)

论文 v4 和官方 README 指向 [XiaoFaJiang/ChessArena](https://github.com/XiaoFaJiang/ChessArena)；README 安装段仍保留 `NEU-CS/ChessArena` 旧地址。本次读取 README 的 blob SHA 为 `7b0a310b025c9f16a39079b39dc624a682c19e75`。公开文档宜同时写论文标识与当前作者仓库，避免混入同名网页项目；本轮未核验旧地址迁移历史。

**ChessBench 不是唯一名称。** 学术对照首先指 Ruoss 等人的 2024 年 ChessBench / `google-deepmind/searchless_chess`，是含 Stockfish 标注的大规模训练与测试资源。[原论文](https://arxiv.org/abs/2402.04494)、[作者仓库](https://github.com/google-deepmind/searchless_chess)。检索还发现独立社区网站 [chessbench.org](https://chessbench.org/methodology)，其当前协议给模型棋盘和合法走法；另有 [chess-bench.com](https://www.chess-bench.com/methodology) 的 Lichess 棋题项目。本报告不合并它们的作者、数据或成绩，亦不将社区站点当作 DeepMind 论文的后续版本。同名站点首次发布日期和实现未逐一审计。

## 3. 14 组优先相关工作

所有来源均于 2026-12-02 核对；论文日期来自原始 arXiv 记录，代码项目按作者文档标示日期。表中“未展示”仅表示本轮检查的论文/文档没有定位到对应协议，不能推导整个项目绝无该能力。数量用于解释设置，不能当作与本项目等价的样本量。

| 工作、日期及主来源 | 已核实设置 | 与 BlindChess 的重叠、可检验区别 |
|---|---|---|
| 1. **ChessArena**，2025-09-29；v4 2026-04-23。[原文](https://arxiv.org/html/2509.24239v4) | 四模式、模型对弈与细粒度诊断，包括盲棋重建。当前作者仓库也发布相关评估代码。 | 盲棋、多轮历史、合法性和状态重建均已覆盖。候选区别是同终点历史反事实、重置/交接干预、预提交条件计划及分布证据；这些需逐项实证，不宜笼统说“我们测 agent，它只测 LLM”。 |
| 2. **Chess as a Testbed for Language Model State Tracking**，2021-02-26；AAAI 2022 扩展版 v2 2022-05-13。[原文](https://arxiv.org/abs/2102.13249) | 从棋步训练语言模型，测试棋子追踪与合法动作；考察完整历史访问及受限注意。 | “棋类有确定真值”“只读走子追踪状态”“历史访问影响表现”不是新问题。本项目以完整系统的会话、笔记和协作为干预单位，而非主要训练架构；这属于研究单位差异，尚非效度证明。 |
| 3. **ChessBench / Amortized Planning with Large-Scale Transformers**，2024-02-07；v2 2024-10-21。[原文](https://arxiv.org/abs/2402.04494)、[仓库](https://github.com/google-deepmind/searchless_chess) | 1,000 万盘棋、150 亿带合法走法/价值标注的数据点；研究监督学习蒸馏搜索与无显式搜索棋策。 | 同样使用棋类研究规划。主要输入与目标是局面价值/动作预测，不能直接充当本项目交接或历史依赖对照；其棋力/当前状态能力控制的思路值得采用。大数据点数不等于交互 episode 数。 |
| 4. **Chess-World-Model**，2026-05-28；v2 2026-10-31。[原文](https://arxiv.org/html/2605.30100v2) | 1,000 万真实棋局；每个前缀预测 75 个状态标签，含占位、行棋方、易位权、吃过路兵与计数器；另有随机合法轨迹及长度匹配测试。明确不编码重复局面裁决所需历史。 | “精确全状态”“历史权利字段”“逐轮全状态指标”已经重叠。本项目的提案生命周期、摘要重启与角色证据可构成区别。不能把本项目棋子布局不变而历史权利变化，简单当作首次提出历史状态。 |
| 5. **Chessmark**，社区代码项目；压缩 ADR 日期 2026-08-27。[项目](https://github.com/ahmedsaed/chessmark)、[压缩 ADR](https://github.com/ahmedsaed/chessmark/blob/main/docs/adr/0018-context-compaction.md) | 作者称其为长时程 agent benchmark，记录合法性、成本与轨迹；接近窗口上限时由同一模型总结旧历史。模型可重新查询 `get_board_state` / `get_legal_moves`。 | 采用棋类 agent harness、持久轨迹与自动摘要都已有代码先例。本项目常规条件不给裁判真值恢复，是相对此项目的明确区别；但下项 XiangqiBench 已有受限观察，所以这一点不能推广成领域首次。ADR 是设计证据，本轮未复现实装。 |
| 6. **XiangqiBench**，2026-10-01，v1。[原文](https://arxiv.org/html/2610.02425v1) | 119 个残局、12 个模型、两观察设置、每个模型–题目–设置保留 3 条已评分轨迹，共 8,568 条；面对引擎执行至结果。Restricted 初始给棋盘/FEN，后续反馈动作、吃子、将军与子力信息；禁棋盘、合法步和模拟查询，历史查询仍可用。 | 已分开首着正确与闭环达成，并研究受限观察、重复可靠性。本项目不能主张首次将规划落到行动或首次取消状态刷新。候选区别为事前防守应对表、分支兑现/修订、历史反事实及跨角色证据归因。当前本项目规划较短，不能凭长事件史称长期规划。 |
| 7. **AgentBench**，2023-08-07；v3 2025-10-04。[原文](https://arxiv.org/abs/2308.03688) | 八类交互环境，评估 LLM 作为 agent 的推理和决策，分析长期推理、决策与指令失败。 | “测完整 agent”“多轮决策”都已有体系。BlindChess 的价值应是精确规则下的可控诊断，不能由棋类成绩推断普遍工作任务胜任度。 |
| 8. **SWE-bench / Verified**，原论文 2023-10-10，v3 2024-11-11；Verified 2024-08-13。[原文](https://arxiv.org/abs/2310.06770)、[Verified 官方说明](https://openai.com/index/introducing-swe-bench-verified/) | 原集 2,294 个真实 GitHub 问题；给仓库和问题，检验修复。Verified 为人工筛查的 500 个实例。 | 可执行判定、任务质量审核与可重跑环境不是本项目独有。区别是受限文字状态与棋规真值；代价是较低现实任务覆盖。需要发布题面充分性、全部可接受答案与评分器边界。 |
| 9. **WebArena**，2023-07-25；v4 2024-04-16。[原文](https://arxiv.org/html/2307.13854v4) | 241 个模板、812 个实例，独立可重置网站环境；以任务执行是否实际达成目标评分。 | 模板与实例分开、程序判定任务结果、长程交互已有先例。BlindChess 可在同一规则动力学下控制信息缺口，减少网页环境混杂；需要证明该控制给出有用诊断，而非仅缩小任务域。 |
| 10. **GAIA**，2023-11-21。[原文](https://arxiv.org/abs/2311.12983) | 466 个真实世界问题，涉及多模态、浏览和工具使用；以可验证回答为目标，部分答案保留用于榜单。 | 作为完整助理能力基准的参照，覆盖面更广。BlindChess 禁代码与检索，结论必须限定到该赛道；可验证答案不等于对全过程规划机制的独立测量。 |
| 11. **τ-bench / τ²-bench**，分别 2024-06-17 / 2025-06-09。[τ 原文](https://arxiv.org/abs/2406.12045)、[τ² 原文](https://arxiv.org/abs/2506.07982) | τ 以领域政策、API 和模拟用户交互，核对终点数据库，并用 pass^k 评重复可靠性。τ² 增加双方能改变共享环境的双控制设置及推理/通信消融。 | 终点真值、可靠性、沟通与推理分离已有先例。BlindChess 的角色分片与权威登记是具体控制变量，但“新增协作/通信指标”本身不足。禁通信在信息不足时的失败不能当作多 agent 优势。 |
| 12. **MemoryAgentBench**，2025-07-07；v4 2026-06-28，作者仓库标为 ICLR 2026。[原文](https://arxiv.org/abs/2507.05257)、[仓库](https://github.com/HUST-AI-HYZ/MemoryAgentBench) | 将长上下文资料分块形成增量多轮输入，比较上下文、RAG 与外部记忆系统；涵盖准确检索、测试时学习、长程理解及信息更新/冲突处理。 | 不能把“从静态长文本改为逐轮注入”当作新贡献。本项目增加严格事件语义与后续合法行动诊断。元数据有细节不一致：arXiv 摘要称 selective forgetting，当前 README 第四类称 Conflict Resolution；引用时应给版本，不擅自统一命名。 |
| 13. **LongMemEval / LongMemEval-V2**，2024-10-14（v2 2025-03-04）/ 2026-05-12。[原版](https://arxiv.org/abs/2410.10813)、[V2](https://arxiv.org/abs/2605.12493)、[V2 作者仓库](https://github.com/xiaowu0162/LongMemEval-V2) | 原版 500 题，测试多会话、时间、更新、弃答等记忆能力。V2 为环境经验：451 题，含动态状态追踪、工作流与前提意识；系统从历史轨迹返回紧凑证据作答。 | 原版不只是“找一句话”；V2 更直接覆盖环境状态与证据压缩。本项目区别在可执行棋规状态及真实后续动作/来源链；“动态状态”和“正确引用”这些术语单独都不能确立首创。 |
| 14. **MemoryArena**，2026-02-18；v2 2026-09-17，原记录标注 ICML 2026。[原文](https://arxiv.org/abs/2602.16313)、[项目](https://memoryarena.github.io/)、[仓库](https://github.com/ZexueHe/MemoryArena) | 将记忆与环境行动结合于相互依赖的多会话子任务，包含网页导航、偏好规划、渐进搜索与形式推理。 | 直接反驳“已有记忆 benchmark 都仅测回忆、不测后续行动”的说法。BlindChess 应强调特定状态/信息干预的可识别性；跨会话记忆支持行动这一大方向已存在。 |

Chessmark ADR 本次通过 GitHub 文件接口重新读取，blob SHA 仍为 `c1fd286f7bb8fb7bdac0b5c009ac096c40968549`。MemoryAgentBench README SHA 为 `b09a77858a47fd50869f78052f377be91c1f7264`；LongMemEval-V2 README SHA 为 `b300e054d28dc456797dc975e114843aa055ad61`。这些是文档快照定位，不代表审计过对应仓库运行时。

**XiangqiBench 二次核对记录（2026-12-02）：** [版本化摘要页](https://arxiv.org/abs/2610.02425v1) 的作者栏显示 Yekun Chai、Qiwei Peng、Haoyi Xiong；[HTML 正文页首](https://arxiv.org/html/2610.02425v1) 只显示 Haoyi Xiong。本轮无法解释两处元数据不一致，书目改用标题与 arXiv 标识，避免替来源作作者推断。摘要与正文都支持 119/12/8,568；正文附录 A.4 明确 8,568 是保留的已评分轨迹，不能等同全部尝试数。表 1 和附录 A.3 支持上述工具限制；Restricted 同时改变提示，附录 E 专门做了拆分消融，因此不能把设置分差归因于单一状态刷新变量。附录 A.5 还披露采集时将军字段错误，故“收到将军反馈”不代表该反馈正确。[正文及附录](https://arxiv.org/html/2610.02425v1)

## 4. 候选 contribution 的独立质疑

| 候选表述与状态 | 有支持的具体内容 | 最强替代解释或反例 | 达到研究结论所缺的证据 |
|---|---|---|---|
| **C1 历史依赖的状态诊断协议**；`mixed` | 四世界保留后缀/最终占位，改变早期历史事实；v5 逐位依赖核验；摘要和交接条件可复用同一任务。 | 只是容易程序回放的有限状态机，或提示/格式难度；长文本可能并不增加必要记忆。 | 多来源独立母题；同底座 full/充分短历史/紧凑自记忆/重置/正确记忆的匹配比较；证明差异超出当前棋力和读取能力。程序回放可作为裁判/开发上界，若开放参评工具须另立赛道。 |
| **C2 事前条件计划—实际执行—修订的联合评分**；`support-located`（实现与个案），科学增益仍 `mixed` | v4 已分开严格计划与实际执行，已有计划承诺错误、续行修正的真实观察。 | XiangqiBench 已有闭环执行差异；严格承诺计分可能惩罚有益修正，结果只是接口遵守差异。 | 对可接受替代路线与修订给予独立评价；在相同首着质量下检验事前应对是否预测后续成功；更深规划与独立来源、重复结果。当前不能称长期规划已测好。 |
| **C3 权威来源冲突下的有据协作**；`mixed` | v5 档案候选相同而登记信息不同；可自主选择联系/复核/一次交接；事实正确与引用完整分列。 | 协作优势由信息可得性造成，或仅是查找固定登记员；引用可能是格式任务，并非真正依赖证据。 | 相同总信息、相同底座与总预算的集中单 agent、多次复核单 agent、固定路由、自主路由；角色映射与任务来源变化；缺失/错置证据干预对事实及引用的联动影响。禁通信只作信息不足诊断。 |
| **C4 可核验运输与实验溯源资产**；实现支持，效度 `not-established` | 公开包字节传输、回显核对、原始回答/用量与配置指纹、失败隔离已有实现；真实无棋联调可复核。 | 属于必要实验工程，工具限制未有 OS 级证明，无法单独解决题目效度和样本独立性。 | 可供外部使用的冻结依赖、可重跑说明、数据许可/泄漏边界、独立复评；真实棋题链路及跨后端复现须在获得后续授权时验证。 |

本次独立重构后，最值得保留的窄问题是：**在规则动力学不变、最终棋子占位相同的条件下，历史权利、有效提案与来源权威的丢失，是否导致可重复的状态错误或行动错误；哪些系统策略能在匹配资源下避免它？** 这是研究假设，不是已证实结果；它比“综合测 context/planning/orchestration”更易被反驳和检验。

建议公开首页使用可事实核对的定位：

> BlindChess 是一个开发中的文字盲棋 agent 诊断套件，用可执行棋规、历史反事实、条件计划和分布证据任务，研究受限工具协议下的状态维护与后续行动可靠性。当前发布代码、开发实例、既有先导轨迹和审计材料；正式独立测试集、经验难度校准及等资源跨系统结论尚未完成。

## 5. 对当前研究主张的具体限制

- **不要把 L1–L4 叫已校准难度。** v4 高难代表题的 Context 已饱和；v5 新题只有依赖与容量核验，尚无模型难度证据。应叫结构层级，并分别列事件数、并行局数、关键依赖距与实际输入 token。
- **不要把事件数当规划长度。** 702 是某些 v5 任务的源事件数量，协作中也不是协调者实际对话轮数。v5 没有新增长期规划任务。
- **不要把 gold 条件分差自动解释为纯记忆因果效应。** 真值输入同时改变长度、表达与推理负担。packed/stream 也改变调用次数、探针和自身历史；gold_memory 与模型笔记未长度匹配。
- **不要用空格微平均或混合总通过率替代能力说明。** 64 格终答有大量空格，应报告占据格、整局状态和关键历史字段；不同领域严格通过定义不同。
- **不要据两来源、少量代表题推断框架排名。** 开发选题、反复观察与模板复用需要登记；真实样本以来源/母题聚类，不能把分支、世界与重复当独立题。
- **当前赛道的工具禁令是解释边界。** 规则回放很容易程序化，受限文字推理结果不能推广为允许代码、检索和外部状态存储的一切 agent 的上限。
- **通信收益要匹配可得信息和资源。** 更多角色拥有额外信息与更多模型调用时，分差不能单独归因于编排。每轮四阶段 reference 的内部调用也必须计入。
- **发布的开发题不再是可信隐蔽测试集。** 可保留开发诊断用途；未来独立保留集需另行冻结来源与暴露记录。此项是研究完整性要求，不要求现在新增棋题或执行实验。

## 6. 方法溯源核对

这次独立审查按 `scientific-brainstorming` 技能第 7 步进行，具体指令为 “Assign a reviewer who did not originate each shortlisted idea.” 第 8 步同时明确有限检索中的缺席不能确立新颖性。本报告采用反例、替代解释与证据缺口检查；没有把多 agent 审查当作独立人类同行评审。

已直接核对 [Scientific Agent Skills 原始记录](https://arxiv.org/abs/2609.00065)：

- 标题：*Scientific Agent Skills: A Library of Procedural Knowledge for Research Agents*。
- 作者：Timothy Kassis、Vinayak Agarwal、Yuhuan He、Darshil Patel、Aubrey M. Brueckner。
- v1：2026-08-30；截至检索时当前版本 v2：2026-09-02。标识为 `arXiv:2609.00065`，不要仅从编号月份推断首次提交日期。
- DOI：[10.48550/arXiv.2609.00065](https://doi.org/10.48550/arXiv.2609.00065)。本次未从原记录核实正式会议/期刊发表，引用为 arXiv 预印本。
- 原摘要明确没有任务级效果评测；它只能作为所用程序化研究工作流的溯源，不能支持 BlindChess 的新颖性、正确性或研究效度。

建议引用：Kassis, T., Agarwal, V., He, Y., Patel, D., & Brueckner, A. M. (2026). *Scientific Agent Skills: A Library of Procedural Knowledge for Research Agents*. arXiv:2609.00065, v2. https://doi.org/10.48550/arXiv.2609.00065。

## 7. 检索记录与边界

检索日期为 2026-12-02；主要检索词包括 `ChessArena four modes blindfold 2509.24239`、`ChessBench chess benchmark blindfold chess DeepMind`、`Blindfold Chess benchmark state tracking language models`、`MemoryAgentBench arxiv`、`LongMemEval arxiv`、`MemoryArena arxiv 2026`；既有文献则按已知 DOI/arXiv/官方仓库直接打开并核对。对比主要围绕观察、工具、交互、终点判定、记忆和协作，而非简单关键词相同。

优先采信原论文、作者仓库与作者项目页。网页搜索镜像、聚合摘要和社区讨论只用于定位，不支撑表中研究判断。ChessArena 通用摘要地址一度获取失败，后以版本化 arXiv 正文与摘要核实；Chessmark ADR 的网页抓取失败，改用 GitHub 文件接口成功核实。未对所列基准运行实验或完整阅读每个仓库；不据 README 推断代码没有缺陷。

本轮是 14 组重点工作的有边界更新，不是穷尽系统综述。2026-11-23 旧报告还列过 Gambit、Fugu、MASBench、编排成本研究、Tandem 等旁证；它们没有因未进本表而被否定，也没有在本轮全部重新核实。若把这些条目移入正式 related work，应再次核实版本、具体设置及当前链接。无法排除命名不同、未索引、未公开或检索日之后的工作；“没找到完全同构协议”不支持“无人做过”。

**下一步仅文档决定：** 将首页与 related work 收紧到上述开发诊断定位；保留待验证贡献与限制；记录新检索到的 MemoryArena、LongMemEval-V2 和 XiangqiBench Restricted 重叠。任何新增棋题或真实模型验证仍须等待用户后续明确恢复授权，本轮没有执行。

## 8. 引用清单（已核实原始来源）

1. Liu, J., et al. *ChessArena: A Chess Testbed for Evaluating Strategic Reasoning Capabilities of Large Language Models*. 2025, arXiv:2509.24239v4 (2026-04-23). [论文](https://arxiv.org/abs/2509.24239v4)；[代码](https://github.com/XiaoFaJiang/ChessArena)。
2. Toshniwal, S., Wiseman, S., Livescu, K., & Gimpel, K. *Chess as a Testbed for Language Model State Tracking*. 2021 preprint / AAAI 2022 extended version. [arXiv:2102.13249](https://arxiv.org/abs/2102.13249)。
3. Ruoss, A., et al. *Amortized Planning with Large-Scale Transformers: A Case Study on Chess*. 2024. [arXiv:2402.04494](https://arxiv.org/abs/2402.04494)。
4. Walker, B., & Lyons, T. *Chess-World-Model: A 10M-Game Benchmark for Exact State Tracking from Chess Move Sequences*. 2026. [arXiv:2605.30100](https://arxiv.org/abs/2605.30100)。
5. `ahmedsaed`（维护者账户）. *Chessmark*, repository and ADR 0018 (2026-08-27). [项目](https://github.com/ahmedsaed/chessmark)；[ADR](https://github.com/ahmedsaed/chessmark/blob/main/docs/adr/0018-context-compaction.md)。按账户/项目归属引用，不将其当作同行评审论文。
6. *Finding the Move Is Not Winning the Game: XiangqiBench for Closed-Loop Evaluation of LLM Agents*. 2026. [arXiv:2610.02425v1](https://arxiv.org/abs/2610.02425v1)。作者元数据在摘要页与 HTML 页首不一致，见上文二次核对记录；此处采用标题引用。
7. Liu, X., et al. *AgentBench: Evaluating LLMs as Agents*. 2023. [arXiv:2308.03688](https://arxiv.org/abs/2308.03688)。
8. Jimenez, C. E., et al. *SWE-bench: Can Language Models Resolve Real-World GitHub Issues?* 2023. [arXiv:2310.06770](https://arxiv.org/abs/2310.06770)。
9. OpenAI. *Introducing SWE-bench Verified*. 2024-08-13. [官方说明](https://openai.com/index/introducing-swe-bench-verified/)。
10. Zhou, S., et al. *WebArena: A Realistic Web Environment for Building Autonomous Agents*. 2023. [arXiv:2307.13854](https://arxiv.org/abs/2307.13854)。
11. Mialon, G., et al. *GAIA: a benchmark for General AI Assistants*. 2023. [arXiv:2311.12983](https://arxiv.org/abs/2311.12983)。
12. Yao, S., Shinn, N., Razavi, P., & Narasimhan, K. *τ-bench: A Benchmark for Tool-Agent-User Interaction in Real-World Domains*. 2024. [arXiv:2406.12045](https://arxiv.org/abs/2406.12045)。
13. Barres, V., Dong, H., Ray, S., Si, X., & Narasimhan, K. *τ²-Bench: Evaluating Conversational Agents in a Dual-Control Environment*. 2025. [arXiv:2506.07982](https://arxiv.org/abs/2506.07982)。
14. Hu, Y., Wang, Y., & McAuley, J. *Evaluating Memory in LLM Agents via Incremental Multi-Turn Interactions*. 2025. [arXiv:2507.05257](https://arxiv.org/abs/2507.05257)。
15. Wu, D., et al. *LongMemEval: Benchmarking Chat Assistants on Long-Term Interactive Memory*. 2024, ICLR 2025. [arXiv:2410.10813](https://arxiv.org/abs/2410.10813)。
16. Wu, D., et al. *LongMemEval-V2: Evaluating Long-Term Agent Memory Toward Experienced Colleagues*. 2026. [arXiv:2605.12493](https://arxiv.org/abs/2605.12493)。
17. He, Z., et al. *MemoryArena: Benchmarking Agent Memory in Interdependent Multi-Session Agentic Tasks*. 2026, ICML 2026. [arXiv:2602.16313](https://arxiv.org/abs/2602.16313)。
18. Kassis, T., Agarwal, V., He, Y., Patel, D., & Brueckner, A. M. *Scientific Agent Skills: A Library of Procedural Knowledge for Research Agents*. 2026, v2. [arXiv:2609.00065](https://arxiv.org/abs/2609.00065)。

更新记录：2026-12-02，独立审查完成；补充名称消歧、14 组重点来源、方法引用元数据和贡献反证条件。未改动原始实验、题库或既有研究记录。计划状态及公开发布文案由主任务依据本审查统一更新。

二次更新：2026-12-02，按主任务复核 XiangqiBench 摘要与正文作者冲突；书目改为标题引用，补全轨迹筛选口径和 Restricted 的反馈/提示混杂说明。仅修改本报告，未运行任何棋题或参评模型。
