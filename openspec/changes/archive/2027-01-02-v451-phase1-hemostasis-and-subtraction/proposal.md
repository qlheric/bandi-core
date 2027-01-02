# Proposal

## Why

`bandi-core v4.5.0` 的全仓代码审计与 Codex 文案/交互专审暴露出 6 处现网 P0 级“自欺/假绿/安全反转/TOCTOU”漏洞（反向语义环境变量 `BANDI_STRICT_CLOUD_DATA_LEVEL`、`ac_worker` 同步旁路、伪盲审泄露构建者并静默盖章 `cross_family_verified=true`、`harness_driver` 推荐命令预填假绿结论、`AcBatchLauncher` 清空勾选反而全量派发、`ReleasePanel` 预览失败仍可发布且不锁指纹、`fde-portal` 异常吞错隐藏诚实披露），同时核心后端文件（`worker_runtime.py` 仅余 1 行、`ac_worker.py` 余 3 行、`http_app.py` 余 6 行）与前端首包（`fde-portal` 距 `test_v40` `85,000 B` 仅余 526 B）已达窒息天花板。在构建 `v4.6.0` Bandi Harness 新执行核与前端 Studio 重构前，必须先执行严格的 Phase 1 止血与减法闸门（`v4.5.1`），堵死假绿风险并释放架构余量。

## What Changes

- **统一出口守卫单义化与堵死旁路**：**BREAKING（兼容 1 版过渡）** 引入无歧义单义环境变量 `BANDI_ALLOW_APPROVED_CLOUD_L1` 与 `BANDI_REQUIRE_LOCAL_ONLY_STRICT`，弃用反向双义 `BANDI_STRICT_CLOUD_DATA_LEVEL`（保留 1 版兼容解析与启动告警）；堵死 `v2/fde/ac_worker.py` 同步执行路径绕过 `egress_guard.enforce_egress()` 的旁路。
- **真盲审三档分级**：修复 `v2/fde/ac_worker_review.py` 盲审 prompt 泄露 `builder_agent_id`/`builder_family` 与 `3000` 字符截断问题，并严格区分 `review_verification_tier`（`cross_family_llm_blind` | `single_local_llm_only` | `structural_only`），仅首档允许置 `cross_family_verified=true`。
- **清零假绿命令模板与可安装 CLI 收口**：清除 `v2/fde/harness_driver.py` 所有预填 `--verdict pass`/`--decision approved` 的命令模板；将 `scripts/fde_portal_admin.py` 推荐链路全部收口进纯 `pip/uv` 安装即可用的 `bandi` 正式子命令（保留 `scripts/` 兼容壳），并清理 `bandi --help` 内部研发工单号。
- **修复现网 3 处实锤缺陷**：修复 `v2/fde/mcp_readonly_host.py:507` `NameError`、`v2/fde/local_executor.py:1244-1275` 忽略 `max_tokens`/`force_final_synthesis`、以及 `fde-ui/src/styles.css` 缺失 `--accent`/`--surface`/`--border`/`--warn`/`--bad` 变量导致选中标签白字透明底故障。
- **后端减法与 Portal 真单事务原子批签**：移除 `v2/fde/http_app.py` 未登记内存幽灵 `_dispatch_jobs` 池、消除 `v2/fde/ac_worker.py` 与 `worker_spi.py` 重复内联执行分支并抽取 `v2/fde/patch_tdrl_adapter.py`；新增后端单事务原子批签端点 `POST /api/portal/ac-approvals/batch`（强绑 `expected_snapshot_sha256`、逐条显式决定、诚实缺口确认校验）。
- **前端 P0 危险交互修复、已有接口接线与首包瘦身**：修复 `AcBatchLauncher` 清空反全派与静默模式降级；修复 `ReleasePanel` `preview===null` 未禁发及发布锁 `expected_candidate_sha256`；接入 `AdminView` 现有受控写接口与 `NextActionBar` 同源 `getHarnessNext`（拆 4 独立事实灯并修带参数阻塞码前缀查表）；修复 `fde-portal` 诚实披露三值态（`loaded | not_supported | fetch_error`）与非阻断 SSE 刷新锁指纹；拆分 `fde-ui/src/api.ts` 与 `fde-portal/src/portalPages.tsx` 懒加载，将首包压回 `fde-ui <= 95 KB`、`fde-portal <= 72 KB`。
- **门禁诚实校准与契约参考包冻结隔离**：在零削弱 R1–R6 前提下校准 `scripts/verify.py`（新增冻结契约包导入边界守卫与 `v2/harness/` 宪法限高预留门禁，清除 `http_app.py` `importlib` 绕过与 `fde-portal/src/App.tsx` 注释藏废弃文案），并将旧字面量测试迁移为语义断言与 6 项 P0 阴性对照。

## Capabilities

### New Capabilities

_(无全新独立能力域；所有改动均深化和修复现有 7 个主规范。)_

### Modified Capabilities

- `egress-governance`: 拆分反向双义环境变量为单义开关并统一 `ac_worker` 同步路径出口守卫，无旁路 fail-closed。
- `evidence-fidelity`: 真盲审剔除构建者身份泄露、突破 3000 字符截断并引入三档复核分级，仅真跨家族 LLM 复核允许标定 `cross_family_verified=true`。
- `active-harness-driver`: 禁止推荐命令预填未实测成功值与审批结论，并将所有推荐管理动作收口为可独立安装的 `bandi` CLI 正式子命令。
- `client-portal`: 新增后端单事务原子批签端点 `POST /api/portal/ac-approvals/batch`，并在发布预览与客户签认链路强制校验预期快照指纹防 TOCTOU。
- `portal-boss-experience`: 诚实披露接口改为 `loaded | not_supported | fetch_error` 三值态（异常常驻阻断终签），SSE 版本变更改为非阻断刷新条不清空未提交批注。
- `ui-and-cli-ergonomics`: 修复批量派发清空反全派与静默降级、接入切服前检查受控写接口与同源 `getHarnessNext` 4 独立事实灯、修齐浅/深主题 CSS 变量并拆包释放首包预算。
- `fde-domain`: 移除 `http_app.py` 未登记内存幽灵派发池、收口单入口 AC 执行路径并冻结契约参考包导入边界，同步修复 `mcp_readonly_host` 与 `local_executor` 缺陷。

## Impact

- **后端受影响文件**：`v2/fde/egress_guard.py`、`v2/console/policy.py`、`v2/fde/preflight.py`、`v2/fde/ac_worker.py`、`v2/fde/ac_worker_review.py`、`v2/fde/harness_driver.py`、`v2/fde/http_app.py`、`v2/fde/worker_runtime.py`、`v2/fde/patch_tdrl_adapter.py`（新增）、`v2/fde/mcp_readonly_host.py`、`v2/fde/local_executor.py`、`v2/portal/approvals.py`、`v2/portal/http_write.py`、`v2/portal/snapshots.py`、`v2/console/fde_routes.py`、`v2/bandi_cli.py`。
- **前端受影响文件**：`fde-ui/src/styles.css`、`fde-ui/src/api.ts`、`fde-ui/src/components/{AcBatchLauncher,ReleasePanel,NextActionBar,shared}.tsx`、`fde-ui/src/views/AdminView.tsx`、`fde-portal/src/{App,PortalBossExtras,portalPages,api,portalHelpers}.tsx?`。
- **门禁与测试**：`scripts/verify.py`、`scripts/audit_legacy_retirement.py`、新增 P0 阴性对照与原子批签单测，以及部分字面量绑定旧测试迁移；零改动 `vendor/**` 五份只读契约，零新增第三方依赖，`tests/conformance/` 12/12 保持原生 100% 完整。
