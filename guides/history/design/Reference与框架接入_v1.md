> 历史记录的公开副本；当时的路径、默认配置和结论不代表当前入口。请先读根目录 guide.md。机器路径与运行标识已去标识化。

**Reference 与现有框架的持续接入**

本配置于2026-11-25实现。三个agent使用同一持续会话接口接收事件并提交行动，候选禁止执行代码、调用棋规库或引擎。裁判与模型客户端的记账独立于参评策略。

**Reference 工作流版本2**

每个环境请求按以下顺序执行四次模型生成，全部经过共享AuditedBackend。

| 阶段与日志角色 | 输入与输出 | 用途 |
|---|---|---|
| 文字状态记录 state_record | 允许看到的历史、上一份私有记录、当前请求；输出单字符串字段record | 更新桌号、相关棋子、行棋方、历史权利、有效提案版本和未完成计划 |
| 候选行动 candidate | 当前历史与新记录；按当前任务Schema输出候选 | 保存可独立判分的候选答案或条件计划 |
| 复核 review | 历史、记录、候选及当前问题；输出单字符串字段review | 检查棋子身份、回合、历史权利、合法性和条件应对，指出需要修正的部分 |
| 正式提交 submit | 同一历史、记录、候选与复核结果；按当前任务Schema提交 | 形成真正交给环境执行或评分的行动 |

文字状态、候选和复核都由受测模型生成。框架只负责保存、拼装消息和传递原始输出。候选与终稿采用相同Schema，因此可比较同一问题上的正确→错误、错误→正确和保持不变。复核文字本身仅作为诊断证据。

私有状态保存note、candidate和review，完整快照附workflow_version=2。旧版本只含note的快照会将原文字载入记录，其余字段初始化为空。正常逐轮处理保留状态，显式reset清空上述字段及历史。交接由题目协议决定送达内容，接收方获得规定笔记和后续事件。

目前每个环境请求均执行四阶段，包括状态探针、摘要、背景确认和规划决策。这个可复现基线的额外调用成本会完整显示在结果中。按请求类型自主跳过复核或委派属于后续策略实验。

**两个现有框架配置**

| 系统 | 持续状态与编排 | 接入边界 |
|---|---|---|
| smolagents 1.22.0 | 同一ToolCallingAgent跨轮run(reset=False)，保留原生TaskStep/ActionStep和私有state，最多两个步骤及最终兜底 | 仅开放final_answer动作；当前提交Schema包装到动作参数；快照序列化实际SDK记忆 |
| AutoGen AgentChat/Core 0.7.5 | 同一analyst/captain团队和事件循环持续运行，保留原生团队状态，每次请求固定两轮发言 | analyst分析、captain按当前Schema提交；使用SDK状态保存与恢复，显式reset清理并重建运行时 |

两个框架继续使用自己的记忆表示和发言流程。它们与四阶段reference的实际调用数可能不同。比较结果对应上述具体配置，预算上限、实际token、调用数、耗时和失败阶段均需报告。

**统一接口与计费**

AgentSession提供observe、act、reset、save_state、load_state、close。SessionResponder将任务引擎的可见历史转为增量观察，并检查已交付的前缀是否一致。SessionGroup创建独立发送者、接收者及规划分支，所有内部生成共享原episode账本。

每种实际防守在相同候选快照上开始。父会话与兄弟分支的私有状态相互独立，快照恢复不回滚费用。每次模型调用记录session_id、actor、role、输入、输出、Schema、ledger_attempt、usage、耗时和停止原因。

**代表题验证**

当前先导使用已有五道题，覆盖两世界的连续状态更新、同名提案修订后的摘要与交接，以及具有两个合法防守的两步将杀。gold提供正确当前状态以诊断读取和基础棋规；given_plan由裁判提供并执行正确首着及其应对表，使模型实际处理后续防守。该诊断的首着能力记为未观测。

运行器使用明确展开的50个job，按母题成组交错执行，协议与源代码在生成前冻结。全部原始结果、评分与预算在独立目录保存。[运行协议](<../evidence/v3/agent_representative/protocol.md>) · [精确调度器](<../../../harness/blindchess_v3/representative.py>)

57项回归通过。50个主实例共711次真实生成、1,063,499 token，47个正常完成，严格0/50。AutoGen在given_plan后对两个真实防守均走出将杀并兑现承诺，但终局仍提交旧防守表，条件计划覆盖分失败。另三个系统分别在复核、笔记解析或笔记字节限制处中止。每个阶段的格式、棋规、计划和预算单独记录。[主实测报告](<../evidence/v3/agent_representative/results.md>)

主实验为两个接收框架分别生成的发送笔记存在差异，新增固定同一笔记的4个接收阶段复演，全部正常完成、终答格式合规，严格0/4，新增24次生成、31,987 token。该事后诊断单列，发送方成本已在主实验计费。[同笔记复演](<../evidence/v3/agent_representative/handoff_replay/results.md>)

本批次只使用现有本地Qwen3-4B-Instruct-2507-Q4_K_M。正确状态条件仍有占位与合法性错误，自主规划首着全错。结果验证了运行和评分的可观察性，并为下一步基础诊断提供失败位置。自主选择协作者、分工或交接时机、跨预算比较和更强底座的验证另行推进。

一般运行入口仍支持 --runtime persistent 和 --agent reference/smolagents/autogen。--receiver指定交接接收者，given_plan可用于具有后续执行机会的规划题。历史legacy入口保留其原流程。[持续适配器](<../../../harness/blindchess_v3/session_agents.py>) · [会话协议](<../../../harness/blindchess_v3/sessions.py>) · [规划诊断](<../../../harness/blindchess_v3/plans.py>)
