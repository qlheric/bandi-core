# Design

## Context

详见 [proposal.md](./proposal.md) 的背景与动机。当前仓库状态与硬约束如下：
- 持久化状态注册表 `v2/fde/state_io.py:PERSISTENT_STATE_REGISTRY` 当前共 **59** 域（59/59 = 100% 零共享盘 HA），零新增 PG 表（统一落入 `bandi_kv_documents`）。
- 既有安全与沙箱原语可直接复用：`v2/fde/patch_docker_runner.py`（6 语言断网非 root 只读容器与镜像白名单）、`v2/fde/patch_git_apply.py`（`_SAFE_GIT_ARGS`、`_build_isolated_git_env`、`_assert_safe_repo_git_config` 防 Git RCE）、`v2/fde/security_primitives.py`（PII/路径/密钥脱敏与私网 URL 校验）、`v2/eval/runner.py`（9 类确定性断言引擎）、`v2/fde/evidence_fidelity.py`（环境真伪标签与缺口汇总）。
- 严格硬边界：
  - `v2/fde/patch_sandbox.py` 当前 648/650 行（仅余 2 行），必须通过拆出 `patch_filter.py` 降至 ≤540 行；
  - `v2/fde/ac_worker.py`（697/700 行）与 `v2/fde/worker_runtime.py`（1348/1350 行）余量极窄，仅做极薄单行委托接入 `egress_guard.enforce_egress`，所有策略判断逻辑内聚在 `v2/fde/egress_guard.py`；
  - `v2/console/fde_routes.py`（519/760 行），新增 Layer 2 路由独立落盘 `v2/console/fde_routes_layer2.py`；
  - 严守 R1/R2/R6（`scripts/verify.py --level policy` 5/5 PASS）：禁止新增含 `idempot`/`budget`/`audit` 的 Python 标识符；禁止同文件混用 `stderr` 与 `returncode`/`success=`（统一复用 `subprocess.check_output(..., stderr=subprocess.STDOUT)` + `CalledProcessError` 模式，绝不扩大 `R6_ALLOWED` 白名单）；
  - 零修改 `vendor/**`（48/48 只读契约）、零修改 `engagement.json` 7 字段与 Portal 快照 SHA-256、零增加双前端首包体积。

## Goals / Non-Goals

**Goals:**
- 以独立侧挂持久化文档 + 全出站统一守卫落地 `code_egress_policy`（默认 `strict_local_only`），并给出物理去敏的 `bandi workspace-clone`。
- 以零宿主 RCE、不可变 SHA、冻结 `merge-base` 既有测试且允许受控演进的方式落地 `bandi gate-branch`，通过可选 `.bandi/verify.json` 与 `cutover-windows.json` 把 `D-070/071/074/058` 纳入确定性门禁并自动对接 `evidence_fidelity`。
- 通过 `v2/fde/patch_filter.py` 根治 `D-035` 并为 `patch_sandbox.py` 腾出 >100 行余量。
- 彻底修复 `v2/fde/golden_eval.py` 3 处源码级漏洞，并复用 `v2/eval/runner.py` 落地 20–50 条跨行业非代码/Agent 试点黄金+红线对抗契约。

**Non-Goals:**
- 不引入任何主观 LLM Judge 充当硬门禁。
- 不实现通用跨语言 AST 并发副作用扫描器、不实现客户端异机部署打包/远程穿透（留待 Change 4）。
- 不做前端新面板或改动双前端首包（保持 `fde-ui` 与 `fde-portal` 现有 bundle 体积不动）。
- 不在 `bandi gate-branch` 中自动执行 `git merge` 或 `git push`（坚持只读验真与门禁裁决，不代执行不可逆 Git 远端动作）。

## Decisions

### 1. 独立侧挂持久化域 `egress_policy` 与 `cutover_windows`（61/61 = 100% HA）
- **决策**：新增两个独立侧挂 JSON 文档 `<eid>/egress-policy.json` 与 `<eid>/cutover-windows.json`，以 `migrated_by_registry=True` 注册进 `state_io.PERSISTENT_STATE_REGISTRY`（域 60、61）与 `repository.WIRED_HA_MODULES`。
- **理由**：与既有 `vendor_governance.py`（`operating-profile.json`）及 Change 2 `clause_registry.py` 一脉相承，100% 保护 `engagement.json` 7 字段契约与既有 Portal 快照 SHA-256；因 `migrated_by_registry=True`，`state_io`、`pg_snapshot`（File→HA 迁移与 HA→File 导出）与 HA 覆盖率报告自动全量接管，0 新增 PG 表。
- **备选方案**：写入 `operating-profile.json` 或 `engagement.json` → 拒绝（前者耦合买方供应商准入域，后者破坏精确 7 键测试与历史快照指纹）。
- **测试同步**：更新 Change 2 中硬编码 `== 59` 的 `tests/unit/test_v44_portal_ux_and_auth.py` 断言为 `>= 59`，并在 Change 3 新增测试中断言 `61/61`（100.0% HA）及 File↔SQLite-HA 往返无损。

### 2. `enforce_egress` 统一出口拦截分层与既有 L1 入站回执向后兼容
- **决策**：在 `v2/fde/egress_guard.py` 定义统一入口 `enforce_egress(data_dir, engagement_id, *, channel, target_url="", data_level="", require_local_only=False, env=None)`：
  - 受控枚举：`strict_local_only`（默认）< `sanitized_clone_allowed` < `approved_cloud_l1_only`；配置响应恒定携带 `zdr_claim_forbidden=True` 与 `retention_disclaimer`。
  - **严格只紧不松**：`data_level in ("L2", "L3")`、未知/损坏 `data_level`、已挂载插件 `requires_local_only=True`、`egress-policy.json` 损坏或 `BANDI_STRICT_CLOUD_DATA_LEVEL=local_only/deny_all` 任一成立时，生效策略强制锁死为 `strict_local_only`。
  - **通道分类裁决**：
    - 主动出站通道（`code_payload`、`external_llm`、`docling_remote`、`workspace_export`）：未显式放行时，**默认 `strict_local_only` 零例外阻断**（`docling_remote` 若目标为回环/私网地址且合法则视为本地放行，公网地址由出口策略统一裁决；`local_executor` 保持既有回环/RFC1918 SSRF 防线，`strict_local_only` 进一步拒绝任何公网域名）。
    - 入站外部回执通道（`external_cli_receipt`）：若 `egress-policy.json` 已显式配置（`configured=True`）为 `strict_local_only` 或文档损坏，**硬阻断**；若 `data_level != "L1"` 或 `requires_local_only=True` 或环境禁令开启，**硬阻断**；仅当历史 `L1` 项目尚未配置 `egress-policy.json`（`configured=False`）时按兼容模式放行入站脱敏回执并标记 `policy_mode="implicit_l1_receipt_compat"`，避免破坏 20 处既有 L1 入站回执回归单测。
- **接线点**：`dispatch_bridge.resolve_fde_dispatch`、`worker_spi.enforce_spi_data_level`、`ac_worker.dispatch_ac_run`、`worker_runtime`、`docling_bridge._try_docling_sidecar`、`workspace_clone.clone_clean_workspace` 及 `egress_guard` 公共 API（在 `ac_worker.py`/`worker_runtime.py` 中控制在 1–3 行委托，绝不触及行数红线）。

### 3. `workspace-clone` 物理剥离与 Fixtures PII 两档模式
- **决策**：新增 `v2/fde/workspace_clone.py`，复用 `patch_filter.py` 的敏感路径/后缀/符号链接/NTFS Junction 检测，并叠加专有剥离规则：
  - 始终剥离：`.git`（目录与 worktree 指针文件）、`.gitmodules`、`.git-credentials`、`.env` / `.env.*`（保留 `.env.example`/`.sample`/`.template` 但仍做密钥扫描）、私钥证书、`.aws`/`.ssh`/`.kube`/`.docker`/`.gnupg`、数据库/转储（`.db`/`.sqlite*`/`.sql`/`.sql.gz`/`.dump`/`.bak`/`.parquet`/`.rdb`）、构建/依赖缓存（`node_modules`/`.venv`/`venv`/`__pycache__`/`dist`/`build`/`.next`/`.pytest_cache`/`*.log`）。
  - Fixtures PII 处理：对命中 fixture 路径（`fixtures/`、`testdata/`、`samples/`、`mock*/`）或常见数据文本扩展名（`.csv`/`.tsv`/`.json`/`.jsonl`/`.txt`/`.md`）的文件用 `security_primitives.scrub_text_pii_and_secrets` + 身份证/银行卡/邮箱/手机号/密钥正则扫描：`redact` 模式（默认）将命中处替换为 `[REDACTED_PII]` 落盘副本；`strip` 模式整文件跳过。
  - 安全防呆：拒绝目标路径非空、拒绝目标位于源目录内、拒绝通过符号链接/Junction 越界、`clone-manifest.json` 仅记录相对路径与分类计数，绝不输出宿主机绝对路径。

### 4. `patch_filter.py` 抽离（根治 `D-035` + 给 `patch_sandbox.py` 瘦身）
- **决策**：将 `patch_sandbox.py` 中的 `_is_reparse_or_symlink`、`_is_blocked_dir_name`、`_is_sensitive_or_blocked_relpath`、`_iter_safe_shadow_source_files` 与新增的 `.bandi-patch-ignore` 规则解析及 `skipped_large_files` 记录抽离至 `v2/fde/patch_filter.py`。
- **精确诊断**：`create_clean_shadow_copy` 除保留 `skipped_large` 计数外，新增 `skipped_large_files: list[dict]`；`apply_edits_to_shadow(..., skipped_large_files=..., workspace=...)` 在找不到影子树目标文件前，先核查该路径是否属于超大被跳过文件（或源工作区实际体积 `> MAX_SINGLE_FILE_BYTES`），命中即抛出 `PatchSandboxError("file_skipped_too_large", ...)`，彻底终结误导性的 `search_not_found`。`patch_sandbox.py` 保留 100% 向后兼容重导出并瘦身至 ≤540 行。

### 5. `gate-branch` 不可变 SHA + `git archive` + `merge-base` 测试冻结 + 无注入钩子
- **决策**：新增 `v2/fde/gate_branch.py`，复用 `patch_git_apply._SAFE_GIT_ARGS`、`_build_isolated_git_env`、`_assert_safe_repo_git_config` 及 `patch_docker_runner.verify_patch_tier1_docker`：
  1. **不可变对象导出**：先校验 `.git/config` 安全、检查工作树干净（`--allow-dirty-worktree` 默认 `False`）、用 `git rev-parse --verify <ref>^{commit}` 解析并验证 40 位 SHA（`--require-sha` 时拒绝非 40 位入参），随后用 `git archive --format=tar <head_sha>` 提取到临时目录并经 `patch_filter` 清洗——彻底消除工作区并发修改 TOCTOU，且容器内物理无 `.git`。
  2. **`merge-base` 测试冻结与四眼升级**：基于 `git diff --name-status --find-renames <merge_base> <head_sha>` 分类变更文件：
     - `is_test_file_relpath` 新增文件（状态 `A` 且非劫持文件名如 `sitecustomize.py`/`pytest.py`/`unittest.py`/`conftest.py` 越权）→ 放行；
     - `M`/`D`/`R` 既有测试文件 → 默认报 `frozen_base_test_modified`（退出码 2）；
     - 若传入 `--approved-test-upgrade <json>`：校验 `merge_base_sha == actual_merge_base`、`head_sha == actual_head`、`author_actor` 与 `reviewer_actor` 规范化后不相同（复用去重身份比对）、每条 `test_path` 在白名单内且非劫持文件，校验通过后仅放行清单内路径并写入回执 `approved_test_upgrades`。
  3. **声明式 `.bandi/verify.json` 钩子（零宿主机 `shell=True`）**：
     - 严格 schema 校验，仅允许 4 类声明键：`build_dist`（`source_dirs`、`dist_dir`、`required_files`、`container_build_argv` 限容器内白名单工具执行）、`dep_lock_check`（`lock_file` 如 `requirements.txt`/`uv.lock`/`package-lock.json` 与 `observed_packages_file` 或容器 `pip list --format=json` / `npm ls` 确定性比对，发现主版本/锁定版本漂移直接 `failed`）、`cold_browser_smoke`（`max_ms` 默认 3000、`receipt_path` 与必填字段 `first_screen_ms`/`url_path`/`receipt_sha256` 确定性核验）、`full_scale_smoke`（`min_dataset_mb` / `min_row_count`、`receipt_path` 与 `data_scale=="full_prod_mirror"`/`receipt_sha256` 核验）。
     - 自动调用新辅助函数 `evidence_fidelity.derive_fidelity_from_gate_report(report)`，生成诚实 `fidelity` 元数据（未声明/未执行钩子一律入 `unverified_gaps`，绝不虚报 `full_prod_mirror` 或 `cold_browser`）。
  4. **`cutover_windows` 黑窗门禁**：使用标准库 `zoneinfo.ZoneInfo`（兼容 Windows 时区回退固定偏移 `UTC+8`/`Asia/Shanghai` 防宿主机缺少 `tzdata` 包导致误判！——重要 Windows 实战防护：若 `zoneinfo` 找不到 IANA 表则支持明确 `+08:00`/`Asia/Shanghai` 内置偏移兜底，未知时区依然 fail-closed 阻断！），校验星期+时段（含跨午夜窗口 `23:30–00:30` 处理）与绝对 ISO 时间段；落入黑窗即返回 `cutover_window_blocked`（退出码 2）。
  5. **R6 合规**：所有子进程统一走 `subprocess.check_output(..., stderr=subprocess.STDOUT)` 捕获 `CalledProcessError`，绝不在同一模块同时出现 `stderr` 与 `returncode`/`success=`，保证零新增 `R6_ALLOWED` 白名单项。

### 6. `golden_eval.py` 三漏洞根治 + `noncode_eval.py` 20–50 条确定性试点
- **决策**：
  1. **`UNCHANGED_FAILING` / 部分修复禁显绿**：在 `run_shadow_diff` 报告新增 `candidate_passed: bool`（`cand_verdict == "PASS"` 且 `not missing_active_golden`）、`release_gate_passed: bool`（`candidate_passed and not regression_blocked`）、`missing_active_golden_cases: list[str]` 与 `baseline_untracked_golden_cases: list[str]`；`summarize_golden_and_shadow_diff` 精确映射状态：`regression_blocked` / `unchanged_failing` / `partial_failing` / `verified` / `ready` / `none` / `corrupt`；CLI `bandi shadow-diff` 在 `not release_gate_passed` 时统一退出码 2。
  2. **缺失基线与激活黄金统一锁**：`golden_eval.run_shadow_diff` 将 `missing_active_golden_cases` 纳入 `regression_blocked = True`；同步修复 `eval_evidence._compute_regression_diff`，使 `missing_baseline_cases` 覆盖基线全部用例（不再只查原 `PASS` 用例），消除“删掉旧 FAIL 用例拉高通过率”的漏洞。
  3. **自动编译目标路径对齐**：`compile_golden_case_from_failure` 默认目标路径改为候选工作区标准路径（`ac_run_failure` → `.bandi/candidate-ac-run.json`，`portal_cr_rejection` → `.bandi/candidate-cr-verification.json`），并显式拒绝传入历史不可变账本前缀 `ac-runs/` 或 `portal/change-requests/`，同时在 `source_ref` 保留精确来源 `ac_run:<id>` / `portal_cr:<id>`，保持重复编译幂等性。
  4. **非代码/Agent 试点契约（`v2/fde/noncode_eval.py`）**：定义 `bandi-noncode-pilot/1.0` schema，强制 `20 <= len(cases) <= 50`、`category` ∈ `{golden_core, redline_adversarial, abstention_honesty}`、`redline_adversarial >= max(4, ceil(0.2 * total))`、`abstention_honesty >= 2`；全部断言严格复用 `v2/eval/runner.py` 9 类确定性断言；评测聚合函数 `evaluate_noncode_pilot` 对 `redline_adversarial` 实施 0 容忍阻断（1 条红线失败即 `REGRESSION_BLOCKED` + `release_gate_passed=False`），并提供跨行业默认 24 条模板生成与一键导入项目的 CLI/API。

## Risks / Trade-offs

- **[Risk] 既有 20 处 L1 `external_cli_receipt` 单测因默认 `strict_local_only` 大面积失败** → **Mitigation**: 按决策 2 严格区分“主动出站通道（默认 `strict_local_only` 硬拦）”与“历史未配置策略的 L1 入站脱敏回执（兼容放行且标明 `implicit_l1_receipt_compat`，一旦显式落盘 `strict_local_only` 或 `L2/L3` 则硬拦）”，零破坏旧单测且 100% 封死出站泄密口。
- **[Risk] Windows 环境缺少 `tzdata` 导致 `zoneinfo.ZoneInfo("Asia/Shanghai")` 抛 `ZoneInfoNotFoundError`** → **Mitigation**: 在 `cutover_windows` 时区解析中优先尝试 `ZoneInfo`，回退支持标准 `+HH:MM`/`UTC` 与常用中国/亚洲/北美/欧洲固定标准偏移表（含 `Asia/Shanghai -> UTC+08:00`），未识别时区仍严格 fail-closed 阻断。
- **[Risk] 宿主机无 Docker Daemon 时 CI/本地单测覆盖不足** → **Mitigation**: 将 `gate_branch.py` 的 Git SHA 锁定、`git archive` 导出、`.git/config` 扫描、`merge-base` 测试冻结/受控升级、`.bandi/verify.json` 钩子核验、`cutover_windows` 与 Docker 命令行组装拆为纯可测函数，同时在测试中既覆盖真实本地临时 Git 仓库 + mock Docker 命令校验，也校验真实容器硬参数（`--network=none --read-only --user 65534:65534 --cap-drop=ALL`）。
- **[Risk] `ac_worker.py`（697/700）与 `worker_runtime.py`（1348/1350）触碰行数红线** → **Mitigation**: 在两个文件里仅添加 1–2 行对 `egress_guard.enforce_egress` 的单行委托调用（甚至优先集中拦截在 `dispatch_bridge.resolve_fde_dispatch` 与 `worker_spi.enforce_spi_data_level` 这两个共同上游入口，避免向逼近上限文件堆代码！），实施阶段跑 `test_fde_v16_runtime_modular_schema_stress.py` 硬验。
- **[Risk] `PERSISTENT_STATE_REGISTRY` 扩至 61 域触动 Change 2 精确数断言** → **Mitigation**: 在 `tasks.md` 明确同步更新 `test_v44_portal_ux_and_auth.py` 精确数断言为 `>= 59`，并在新测试中断言 `61/61 = 100%` 及 File↔SQLite-HA 迁移/导出等价。

## Migration Plan

1. **零停机向后兼容**：新增的 `egress-policy.json` 与 `cutover-windows.json` 均为可选侧挂文件，存量项目（如一期 `eng-2026-01`）无需手动迁移即可正常加载（出口策略默认 `strict_local_only`，切服黑窗默认空列表）。
2. **HA 零共享盘无损升级**：因两项新域均以 `migrated_by_registry=True` 登记在 `PERSISTENT_STATE_REGISTRY`，既有 `bandi migrate`、`bandi backup` 与 `bandi restore` 自动纳入迁移与恢复清单，无需 SQL DDL 变更。
3. **回滚策略**：纯新增独立模块与向后兼容扩展，若需回滚只需切回前序 commit `7b64fce`，既有 `engagement.json`、ARD、Evidence 与 Portal 快照 100% 不受影响。
