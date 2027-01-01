# Spec Delta

## ADDED Requirements

### Requirement: Declarative Verifier and Non-Code Eval Fidelity Mapping
系统 SHALL 为容器化分支门禁（`gate-branch`）声明式钩子与非代码试点评测结果提供确定性环境真伪映射：由服务端根据实际通过的钩子客观派生 `fidelity`（`verified_by_runner=true` 仅赋予实际通过的受验运行器结果），凡未声明、未执行或失败的 `dep_lock_check`、`cold_browser_smoke`、`full_scale_smoke`、`dist_freshness` 钩子 MUST 自动转化为明确的 `unverified_gaps` 并保持对应维度为未满足状态，绝不凭空标绿。

#### Scenario: Branch gate with only unit tests discloses missing fidelity dimensions
- **WHEN** `bandi gate-branch` 在离线容器中跑通全部单元测试，但项目未声明 `dep_lock_check`、`cold_browser_smoke` 与 `full_scale_smoke` 钩子
- **THEN** 映射生成的 `fidelity` 对象 MUST 置 `verified_by_runner=true`、`surface="unit"`、`data_scale="unknown"`、`dep_lock_verified=false`，并在 `unverified_gaps` 中显式列出未执行的验证项

#### Scenario: Passed build, dep lock, cold browser, and full scale hooks upgrade fidelity truthfully
- **WHEN** `bandi gate-branch` 实际执行并验真通过 `dep_lock_check`、`cold_browser_smoke` 与 `full_scale_smoke` 钩子回执
- **THEN** 映射生成的 `fidelity` 对象 MUST 客观置 `verified_by_runner=true`、`dep_lock_verified=true`、`surface="cold_browser"` 与 `data_scale="full_prod_mirror"`，并在项目级缺口汇总中消除对应已验缺口
