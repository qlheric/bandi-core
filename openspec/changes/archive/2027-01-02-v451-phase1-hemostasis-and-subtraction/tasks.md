# Tasks: `v4.5.1` Phase 1 止血、减法、预算救援与原子批签

## 1. 后端 P0 安全、真盲审与实锤 Bug 止血
- [x] 1.1 在 `v2/fde/egress_guard.py`、`v2/console/policy.py`、`v2/fde/preflight.py` 拆分单义开关 `BANDI_ALLOW_APPROVED_CLOUD_L1` 与 `BANDI_REQUIRE_LOCAL_ONLY_STRICT`，保留旧 `BANDI_STRICT_CLOUD_DATA_LEVEL` 一版兼容与弃用告警；在 `v2/fde/ac_worker.py` 堵死同步路径绕过 `enforce_egress()` 旁路
- [x] 1.2 改造 `v2/fde/ac_worker_review.py` 真盲审：剔除提示词中的 `builder_agent_id`/`builder_family` 泄露、分块馈入完整 diff/产物、输出三档 `review_verification_tier`，仅 `cross_family_llm_blind` 置 `cross_family_verified=True`
- [x] 1.3 清除 `v2/fde/harness_driver.py` 所有预填未实测成功值与审批结论（`--verdict pass` / `--decision approved` / `--samples 100`）
- [x] 1.4 修复 `v2/fde/mcp_readonly_host.py:507` `NameError`（改为 `eng.engagement_id`）与 `v2/fde/local_executor.py` `run_local_chat_completion` 透传 `max_tokens` 与 `force_final_synthesis`

## 2. 后端减法、Portal 真单事务原子批签与可安装 CLI 收口
- [x] 2.1 移除 `v2/fde/http_app.py` 未登记内存幽灵 `_dispatch_jobs` / `_dispatch_pool` 与 `importlib` 绕过，异步派发统一走已登记 `worker_runtime` 队列（释放至 `1,376` 行）
- [x] 2.2 消除 `v2/fde/ac_worker.py` 内联重复执行路径并抽取 `v2/fde/patch_tdrl_adapter.py`，释放 `ac_worker.py` 与 `worker_runtime.py` 行数余量
- [x] 2.3 在 `v2/portal/snapshots.py` / `v2/console/fde_routes.py` 发布接口支持并校验 `expected_candidate_sha256`（冲突返 `409 snapshot_stale`）；在 `v2/portal/approvals.py` / `v2/portal/http_write.py` 新增单事务原子批签端点 `POST /api/portal/ac-approvals/batch`
- [x] 2.4 在 `v2/bandi_cli.py` 新增可安装正式子命令覆盖 `scripts/fde_portal_admin.py` 全部推荐动作（`release` / `invite` / `evidence` / `cr` 等），更新 `harness_driver.py` 仅推荐 `bandi ...` 并分组清理 `bandi --help` 内部研发工单号（`scripts/fde_portal_admin.py` 保留兼容壳）

## 3. 前端 P0 危险交互修复、接口接线、CSS 令牌补齐与首包瘦身
- [x] 3.1 修复 `fde-ui/src/styles.css` 缺失 `--accent`/`--surface`/`--surface-2`/`--border`/`--warn`/`--bad` 令牌；修复 `AcBatchLauncher.tsx` 清空反全派、非法依赖静默跳过与模式静默降级；修复 `ReleasePanel.tsx` `preview===null` 未禁发并锁传 `expected_candidate_sha256`
- [x] 3.2 改造 `fde-ui/src/views/AdminView.tsx` 切服前 5 项检查直连现有 `fde_routes_layer3.py` 受控 CAS 写接口；改造 `NextActionBar.tsx` 消费 `getHarnessNext`、拆 4 个独立事实灯并修 `shared.tsx`/`ReleasePanel.tsx` 带参数阻塞码前缀匹配
- [x] 3.3 改造 `fde-portal/src/App.tsx` 与 `PortalBossExtras.tsx` 实现 `attestation` 三值态（`loaded | not_supported | fetch_error`，异常常驻阻断终签）、弹窗锁 `snapshotSha` 与非阻断 SSE 刷新条；清除 `fde-portal/src/App.tsx:53` 注释藏旧文案
- [x] 3.4 拆分 `fde-ui/src/api.ts` Barrel + 弹窗/重卡懒加载（压回 `<= 105 KB`）与 `fde-portal/src/portalPages.tsx` 路由懒加载 + 等高骨架（压回 `<= 82 KB`，严守 `test_v40` `85 KB` 与 `postNavCls < 0.05`）

## 4. 门禁诚实校准、测试迁移与全量验收归档
- [x] 4.1 校准 `scripts/verify.py` 与 `scripts/audit_legacy_retirement.py`：守住 R1–R6、新增冻结契约参考包导入隔离守卫与 `v2/harness/` 宪法限高预留门禁
- [x] 4.2 补齐全部 P0 漏洞与原子批签阴性对照单测，迁移强绑废弃字面量的旧静态测试为语义/安全断言，新增纯 wheel 无 `scripts/` CLI 验真用例
- [x] 4.3 运行全量 `pytest`（含 `tests/conformance/` 12/12）、5 项硬仓库门禁、隔离 wheel CLI 验证、真无头 Chrome CDP 核验，归档 OpenSpec 变更并提交打 tag `v4.5.1`
