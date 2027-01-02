# Tasks

## 1. 后端增量能力：成果预览、`solo_fast` 单人终验、离线验收包/回执与外发自检

- [x] 1.1 在 `v2/portal/http_read.py`、`v2/portal/http_api.py` 与 `v2/fde/asgi_app.py` 实现 `GET /api/portal/engagement` 顶层投影（`governance_tier_mode`、`solo_signoff_allowed`、`evidence_previews`，零改动 `snapshots.py` 哈希）及受鉴权、路径囚禁、安全 MIME 白名单与 `nosniff`/`CSP: default-src 'none'` 保护的 `GET /api/portal/evidence/{evidence_id}/preview`，并通过单测验证合法图片/文本放行、越权/未公开/路径穿越/SVG/HTML 阻断及快照哈希零漂移
- [x] 1.2 在 `v2/portal/approvals.py`、`v2/portal/http_write.py`、`v2/portal/http_read.py` 与 `v2/portal/readiness.py` 打通 `solo_fast` 项目 `client_approver` 在全部 AC 批准后的单人终验（`solo_owner_signoff`）并保持 `enterprise_strict` 双签与 OTP/TOTP 零松动，通过单测验证两种档位正反对照
- [x] 1.3 新增 `v2/portal/offline_review_pack.py`（遵守 R2 命名红线）并挂接至 `v2/portal/admin_cli.py`、`v2/bandi_cli.py`（`bandi portal export-review-pack` / `import-receipt`）与 FDE HTTP 路由（`GET /api/fde/engagements/{eid}/portal/review-pack`、`POST /api/fde/engagements/{eid}/portal/import-receipt`），通过单测验证导出→篡改拒收→快照漂移 409→合法回执原子入账闭环
- [x] 1.4 增强 `v2/bandi_cli.py` 中 `bandi up --portal-only --lan --dry-run` 输出 4 项安全自检清单、物理 `/fde/` 404 隔离说明与可复制 `cloudflared`/Nginx HTTPS 最小配置片段，并通过 `tests/unit/test_v410_external_boss_portal_readiness.py` 全部回归与阴性对照测试

## 2. 外部老板验收端（`fde-portal`）可交付重构

- [x] 2.1 统一顶栏唯一「老板白话 / 审计视图」切换并移除正文重复视角开关，净化 `boss_plain` 下导航、角色/密级徽章、批准/驳回确认框与首屏进度卡（隐藏 `21 CFR Part 11`/`RFC 6238`/`TOTP`/`SHA-256`/内部短码，`tech_audit` 完整保留），运行 `npm --prefix fde-portal run build` 校验编译通过
- [x] 2.2 在 `02 验收清单` 内嵌客户可见交付成果预览（原生 `<dialog>` 高清大图灯箱 + 多图切换 + 文本展开 + 原型入口）并将 `03 交付成果` 在白话模式升级为清爽图文画廊，验证 `tech_audit` 下原始 SHA-256 表与离线验签指引仍完整保留
- [x] 2.3 在 `04 提意见与终验` 落地 `solo_fast` 单人一步终验流与双分段 Tab 结构，新增首次一次性链接进门顶部设密提示条、平等双入口登录页（密码直登 + 粘贴链接）、`390×844` 移动端适配及按需懒加载离线验收包/回执导出适配层（`portalOfflineMode.ts`），验证 `node scripts/check_frontend_budgets.mjs` 首包 gzip `<= 82,000 B` 且 `scripts/check_visible_copy.py` 零违规

## 3. Windows 双击桌面客户端（`portal-desktop/` · Tauri 2）

- [x] 3.1 新建独立 Tauri 2 Rust 工程 `portal-desktop/`（复用 `../fde-portal/dist`，物理零 `/fde/` 代码），实现离线验收包 `.bandi-review.zip` SHA-256 验真读取、防篡改 `.bandi-receipt.json` 保存与在线顾问服务地址直连双模式（含本地地址记忆不存密码与 `portal-target.json` 自动识别），通过 Rust 单元测试（含篡改 1 字节拒收）
- [x] 3.2 编写 `scripts/build_portal_desktop.ps1` 构建并验证产出真实可运行的 Windows 双击客户端 `.exe`（及 NSIS 安装向导如工具链就绪），在当前 Windows 实机启动并验证离线验收包加载与回执生成

## 4. 内部工作台（`fde-ui`）「一屏一件事」重构与 4 项瑕疵修复

- [x] 4.1 在 `fde-ui/src/App.tsx`、新增轻量 `SubTabBar`、`NextActionBar.tsx` 与 `styles.css` 实现 `uiMode` 全四页透传、顶部瘦身、侧栏底部横向中文标签「内部工作台 · 本地鉴权」零裁切与 `< 768px` 窄屏 Toast 避让 Logo
- [x] 4.2 重构 `OverviewView.tsx`、`ArdView.tsx`、`EvidenceView.tsx`（默认首屏由 `HarnessStudioPanel` 独占主角，锁定长中文 AC 下拉框高度 `<= 40px`）与 `AdminView.tsx`（含离线验收包导出、回执导入与一键复制微信话术）为分段 Tab 架构，修复 ARD 关键假设联动与原始资料卡片留白，验证 `npm --prefix fde-ui run build`、`node scripts/check_frontend_budgets.mjs`（首包 gzip `<= 105,000 B`）与 `scripts/check_visible_copy.py` 零违规

## 5. 漫剧真实案例 8 步盲测与全仓硬门禁验收

- [x] 5.1 基于漫剧案例种子脚本（追加真实客户可见精修对比图证据挂接 `AC-04`）在独立端口启动服务，完成 `1440×900` 桌面端、`390×844` 手机端及真实 `portal-desktop` Windows 客户端的完整 8 步盲测（含 `portal_only` 404 与越权预览阴性对照）并留存验证证据
- [x] 5.2 运行全部 6 项仓库硬门禁（`verify.py --level policy`、`check_contract_drift.py`、`touchstone.py`、`check_supply_chain.py`、`audit_legacy_retirement.py --check-retired-clean`、`check_visible_copy.py` + `check_frontend_budgets.mjs`）与全量 `pytest -n 6` 全绿通过

## Workflow follow-up

- 归档 OpenSpec 变更 `v410-dual-ui-external-boss-readiness` 并同步主规范。
- 本地提交改动并打标签 `v4.10.0`（推送远端前汇报等待老大确认）。
