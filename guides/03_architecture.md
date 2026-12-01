# Harness、reference 与两个已有 agent 的实现

## 1. 数据流与职责

```mermaid
flowchart LR
  D[裁判题库 datasets] --> E[事件环境 / 分支 / 评分]
  E --> P[公开文字包 + schema]
  P --> N[原生持续 session]
  P --> T[Codex 自动运输]
  N --> A[bare / reference / smolagents / AutoGen]
  T --> C[独立 Codex 会话]
  A --> R[原始提交与调用日志]
  C --> R
  R --> E
  N --> B[episode 共享预算]
  T --> U[回执 / token 增量 / 失败隔离]
```

裁判知道答案，参评者只知道公开消息。harness 不能把 gold 状态偷偷注入普通条件，也不能替模型修正错误。参评 session 的私有记忆不等于裁判私有真值；前者由模型自己生成。

## 2. 持续会话和状态隔离

[sessions.py](../harness/blindchess_v3/sessions.py) 的 `AgentSession` 约定：`observe(messages)` 接收新增文本，`act(schema)` 提交原始文本，`reset()` 清空状态，`save_state/load_state` 序列化和恢复参评状态，`close()` 释放资源。`act` 必须保存自己生成的回答；生命周期方法不能暗中推理。

`SessionGroup` 通过 factory 建独立实例，拒绝重用活跃对象。`SessionResponder` 核对已投递前缀，只把增量交给持续实例。快照需覆盖可变记忆、团队/协作者及必要随机状态；序列化使用分离的 JSON 值以避免共享可变引用。会话事件记录 actor、session、序号、快照指纹和大小。

规划各分支从同一参评状态副本开始；父会话与兄弟分支隔离。费用 ledger 不在快照中，因此回滚分支不能回滚已经消耗的预算。外部 Codex 分支目前是新上下文重放公开前缀，不声称复制了供应商内部隐藏推理状态。

## 3. 四个具体系统

| 系统 | 持续状态 | 每次请求的流程 | 当前配置边界 |
|---|---|---|---|
| bare `TextSession` | 普通对话及待观察增量 | 一次提交 | 仍是整个 episode 持续实例 |
| reference `ReferenceSession` | 对话、note、candidate、review，workflow_version=2 | 状态记录→候选→复核→提交 | 固定四次调用；不是自主决定何时思考的最优策略 |
| `SmolSession` | SDK TaskStep/ActionStep 和私有 state | ToolCallingAgent `run(reset=False)`，最多两步骤及最终兜底 | 只开放 final_answer；不是 CodeAgent；1–3 次调用界 |
| `AutoGenSession` | 原生 analyst/captain 团队及事件循环 | analyst 分析、captain 按 schema 提交，固定两轮 | SDK 保存/恢复团队状态；不是任意动态群聊 |

具体代码在 [session_agents.py](../harness/blindchess_v3/session_agents.py)。SDK 固定为 smolagents 1.22.0、AutoGen AgentChat/Core 0.7.5。版本锁定是复现配置，不代表最新版本推荐。

reference 的 state_record/review 各返回单字符串字段，候选与终稿采用相同任务 schema，因此可研究错误→正确或正确→错误的复核效果。框架只传递/记录字符串，不调用棋规解题。当前通用候选到终稿自动复评尚未完整实现，不能直接报告“复核提升率”。

## 4. 统一模型调用与预算

[budget.py](../harness/blindchess_v2/budget.py) 的 `AuditedBackend/BudgetConfig` 负责调用前准确输入计数及最大输出预留，调用后记录使用量、停止原因、耗时。每次内部模型调用必须走注入的 backend；状态总结、复核和协作者不能绕账。

[contract.py](../harness/blindchess_v3/contract.py) 定义 schema 和明确提示，`SchemaEndpoint` 将公开格式要求传到支持结构化输出的接口。格式约束不计算真值。`LlamaInspector` 使用服务 tokenizer；通用远程服务没有兼容计数/用量能力时不能假装已经与本地接口等价。

v5 [native.py](../harness/blindchess_v5/native.py) 将新任务接入相同四系统；`preflight` 在请求前估计最低/最高调用界，`run` 显式注入 endpoint 和 ledger。它没有自动选择模型、下载权重或默认执行实验。

## 5. 自动运输的实现与实测边界

[transport.py](../harness/blindchess_v5/transport.py) 负责公开包字节、发送意图、回执及提交事务；[codex_backend.py](../harness/blindchess_v5/codex_backend.py) 使用本机 app-server JSON-RPC。持续回合共用 thread；进程重启后显式 resume；独立角色、交接和分支使用独立 context。

真实联调发现 `turn/completed` 可能只有摘要，旧解析器因此拒收首轮正确回答。现按 thread/turn/item 收集 `item/completed` 实际消息，并与结束摘要核对。发送内容与服务器 userMessage 回显不一致、工具调用、额外指令来源、压缩、错误/重试或缺失用量均隔离；未知是否发送成功时不自动重答。已保存回执可重复交付而不重复生成。

过程局部关闭 shell、exec、插件、apps、浏览器、代码宿主、技能发现等，并使用空工作目录和空环境配置；恢复元数据中的环境必须在推理前明确清除。成功批次日志 0 工具调用、0 MCP 启动，但不是 OS 级阻止读盘的证明。版本化 flags 可能随安装变化，需要新的无棋兼容性检查。

## 6. 当前实现到哪里

持续会话、独立接收者、分支状态、共享预算、reference 四阶段、两 SDK 原生记忆、对弈、主动联系/复核及 v5 一次交接均有实现。历史弱底座和外部 Codex 结果分开保留。未完成：非 Qwen 同底座原生四系统实测、通用远程后端的一致账本、任意自主记忆工具/交接时机、长期动态团队任务、跨运行后端完全一致的预算。

公开布局保留跨版本 import。数据统一从 `harness/blindchess_paths.py` 定位到 `datasets/`；资源定位模块已纳入新实验静态源码指纹。旧冻结结果的哈希仍指原目录代码，整理后的源码不能冒充原冻结快照。
