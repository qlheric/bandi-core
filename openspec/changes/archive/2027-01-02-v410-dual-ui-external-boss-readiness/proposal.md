# Proposal

## Why

真实漫剧公司客户重构实战暴露出班底双前端在“零技术设计师出身的外部老板独立验收”场景下的交付断层：客户门户 `fde-portal` 在白话视角仍向外部老板抛出 `21 CFR Part 11` 法规弹窗、冷冰冰的 SHA-256 表格（看不到交付成品图）、小微项目 `solo_fast` 终验撞上双签死墙且一次性链接易锁死；内部工作台 `fde-ui` 则因 `uiMode` 未在 `02/03/04` 接线与 9 层垂直堆砌导致新人难以上手。同时，面对零技术、零云服务器的甲方老板，亟需提供像设计软件一样双击安装的 Windows 桌面验收客户端（支持离线验收包与防篡改回执回导 + 在线直连双模式），让外部老板零陪同 3 分钟完成独立验收。

## What Changes

- **P0 · 外部老板验收端（`fde-portal`）商用级重构**：
  - 统一全站唯一视角切换入口（仅保留顶栏 `老板白话` ↔ `审计视图`），在 `boss_plain` 下彻底隐藏 `21 CFR Part 11` / `RFC 6238` / `TOTP` / `SHA-256` / 3 字母内部码与英文角色缩写，改为清晰白话引导与首屏单行动焦点；切换 `tech_audit` 时完整保留全部法规三要素、64 位哈希与离线验签命令。
  - 后端在 `GET /api/portal/engagement` 顶层增量透出 `governance_tier_mode`、`solo_signoff_allowed` 与 `evidence_previews`（零修改 `v2/portal/snapshots.py` 快照白名单与哈希），新增路径囚禁 + 安全 MIME 白名单（拒 `html`/`svg` 防 XSS）+ `CSP: default-src 'none'` 的客户成果预览端点 `GET /api/portal/evidence/{evidence_id}/preview`；在 `02 验收清单` 内嵌大图灯箱与文本对照预览，`03 交付成果` 在白话模式升级为设计师级清爽画廊。
  - 打通 `solo_fast` 单人老板（`client_approver`）在全部 AC 批准后的无死墙单人终验路径（绑定快照 SHA-256 与不可篡改审计事件链，记为 `solo_owner_signoff`），严格保持 `enterprise_strict` 双人串行双签 + OTP/离线核验码/TOTP 零松动。
  - 新增首次一次性链接入场顶部温和设密提示条、平等双入口登录页（已有密码直登 + 粘贴新链接）及 `390×844` 手机端响应式适配。
- **P0 · 班底验收端 Windows 双击桌面客户端（`portal-desktop/` · Tauri 2）与离线验收闭环**：
  - 新增 `v2/portal/offline_review_pack.py`、`bandi portal export-review-pack` / `import-receipt` 及 FDE HTTP 接口，支持导出包含不可变快照、客户可见成品文件与全文件 SHA-256 清单的 `.bandi-review.zip`，并支持校验回导防篡改签收回执 `.bandi-receipt.json` 原子入账（快照漂移或 1 字节篡改 fail-closed 409 拒绝）。
  - 新建物理独立 Tauri 2 工程 `portal-desktop/`（直接复用 `../fde-portal/dist`，零复制前端代码、物理不含任何内部 `/fde/` 代码），支持「打开离线验收包 `.bandi-review.zip` 并导出 `.bandi-receipt.json`」与「在线直连顾问验收地址」双模式；提供 `scripts/build_portal_desktop.ps1` 构建脚本。
  - 增强 `bandi up --portal-only --lan --dry-run` 外发安全自检与可复制 `cloudflared`/Nginx HTTPS 最小配置片段，以及 FDE 工作台一键复制发给老板的微信操作话术。
- **P1 · 内部 FDE 工作台（`fde-ui`）「一屏一件事」分段重构与 4 项实景瑕疵修复**：
  - 顶层 `uiMode` 全量透传四页，压缩顶部引导条高度，四页全部通过轻量分段 Tab（`.subtab-bar`）将默认首屏收敛至单一主角并按需切换次级/专业面板。
  - 修复侧栏底部旋转徽章截断（改为横向 `内部工作台 · 本地鉴权`）、窄屏 Toast 遮挡 Logo、`HarnessStudioPanel` 长中文 AC 下拉框高度锁定 `<= 40px`、`ArdView` 关键假设联动与原始资料卡片多余留白。

## Capabilities

### New Capabilities
- `portal-desktop-client`: 独立 Tauri 2 Windows 双击客户验收桌面端与离线验收包（`.bandi-review.zip`）/ 防篡改签收回执（`.bandi-receipt.json`）端到端闭环，物理隔离内部工作台代码。

### Modified Capabilities
- `portal-boss-experience`: 净化老板白话体验（唯一顶栏开关、白话确认框、去英文缩写、首屏单行动焦点）、内嵌成果大图灯箱与画廊验收、首次进门设密条与平等双入口登录、手机端 `390×844` 适配。
- `client-portal`: 顶层扩展 `governance_tier_mode`/`evidence_previews`/`solo_signoff_allowed`（不改动不可变快照哈希）、新增受控安全成果预览端点、`solo_fast` 单人老板无死墙终验路径（保留 `enterprise_strict` 双签）、离线验收包导出与回执原子入账。
- `ui-and-cli-ergonomics`: 内部工作台 `fde-ui` 顶层 `uiMode` 全四页接线、四页「一屏一件事」分段 Tab 重构、4 项实景缺陷修复、FDE 侧离线验收包导出/回执导入与一键复制微信话术。
- `portal-exposure-and-autostart`: `bandi up --portal-only --lan --dry-run` 外发安全自检与可复制 `cloudflared` / Nginx HTTPS 最小配置片段输出。

## Impact

- **后端受影响模块**：`v2/portal/http_read.py`、`v2/portal/http_write.py`、`v2/portal/http_api.py`、`v2/portal/approvals.py`、`v2/portal/readiness.py`、`v2/portal/admin_cli.py`、新增 `v2/portal/offline_review_pack.py`、`v2/console/fde_routes_portal_admin.py`、`v2/fde/http_app.py`、`v2/fde/asgi_app.py`、`v2/bandi_cli.py`（零修改 `v2/portal/snapshots.py` 快照字段白名单、`v2/harness/`、`v2/harness_track2/`、`vendor/**`、`pyproject.toml` 核心依赖）。
- **前端与桌面端受影响模块**：`fde-portal/src/*`（首包 gzip 严格 `<= 82,000 B`）、`fde-ui/src/*`（首包 gzip 严格 `<= 105,000 B`）、新增独立顶层目录 `portal-desktop/` 与 `scripts/build_portal_desktop.ps1`。
- **测试与门禁影响**：新增 `tests/unit/test_v410_external_boss_portal_readiness.py`，保持全量既有单测、`VISIBLE_COPY`、`check_frontend_budgets.mjs` 与全部 6 项仓库硬门禁全绿。
