## ADDED Requirements

### Requirement: No Pre-Filled Unverified Green Verdicts or Source-Repo Script Dependencies in Harness Guidance
主动式交付状态驱动器（`v2/fde/harness_driver.py`）生成的所有人类或外部 Agent 推荐命令 SHALL 严守事实与授权边界：严禁在推荐命令中预填未经实测的成功数据或人类审批结论（如 `--verdict pass`、`--samples 100 --divergences 0 --rollback-tested`、`--decision approved`），必须改为显式占位符；同时所有推荐命令 MUST 仅引用可随纯 `pip/uv` wheel 安装即用的 `bandi` 正式子命令，彻底消除对源码仓 `python scripts/fde_portal_admin.py` 的硬依赖。

#### Scenario: Review and shadow recommendations never prefill pass or approved
- **WHEN** 项目处于 `independent_review` 或 `shadow_gate_unmet` 阶段并调用 `bandi next --json`
- **THEN** 返回的 `recommended_commands` MUST 使用 `<approved|rejected>`、`<pass|fail>`、`<实测样本数>` 等显式占位符，绝不包含预填的 `--decision approved` 或 `--verdict pass`

#### Scenario: Pure wheel installed CLI executes all harness-recommended portal admin commands without scripts directory
- **WHEN** 在不含源码仓 `scripts/` 目录的独立虚拟环境中通过 wheel 安装 `bandi`，并执行 `bandi next` 推荐的发布、邀请、证据可见性与紧急变更复盘子命令
- **THEN** 所有推荐命令 MUST 以 `bandi ...` 正式子命令形式存在并可正常解析执行，不报 `scripts/fde_portal_admin.py` 文件不存在错误
