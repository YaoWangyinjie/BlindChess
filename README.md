# BlindChess

**A development benchmark for text-only agent state tracking, conditional planning and evidence-grounded orchestration.**

BlindChess 用文字盲棋研究完整 agent 在持续对话中维护状态、执行条件计划、压缩与交接记忆、组织协作者的可靠性。当前赛道禁止参评端执行代码、查询棋盘或调用棋类引擎；裁判端用程序维护真实状态和评分。

这是研究开发快照（2026-12-02），包含版本化代码、开发题库、历史结果及局限说明。**正式独立测试集、经验难度校准、等资源四系统比较尚未完成；v5 新棋题尚未实测。** 本次发布不新增棋题实验。

- **首次接手的 agent：先读 [guide.md](guide.md)**，不要直接遍历答案文件。
- 项目完整方案：[项目总报告](guides/00_project_report.md)。
- 已有结果：[实验与解释](guides/05_results.md)。
- 与 ChessArena 等工作的关系：[Related work 与新颖性审查](guides/06_related_work.md)。
- 当前任务：[进度与下一步](guides/08_roadmap.md)。

| 目录 | 内容 |
|---|---|
| `guides/` | 研究方案、协议、代码地图、结果、限制、相关工作；`history/` 保留历史记录 |
| `datasets/` | JSON/JSONL 题库、manifest、裁判侧依赖核查；包含答案信息 |
| `harness/` | v1–v5 环境、评分、预算、持续会话、reference/smolagents/AutoGen 适配和传输 |
| `configs/` | 配置示例，v5 示例尚未绑定模型或 token 总额度 |
| `results/` | 去标识化的历史结果、逐题记录和审计；并非新跑的成绩 |
| `tools/` | 发布检查；`legacy/` 是原研究脚本，路径语义见指南 |
| `release/` | 来源映射、文件指纹和发布检查记录 |

现有 v4 为 150 个开发实例、24 个来源分组；v5 为 48 个新增诊断实例、两个程序化来源家族。版本之间和世界之间有复用，不能相加成为独立样本总数。原 150 题未删除；134 题精简建议只是一份候选清单。

## 本地阅读与离线检查

需要 Python 3.11+；建议独立虚拟环境，从源码目录工作。数据位于源码仓库中；目前不支持脱离仓库的 wheel 分发。

```sh
python -m venv .venv
# 激活环境后：
python -m pip install -e ".[agents]"
python tools/check_release.py
python manage.py blindchess_v5.cli --help
python manage.py unittest blindchess_v5.test_revision.TransportTests blindchess_v5.test_revision.BackendTests -v
```

以上检查不调用模型。`manage.py` 也支持不安装 editable package、仅安装依赖后直接从源码运行。真实实验配置与权限边界见 [复现指南](guides/07_reproducibility.md)；不要把这里的源码、题库、答案或报告提供给参评 agent。

本仓库公开发布，但尚未指定代码及数据的开放许可；参见 [资产与许可说明](guides/10_release_scope.md)。研究流程使用并注明 Scientific Agent Skills 的 scientific-brainstorming 方法，不以该方法代替实证验证。
