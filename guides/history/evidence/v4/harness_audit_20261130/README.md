> 历史记录的公开副本；当时的路径、默认配置和结论不代表当前入口。请先读根目录 guide.md。机器路径与运行标识已去标识化。

**2026-11-30 Harness 与 Agent 离线审查**

66 项回归全部通过，真实模型生成 0 次。覆盖 v4 环境、原生持续 agent、共享预算、分支与重置隔离、自主路由、对弈、公开 relay、150 题接线及新增报告器。测试使用脚本响应，其中部分具有裁判真值访问权，结果只证明运行机制。

- tests.txt 保留完整测试输出，运行 14.493 秒。
- audit.json 保存源码与产物指纹、验证范围和限制。
- public_starters.jsonl 保存更新后的 150 个公开首包，含协调者消息字节规则。其余内部文件不能作为参评输入。
- next_pilot_jobs.json 保存未绑定模型的四批调度，共 32、48、8、64 个 episode，当前实际运行数为 0。结构预算预检全部通过，真实 token、费用和时间待测。

测试命令如下，需从项目根目录执行。Windows 的原生 AutoGen 事件循环可能需要允许本机 socketpair 的运行环境。

```powershell
& 'blindchess_pilot/.venv/Scripts/python.exe' -X utf8 -m unittest blindchess_v4.test_protocol blindchess_v4.test_environments blindchess_v4.test_run blindchess_v4.test_arena blindchess_v4.test_orchestration blindchess_v4.test_curriculum blindchess_v4.test_relay blindchess_v4.test_report blindchess_v3.test_sessions blindchess_v3.test_session_agents blindchess_v3.test_persistent_episodes -v
```

向新目录保存完整测试日志为 tests.txt 后，可运行以下脚本重新导出清单和公开包。脚本拒绝覆盖已有产物。

```powershell
& 'blindchess_pilot/.venv/Scripts/python.exe' -X utf8 -m scripts.prepare_harness_audit --out NEW_AUDIT_DIRECTORY
```

审查结论与下一步见 [搭建审查](<../../../design/Harness与Agent搭建审查_2026-11-30.md>)。此前 expanded150_20261130 的验证、数据及公开包保留其原指纹，本次运行提示使用新指纹。
