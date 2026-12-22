# Proposal: v0.2-c 离线交接归档包、读路径缓存优化与只读索引顾问增强

## Why

完成 `v0.2` 与 `v0.2-b` 后，FDE 从建项到签认的主干写路径与 UI 已闭环，但在进入真实客户交付前仍有三项高杠杆短板（审计报告 P1 #8、§3.2 #5 与 P0 #4 的确定性前置步）：
1. **缺少客户可离线验真的交接归档单包**：客户归档或审计需要一个包含快照、ARD、证据索引、审批派生结论、`SolutionManifest` 与事件账哈希链的独立 ZIP 包，并能在脱离班底环境的情况下离线核验防篡改。
2. **读路径存在 O(N) 磁盘重扫与重复哈希校验**：`select_lifecycle` 每次请求全量重验 `events.jsonl` 哈希链；`v2/portal/store.py` 每次请求全扫 `sessions/` 与 `invites/` 目录。
3. **只读索引顾问对隐藏 CTE 写语句与缺失 plan 列的真实 SQL 覆盖不足**：需要强化 `readonly_guard` 拦截 `WITH ... (INSERT/UPDATE/DELETE)` 隐藏写操作，补充纯词法 SQL 谓词提取回退与高索引数写放大提醒（同时保持 `l3_acceptance=False` 口径不变）。

## What Changes

1. **新增 `v2/fde/handover_bundle.py`**：实现 `export_handover_bundle` 与独立只读 `verify_handover_bundle`（防 Zip Slip/Zip Bomb、逐文件 SHA-256、整包 `bundle_sha256`、事件哈希链校验、默认剔除内部敏感信息）；接入 `scripts/fde.py`（`handover-export` / `handover-verify`）、`POST /api/fde/engagements/{eid}/handover-bundle` 与 `OverviewView.tsx` 导出按钮。
2. **消除读路径 O(N) 热点**：
   - `v2/fde/portal_events.py`：`select_lifecycle` 增加基于 `(path, mtime_ns, size)` 的合法投影内存缓存（写即自动失效，损坏不缓存）；
   - `v2/portal/store.py`：`find_invite_by_hash` / `find_session_by_hash` 增加 `token_hash -> filename` 内存索引（命中直接 O(1) 重读最新磁盘文件，未命中回退全扫并回填）。
3. **增强只读索引顾问（`v2/fde/index_advisor.py`）**：
   - 强化 `readonly_guard` 拦截 CTE 隐藏写/DDL；
   - 新增纯只读 `extract_sql_predicates` 在 plan 未显式给列时回填谓词列；
   - 表已有索引数 ≥ 6 时在建议证据中附加 `write_amplification_warning=True`（不破坏既有基准精度，`l3_acceptance` 仍恒为 `False`）。
4. **同步规格与验证**：更新 `openspec/specs/{fde-domain,client-portal,index-advisor}/spec.md`、`docs/requirements-map.json`，补齐单元测试、前端构建与 E2E 回归。
