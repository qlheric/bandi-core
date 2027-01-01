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
分支门禁 SHALL 支持读取目标项目可选的 `.bandi/verify.json` 声明式验证配置（覆盖 `build_cmd` 与 `dist_freshness`、`dep_lock_check`、`cold_browser_smoke`、`full_scale_smoke` 四类钩子），严格执行参数数组与 schema 校验（严禁宿主机 `shell=True` 执行仓库命令），并对每项钩子产出 `passed`、`failed`、`skipped_undeclared` 或 `skipped_not_executed` 四态结果。

#### Scenario: Stale dist artifact or dependency lock mismatch fails hook
- **WHEN** 项目声明了 `dist_freshness` 或 `dep_lock_check` 钩子，且构建产物早于源码修改时间或锁文件与已装依赖版本不一致
- **THEN** 分支门禁 MUST 将对应钩子标记为 `failed`、阻断门禁绿灯并输出具体差异项

#### Scenario: Undeclared optional hooks do not block small projects but are disclosed honestly
- **WHEN** 小型项目未声明 `.bandi/verify.json` 或仅声明其中部分钩子
- **THEN** 分支门禁 MUST 将未声明钩子记为 `skipped_undeclared`，不强制阻断基础单元测试，但自动将其写入回执的未覆盖维度与诚实缺口列表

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
