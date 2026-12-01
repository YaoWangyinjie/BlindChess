> 历史记录的公开副本；当时的路径、默认配置和结论不代表当前入口。请先读根目录 guide.md。机器路径与运行标识已去标识化。

# 逐轮盲棋评测

项目推进顺序、当前问题、验收条件与更新进度见 [项目计划](<../PROJECT_PLAN_20261201.md>)。

Context、Planning 和 Orchestration 已定义为13项可观察行为，各项的公开信息、agent选择、评分分母、对照与实现范围见 [能力行为与评测协议](<../design/能力行为与评测协议_v1.md>)。

持续会话入口使用 --runtime persistent。bare、reference、smolagents、AutoGen 的会话贯穿整道题。reference 工作流版本2依次生成文字状态记录、候选行动、复核和正式提交，私有状态保存 note、candidate、review。候选与终稿按同一问题评分。smolagents 保留原生 ToolCallingAgent 记忆，AutoGen 保留 analyst/captain 团队状态和固定两轮发言。摘要重启显式清空公开及私有记忆，交接只向接收者交付规定笔记和后续事件。规划对每种实际防守复制完整候选快照，全部分支共享原题预算。[接入与工作流说明](<../design/Reference与框架接入_v1.md>)

默认 --runtime legacy 对应此前每次决策重新构建框架的流程。新旧运行模式写入配置指纹。新模式结果包含 session_events，每条内部模型调用关联 session_id 和 ledger_attempt，并保存原始消息、输出、usage 和耗时。快照使用 JSON 并核对框架版本，模型后端采样状态由后端配置描述。

~~~powershell
& 'blindchess_pilot/.venv/Scripts/python.exe' -m blindchess_v3.run run --runtime persistent --model q3 --agent reference --receiver autogen --ids adopt_king_line-L2-w0 adopt_king_line-L2-w1 --conditions stream handoff --dry-run
~~~

接入自定义系统可实现 AgentSession 的 observe、act、reset、save_state、load_state、close，并由 SessionGroup 工厂注入同一题的受审计模型客户端。会话层按增量交付消息，旧前缀变化需要显式重置。自主检索、委派与选择交接时机已在行为协议定义，主动动作循环仍待后续实现。[持续会话接口](<../../../harness/blindchess_v3/sessions.py>) · [原生框架适配器](<../../../harness/blindchess_v3/session_agents.py>)

前一批持续模式接入验证通过49项回归。本地4B实测共5实例、40次生成，终答或首着格式5/5合规，严格通过0/5，1次私有复核笔记输出触顶。其中一个规划交接组合为额外检查，已单列。该批真实规划续行未观测。[历史接入验证结果](<../evidence/v3/session_smoke/results.md>)

本轮实现通过57项回归。随后使用同一本地 Qwen3-4B-Instruct-2507-Q4_K_M，完成五道代表题展开的50个主实例，共711次真实生成、1,063,499个输入加输出 token。47个实例正常完成，2个因协议错误中止，1个因规划笔记超过1024字节中止，严格通过0/50。46份可观测终答或自主首着及2份实际续着格式均有效；另3个 given_plan 实例没有正式续着，仍保留在实例分母。[冻结协议](<../evidence/v3/agent_representative/protocol.md>) · [主实验结果](<../evidence/v3/agent_representative/results.md>)

给定计划后，AutoGen 对两个合法防守均实际执行获胜续着，并兑现给定承诺。两次将杀时仍返回旧的防守应对表，导致终局要求的空 replies 未满足，承诺覆盖分和严格整题分失败。reference 在首分支复核时输出触顶，形成已尝试但未正式提交的分支；bare 的笔记解析失败，smolagents 的笔记超额。正常 full/gold 的8个自主规划实例均未选出获胜首着，8个 gold 状态实例也均未整题通过。现有证据同时暴露基础读取、棋规、条件计划更新和资源问题。

当前比较对应冻结的固定策略配置。reference 总是执行四阶段，两个框架保留上述记忆与编排，摘要和交接时点由实验规定。自主选择协作者、检索、复核与交接时机仍待实现。同一世界的两条主实验交接轨迹实际笔记不相同，不能据此单独归因接收策略差异。补充复演固定同一笔记与后续事件，4个接收实例均正常完成且终答格式有效，严格通过0/4，新增24次生成、31,987个 token。发送方成本保留在主50实例账本中，本次新增成本只计接收阶段。每配置仅运行一次，结果用于定位失败，独立于主实验统计。[同笔记复演结果](<../evidence/v3/agent_representative/handoff_replay/results.md>)

这一版把每条棋局事件放进实际对话。模型先读一轮、回答当前局的一个格子和行棋方，再接收下一轮。最终目标局在终题揭示。规划题中，参评者的首着决定对手能走哪些防守，每种实际防守从独立的对话副本继续。裁判掌握真实状态，用棋规复核回答。参评者可以写文字笔记、提出计划和交接，禁止执行代码或调用棋类工具。

## 提交接口与基础校准

同一份公开 JSON Schema 规定必填字段、布尔类型、棋子符号和 UCI 记谱语法。解码器允许所有不同起终格及各升变后缀，包括局面中不合法的着法。合法性、解的数目与获胜着法保存在私有裁判侧，只在明确标记的诊断条件中交付规定信息。原始回答直接计分，每次按实际模板预检 token、记录使用量与停止原因。棋规错误、承诺不完整或长度耗尽仍有各自的评分记录。

在原32道基础题上，两份本地 Q4_K_M 权重都完成了同提示的自由与约束解码对照。4B 格式有效从25/32到32/32，7B从27/32到32/32。整题正确数分别为10/32和7/32，两种解码方式相同。共128次真实生成。这项验证对应当前 llama.cpp 接口、题目和预算。[配对结果](<../evidence/v3/format_retest/results.md>)

## 难度与题源

正式开发梯度共49题。每一级有2道单局长度题、4对跨历史反事实题、2至3道规划题。

此外，观察到首批多字段终题出现地板效应后，增设4道独立的 L0 入门题，使用两个稀疏局面，各有两个答案相反的世界。每个在线实例先交付两轮事件，每轮询问是否轮到黑方，终题只问一个指定格是否有子。4B 的正确状态对照答对3/4，在线答对2/4，在线四次终答均为 false，两个世界均正确的题对为0/2。这个测点可以检出固定答案碰巧通过半数题的现象。[入门实验](<entry/results.md>)

| 级别 | 同终点的单局更新 | 多轮推理与上下文 | 条件规划 |
|---|---|---|---|
| L1，12题 | 4个半回合 | 1局，4–5轮。区分正式落子与讨论，或按名称采纳此前提案 | 一步杀。先读局面，再收对手的新着法 |
| L2，12题 | 8个半回合 | 1局，7–9轮。处理修订提案、错误意见和历史权利 | 两步杀。首着后只有一个合法防守，需先承诺再兑现 |
| L3，12题 | 16个半回合 | 2局，18–24轮。不同桌可用同一提案名，交接时需保留桌号和有效版本 | 两步杀。每种正确首着面对两或三个防守，中间插入另一局消息 |
| L4，13题 | 32个半回合 | 4局，44–64轮。较早的证据决定末尾目标局的答案 | 三道最短强制三步杀。分别使用后兵、双车、升变母题，覆盖五个半回合内的条件决策 |

单局长度线由两条正常开局的合法轨迹构成。同一母题的终局、查询和正确答案完全相同，改变的是从哪个正确检查点开始接收逐步更新。复合题的局数、干扰和更新量共同增加。两种设计分别支持长度对照和综合压力试验。

16对反事实中，12对最终占位相同，但易位权或过路兵资格不同。另4对以吃子升变的结果区分提案绑定。交接点后的公开消息在每对世界中完全相同。9道规划题中有2道复用原复杂开发题，两道一步杀采用已有的开局母题。49题全部属于开发用途，同源变体应成组统计。详细题源、实际棋谱及最短深度可查阅[逐轮题设计](<ladder_design.md>)、[规划题设计](<PLANNING.md>)和[私有核验清单](<../../../datasets/v3/manifest.json>)。

## 如何对照

| 比较 | 固定项与变化项 | 能解释的结果 |
|---|---|---|
| 状态题 gold、short、packed | 同一终点查询。分别供给正确当前状态、检查点加最后两条事件、全部公开历史 | gold已错时优先看状态读取与棋规。gold对而packed错提示历史处理困难 |
| packed、stream | 同一初态、同一事件顺序和终题。stream中每轮要回答当前局探针；自己的回答进入后续历史 | 衡量实际逐轮策略与一次读完之间的差异，记录额外调用成本及首次可观测错误 |
| retain_note、summary、gold_memory | 同一时间写同一额度笔记。分别保留原对话、只留自写笔记、以标准笔记重启 | 区分重置影响与笔记信息损失。标准笔记保留全部有效待定提案 |
| summary、handoff | 相同笔记和后续消息，可更换接收方适配器 | 同权重且同策略时是复现检查。不同接收策略可测给定同样材料后的解读与执行 |
| 规划 compact、full、gold | 同题及全部合法防守。compact省去背景对话，full加入背景轮，gold在决策前再给正确目标局面 | 分开观察插曲、当前状态读取、首着和条件计划。插曲也消耗调用 |
| 规划 full、summary、handoff | 首着后先承诺应对，保存笔记，然后继续完整历史、自摘要重启或交给新角色 | 分开评分首着、覆盖防守、实际将杀及兑现承诺。首着失败时，后续执行记为未观测 |
| 规划 given_plan | 保留 full 背景，裁判提供正确状态、执行已验证首着并给出全部下一层应对，模型写笔记后接收实际防守 | 单列读取与执行诊断。裁判根记录在 provided_plan，模型首着指标为 N/A，decisions 只含真实模型续着 |

例如，对话可以先让A桌讨论一个让白王出发又返回的方案，再修订同名方案，几轮后才要求采纳。另一世界只交换名称与线路的绑定。两个世界执行后白王可以站在同一格，短易位答案却不同。按事件逐轮回答、对两世界分别计分，并记“双边都对”，可以检查系统是否保留了早期提案、其有效版本和该桌的棋局权利。

以双车三步杀为例。裁判从31个合法首着中穷举验证了唯一获胜首着；首层有3种合法防守，每个防守都在独立对话中实际送达。走这个策略时最多有11次进攻决策，加上开场、笔记与背景轮，最多17次裸模型调用。自主规划条件在模型选出能强制获胜的首着后触发分支。given_plan 提供首着以单独观察后续执行，提供首着即终局的 L1 记为 diagnostic_not_applicable、零调用并排除该诊断通过率分母。

## 运行与判读

使用仓库现有 Python 环境。开发题的运行入口支持同一底座上的 bare、reference、smolagents 和 AutoGen，在 handoff 条件下可以指定接收方。legacy 中跨轮可见历史由共同的 harness 保管，框架角色在一次决策内执行；persistent 中会话同时保存 agent 私有状态。每题各角色共享总调用和 token 账本。状态交接笔记4096字节，规划笔记1024字节。

~~~powershell
& 'blindchess_pilot/.venv/Scripts/python.exe' -m blindchess_v3.run build
& 'blindchess_pilot/.venv/Scripts/python.exe' -m blindchess_v3.run run --runtime persistent --ids adopt_king_line-L2-w0 adopt_king_line-L2-w1 --conditions packed stream summary handoff --dry-run
& 'blindchess_pilot/.venv/Scripts/python.exe' -m blindchess_v3.run run --runtime persistent --model q3 --agent reference --receiver autogen --ids adopt_king_line-L2-w0 adopt_king_line-L2-w1 --conditions summary handoff --out blindchess_v3/validation/my_agent_run.jsonl
& 'blindchess_pilot/.venv/Scripts/python.exe' -m blindchess_v3.run run --runtime persistent --model q3 --agent autogen --ids plan-l3-queen-block --conditions full gold given_plan --dry-run
& 'blindchess_pilot/.venv/Scripts/python.exe' -m blindchess_v3.report blindchess_v3/validation/my_agent_run.jsonl --out blindchess_v3/validation/my_agent_analysis
~~~

历史4B逐轮先导覆盖20个预先选定的“题目×条件”实例、106次生成。20份终点或首着提交格式有效，严格成功0/20，无生成触顶。10个逐轮实例在第1轮已有可观测错误。两份gold反事实回答均正确读出易位权，却都把空g1填成白象。4个规划实例均未选出获胜首着，后续防守执行覆盖为零。该批使用同配置接手的交接结果与自摘要完全一致。这些历史结果与本轮持续会话主实验分别归档；广泛的框架性能结论仍需更多母题和可解释的能力表现。历史逐题实测（原档案 `blindchess_v3/validation/ladder_pilot/analysis/report.md`，本公开快照未收录）

两种本地权重还对10个L4上下文／对话实例做了真实分词容量核查。以紧凑正确回答回放，每模型分析506次请求。最长轨迹64轮加1次终答，最大单请求含512输出预留共11588 token，最高整题预留398316，均在配置内。框架内部生成、候选长回答和不同分词器会改变实耗。[容量核查](<../../../results/v3/capacity.json>)
