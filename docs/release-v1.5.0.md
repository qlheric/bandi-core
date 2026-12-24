# Bandi FDE v1.5.0 发布说明

> **发布日期**：2026-12-25 · **基于**：`v1.4.0`（`c998bf9`）
> **主题**：双前端「沉稳浅金属质感（Anodized Titanium × Brushed Gunmetal）」视觉换代、内部工作台阶段下一动作牵引条与 `Ctrl+K` 快捷检索面板、Client Portal 模块化拆解与商业双签体验升级

---

## 1. 核心变更一览

### 1.1 双前端沉稳浅金属设计体系（`fde-ui/src/styles.css` + `fde-portal/src/styles.css`）
- **去赛博黑底，立沉稳金属骨架**：彻底移除旧版全屏 CRT 扫描线（`body::before`）、荧光青网格线（`body::after`）与刺眼霓虹阴影，默认切换为低眩光「**深枪铁导航导轨 × 雾面阳极氧化钛灰面板 × 1px 金属高光斜面线**」双金属工业质感；
- **人本化可读字阶**：告别旧版 `8px/9px` 极小等宽蚂蚁字，正文提升至 `14.5px`、辅助元信息提升至 `11.5–12.5px`，对比度清晰、久坐审阅不疲劳；修复 `StageTrack` 自适应铺满与 `EVIDENCE BUS` 长类型标签列宽防重叠；
- **零持久化双主题切换**：双端顶栏均提供「深枪铁 / 浅钛灰」一键切换，纯 React 内存状态驱动（零 `localStorage` / `sessionStorage` / 外部 CDN / 外部字体），暗色模式同步升级为无扫描线的沉稳拉丝枪铁风。

### 1.2 内部工作台阶段牵引与快捷命令面板（`fde-ui`）
- **阶段下一动作牵引条（`fde-ui/src/components/NextActionBar.tsx`）**：挂载于项目 `StageTrack` 下方，直接基于后端 `engagement.stage`、`delivery_gates.release_blockers` 与 `operate_blockers` 推导当前首要推进步骤，提供直达对应视图的主操作按钮（绝不将未通过门禁误判为就绪）；
- **全局快捷检索面板（`fde-ui/src/components/CommandPalette.tsx`）**：支持 `Ctrl+K` / `⌘K` 与顶栏按钮呼出，键盘 `↑/↓/Enter/Esc` 极速检索全部项目、当前项目四视图与外观切换（纯内存无 storage）。

### 1.3 Client Portal 模块化拆解与商业双签升级（`fde-portal`）
- **`fde-portal/src/App.tsx` 结构瘦身（`1,024 → 571` 行，-453 行）**：
  - 抽离格式化/状态映射与派生计算至 `fde-portal/src/portalHelpers.ts`；
  - 抽离通用面板、页头、概览汇总卡、ARD 卡片、证据页、CR 列表/表单与隔离上传区至 `fde-portal/src/portalPages.tsx`；
  - `App.tsx` 专注会话兑换、客户四步阶段条、AC 快照 SHA 绑定、Go-Live 邮箱 OTP 内存清零及登出清理，完整守住既有全部静态与浏览器 E2E 安全契约；
- **商业双签视觉与中英双标导航**：客户侧导航与页头呈现清晰中文主标（`项目概览`、`需求与验收`、`交付证据`、`变更与审批`）配英文术语副标及当前快照 SHA 指纹，同时严格保持既有 E2E 选择器契约零破坏。

---

## 2. 实测验证证据（2026-12-25）

- **双前端生产构建**：`fde-ui`（44 modules，0 错误）与 `fde-portal`（32 modules，0 错误）；
- **前端与 Portal 静态安全守护 + `v1.5.0` 新增单测**：`tests/unit/test_fde_v15_metallic_ui_workflow_portal.py`（3/3）+ 全部 8 组既有前端/Portal 静态守护（`157 passed, 0 failed`）；
- **真机 Chrome 浏览器 E2E**（`uv run pytest tests/e2e/ -q`）：**7 passed, 0 failed**；
- **真机 Chrome 视觉与交互验收**：在隔离沙箱真服下对 `fde-ui`（浅钛灰 / `Ctrl+K` 面板 / 深枪铁暗色）与 `fde-portal`（浅钛灰商业双签）实拍截图复检，0 JS 报错、0 水平溢出、`NextActionBar` / `CommandPalette` / 主题切换均实测通过；
- **提交后全套门禁**：`dev_gate` **GREEN**、`verify.py --level policy` **5/5**、`check_contract_drift.py` **48/48**、`touchstone.py` **0 命中**、`check_supply_chain.py` **5/5**；
- **OpenSpec 活规格**：`2026-12-25-v1-5-metallic-ui-workflow-portal-refactor` 已严格校验并归档合并至 `openspec/specs/fde-domain/spec.md`。

---

## 3. 诚实边界声明

- 本版本仅升级双前端交互、视觉体系与模块化结构，未触动后端 `v2/` 运行时状态机与安全策略；继续保持零外部客户数据、`l3_acceptance=false`、`dba_reviewed=false`、`l3_real_acceptance_count=0`。
- 零新增第三方运行依赖（`package-lock.json` 与 `uv.lock` 零膨胀）。
