# 质量门调用口径（2026-11-20 审计后）

工具本身是只读的，但**扫错根目录会让结论失真**。以下是本仓的固定调用口径。

## 1. 边界条件门 / 危险模式门

不要直接扫仓根：`var/console/workspaces` 里是历史 job 的完整副本，`var/*.js` 是生成产物；扫进去会产生大量与当前源码无关的红。

```text
gate_edge_conditions(repoRoot="G:\Agentwork_v2\v2", strict=false)
gate_dangerous_patterns(repoRoot="G:\Agentwork_v2\v2", strict=false)
```

`tests/` 另扫；测试里的 `sk-...` 是假 token，不按真实泄漏处理。

## 2. 可观测/回滚门

必须显式指定本仓的真实产物，不能靠自动发现（自动发现曾把 `doc/code-review-8877d9c-task-061.md` 当成 runbook）：

```text
gate_observability_rollback(
  repoRoot="G:\Agentwork_v2",
  runbookPath="docs/ops-runbook.md",
  rollbackPath="scripts/rollback.ps1",
  alertPath="docs/alerts.yml"
)
```

## 3. 依赖漏洞

`dep_vuln_scan` 识别 npm/pip/go/cargo/maven 等锁文件，**不识别 `uv.lock`**；本仓扫出 0 个锁文件不是“无漏洞”，而是**未覆盖**。

当前替代：
- `tests/unit/test_lock_env.py` 只校验 `lark-oapi` 实装版本 == `uv.lock`；
- 供应链漏洞仍需外部 OSV/SCA 对 `uv.lock` 做导出后扫描，**这是已知缺口，不宣称已绿**。

## 4. 断言探针

`gate_assertion_probe` 全绿；72 条 warn 里包含刻意慢测 skip、集成测试环境 skip 和 `var/` 副本。默认套件 4 条慢测仍跳过，需 `BANDI_RUN_SLOW=1` 才跑。

## 5. 结论

门全绿 ≠ 风险已覆盖。每次报告必须同时写：
- 扫的是哪个根；
- 哪些路径被排除/副本污染；
- 哪些门是“未覆盖”而不是“通过”。
