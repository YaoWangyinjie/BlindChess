> 历史记录的公开副本；当时的路径、默认配置和结论不代表当前入口。请先读根目录 guide.md。机器路径与运行标识已去标识化。

# v4 公开题面与干净上下文接入

本文件面向控制端，参评者只接收逐轮公开消息。沿用v3的49道开发题及真值；新协议、源代码指纹和新结果独立保存，v3历史结果保持原样。

## 本轮修正

- 明确棋子代码大小写、完整有子格列表、未列格为空、标准开局、正式落子后的行棋方，以及自己的合法提交何时生效。
- 普通规划与给定计划诊断不再要求先写笔记；只有summary/handoff记忆条件保留笔记任务。独立报告格式、合法行动、目标达成、条件表和履约，严格总分定义保留。
- 本地模型入口使用2048输出token，原有192调用额度可通过`--max-calls`明确覆盖。对固定状态调度，若最少内部调用也超过额度，在调用模型前拒绝该配置。规划的最大调用估计单独报告。
- 外部参评采用逐轮relay，白名单只包含当前公开消息、当前Schema和不透明标识。题目来源、隐藏线路、未来事件、答案、评分与运行清单保存在控制端。

终局`replies=[]`、棋规错误和记忆遗漏仍参与评分；没有按实测答案改写题目或修正候选回答。各项修正一起组成v4，不能用本轮结果单独估计某一项修正的作用。

## 已完成的干净Codex诊断

用户选定上轮五道代表题。使用9个不继承本对话历史的参评实例，产生37份真实逐轮回答。两个连续状态题、两个自摘要重启题和一个分支规划题均结束，严格通过4/5。规划首着与两条实际续着均达到目标，但最初有一条条件应对写错，实际执行时更换了该应对，因而条件计划与履约未通过。

每道题独立上下文，摘要后只给新实例实际笔记和后缀。两个规划分支各自新开实例，只重放分叉前公开消息及既有正式回答。该重放不等价于复制隐藏思考状态。初始两个参评实例的中文操作前缀作了同义精简，英文规则和题面按控制包转发；完整实际转发记录在本次对话的协作调用中。

参评指令禁止所有工具、文件及其它对话访问，但协作工具没有撤销文件访问能力的参数，也未向控制端暴露完整候选工具调用日志。本轮记录上下文隔离与禁工具协议，不声称操作系统级隔离或已独立验证零工具调用。实际底座版本、推理token和供应商输出上限无法从协作接口完整取得，因此与此前Qwen实验不作等资源或修正因果比较。

[本轮协议](<../evidence/v4/clean_codex/protocol.md>) · [结果报告](<../evidence/v4/clean_codex/results.md>)

## 用户新开对话复测

已准备独立、尚未作答的`validation/manual_01`运行。用户应新开不关联本项目的空白对话，不使用当前对话的分叉，不附项目目录或报告。只把第一题首轮prompt（原档案 `blindchess_v4/validation/manual_01/participant_starters/P01.txt`，本公开快照未收录）的完整文字复制进去。参评窗口只输出JSON，将原文带回控制端，由控制端提供下一轮。摘要重启和规划分支需要再新开对话，控制端仅交付允许的内容。

`participant_starters`只有五题首轮及通用使用说明。不要把`private`或`controller_outbox`整个目录交给参评者，也不要一次发送全部后续事件。后续事件与分支依赖实际提交。

下面命令仅供控制端执行，参评窗口禁止执行。

```powershell
# 新建另一轮，指定新的输出目录，避免覆盖已有回答
& 'blindchess_pilot/.venv/Scripts/python.exe' -X utf8 -m blindchess_v4.relay init --out blindchess_v4/validation/manual_02

# 将某一轮候选JSON原文存为控制端文件，再提交。candidate-id对应实际独立对话。
& 'blindchess_pilot/.venv/Scripts/python.exe' -X utf8 -m blindchess_v4.relay submit --out blindchess_v4/validation/manual_01 --episode P01 --candidate-id manual-P01 --answer-file candidate_answer.json
& 'blindchess_pilot/.venv/Scripts/python.exe' -X utf8 -m blindchess_v4.relay show --out blindchess_v4/validation/manual_01 --episode P01

# 全部五题完成后才能释放整批报告
& 'blindchess_pilot/.venv/Scripts/python.exe' -X utf8 -m blindchess_v4.relay report --out blindchess_v4/validation/manual_01
```

relay保存每份原始回答及公开请求的SHA-256，重放时检查上下文前缀和来源代码。`fresh_context=true`必须创建新参评实例；同一连续context保持同一实例。一个实例ID跨题或跨重置复用会被拒绝。控制端重放是确定性的环境计算，没有额外参评模型调用。

## 已有agent的本地入口

bare、四阶段reference、smolagents和AutoGen使用持续适配器。每次内部生成、所有分支、摘要、复核、框架兜底均进入统一账本。2026-11-29按用户决定先完成框架与题库准备，非Qwen底座稍后选择。

```powershell
& 'blindchess_pilot/.venv/Scripts/python.exe' -X utf8 -m blindchess_v4.run --base-url http://127.0.0.1:9999/v1 --model MODEL_ID --agent reference --ids rook_return-L1-w0 plan-l3-queen-block --conditions gold --dry-run
```

实际运行需要去掉`--dry-run`并指定一个尚不存在的`--out`文件。L4最长连续状态题的四阶段reference至少需要260次内部生成，可显式设置`--max-calls 512`；token总额与每次上下文容量仍按真实请求分别检查。

本轮22项v4测试通过，涵盖公开约定、40道状态题的gold/stream、9道规划题的各条件、公开导出、重置与分支、五题relay、四种原生适配器与预算预检。脚本测试访问私有裁判真值，只用于验证控制端机制。

**2026-11-29 的框架准备**

运行入口要求显式选择模型。`--weights`接受本地GGUF的完整路径，启动已有llama.cpp；`--base-url`与`--model`接受现有loopback llama.cpp服务，服务须提供当前预算核算需要的模板分词与容量检查接口。可用`--model-revision`记录现有服务的实际模型修订。现有服务的随机种子记录为未知；自行启动GGUF采用42。远程供应商API的精确分词、费用和输出约束适配仍待模型选择。下面的端口和模型名是干跑占位值，干跑只生成配置。

```powershell
# 事实填写、状态读取、单步合法性及一步规划，共32题
& 'blindchess_pilot/.venv/Scripts/python.exe' -X utf8 -m blindchess_v4.run --suite foundations --conditions gold --agent bare --base-url http://127.0.0.1:9999/v1 --model MODEL_ID --dry-run

# 既有开发集四个联合世界，四种信息/协作条件
& 'blindchess_pilot/.venv/Scripts/python.exe' -X utf8 -m blindchess_v4.run --suite orchestration --conditions autonomous fixed centralized no_communication --agent reference --receiver smolagents --base-url http://127.0.0.1:9999/v1 --model MODEL_ID --dry-run

# 一个初始开局、三个agent，每开局三场自对弈和六场换色交叉对弈
& 'blindchess_pilot/.venv/Scripts/python.exe' -X utf8 -m blindchess_v4.arena --base-url http://127.0.0.1:9999/v1 --model MODEL_ID --dry-run
```

协作模式允许协调者选择send、review或submit。发送/复核请求可自行写子任务，最多四次往返，每条请求和回复各限4096 UTF-8字节。记录员仅收到自身事件分片与发给它的消息，私有会话持续保存。全队共用整题预算。fixed逐一询问三名记录员，centralized让协调者直接获得完整事件，no_communication只给协调者本地视图。集中和禁通信条件不产生worker调用。首次选择submit后单独收集最终答案。自主交接时点和记忆检索动作尚待扩展。

对弈双方各自持续实例和账本，当前统一底座。`--openings`接受含`id`与`moves`的JSON列表，moves为从标准初态开始的合法UCI序列。公开输入只含初态说明、正式落子和当前请求。默认上限120个新增半回合，每方最多512次内部调用。自然棋局终止、非法/格式弃权、预算耗尽、运行故障及步数截断分别记录。使用自动和棋终止，当前协议不包含主动提和、申诉和棋或认输动作。达到步数上限时结果为空，截断单列。

33项离线回归通过。本批模型生成0次，输出在[准备验证记录](<../evidence/v4/readiness_20261129/README.md>)。参评模型能否按新协议完成任务需随后实测。

**2026-11-30 的150题开发集**

`--suite expanded150`接入150个实例，含Context 56、多轮对话48、Planning 22、Orchestration 24。L1有30题，L2–L4各40题。支持`--levels`和`--domains`选题，原有四种持续agent及receiver接口均可使用。`--context-tokens`、`--output-tokens`和`--total-tokens`可显式调整长题额度。

本批新增64道历史与提案题、13道对称变换/延迟规划题及24道分布证据题，原49题保留。150实例属于24个来源分组，整体作为开发集；配对变体及不同长度版本按来源聚类。真实模型难度待校准。

运行示例、难度表、逐题目录和审计结果见[150题设计文档](<../design/150题难度梯度与评测设计_2026-11-30.md>)。37项v4回归及整题脚本验证通过，模型生成0次。

**2026-11-30 的 Harness 审查与统一报告**

66项联合离线回归通过，包含持续会话与原生SDK状态测试。协调者公开提示已补齐请求/回复各4096 UTF-8字节的规则。新增`python -m blindchess_v4.report --inputs RUN.jsonl --out REPORT.json`汇总v4运行记录，检查运行manifest及题库指纹，保留缺失任务、预算失败、未观测续行和完整配对世界分母。RUN.jsonl与REPORT.json是待替换的文件名，报告输出必须是新文件。

报告使用已有裁判评分，当前提供描述统计，因果归因、来源级置信区间及reference候选到终稿的通用复评仍待补充。下一批已准备32题基础校准、48实例核心对照、8实例给定计划与64实例协作对照，模型未选择且均未运行。详见[搭建审查与下一步](<../design/Harness与Agent搭建审查_2026-11-30.md>)。
