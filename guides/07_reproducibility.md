# 安装、复现、预算与运行边界

## 1. 安装和发布检查

Python 3.11+，固定 `chess==1.11.2`。原生框架额外固定 `smolagents==1.22.0`、`autogen-agentchat==0.7.5`、`autogen-core==0.7.5`。仓库不包含虚拟环境、llama.cpp二进制或模型权重。建议 editable 源码安装；数据在仓库外于Python包的 `datasets/`，目前不支持仅安装wheel后脱离源码运行。

```sh
python -m venv .venv
# PowerShell: .venv\Scripts\Activate.ps1
# POSIX shell: source .venv/bin/activate
python -m pip install -e ".[agents]"
python tools/check_release.py
python manage.py blindchess_v4.run --help
python manage.py blindchess_v5.cli --help
python manage.py unittest blindchess_v5.test_revision.TransportTests blindchess_v5.test_revision.BackendTests -v
```

这些操作不进行模型推理。`check_release.py` 只验证代码语法、路径、数据格式/数量/哈希和本地文档链接。最后一条仅使用假服务测试运输和后端；没有运行 `TaskTests`、没有真实Codex生成，也没有模型做题。

`manage.py MODULE ...` 在本次源码目录注入 `harness/` 后运行模块；完成editable安装也可直接 `python -m MODULE ...`。legacy v1 入口已改为包导入。`tools/legacy/` 保留历史脚本供追溯，其历史文件布局和私有附件前提不满足时不能直接用于公开快照；当前入口以这里的命令为准。

## 2. 零推理准备

```sh
python manage.py blindchess_v5.cli prepare --directory runs/prepared_example --spec configs/v5_prepare.spec.json
```

此命令只冻结数据/配置/源码并生成公开首包，不请求模型。目录必须为空，不能覆盖历史运行。示例有3个job，但模型、effort、总token尚未绑定；它不是可执行正式实验配置。准备目录保存私有manifest和题目进展，不应作为参评工作目录。

当前研究所有者已暂停棋题模型实验。发布和安装检查不表示恢复实测授权。后续只有在明确恢复后，才修改新spec、设定后端及预算并走CLI `run --execute`。本次没有执行这条路径。

## 3. 原生四系统的接入

v4 `run.py` 提供命令入口，`arena.py` 提供持续对弈；`--help` 展示实际参数。v5 当前主要是 Python `native.run(case, condition, agent, receiver, endpoint, ledger)`，需显式注入模型接口和共享账本。agent/receiver值为 `bare/reference/smolagents/autogen`。

运行前核对 `native.preflight`。所有候选调用都经 `persistent_group` 创建的计账回调；内部分工、记录、复核与最终输出均计费。不要给框架一个能绕过ledger的客户端。普通状态条件不给裁判真值；gold/given_plan/gold_memory只作为标记诊断。

目前本地接口依赖 llama.cpp式tokenization/usage；远程 endpoint 的文本接口兼容并不等于准确预算兼容。通用远程后端和匹配资源实验仍待完成。不要因为存在`--base-url`就声明所有服务已实测。

## 4. 预算核算

| 预算 | 原生路径 | Codex自动运输 |
|---|---|---|
| 模型调用数 | 每个内部调用扣减；预检最低/最高界 | 请求计数，已回执不重复生成 |
| 上下文/输出token | 使用真实tokenizer预留输入与最大输出 | 尚无本项目已核实的硬输出token上限 |
| 整题token | 调用前预留、调用后记实耗 | 回合之间软停止线，最后一轮可能越线 |
| 笔记/通信 | 按任务规定UTF-8字节及轮数 | 同样由环境执行；不等同token |
| 货币费用 | 需显式价格、缓存/推理计价规则和账单 | 未取得统一价格，当前记录为unknown/null |

L4 Dialogue stream有702事件＋终答=703公开回应；reference每次4阶段，最低2,812内部调用。summary/handoff还增加笔记请求。旧192或1024额度不能直接用于这种实验。smolagents范围和协作循环有不确定实际调用量，应报告最小需求、上界和实际消耗。

价格估计需按供应商计费定义分别计算非缓存输入、缓存读取/写入、输出及其他计费项。reasoning通常是报告output的子集时不能再次相加；unknown usage不能当0。字节、可见输出token和含内部推理token不能混用。长stream反复携带历史可产生很大的累计input，即使单次窗口未满。

## 5. 冻结与失败管理

实验前固定：数据SHA、源码闭包、协议版本、母题/世界/条件/种子/重复调度、模型标识及推理档、SDK版本、tokenizer、预算、权限和停止规则。若代码改变，另建目录，不复用旧冻结配置。历史结果不会被当前版本自动重新打分替换。

实际保存：公开发送意图、服务器回显、session/turn关联、原始回答、用量、评分、状态和失败位置。错误首包、重复风险、基础设施中断和调试输出单独登记，不能悄悄删去或算成参评者零分。使用原始评分和后验诊断两列；修解析器不重写原回答。

Codex后端与某次本机schema/feature集绑定；新安装先做独立无棋兼容联调。公开的是过滤后的证据，原始服务日志没有上传。新实验的本地运行日志可能有账号信息，不能自动commit。

## 6. 隔离与可复现的实际含义

不继承开发对话、空工作目录、仅公开消息、禁工具配置、日志无工具调用分别是独立检查项。它们不能互相替代，更不自动构成操作系统读盘隔离。读过题库的开发会话不能伪装成干净参评者。

公开快照可以检查数据、阅读实现、运行离线协议回归，并查看去标识化结果。**不承诺当前代码可逐字复现历史供应商输出或用历史冻结manifest直接恢复原实验**：公开源码做过路径适配，部分私有运行附件未包含，模型别名不是不可变快照。记录这些差异比宣称完全复现更准确。
