# Change: v1.11 架构减肥、历史包袱清理与零旧依赖独立 `fde_server`

## Why
- 全仓经 507 次提交的架构考古确认：`v2/fde` 与 `v2/portal` 在逻辑上已几乎与 11 月前 FDE 1.0 遗留代码（3D 剧院、Orca、飞书、M1，~34,000 行）解耦，但仍共用 3,222 行巨型 `v2/console/server.py` 与 `scripts/console.py` 入口，导致私有化镜像夹带 `lark-oapi` 与前 FDE 模块、攻击面扩大。
- 仓库内残留零引用历史包袱（`console/tauri/` 16.5 MB、`scripts/repair_duplicate_run_tasks.py`、24 份 `docs/2026-11-*` 过时流水文档、未追踪杂目录）以及文档版本漂移（`README.md` / `docs/README.md` 仍停在旧版）。
- `v1.10.0` 新增带 SoD 与证据哈希绑定的 L3 独立复核签认后，`export-compliance-pack` 汇总头仍硬编码 `l3_acceptance=False`，尚未与 `verify_l3_acceptance_file` 实时联动。

## What Changes
1. **L0 / L1 安全清理与文档收口**：
   - 移除 0 引用历史包袱：`console/tauri/`、`scripts/repair_duplicate_run_tasks.py` 及顶层未追踪杂目录（`Client Portal/`、`doc/`、`*review-receipts/`）。
   - 将 24 份 0 代码/测试引用的 `docs/2026-11-*` 历史日志归档至 `docs/archive/`；新增根级单一 `CHANGELOG.md` 并同步更新 `README.md` 与 `docs/README.md`。
2. **独立纯净的 FDE + Portal 运行时（`D-041` 终局剪脐带）**：
   - 新增 `v2/fde/http_app.py`（`FdeApp` / `FdeHandler` / `make_fde_server`）与 `scripts/fde_server.py`，仅加载 FDE 与 Portal 必需模块，**严格禁止导入 `v2.console.server`、`orca`、`v2.touch`、`v2.bridge`、`v2.chain`、`console-theater` 等前 FDE 1.0 遗留代码**；支持完整 FDE 工作台（`18086`）与 `--portal-only`（`18087`）物理双监听及 `SIGTERM` 优雅排空。
   - 私有化 `deploy/Dockerfile`（同步移除不必要的 `lark-oapi`）及桌面双前端启动器（`scripts/bandi_fde_open.vbs`、`scripts/bandi_portal_open.vbs`）切换至 `scripts/fde_server.py`；保留 `scripts/console.py` 向后兼容传统控制台与飞书网关。
3. **合规证据包 L3 状态诚实联动与防伪验真**：
   - `v2/fde/handover_bundle.py` 的 `export_compliance_pack` 实时调用 `change_quota_realism.verify_l3_acceptance_file`：未签认或损坏仍 fail-closed 为 `False`，已验真则诚实回传 `l3_acceptance=True`、`dba_reviewed` 与脱敏 `l3_signoff` 摘要（永不改变 `regulatory_certification=False`）。
   - `verify_compliance_pack` 防伪验真：若声明 `l3_acceptance=True`，强制校核合法 `l3_signoff` 字段、64-hex 证据/数据集哈希、`domain_replay ⇒ dba_reviewed=False` 及 `internal_review` 下 `events.jsonl` 哈希链交叉存在性，裸篡改 `l3_acceptance=True` 必 fail-closed 报错 `integrity_error`。
4. **架构守卫测试**：
   - 新增 `tests/unit/test_fde_v111_slimming_and_standalone_server.py`：含干净子进程 `sys.modules` 零旧模块导入硬断言、`fde_server` 全路由实跑（健康探针/鉴权/FDE CRUD/Portal-only 404/3 MiB 413）、L3 合规包真联动与防篡改阴性对照、清理与文档防漂移守卫。

## Impact
- 零破坏既有 `scripts/console.py`、飞书网关、Client Portal 快照格式与全部 3,600+ 既有测试；
- 私有化容器攻击面显著缩小，去除飞书 SDK 与 34k 行旧控制台代码加载；
- 遵循 `D-041`（strangler pattern）、`D-019`（L3 诚实边界）、R1/R2/R6 红线。
