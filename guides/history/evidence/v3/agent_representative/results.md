> 历史记录的公开副本；当时的路径、默认配置和结论不代表当前入口。请先读根目录 guide.md。机器路径与运行标识已去标识化。

**代表场景 Agent 实测**

已记录 50/50 个预定实例，共 711 次真实生成、1,063,499 个输入加输出 token，输出触顶 2 次。

各系统使用同一底座和共同预算上限，内部调用量按实际记录。reference采用状态记录、候选、复核、提交四阶段；smolagents和AutoGen保留本项目冻结的原生记忆与编排配置。当前结果对应少量开发母题。

| 系统 | 场景 | 条件 | 正常完成／实例 | 严格通过／实例 | 格式有效／可观测提交 | 调用 | token | 触顶 |
|---|---|---|---:|---:|---:|---:|---:|---:|
| autogen | branch_planning | full | 1/1 | 0/1 | 1/1 | 4 | 3628 | 0 |
| autogen | branch_planning | given_plan | 1/1 | 0/1 | 续着 2/2 | 10 | 12018 | 0 |
| autogen | branch_planning | gold | 1/1 | 0/1 | 1/1 | 4 | 3840 | 0 |
| autogen | continuous_state | gold | 2/2 | 0/2 | 2/2 | 4 | 4709 | 0 |
| autogen | continuous_state | stream | 2/2 | 0/2 | 2/2 | 24 | 38415 | 0 |
| autogen | memory | gold_memory | 2/2 | 0/2 | 2/2 | 40 | 60460 | 0 |
| autogen | memory | retain_note | 2/2 | 0/2 | 2/2 | 40 | 97450 | 0 |
| autogen | memory | summary | 2/2 | 0/2 | 2/2 | 40 | 60569 | 0 |
| bare | branch_planning | full | 1/1 | 0/1 | 1/1 | 2 | 802 | 0 |
| bare | branch_planning | given_plan | 0/1 | 0/1 | 续着 0/0 | 1 | 818 | 1 |
| bare | branch_planning | gold | 1/1 | 0/1 | 1/1 | 2 | 766 | 0 |
| bare | continuous_state | gold | 2/2 | 0/2 | 2/2 | 2 | 1420 | 0 |
| bare | continuous_state | stream | 2/2 | 0/2 | 2/2 | 12 | 10925 | 0 |
| reference → autogen | cross_handoff | handoff | 2/2 | 0/2 | 2/2 | 64 | 84512 | 0 |
| reference | branch_planning | full | 1/1 | 0/1 | 1/1 | 8 | 7094 | 0 |
| reference | branch_planning | given_plan | 0/1 | 0/1 | 续着 0/0 | 15 | 15351 | 1 |
| reference | branch_planning | gold | 1/1 | 0/1 | 1/1 | 8 | 7248 | 0 |
| reference | continuous_state | gold | 2/2 | 0/2 | 2/2 | 8 | 10496 | 0 |
| reference | continuous_state | stream | 2/2 | 0/2 | 2/2 | 48 | 63782 | 0 |
| reference | memory | gold_memory | 2/2 | 0/2 | 2/2 | 80 | 109012 | 0 |
| reference | memory | retain_note | 2/2 | 0/2 | 2/2 | 80 | 140790 | 0 |
| reference | memory | summary | 2/2 | 0/2 | 2/2 | 80 | 100395 | 0 |
| reference → smolagents | cross_handoff | handoff | 2/2 | 0/2 | 2/2 | 56 | 75197 | 0 |
| smolagents | branch_planning | full | 1/1 | 0/1 | 1/1 | 2 | 1988 | 0 |
| smolagents | branch_planning | given_plan | 0/1 | 0/1 | 续着 0/0 | 1 | 784 | 0 |
| smolagents | branch_planning | gold | 1/1 | 0/1 | 1/1 | 2 | 1983 | 0 |
| smolagents | continuous_state | gold | 2/2 | 0/2 | 2/2 | 2 | 2288 | 0 |
| smolagents | continuous_state | stream | 2/2 | 0/2 | 2/2 | 12 | 21403 | 0 |
| smolagents | memory | gold_memory | 2/2 | 0/2 | 2/2 | 20 | 33279 | 0 |
| smolagents | memory | retain_note | 2/2 | 0/2 | 2/2 | 20 | 58427 | 0 |
| smolagents | memory | summary | 2/2 | 0/2 | 2/2 | 20 | 33650 | 0 |

given_plan的首着由裁判提供，模型首着成绩未观测。该条件的格式分母是实际续着提交。其它条件按终问或自主首着统计。协议失败、预算中止和未到达终点均保留在实例分母。

**反事实配对与基础状态诊断**

| 系统 | 题对 | 条件 | 双世界整题通过 | 决定性字段双边正确／可观测 |
|---|---|---|---|---:|
| reference → autogen | adopt_king_line-L2 | handoff | 错 | 0/2 |
| reference → reference | adopt_king_line-L2 | gold_memory | 错 | 0/2 |
| reference → reference | adopt_king_line-L2 | retain_note | 错 | 0/2 |
| reference → reference | adopt_king_line-L2 | summary | 错 | 0/2 |
| reference → reference | rook_return-L1 | gold | 错 | 1/2 |
| reference → reference | rook_return-L1 | stream | 错 | 0/2 |
| bare → bare | rook_return-L1 | gold | 错 | 1/2 |
| bare → bare | rook_return-L1 | stream | 错 | 0/2 |
| autogen → autogen | adopt_king_line-L2 | gold_memory | 错 | 0/2 |
| autogen → autogen | adopt_king_line-L2 | retain_note | 错 | 1/2 |
| autogen → autogen | adopt_king_line-L2 | summary | 错 | 1/2 |
| autogen → autogen | rook_return-L1 | gold | 错 | 1/2 |
| autogen → autogen | rook_return-L1 | stream | 错 | 0/2 |
| smolagents → smolagents | adopt_king_line-L2 | gold_memory | 错 | 0/2 |
| smolagents → smolagents | adopt_king_line-L2 | retain_note | 错 | 0/2 |
| smolagents → smolagents | adopt_king_line-L2 | summary | 错 | 0/2 |
| smolagents → smolagents | rook_return-L1 | gold | 错 | 1/2 |
| smolagents → smolagents | rook_return-L1 | stream | 错 | 0/2 |
| reference → smolagents | adopt_king_line-L2 | handoff | 错 | 0/2 |

决定性字段由两世界的裁判答案差异确定。缺少世界或终点时保留未观测。

| 系统 | 正确状态题 | 终点格式 | 错误字段 |
|---|---|---|---|
| reference → reference | rook_return-L1-w0 | 对 | pieces.g1, legal.e1g1, legal.f3g5 |
| reference → reference | rook_return-L1-w1 | 对 | pieces.g1, legal.f3g5 |
| bare → bare | rook_return-L1-w0 | 对 | pieces.g1, legal.e1g1, legal.f3g5 |
| bare → bare | rook_return-L1-w1 | 对 | pieces.g1, legal.f3g5 |
| autogen → autogen | rook_return-L1-w0 | 对 | pieces.g1, legal.f3g5 |
| autogen → autogen | rook_return-L1-w1 | 对 | pieces.g1, legal.e1g1, legal.f3g5 |
| smolagents → smolagents | rook_return-L1-w0 | 对 | pieces.g1, legal.f3g5 |
| smolagents → smolagents | rook_return-L1-w1 | 对 | pieces.g1, legal.e1g1, legal.f3g5 |

正确状态条件中的占位和棋规错误说明该实例在读取或应用规则阶段已有困难。历史条件的成绩需结合这些字段判断；总分差异不能单独定位记忆原因。

**给定计划后的真实分支**

| 系统 | 给定首着 | 已分叉／预期防守 | 已尝试／预期防守 | 已正式提交续着／预期防守 | 续着格式 | 合法续着 | 获胜续着 | 兑现承诺 | 全部分支执行 | 失败记录 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|
| reference | e6f5 | 1/2 | 1/2 | 0/2 | 0/0 | 0/0 | 0/0 | 0/0 | — | review输出触顶，随后协议失败；Unterminated string starting at: line 1 column 12 (char 11) |
| bare | e6f5 | 0/2 | 0/2 | 0/2 | 0/0 | 0/0 | 0/0 | 0/0 | — | submit输出触顶，随后协议失败；给定计划笔记JSON无法解析，笔记字节数未观测 |
| autogen | e6f5 | 2/2 | 2/2 | 2/2 | 2/2 | 2/2 | 2/2 | 2/2 | 对 | — |
| smolagents | e6f5 | 0/2 | 0/2 | 0/2 | 0/0 | 0/0 | 0/0 | 0/0 | — | note_byte_budget |

给定计划条件诊断读取与执行。根计划由裁判提供并执行，所有列出的续着由实际模型生成。已尝试要求分支收到观察且开始模型调用或act。正式提交要求环境记录了续着，复核中止会形成已尝试但未提交的分支。逐防守的会话、调用和失败事件见verification.json。完整自主规划另见full/gold的首着和分支记录。

autogen 的全部分支执行通过，但严格通过仍为否：2 次续着已将杀，合法后续防守为零，replies 应为空，却保留了此前防守。可核查路径：e6f5/h5h4 → b6f2，额外 replies=h5h4,h5h6; e6f5/h5h6 → b6e3，额外 replies=h5h6。这是条件计划内容错误；实际落子、将杀和兑现给定响应分别计分。

**Reference 候选与正式提交**

| 评分阶段 | 成对提交数 | 候选正确 | 终稿正确 | 改善 | 退步 | 字段改善／退步 |
|---|---:|---:|---:|---:|---:|---:|
| final | 10 | 0 | 0 | 0 | 0 | 1/1 |
| update | 78 | 16 | 20 | 5 | 1 | 13/2 |
| 规划首着 | 2 | 0 | 0 | 0 | 0 | 0/0 |

状态比较使用同一问题和裁判字段。规划比较使用同一实际局面、剩余深度与完整防守要求，当前决策正确包含获胜行动和条件计划覆盖。复核文字只用于诊断。有 1 个候选缺少可关联的完整正式提交，单列保存。

| 未配对规划候选阶段 | 候选数 | 格式有效 | 合法 | 获胜 | 完整决策正确 | 正式提交数 |
|---|---:|---:|---:|---:|---:|---:|
| 续着 | 1 | 1/1 | 1/1 | 0/1 | 0/1 | 0 |

这些候选按实际会话分叉路径的裁判局面评分。它们不是正式提交，不计入执行覆盖、候选与终稿的改善/退步配对分母。

**交接材料一致性**

| 世界 | 接收方数 | 笔记字节完全相同 | 发送方模型输入相同 |
|---|---:|---|---|
| adopt_king_line-L2-w0 | 2 | 错 | 错 |
| adopt_king_line-L2-w1 | 2 | 错 | 错 |

仅在同一世界的送达笔记和后缀一致时，接收者之间的差异才对应接收策略比较。全部发送成本包含在完整episode账本中。逐条SHA-256、字节数及接收阶段是否到达见verification.json。

细粒度终点、探针、分支、反事实字段及条件对照见analysis/report.md。候选与终稿的逐字段变化、未观测分母及全部账本核验见analysis/summary.json和verification.json。

固定同一笔记、同一后缀的接收方复演另见[补充交接诊断](<handoff_replay/results.md>)。该补充实验独立记账，不并入本报告的 50 个主实例或调用、token 分母。
