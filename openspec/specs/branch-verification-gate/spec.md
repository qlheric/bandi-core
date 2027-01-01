# branch-verification-gate Specification

## Purpose

定义基于不可变 Commit SHA 的容器化断网非 root 分支验真门禁、`merge-base` 既有测试冻结与受控升级、声明式项目验证钩子、切服黑窗阻断及超大文件透明补丁过滤契约。

## Requirements

### Requirement: Immutable Commit SHA Containerized Offline Branch Gate
顶层 CLI `bandi gate-branch` SHALL 锁定不可变 40 位 Commit SHA（拒绝脏工作树与未锁定的可变引用），前置扫描目标仓 `.git/config` 拦截高危外部命令/过滤器 RCE，并通过只读 `git archive` 导出洁净快照，在 `--network=none --read-only --user 65534:65534 --cap-drop=ALL` 断网非 root 容器内运行项目显式声明的受白名单验证镜像与静态红线检查。

#### Scenario: Branch gate locks exact commit SHA and runs offline non-root container
- **WHEN** 操作员对洁净 Git 仓库的指定 `base_commit` 与 `head_commit` 执行 `bandi gate-branch --json`
- **THEN** 系统 MUST 记录不可变 40 位 `base_sha`、`head_sha` 与 `merge_base_sha`，通过 `git archive` 导出无 `.git` 快照并在断网非 root 只读容器内运行测试，且保持源仓库零字节改动

#### Scenario: Dirty tree or dangerous git config fails closed
- **WHEN** 目标仓库存在未提交改动（启用工作树检查时）或 `.git/config` 含有 `filter.*.smudge`、`core.fsmonitor`、`core.sshcommand` 等高危配置
- **THEN** `bandi gate-branch` MUST 在任何容器或检出动作前直接 fail-closed 拒绝并返回非零退出码

### Requirement: Merge-Base Existing Test Freeze With Controlled Additions and Reviewed Upgrades
分支门禁 SHALL 基于 `merge-base` 与 `head_sha` 差异冻结既有测试文件：允许新增独立测试文件以支持多轮 TDD，默认阻断修改、删除或重命名 `merge-base` 中已存在的测试文件以及引入测试劫持文件；仅当提供绑定精确 SHA 且满足独立复核人四眼签认的测试升级许可时方可放行既有测试修订。

#### Scenario: Adding new regression test file passes test freeze
- **WHEN** 候选提交在 `tests/` 下新增测试文件且未修改任何 `merge-base` 既有测试或劫持文件
- **THEN** 分支门禁 MUST 放行测试冻结检查并在回执中记录新增测试文件清单

#### Scenario: Modifying or deleting existing test without review approval fails closed
- **WHEN** 候选提交修改或删除 `merge-base` 已存在的测试文件，或新增 `sitecustomize.py` / `pytest.py` 等劫持文件，且无有效四眼测试升级许可
- **THEN** 分支门禁 MUST 阻断通过并返回错误码 `frozen_base_test_modified`（退出码 2）

#### Scenario: Independently reviewed test upgrade bound to exact SHAs is allowed and disclosed
- **WHEN** 调用方提供绑定当前 `merge_base_sha`、`head_sha`、`test_path` 且 `reviewer_actor != author_actor` 的有效测试升级许可文件
- **THEN** 分支门禁 MUST 仅对清单内列明的既有测试放行，并在输出回执中显式披露 `approved_test_upgrades` 供验收核查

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

### Requirement: Persistent Cutover Blackout Windows Enforcement
系统 SHALL 支持为项目维护侧挂持久化的切服黑窗配置（`cutover-windows.json`，支持周期性星期+时分窗口与绝对 ISO 时间段及明确时区），在 `bandi gate-branch` 执行切服或合并级校验且当前评估时刻落入活跃黑窗内时 fail-closed 阻断并返回退出码 2；配置损坏或时区非法时 MUST 阻断放行。

#### Scenario: Cutover action inside active blackout window is blocked
- **WHEN** 项目配置了 `Asia/Shanghai` `21:10–21:35` 跨仓快照黑窗且在 `21:20`（含 `--now` 确定性时间输入）执行 `bandi gate-branch --action cutover`
- **THEN** 系统 MUST 返回 `cutover_window_blocked`（退出码 2）并说明命中的黑窗名称与放行时间

#### Scenario: Action outside blackout window proceeds normally
- **WHEN** 同一项目在 `20:50` 执行切服门禁校验且其余检查全部通过
- **THEN** 黑窗门禁 MUST 放行并在回执中记录校验时刻与已核查黑窗数量

### Requirement: Transparent Large-File and Patch Ignore Filtering
补丁沙箱 SHALL 将敏感路径、`.bandi-patch-ignore` 规则与超过 `512 KiB` 大文件过滤职责独立封装为 `patch_filter`；当补丁编辑目标命中因超过单文件体积上限被影子树跳过的文件时，系统 MUST 返回精确错误码 `file_skipped_too_large`（包含相对路径、实际字节数、上限与忽略建议），严禁返回误导性的 `search_not_found`。

#### Scenario: Editing a file larger than 512 KiB reports file_skipped_too_large
- **WHEN** 目标工作区存在超过 `512 KiB` 的普通文本文件且补丁提案尝试对该文件执行 SEARCH/REPLACE
- **THEN** 沙箱 MUST 拒绝补丁并返回错误码 `file_skipped_too_large` 及该文件实际字节数与 `512 KiB` 上限说明，绝不返回 `search_not_found`

#### Scenario: Shadow metadata exposes skipped large files and honors safe .bandi-patch-ignore
- **WHEN** 工作区包含超大文件以及合法的 `.bandi-patch-ignore` 相对通配规则
- **THEN** 影子树克隆摘要 MUST 列出结构化 `skipped_large_files`（含 `path` 与 `size_bytes`）并按 `.bandi-patch-ignore` 跳过无关构建噪声文件，同时拒绝含 `..` 或绝对路径的非法忽略规则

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
