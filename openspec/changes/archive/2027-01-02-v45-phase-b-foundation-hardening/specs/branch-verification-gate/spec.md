## ADDED Requirements

### Requirement: Gate-Branch Evidence Recording With Mandatory Head-SHA Binding
顶层 CLI `bandi gate-branch` SHALL 支持 `--record-evidence --engagement <eid> --ac <ac_id>`，仅在门禁整体通过且所有外部受信回执均严格绑定当前不可变 40 位 `head_sha` 并核验可选原始产物 `artifact_sha256` 后，由服务端客观派生 `fidelity.verified_by_runner=true` 与 `verification_source` 落盘为 `Evidence`。

#### Scenario: Passed gate-branch with trusted full-scale and cold-browser receipts records verified evidence
- **WHEN** 操作员对通过全量镜像与清缓存冷开受信回执（含匹配 40 位 `head_sha` 与 64 位 `receipt_sha256`）的分支执行 `bandi gate-branch --receipts-dir <dir> --record-evidence --engagement <eid> --ac AC-1`
- **THEN** 系统 MUST 持久化落盘带服务端派生 `fidelity.verified_by_runner=true`、`data_scale="full_prod_mirror"`、`surface="cold_browser"` 与 `verification_source="external_probe_receipt"` 的 `Evidence`，且项目级诚实缺口汇总中对应生产维度转为已满足

#### Scenario: Missing head_sha or tampered receipt refuses evidence recording fail-closed
- **WHEN** 受信回执缺少 `head_sha`、`head_sha` 与当前提交不匹配、或 `receipt_sha256` / `artifact_sha256` 校验失败
- **THEN** `bandi gate-branch` MUST 判定对应钩子失败、返回非零退出码且绝不写入任何 `Evidence`

### Requirement: Polyglot Verifier Scaffold Lock Alignment and Safe SQLite Tmp URL
`bandi init-verifier` 生成 `.bandi/verify.json` 时 SHALL 将 `dep_lock_check` 锁文件与检测到的 `runner` 强绑定，且目标仓 `dist/` 未被 Git 跟踪时 MUST 生成受信外部 `build_dist` 回执配置；容器 `/tmp/*` 安全环境变量白名单 MUST 放行指向 `/tmp/` 且无 `..`/凭据/query 的 `sqlite:////tmp/<safe-path>` 测试连接串。

#### Scenario: Polyglot Python-and-Node repo binds Python lockfile instead of package-lock
- **WHEN** 对同时存在 `backend/pyproject.toml` 与 `frontend/package-lock.json` 且检测为 `pytest` 的混编仓执行 `bandi init-verifier`
- **THEN** 若存在 Python 锁文件 MUST 绑定 Python 锁文件，若无 Python 锁文件 MUST 不错误绑定 `frontend/package-lock.json`

#### Scenario: Safe sqlite tmp URL allowed while host sqlite URL rejected
- **WHEN** `container_tmp_env` 传入 `TEST_DATABASE_URL="sqlite:////tmp/app/test.db"` 与 `BAD_DB="sqlite:////var/lib/prod.db"`
- **THEN** 前者 MUST 通过白名单校验并透传至容器，后者 MUST 被 `unsafe_env` 拒绝

## MODIFIED Requirements

### Requirement: Declarative Project Verification Hooks Without Host Shell Injection
分支门禁 SHALL 读取 `.bandi/verify.json` 声明式验证配置（覆盖 `build_dist`、`dep_lock_check`、`cold_browser_smoke`、`full_scale_smoke`），严格执行 schema 校验（严禁宿主机 `shell=True`），输出四态结果；`build_dist` SHALL 同时支持快照内检查与外部受信构建回执；Tier-0 `DP-02-PII` / `DP-02-PATH-WARN` MUST 报告实际命中行号。

#### Scenario: Stale dist artifact or dependency lock mismatch fails hook
- **WHEN** 项目声明了 `dist_freshness` 或 `dep_lock_check` 钩子，且构建产物早于源码修改时间或锁文件与已装依赖版本不一致
- **THEN** 分支门禁 MUST 将对应钩子标记为 `failed`、阻断门禁绿灯并输出具体差异项

#### Scenario: Undeclared optional hooks do not block small projects but are disclosed honestly
- **WHEN** 小型项目未声明 `.bandi/verify.json` 或仅声明其中部分钩子
- **THEN** 分支门禁 MUST 将未声明钩子记为 `skipped_undeclared`，不强制阻断基础单元测试，但自动将其写入回执的未覆盖维度与诚实缺口列表

#### Scenario: Gitignored frontend dist passes build_dist via trusted external receipt
- **WHEN** 目标仓 `.gitignore` 排除了 `frontend/dist`，且 `.bandi/verify.json` 声明 `build_dist.receipt_path` 并在外部受信 `receipts_dir` 提供绑定当前 `head_sha`、源码树哈希与产物哈希的有效构建回执
- **THEN** `bandi gate-branch` MUST 校验源码树哈希一致性并判定 `build_dist` 为 `passed`；若修改前端源码未更新构建回执则 MUST 判定 `failed`

#### Scenario: Tier-0 PII or path finding reports exact added line number
- **WHEN** 补丁在文件第 18 行新增含邮箱或宿主机绝对路径的字面量（而前 17 行为合法代码）
- **THEN** Tier-0 静态检查输出的 `DP-02-PII` / `DP-02-PATH-WARN` 告警 `line` 字段 MUST 为 `18` 而非 `1`
