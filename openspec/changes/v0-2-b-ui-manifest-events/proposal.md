# Proposal: v0.2-b 完整写入工作台、SolutionManifest 与事件账写扩展

## Why

`v0.2` 第一批已落地生产写入内核（`v2/fde/writer.py`）、统一 CLI（`scripts/fde.py`）、`Task ↔ AC ↔ Evidence` 追溯链与飞书脱敏通知，但在实际 FDE 现场交付中仍存在三处断点：
1. **UI 写入体验未闭环**：FDE 工作台尚只能在页面建草稿项目、锁 ARD 和任务转证据，仍无法在界面直接完成 D-003 准入激活、起草新 ARD、手工登记/作废内部证据及组装 `GoLivePacket`。
2. **`SolutionManifest` 仍缺席（D-014 / D-015 / D-038）**：九对象之一缺少文件优先的模型、校验、定制级别（L0/L1/L2/L3）与升级兼容性声明，且无法与交接演练和总览面板串联。
3. **事件账写入面仍停留在 Portal 签认（D-002 / D-039）**：`activate_engagement`、`record_evidence`、`invalidate_evidence` 尚未自动回写 `events.jsonl`，导致事件账投影在真实写路径中无法自动生效。

## What Changes

1. **新增 `v2/fde/solution_manifest.py`**：实现 `SolutionManifest`（版本、core_version、L0/L1/L2/L3 定制层级、交付类型、扩展清单、回滚/Runbook 引用、派生 `upgrade_supported`），复用 `fs_lock.py` 跨进程锁与原子写，损坏时 fail-closed；接入 `engagement_detail`、`scripts/fde.py`（`manifest-save` / `manifest-show`）及 `POST /api/fde/engagements/{eid}/manifest`。
2. **扩展事件账写路径**：在 `v2/fde/writer.py` 中，将 `activate_engagement`（`phase1` 签认）、`record_evidence`（`evidence.recorded`）、`invalidate_evidence`（`evidence.invalidated`）安全同步至 `events.jsonl`（保持损坏 fail-closed，兼容历史 legacy 证据，不发生锁嵌套）。
3. **补齐 FDE 工作台完整写入闭环 UI**：
   - `OverviewView.tsx`：展示 D-003 准入状态与 `draft` 态一键准入激活表单，以及 `SolutionManifest` 展示与编辑表单；
   - `ArdView.tsx`：新增「新建 ARD 版本」交互表单（问题、范围、非目标、动态 AC 条目）；
   - `EvidenceView.tsx`：新增「登记内部证据」表单、有效证据「作废」按钮（带确认与原因）及「组装 GoLivePacket」面板（仅 `draft`/`ready`，禁止 FDE 自签 `signed`）。
4. **同步规格与验证**：更新 `openspec/specs/{fde-domain,event-ledger}/spec.md`、`docs/requirements-map.json`，补齐单元测试与真实浏览器 E2E 测试。

## Impact

- 不修改 `vendor/**` 五份冻结契约，不破坏旧 `Engagement` raw dict 键集合；
- 所有新增写端点仅挂内部 Console（`X-Console-Token` 保护，portal-only 18087 仍 404）；
- L3 索引顾问口径保持 `l3_acceptance=false`，不做虚假升级。
