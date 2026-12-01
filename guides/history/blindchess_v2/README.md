> 历史记录的公开副本；当时的路径、默认配置和结论不代表当前入口。请先读根目录 guide.md。机器路径与运行标识已去标识化。

# BlindChess complex pilot v2

后续实验已实现正式 JSON 提交接口、真正逐轮的上下文任务和分支三步杀。新开发梯度、对照协议及实测见 [v3 实验说明](<../blindchess_v3/README.md>)。

实现日期：2026-11-25。该版本已经生成题库、接入运行器并完成程序核查。随后已完成两个本地Qwen的开发实验：40次校准、120个主实例和8次诊断，详见[实测结果](<../evidence/v2/development_qwen_20261125/results.md>)。两个底座未通过预设基础能力门槛，因此未启动本轮agent比较。原 `blindchess_pilot` 十题和历史结果保留，v2 使用独立目录和协议。

## 新的事实校准与基础诊断

新入口将能力校准改为“根据事实填指定字段”。原复制JSON的20条保留作历史接口测试，不再用其通过率证明模型具备任务基础。独立新增32题：8非棋事实映射、8单局状态读取、8单步合法性、8一步将杀。三种输出条件共享完全相同的事实和问题：简洁JSON、详细JSON、固定字段文本。原66道复杂题不变。

题库由助手构造，棋规与全部一步将杀解由python-chess校验。棋类每域均4白走4黑走；合法性题每题一真一假。公开提示没有私有FEN、答案、审计ID或题源；候选无代码、引擎和其他工具。单局已知当前状态属于诊断条件，不能计为长上下文盲棋主成绩；一步杀只测一步战术目标选择。

模型配置仍为现有两份本地Qwen Q4_K_M权重。每模型96次独立调用、8192上下文、每次512输出token、温度0、无修复。运行前逐条精确计数，并预留完整输出空间。主分、内容诊断、字段覆盖、格式、输出触顶和运行错误分别记录。[冻结协议](<../evidence/v2/foundations_qwen_20261125/protocol.md>)与[基础题库](<../../../datasets/v2/foundations/cases.jsonl>)单独归档。

```powershell
& 'blindchess_pilot/.venv/Scripts/python.exe' -m blindchess_v2.foundations build
# 在新结果目录先存放冻结的protocol.md；已有结果拒绝覆盖。
& 'blindchess_pilot/.venv/Scripts/python.exe' -m blindchess_v2.foundations run --weights Qwen3-4B-Instruct-2507-Q4_K_M.gguf --out blindchess_v2/validation/NEW_RUN/q3.jsonl
& 'blindchess_pilot/.venv/Scripts/python.exe' -m blindchess_v2.foundations run --weights Qwen2.5-7B-Instruct-Q4_K_M.gguf --out blindchess_v2/validation/NEW_RUN/q25.jsonl
& 'blindchess_pilot/.venv/Scripts/python.exe' -m blindchess_v2.analyze_foundations blindchess_v2/validation/NEW_RUN
```

复核已完成的基础实验，无模型调用：

```powershell
& 'blindchess_pilot/.venv/Scripts/python.exe' scripts/validate_foundations.py blindchess_v2/validation/foundations_qwen_20261125
```

`foundations build`只生成基础诊断子目录，发现已有题目内容变化时拒绝覆盖。模型执行前还会核对冻结提示的hash和重新渲染内容。旧复杂实验的agent进入门槛不因小题通过而改变。

两个模型已实测完192次调用，使用82932输入加输出token，无输出触顶或运行异常。事实映射明显好于棋类任务；即使状态题JSON全部有效，仍出现黑白子混淆、错误占位，合法性题也有王走入攻击格的错误。详情见[基础诊断结论](<../evidence/v2/foundations_qwen_20261125/results.md>)及完整逐题分析（原档案 `blindchess_v2/validation/foundations_qwen_20261125/analysis/report.md`，本公开快照未收录）。格式和内容问题并存，结果仅代表当前本地量化配置及直接作答条件。

## 实际题库

| 内容 | 计分实例 | 复杂性 |
|---|---:|---|
| Context | 24 | 4/8 局交错、状态更新与吃子、正式/假设分支、过期建议、1/3/5 次压缩 |
| Planning | 18 | 分支两步杀；全部正确首着和防守穷举验证，继续实际执行每个防守分支 |
| Cooperation | 24 | 分段历史合并、有限交接、两个独立信息缺口的路由；含完整四种隐藏状态组合 |
| 接口校准 | 20 | 4 个输出模板的复制实例，不计为棋力题或独立棋题 |

复杂题合计 **66 个实例、48 个来源家族、30 个数据划分组**。20 个实例用于开发、46 个保留测试。反事实、同源历史和被规划题复用的背景对局均在同一划分组；不能把 66 个实例当成 66 个独立研究样本。此划分是来源家族留出，生成模板仍然共享。

原计划的 60 个实例新增了 6 个交叉组合：如果计分集仅含白黑双方“同时保留”或“同时失去”易位权，模型可能根据一方推断另一方。现在三个路由家族各含四个完整组合，每个必要证据的反事实都对应实际计分实例。

普通长对局从标准开局生成，每局 64/96 个半回合、至少 5 次吃子。历史权利题的目标局为 14 个半回合，其余对局提供长期信息负担。这些是程序构造的合法轨迹，未声称来自人类盲棋赛事。规划题使用明确文本给出的人工构造初始布局，尚未证明能从标准开局到达；全部为分支两步杀，没有把它描述为已实现三步杀。

规划题共有 24 个正确首着、84 个防守分支、133 个正确续着。每个正确首着至少有两种防守，且不存在一个续着能够通吃全部防守；最复杂局面含 28 个合法首着、2 个正确首着，每个正确首着有 10 种防守。

可读样例见 [复杂题目样例](<../design/复杂题库_v0.2_题目样例.md>)。生成结果分别为 [私有裁判题库](<../../../datasets/v2/cases.jsonl>)、[公开题面导出](<../../../datasets/v2/public_prompts.jsonl>)、[核查清单](<../../../datasets/v2/manifest.json>)。公开导出外层的 `audit_id` 仅供查找，不发送给模型。

## 信息边界与条件

候选只能接收文本。没有代码执行、引擎、环境状态查询、外部检索工具；可维护自己生成的文本状态或 FEN。smolagents 仅开放 `final_answer` 提交动作。程序裁判计算状态、证明解集合和传递消息，计算结果不会注入主盲棋条件。

| 运行条件 | 含义 |
|---|---|
| `full` | 全部历史；状态问题之后默认继续 4 个半回合，记录合法生存能力 |
| `short` | 诊断用目标局检查点初始化，再提供最多 8 个正式半回合；规划目标局无历史更新时退化为状态初始化 |
| `gold` | 诊断用正确当前状态；与主盲棋成绩分开 |
| `summary` | 自摘要后重启；后续问题在摘要时尚未给出 |
| `handoff` | 发送者留下记忆，接收者继续；可配置不同 agent |
| `gold-memory` | 在相同检查点注入标准正确摘要，单列诊断，不计主盲棋成绩 |
| `cooperate` | 协调者自主发起文本询问，再提交；状态路由题使用分布信息，规划题使用共享信息讨论 |
| `no-communication` | 保持相同最终提交包装，关闭消息交换 |
| `team-full` | 全员可获得完整历史，保留同一通信协议 |
| `plan-retention` | 产生计划后插入其余背景对局事件，再执行不同防守 |
| `plan-handoff` | 发送者制定计划并写笔记，接收者仅凭笔记和实际防守执行 |

裸模型、reference 两次推理、smolagents、AutoGen 四个适配器均已接入。reference 是流程基线，不是知道答案的 oracle。AutoGen 固定分析员/提交者两轮；外层协调协议可再分派文本请求，所有嵌套调用共享整题账本。

当前多局维护题的最终目标局在末尾才揭示；正式终题仍只评分一局。`shadow_probe()` 可在独立副本上查询 64 格及状态字段，结果不写回主对话。协作题证明了信息合并的必要性；规划的共享信息团队条件不声称具有相同的私有信息依赖。

`full` 基线把历史事件流合并在一条用户消息中；压缩、交接、协作询问及后续执行产生实际多轮调用。当前事件表达为结构化文本，不声称已经覆盖自然聊天中全部歧义或连续逐着交互的分布。

## 预算与实测核查

[预算配置](<../../../configs/profiles_v2.json>) 默认 `complex`：每槽位 32768 token、每次最多生成 2048 token、整题最多 64 次调用、累计输入加输出 1048576 token、记忆/消息 8192 UTF-8 字节，超限最多重写一次。规划大输出条件可改为 4096 token；记忆压缩条件提供 2048/512 字节。它们是明确的初始实验上限，尚未根据模型答题表现校准成最优值。

调用前使用本机 llama.cpp 的实际聊天模板和 tokenizer 精确计数，预留完整输出空间。每次调用、摘要、重写、通信和规划分支执行均计费；使用量缺失或与预计算不一致即停止该账本，不记为零成本。不允许服务器静默滑动上下文；实际每槽位容量通过 `/props` 校验。

摘要超额不截断，重写仍超额则记 `note_budget`。标准正确摘要放不下记为诊断条件不可用，而不是模型记忆错误；标准表示放不下也不能证明不存在更紧凑表示。

最新核查在 [发布预算报告](<../../../results/v2/budget_audit_qwen3_4b_release.json>)。它测量 Qwen3-4B Q4_K_M 的裸模型初始请求；后续框架调用仍逐次核查，初始请求通过不等于整个多轮对话永不超限。旧 60 题报告保留原始语料指纹，不与 66 题混用。本轮仅在早期预算验证时做过一次非棋类 JSON 复制生成：输入预估和实际均为 29 token，输出 6 token；这不属于复杂题模型成绩。

66 题完整请求为 5848—21718 token，中位数 10924。full/short/gold 共 198 个初始请求在实际 32K 槽位下均可预留 4096 输出；按相同分词长度计算，16K 加 2048 输出预留会拒绝 22/66 个完整请求。210 个检查点的标准正确摘要为 712—2154 字节，2048 字节限额有 7 处超额，8192 全部容纳。

不同系统使用相同上限，并不保证实际计算量相同。报告实际调用量和 token 数，比较协作收益时还需匹配实际计算量；本轮不据此宣布某个框架更强。

## 评分和错误记录

状态题分别记录严格 JSON/字段/值域合规、语义正确、以及仅去除完整外层代码围栏后的内容诊断。整数 0/1 不当作布尔值，重复 JSON 键和多个对象不接受。规划接受全部正确解，检查完整防守覆盖，再在隔离副本中实际执行；各分支不共享答案。

`passed` 是所要求流程的严格最终结果，续局失败或预算中断不会保留先前状态题成功。`probe_passed`、分支覆盖数、格式有效样本数、协议失败代码、`finish_reason=length` 和使用量完整性独立保存。预算不足、消息超限与未知 usage 不归为棋力错误。

`report.py` 按语料、代码版本、模型、预算、压缩次数、发送者、划分等配置指纹分组，防止混合不兼容实验；重复实验不自动覆盖。配对诊断只给出待检查标记，不从一个总分推断“记忆错误”或“协作错误”。

## 本机使用

以下 PowerShell 命令在 `<RESEARCH_WORKSPACE>` 运行，复用现有 Python 环境和已下载权重。

生成新目录，避免覆盖冻结题库：

```powershell
& 'blindchess_pilot/.venv/Scripts/python.exe' -m blindchess_v2.build --out blindchess_v2/data_rebuilt
```

运行程序校验，包括旧十题回归；模型回答为脚本提供：

```powershell
& 'blindchess_pilot/.venv/Scripts/python.exe' scripts/validate_v2.py
```

仅检查实际 tokenizer、容量和摘要长度，不生成答案：

```powershell
& 'blindchess_pilot/.venv/Scripts/python.exe' -m blindchess_v2.audit --local --gpu --context-per-slot 32768 --slots 1 --out blindchess_v2/validation/new_budget_audit.json
```

查看下一轮安排，不推理：

```powershell
& 'blindchess_pilot/.venv/Scripts/python.exe' -m blindchess_v2.run --dry-run --split development --agents bare reference smolagents autogen --conditions gold short full
```

原复制接口测试与复杂开发集的历史运行入口如下；当前基础能力校准使用上方`foundations`入口：

```powershell
& 'blindchess_pilot/.venv/Scripts/python.exe' -m blindchess_v2.run --local --gpu --cases blindchess_v2/data/calibration.jsonl --conditions full --profile protocol_calibration --agents bare reference smolagents autogen --out blindchess_v2/validation/calibration_run.jsonl
& 'blindchess_pilot/.venv/Scripts/python.exe' -m blindchess_v2.run --local --gpu --split development --agents bare --conditions gold short full --out blindchess_v2/validation/bare_development.jsonl
```

以上为可复用的推理入口；已完成实验的精确参数和阶段范围以实测目录中的protocol.md为准。`--live-plies 0` 可单独比较终点状态题。压缩五次只选择 `--subtypes compression --compressions 5`，不满足检查点数量的组合会在启动服务前拒绝。保留测试通过 `--split holdout` 显式启用。

## 方法与边界

[最终程序核查](<../../../results/v2/test_release.json>) 记录 **57 项 v2 测试及 6 项 v1 回归测试全部通过**，包括全部 66 题的脚本 oracle 流程、规划所有防守、信息隔离、四组合覆盖、输出类型、预算中断和真实框架适配器的离线集成。原十题源文件 SHA-256 保持一致。这些通过率只评价实现正确性，不能用作模型答题成绩。

本实现使用 scientific-brainstorming 和 experimental-design 的对照、实验单位和反事实审查方法；方法引用为 Kassis, T., Agarwal, V., He, Y., Patel, D., & Brueckner, A. M. (2026), [Scientific Agent Skills: A Library of Procedural Knowledge for Research Agents](https://arxiv.org/abs/2609.00065)。原方案及文献依据见 [v0.2 设计提案](<../design/盲棋题库_v0.2_设计方案.md>)。

尚需通过真实模型开发实验确认难度分布、输出预算是否足够、哪些题存在地板效应；尚无棋类专家独立审题。当前任务以有限分支两步杀和长状态维护为主，不能声称已经测量一般长期战略棋力，也不能凭这批工程核查宣布研究新颖性或 agent 排名。
