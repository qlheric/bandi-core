# Proposal: v1.5.0 Brushed Metallic UI Upgrade, Guided Next-Action Workflow, Command Palette & Client Portal Modularization

## Why
1. 现有 `fde-ui` 与 `fde-portal` 采用纯暗黑赛博枪灰（`#07090c` + 全屏 CRT 扫描线 + 荧光青网格 + 8–10px 极小等宽字），久坐审阅易疲劳，且客户验收门户气质偏内部监控工具而非商业双签交付台；
2. 内部 FDE 交付链跨越多个视图与 20+ 卡片，缺少基于后端 `delivery_gates` 阻塞项的「下一步推进牵引条」与跨项目/视图快速检索（`Ctrl+K`）；
3. `fde-portal/src/App.tsx` 膨胀至 1,024 行单文件，急需在严格守住既有静态安全契约（`test_portal_static.py`、`test_portal_otp_ui.py`）前提下进行模块化拆解，并统一客户侧中文主标与英文术语。

## What Changes
1. **双前端「沉稳浅金属质感（Anodized Titanium / Brushed Slate）」设计体系换代**：
   - `fde-ui/src/styles.css` 与 `fde-portal/src/styles.css` 默认切换为柔沉冷岩灰/阳极氧化铝浅金属主题（枪铁导航骨架 × 雾面浅钛银面板 × 1px 金属高光斜面线 × 沉稳钢青主色，绝不刺白，彻底移除 CRT 扫描线与荧光网格）；
   - 全面提升可读字阶（告别 8px/9px 蚂蚁字），并提供纯内存驱动（零 `localStorage`/`sessionStorage`）的「钛灰 / 枪铁暗色」一键切换；
   - 完整保留 `test_fde_ui_admin.py` 与 7/7 Chrome E2E 所需的全部类名与 DOM 契约。
2. **内部工作台流程牵引与快捷检索（`fde-ui`）**：
   - 新增 `fde-ui/src/components/NextActionBar.tsx`：基于 `engagement.stage`、`delivery_gates.release_blockers` 与 `readiness` 计算当前第一优先级推进动作与一键跳转目标；
   - 新增 `fde-ui/src/components/CommandPalette.tsx`：支持 `Ctrl+K` / `⌘K` 跨项目与视图/主题极速跳转（纯内存、无外链、无 storage）；
   - 接入 `fde-ui/src/App.tsx` 顶栏主题切换与快捷检索入口。
3. **客户门户模块化拆解与双签体验升级（`fde-portal`）**：
   - 将 `fde-portal/src/App.tsx`（1,024 行）的格式化/映射工具与独立视图面板拆至 `fde-portal/src/portalHelpers.ts` 与 `fde-portal/src/portalPages.tsx`，使 `App.tsx` 聚焦会话/四步客户阶段条/AC 审批/Go-Live OTP 核心安全状态机（`< 550` 行）；
   - 页签文案升级为中英双标（如 `概览 Overview`、`需求与验收 Requirements`、`交付证据 Evidence`、`变更与审批 Requests & Approvals`），零破坏所有静态与浏览器 E2E 断言。

## Non-Goals
- 不改动任何后端 API 路径、鉴权规则、OTP 安全语义或 `vendor/**` 冻结契约；
- 不在前端引入任何 `localStorage` / 外部 CDN / 第三方 UI 库依赖。
