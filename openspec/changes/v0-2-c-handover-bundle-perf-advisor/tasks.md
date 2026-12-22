# Tasks: v0.2-c 离线交接归档包、读路径缓存优化与只读索引顾问增强

## 1. 离线交接归档包与独立验真
- [x] 1.1 新建 `v2/fde/handover_bundle.py`（脱敏打包、原子写 ZIP、逐文件与整包 SHA-256、防 Zip Slip/Bomb 离线验真）
- [x] 1.2 接入 `scripts/fde.py`（`handover-export` / `handover-verify`）、`v2/console/fde_routes.py`（`POST .../handover-bundle`）与 `fde-ui`（`OverviewView.tsx` 导出按钮）

## 2. 读路径 O(N) 性能消除（file-first 内存索引与 mtime+size 缓存）
- [x] 2.1 在 `v2/fde/portal_events.py` 为 `select_lifecycle` 增加 `(path, mtime_ns, size)` 合法事件投影缓存
- [x] 2.2 在 `v2/portal/store.py` 为 `find_invite_by_hash` / `find_session_by_hash` 增加 O(1) 内存文件索引（始终读磁盘最新内容，未命中自动回退全扫）

## 3. 只读索引顾问增强（保持 l3_acceptance=False）
- [x] 3.1 增强 `v2/fde/index_advisor.py`：拦截 CTE 隐藏写/DDL、新增 `extract_sql_predicates` 回退提取、附加写放大风险标记

## 4. 规格同步与全量测试门禁
- [x] 4.1 同步 `openspec/specs/{fde-domain,client-portal,index-advisor}/spec.md` 与 `docs/requirements-map.json`
- [x] 4.2 补齐单测（`test_fde_v02c_bundle_perf_advisor.py`），全量门禁 + 单测 + E2E 实测通过并推送
