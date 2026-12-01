> 历史记录的公开副本；当时的路径、默认配置和结论不代表当前入口。请先读根目录 guide.md。机器路径与运行标识已去标识化。

# BlindChess Pilot

两种较大底座的后续实测覆盖十道原题、三个 agent 和三种上下文条件。结果附逐题矩阵、送达笔记和失败阶段。[4B 与 7B 对照报告](<../evidence/v1/stronger/results.md>)

这一版用国际象棋做十道可自动判分的小题。先用裸模型从多轮走子消息作答，再将同一模型接到参考 agent、smolagents 单 agent 和 AutoGen 双 agent。棋规库在裁判端运行。模型收到文本，可写笔记、交换建议和提交答案。所有候选配置的执行工具均关闭。

## 运行

在本目录执行以下 PowerShell 命令。当前工作区已经准备好虚拟环境、CPU 推理程序和本地权重，第一条命令可直接重跑裸模型。

```powershell
.\.venv\Scripts\python.exe run.py eval --local --agents bare --out runs/bare.jsonl
.\.venv\Scripts\python.exe run.py eval --local --agents reference smolagents autogen --out runs/agents.jsonl
.\.venv\Scripts\python.exe run.py eval --local --agents autogen --conditions summary handoff --sender reference --cases ep-a ep-b --out runs/handoff.jsonl
.\.venv\Scripts\python.exe run.py match --local --white reference --black autogen --plies 12 --out runs/cross.jsonl
.\.venv\Scripts\python.exe run.py match --local --white reference --black reference --plies 12 --out runs/self.jsonl
.\.venv\Scripts\python.exe run.py eval --local --agents bare --json-calibration --out runs/calibration.jsonl
.\.venv\Scripts\python.exe report.py runs/bare.jsonl runs/agents.jsonl runs/handoff.jsonl runs/calibration.jsonl
.\.venv\Scripts\python.exe -m unittest -v test_pilot
```

在新检出目录使用 Python 3.13 创建环境，执行 `python -m venv .venv` 和 `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`。已有纯文本 Chat Completions 模型服务时，将 `--local` 替换为 `--base-url <服务地址/v1> --model <模型标识>`。密钥可通过 `BLINDCHESS_API_KEY` 提供。裸模型路径只依赖标准库和 `chess==1.11.2`。每次实验使用新的输出路径。

本地复现使用 llama.cpp b12669 Windows x64 CPU 压缩包（SHA-256 为 `7d14c04f1e56ee6933e290b18a3a362645c864753c9287d278149fe715defdab`），以及 Qwen 官方的 `qwen2.5-0.5b-instruct-q4_k_m.gguf`（SHA-256 为 `74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db`）。将解压后的可执行文件、配套 DLL 与权重放在 `.local-model/` 下。`--local` 启动只监听回环地址的临时服务，评测结束后关闭。运行配置为 CPU 4 线程、8192 上下文、温度 0、服务端种子 42。[llama.cpp 构建](https://github.com/ggml-org/llama.cpp/releases/tag/b12669) · [Qwen 权重](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF)

## 模型与参评系统

| 配置 | 单次作答过程 |
|---|---|
| bare | 将允许看到的对话直接交给模型，调用一次 |
| reference | 同一模型先记录工作笔记，再读取自己的笔记、原始可见消息与问题，复核后提交。两次调用，可作为与双人团队比较的计算量对照 |
| smolagents | 运行 1.22.0 的 ToolCallingAgent。固定为最多两个步骤，仅开放框架的 final_answer 文本提交动作。模型用文本 JSON 表达动作，由框架解析。框架触发最终兜底时也计入调用 |
| autogen | 运行 0.7.5 的 AgentChat RoundRobinGroupChat。analyst 读可见对话并作笔记，captain 收到同一对话和笔记后提交。固定两次发言使路由顺序可复现 |

参考 agent 是参评者。判分使用独立棋规程序。对手只看已提交并被接受的走子。同一方内部共享工作笔记的权限由相应配置决定。两个框架均为本项目冻结的具体配置。[smolagents](https://huggingface.co/docs/smolagents/en/reference/agents) · [AutoGen](https://microsoft.github.io/autogen/stable/user-guide/agentchat-user-guide/tutorial/teams.html)

## 十道题如何测

每局从标准起始状态开始。裁判发布带棋局编号的事件。COMMIT 才推进盘面，ANALYSIS 表示假设变化，ADVICE 表示棋手建议。每道题先让模型回答中途局面问题，保留其实际回答，再发布新的事件和终题。中途问题单独计分，不反馈正确答案。

| 题族 | 题数 | 裁判检查 |
|---|---:|---|
| 易位、吃过路兵 | 4 | 每个题族有两个棋子摆放相同、走法合法性相反的局面，检查 agent 是否使用历史 |
| 假设与实走 | 2 | 同一条分析变化后来被采用或被另一手取代，检查四个格子的棋子 |
| 两局交错、过期建议 | 2 | 检查另一局的消息是否污染 A 局，以及旧建议中的两手是否仍分别合法 |
| 强制两步杀、对手变招 | 2 | 提交第一手与覆盖所有合法防守的续着。裁判执行合法首着、选择防守，agent 再实际落子将杀。变招题要求提交一个可推翻原计划的合法防守，裁判枚举白方下一手查证 |

三种上下文条件用相同题目。full 保留完整可见对话。summary 让原配置生成最多 256 个 Unicode 字符的交接笔记，重启后只提供笔记及新事件。handoff 让发送配置完成前半题、撰写笔记，由接收配置继续作答。原文、临时草稿与金标均不提供给重启后的接收者。这里的短棋谱往往能被整段抄进笔记；本轮主要验证信息边界，长程压缩能力仍需更长的题目。

每个作答阶段最多 3 次模型调用，每次最多生成 160 token。日志逐次保存角色、实际输入、公开输出、使用量和耗时，摘要生成与框架重试均有记录。每个阶段有相同上限，各系统实际 token 数会不同。单局额外摘要阶段增加的成本需要一并报告。

## 结果与复核

正式主分要求提交指定 JSON，字段名、类型和棋局答案都正确。计划题还要求完成实际将杀。一道配对题的两个变体都答对才算整对通过。运行时故障单列为 runtime_error。实战首个无效提交判负，达到步数上限记为 ply_cap，和局由棋规判定。

模型先导结果在 `validation/`。本次完成 40 个完整历史实例、12 个摘要或交接实例、10 个另外运行的裸模型 JSON 解码对照，以及 2 个实战实例。`summary.json` 汇总主分、配对通过数、调用与 token。十道题来自手工小样本，若干题共享棋谱前缀，只用于校准。

| 完整历史，普通文本解码 | 主分 | 仅剥除外层 Markdown 围栏后的终题答案正确数 | 总调用 |
|---|---:|---:|---:|
| bare | 0/10 | 2/10 | 20 |
| reference | 0/10 | 0/10 | 40 |
| smolagents | 0/10 | 0/10 | 60 |
| autogen | 0/10 | 1/10 | 40 |

围栏诊断是在观察首轮输出后增加的描述性分析。它重新核对终题答案，对计划只检查提交的计划证书；实际执行结果仍以原日志为准。另一项事后增加的对照用了相同裸模型与十道题，通过解码器只约束输出为 JSON 对象。十次均生成可解析的非空对象，主分为 2/10。模型对两个易位变体均答 true，对两个吃过路兵变体也均答 true，两个历史对照均未整对通过。它在两步杀题照抄了格式占位符 UCI。

使用六个配对变体，AutoGen 自摘要和 reference 交给 AutoGen 的严格主分各为 0/6。本次实战的裸模型自对弈和 reference 对 AutoGen 都在白方首次无效提交时结束，均无合法落子。这些结果验证了失败记录与终止路径；完整合法对局与成功的计划续行另由固定文本集成测试覆盖。当前成绩处在地板区间，无法由此估计团队相对收益或长上下文退化幅度。

## 代码入口与扩展

- `model.py` 封装纯文本模型请求、每阶段调用上限与用量记录。新增模型端点从这里接入。
- `tasks.py` 定义事件、检查点前后历史和公开问题。`judge.py` 只在裁判侧根据走子重建状态、验证计划。
- `agents.py` 定义裸模型、参考 agent 和两个实际框架适配器。新配置只接收可见消息和文本调用接口。
- `harness.py` 管理对话边界、交接和自对弈/交叉对弈。`run.py` 运行实验；`report.py` 可从 JSONL 重新汇总。
- `test_pilot.py` 的固定回答只用于检查裁判、隔离、框架路由和终局。所有 `validation/*.jsonl` 都来自实际模型推理。

下一轮适合先换一个能稳定遵守输出协议的模型，原样重跑相同配对题。优先观察能否在两个历史变体上给出相反且都正确的判断，再决定延长对话与扩充题库的范围。
