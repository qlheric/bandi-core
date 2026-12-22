# Tasks: v0.2-b 完整写入工作台、SolutionManifest 与事件账写扩展

## 1. SolutionManifest 领域对象（D-014 / D-015 / D-038）
- [x] 1.1 新建 `v2/fde/solution_manifest.py`（schema 校验、跨进程锁原子写、损坏 fail-closed 加载、`upgrade_supported` 派生）
- [x] 1.2 接入 `v2/fde/api.py`（`engagement_detail` 顶层只读字段 `solution_manifest`）、`v2/console/fde_routes.py`（`POST /api/fde/engagements/{eid}/manifest`）与 `scripts/fde.py`（`manifest-save` / `manifest-show`）

## 2. 事件账写路径扩展（D-002 / D-039）
- [x] 2.1 在 `v2/fde/writer.py` 中将 `activate_engagement` / `record_evidence` / `invalidate_evidence` 同步写入 `events.jsonl`（遵循锁序、损坏 fail-closed、兼容历史 legacy 证据）
- [x] 2.2 补充单测验证激活后双投影自动选中 `event_log`、证据增废进哈希链、损坏日志 fail-closed

## 3. FDE 工作台完整写入闭环 UI
- [x] 3.1 更新 `fde-ui/src/types.ts`、`fde-ui/src/api.ts`、`fde-ui/src/App.tsx`
- [x] 3.2 更新 `OverviewView.tsx`（D-003 准入激活表单 + `SolutionManifest` 卡片与维护表单）
- [x] 3.3 更新 `ArdView.tsx`（新建 ARD 版本表单 + 动态 AC 列表）
- [x] 3.4 更新 `EvidenceView.tsx`（登记内部证据表单 + 作废证据 + 组装 GoLivePacket 面板）

## 4. SDD 规格同步与全量验证
- [x] 4.1 同步更新 `openspec/specs/{fde-domain,event-ledger}/spec.md` 与 `docs/requirements-map.json`
- [x] 4.2 补齐单元测试（`tests/unit/test_fde_solution_manifest.py` 及 writer/events 回归）与生产前端构建 + E2E / 门禁全量实测
