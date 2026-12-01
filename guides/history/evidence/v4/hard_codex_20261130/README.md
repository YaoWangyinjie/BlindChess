> 历史记录的公开副本；当时的路径、默认配置和结论不代表当前入口。请先读根目录 guide.md。机器路径与运行标识已去标识化。

**隔离 Codex 分层高难代表题验证**

本目录是开发诊断实验的控制端归档，不得交给任何参评实例读取。34 个逻辑 episode、15 个实例、6 个来源组在首次提交前固定；每条件一次。任务按结构指标选择，不代表已实证校准的最难题，也不代表150题总体。

实验协议和原始题库、评分实现冻结。本批包括真实多轮连续会话、真实摘要后重启、公开前缀隔离重放的规划分支，以及由协调者真实选择记录员的文本通信。没有执行原生 reference、smolagents 或 AutoGen 的同底座对比。

- `protocol.md`：运行前固定协议。
- `spec.json`、`private/manifest.json`：任务清单和配置、源文件指纹。
- `private/H*.json`：逐次公开 packet、原始回应、实例标识、控制端送达声明、私有裁判结果。
- `receipts/`：逐次收到的原始回应收据。更早的部分回应仅在 private journal 内。
- `attempt_registry.json`、`deviations.md`：基础设施中断恢复映射与两次人工转发偏差。
- `../hard_codex_recovery_20261130/`：R005/R015 的全新整题恢复，原中断尝试保留。
- `recovered_runtime_responses/`：事后从本实验运行日志找回、未补入原中断裁判轨迹的输出。
- `design_audit.json`、`measurement_audit_notes.md`：未查看成绩时完成的题目结构审查。
- `runtime_audit_snapshot.json`：运行中的局部审计快照；不作为最终总数。
- `runtime_audit.json`：全部完成后的运行元数据审计，包括创建选项、实际输出比对、工具调用与平台 token 遥测。
- `analysis_v2.json`：最终分项分析，全部完成后经过确定性重放；初版 `analysis.json` 保留。
- `public_planning_audit_v2.json`：绑定v2分析，使用独立文字解析路径重建公开规划局面，核对私有状态、合法性和防守集合；不独立重证全部限步杀解。初版审计也保留。
- `results.md`：完成后的研究解释、逐题结果和下一步。
- `verification.json`：最终计数、28个冻结源文件核验、报表修订一致性、资源分账与主要产物指纹。

普通 relay report 会因保留的 H005/H015 中断轨迹而拒绝释放成绩。应使用下列分析入口；它要求全部34个逻辑 episode 的预定有效尝试完成，并核验恢复任务与原题/条件一致，不能用部分成功任务提前汇总。

```powershell
& 'blindchess_pilot/.venv/Scripts/python.exe' -X utf8 -m scripts.analyze_hard_codex --out blindchess_v4/validation/hard_codex_20261130
& 'blindchess_pilot/.venv/Scripts/python.exe' -X utf8 -m scripts.audit_public_planning --out blindchess_v4/validation/hard_codex_20261130
```

命令以独占方式创建文件，不会覆盖已有结果。本目录已经完成，勿直接重复这些默认输出名；分析修订使用 `--report-name analysis_v2.json`，规划审计对应 `--analysis-name analysis_v2.json --report-name public_planning_audit_v2.json`，这些文件也已存在。初版报表遗漏原中断前缀的已观察trace与协作逐字段结果，v2已修正，全部34项评分及规划决策保持一致。详见results.md。重放核验不是重新调用模型。

`scripts/audit_codex_runtime.py` 仅从本实验相关运行日志读取元数据与真实输出，不解密入站正文；其日志路径和 SHA256 保留在最终审计文件。平台工具权限未被撤销，输入全文的实际传输仍不能仅凭声明哈希得到独立证明。

后续题面、评分或传输改动应进入新版本及新实验目录。现有失败、中断、转发偏差、原始回复与配置指纹均需保留。
