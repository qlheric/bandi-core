# Design

## Context

参见 `proposal.md` 的背景与触发场景。当前代码基线为 `v4.9.0`（提交 `c0fd4a9`），已具备：
- 不可变客户快照（`v2/portal/snapshots.py` 5 键白名单 + `canonical_json` SHA-256）；
- 双规模治理档位（`v2/fde/governance_tier.py` 的 `solo_fast` / `enterprise_strict`）；
- `fde-portal`（React 19.2 + Vite 7，当前首包 gzip `< 82 KiB`）与 `fde-ui`（当前首包 gzip `< 105 KiB`）；
- 本机已就绪 `rustc 1.99.1` / `cargo 1.99.1` / `node v22` / Windows Edge WebView2 Runtime。

约束红线：不改 `snapshots.py` 快照字段白名单与哈希；不弱化 `portal_only=True` 404 隔离；不删 `tech_audit`/Part 11/`enterprise_strict` 合规能力；`v2/harness/`、`v2/harness_track2/`、`vendor/**`、`pyproject.toml` 核心依赖保持零修改；严守 `scripts/verify.py` R2 命名红线（新增 `v2/portal/` 文件不使用含 `idempot`/`budget`/`audit` 的 Python 标识符）。

## Goals / Non-Goals

**Goals:**
1. 让 `fde-portal` 在默认 `boss_plain` + `solo_fast` 模式下实现零陪同 3 分钟商用验收（大图画廊与内嵌灯箱、纯白话确认框、单人终验闭环、顶部一键设密、手机端单列适配）。
2. 提供独立的 `portal-desktop/`（Tauri 2 Windows 桌面验收客户端），物理零内部代码，复用 `fde-portal/dist`，支持离线 `.bandi-review.zip` 打开验真→导出 `.bandi-receipt.json` 回导入账与在线直连双模式。
3. 将 `fde-ui` 四个主工位重构为「一屏一件事」分段 Tab 架构，透传 `uiMode` 并修复 4 项实景巡检缺陷，同时保持既有单元测试与所有前端体积/文案门禁全绿。

**Non-Goals:**
- 不改动 `v2/portal/snapshots.py` 的快照字段结构或历史哈希算法。
- 不开发漫剧公司的业务创作工作台代码本身（本次仅打造班底双前端与独立双击验收端，并用漫剧真实案例做端到端盲测）。
- 不降低 `enterprise_strict` 双人双签与 `portal_only` 隔离的任何安全门槛。

## Decisions

### 1. 快照哈希零漂移的顶层增量投影与安全成果预览端点
- **决策**：在 `v2/portal/http_read.py:build_engagement_view` 顶层增加 `governance_tier_mode`、`solo_signoff_allowed`、`evidence_previews`，不改动 `snapshots.py` 中的 `EVIDENCE_FIELDS` 等 5 个白名单元组。
- **预览端点安全设计**：`GET /api/portal/evidence/{evidence_id}/preview` 走 5 重校验：
  1. 会话已鉴权且归属当前 `engagement_id`；
  2. 目标 `evidence_id` 必须出现在**当前已发布快照** `snap.payload["evidence"]` 白名单中（天然排除未发布、`internal` 与已作废证据）；
  3. 仅对指向受控本地路径（位于项目目录、`data_dir` 或配置的白名单工作区内，且拒绝 `..` 及解析后逃逸出根目录的符号链接）且文件大小不超过上限（如 16 MiB）的文件开放；
  4. MIME 严格白名单：仅允许 `image/png`、`image/jpeg`、`image/webp`、`text/plain`、`text/markdown`（明确拒绝 `text/html`、`image/svg+xml`、脚本或可执行文件，防存储型 XSS）；
  5. 响应强制附带 `X-Content-Type-Options: nosniff`、`Content-Security-Policy: default-src 'none'`、`Cache-Control: no-store`。
- **备选方案对比**：将图片 base64 塞进快照 JSON 会破坏既有 `snapshot_sha256` 契约并导致 JSON 膨胀，因此采用独立受鉴权预览端点 + 顶层元数据投影。

### 2. `solo_fast` 单人老板终验路径（与 `enterprise_strict` 严格隔离）
- **决策**：在 `v2/portal/approvals.py` 增加 `solo_owner` 步骤（`SOLO_GO_LIVE_STEP = "solo_owner"`）与 `approve_go_live_solo(...)`（或在 `approve_go_live` 中增加显式 `auth_mode="solo_owner_signoff"` 分支），仅当满足全部 4 条件时放行：
  1. `governance_tier.get_governance_tier(data_dir, engagement_id)["mode"] == "solo_fast"`；
  2. 操作人为 `client_approver`；
  3. 当前已发布快照存在且所有 AC 在 `readiness` 下均已 `approved`（且未曾被驳回）；
  4. 携带精确匹配的 `snapshot_sha256`。
- 审批落盘仍走既有 `ApprovalRecord(kind="go_live", step="solo_owner", ...)` + `_save_and_sync_event`（写入 `events.jsonl` `signoff.recorded` `scope="go_live"` `target="solo_owner"`）+ 审计事件；`go_live_status` 在检测到 `solo_fast` 且存在当前快照的 `solo_owner` 批准记录（且无拒绝）时推导 `state="approved"`，同步透出 `solo_owner` 字段与 `mode="solo_fast"`。
- `enterprise_strict` 项目绝不接受 `solo_owner_signoff`（直接返回 403 `solo_signoff_forbidden`），保持 `business -> risk` 双人串行双签与 OTP/离线码/TOTP 100% 不变。

### 3. 离线验收包（`.bandi-review.zip`）与防篡改签收回执（`.bandi-receipt.json`）协议
- **决策**：新建 `v2/portal/offline_review_pack.py`（严格遵守 R2 命名红线）：
  - **验收包结构**（`schema_version: "bandi-review-pack/1.0"`）：
    - `manifest.json`：含 `engagement_id`、`snapshot_sha256`、`governance_tier_mode`、`exported_at`、`files`（`[{path, sha256, bytes, mime_type}]`）与 `manifest_body_sha256`（不含自身字段的规范 JSON SHA-256）；
    - `portal-view.json`：与在线 `GET /api/portal/engagement` 等价的白名单脱敏视图（图片/文本 `preview_url` 指向包内相对路径 `assets/<evidence_id><ext>`）；
    - `attestation.json`：脱敏诚实披露与条款/里程碑视图；
    - `assets/*`：仅打包当前已发布快照内允许预览的白名单成品文件。
  - **回执结构**（`schema_version: "bandi-review-receipt/1.0"`）：
    - `engagement_id`、`snapshot_sha256`、`signer_email`、`signer_name`、`governance_tier_mode`、`ac_decisions`（`[{ac_id, decision, comment, signature_meaning}]`）、`final_signoff`（可选 `{decision, comment, signature_meaning}`）、`signed_at`（UTC ISO）、`honesty_gaps_acknowledged`、`receipt_sha256`（覆盖除 `receipt_sha256` 外全部字段的规范 JSON SHA-256）。
  - **回导入账校验**：
    - 重算 `receipt_sha256` 不符 → 409 `receipt_tampered`；
    - `engagement_id` 或 `snapshot_sha256` 与当前已发布快照不符 → 409 `snapshot_stale`；
    - 校验 `signer_email` 对应本项目有效（未撤销）的 `client_approver` 邀请记录（拒绝冒名或 `client_reviewer` 越权，403 `forbidden`）；
    - 单锁原子调用既有 `approve_ac_batch`（及 `solo_fast` 下的 `solo_owner_signoff`）入账，写全审计与事件链。
  - **CLI 与 HTTP 入口**：
    - CLI：`bandi portal export-review-pack` / `bandi portal import-receipt`（同时在 `bandi_cli.py` 新增 `portal` 顶层转发至 `admin_cli.py` 并保留原有快捷子命令）；
    - FDE HTTP API：`GET /api/fde/engagements/{eid}/portal/review-pack`（导出 ZIP 流）与 `POST /api/fde/engagements/{eid}/portal/import-receipt`（导入回执 JSON）。

### 4. `fde-portal` 离线适配层 + `portal-desktop/`（Tauri 2）
- **决策**：
  - 在 `fde-portal` 中新增按需懒加载离线适配模块 `fde-portal/src/portalOfflineMode.ts`（不增加首包 gzip！），支持：
    1. 在 Tauri 桌面端经 `window.__TAURI_INTERNALS__`（使用零外部 npm 依赖的原生 `invoke` 桥接，避免给 `fde-portal/package.json` 增加重包）调用 Rust 命令打开 `.bandi-review.zip`、读取经 Rust SHA-256 校验后的 `portal-view.json` / `attestation.json` / base64 Data URL 成品图片，并调用 Rust 命令安全写入 `.bandi-receipt.json`；
    2. 在普通浏览器环境中也可作为降级支持（通过选择本地文件体验离线回执导出）。
  - `portal-desktop/` 采用标准 Tauri 2 Rust 工程（`src-tauri/Cargo.toml` 使用 `tauri = "2"`、`serde`/`serde_json`、`zip`、`sha2`、`hex`、`rfd` 或原生 Windows 文件对话框 / 拖放），`frontendDist = "../../fde-portal/dist"`，并在启动时自动检测同目录 `portal-target.json` 或展示简洁「打开离线验收包 / 连接在线验收地址」双模启动层。
  - `scripts/build_portal_desktop.ps1` 自动先构建 `fde-portal`，再编译 `cargo build --release` 生成便携版 `bandi-portal.exe`，若检测到 NSIS/Tauri CLI 则同时生成 `班底验收端_*_x64-setup.exe`。

### 5. `fde-ui` 四页分段 Tab 架构与既有单测兼容策略
- **决策**：
  - 抽象极轻组件 `SubTabBar`（`< 0.4 KiB` gzip），四页均默认打开 Tab 1，并把 `uiMode` 从 `App.tsx` 透传给全部四页。
  - 兼顾既有静态源码断言单测：
    - `OverviewView` 在 `guided` 模式下用极简紧凑条保留 `data-testid="guided-mode-banner"`（单行不占高，不与 `NextActionBar` 重复长文案），满足 `test_fde_v32` 断言同时显著压低首屏高度；
    - `AdminView` 在 `solo_fast` 下将核心面板和折叠开关留在明确可访问的 Tab 中，保留 `data-testid="toggle-enterprise-panels-btn"` 与 `data-testid="panel-pre-cutover"` 等全部既有 `data-testid`。

## Risks / Trade-offs

- **[Risk] 离线环境下 Cargo 拉取 Tauri 2 crates 速度或 NSIS 缺失** → 先检查本机 Cargo 缓存与外网连通性；构建脚本保证便携版 `.exe` 100% 编译成功，并尽可能通过 `tauri-cli` / NSIS 生成双击安装向导，同时实机验证便携 `.exe` 加载漫剧 `.bandi-review.zip` 与导出回执。
- **[Risk] 双前端首包 gzip 超出预算（`fde-portal <= 82 KB`、`fde-ui <= 105 KB`）** → 所有新增离线验收包面板、设密弹窗、大图灯箱辅助或桌面桥接均放入既有懒加载 chunk（`portalRoutePages`、`PortalAuthGate`、`portalOfflineMode`、`AdminView`），构建后必跑 `node scripts/check_frontend_budgets.mjs` 并人工核验低于 `82,000 B` / `105,000 B`。
- **[Risk] R2 命名红线被新 Python 文件触碰** → 新建 `v2/portal/offline_review_pack.py` 与改动 `http_read.py` / `http_write.py` 时严禁出现含 `idempot` / `budget` / `audit` 的代码标识符，复用 `portal_approvals` 内部封装完成记账，并通过 `scripts/verify.py --level policy` 验证。
- **[Risk] 既有前端静态测试依赖旧 `data-testid` 或文案片段** → 修改前端前已全量定位 `tests/unit/` 中涉及 `fde-portal` 与 `fde-ui` 的测试文件，改动后必跑全量 `pytest -n 6` 零回归。
