## ADDED Requirements

### Requirement: 双前端沉稳浅金属质感体系与零持久化双主题切换（v1.5.0）
内部工作台（`fde-ui`）与客户验收门户（`fde-portal`）MUST 默认采用低眩光沉稳浅金属视觉主题（移除全屏 CRT 扫描线与荧光网格），支持用户一键切换至深枪铁暗色主题，且 MUST 不引入任何 `localStorage` / `sessionStorage` / 外部字体或 CDN 依赖。

#### Scenario: 默认沉稳浅金属渲染与纯内存主题切换
- **WHEN** FDE 或客户打开 `fde-ui` 或 `fde-portal`
- **THEN** 界面默认呈现低眩光浅钛金属工作区与高可读字阶（无 CRT 扫描线），点击主题切换按钮后即时切换 `[data-theme="dark"]` 深枪铁模式，且全源码零 `localStorage`、零 `console.*`（Portal）、零外部 URL。

### Requirement: 内部工作台阶段驱动下一动作牵引条与快捷命令面板（v1.5.0）
`fde-ui` MUST 在项目详情顶部基于后端 `delivery_gates.release_blockers` 与 `engagement.stage` 提供确定性的下一步推进牵引条（`NextActionBar`），并提供 `Ctrl+K` 快捷检索面板（`CommandPalette`）支持跨项目、视图与主题切换。

#### Scenario: 基于阻塞项给出下一步直达动作
- **WHEN** 操作员打开任一未放行项目（如 `draft` 或存在 `ard_not_locked` / `ac_uncovered` / `release_unpublished` 阻塞）
- **THEN** `NextActionBar` MUST 如实映射当前首要阻塞项与直达按钮（绝不将未通过门禁误判为就绪），点击即可跳转至对应处理视图。

### Requirement: Client Portal 前端模块化拆解与安全契约零退化（v1.5.0）
`fde-portal` MUST 将非核心页面渲染与工具函数拆出 `App.tsx`（保持 `App.tsx < 600` 行），同时完整保留客户四步阶段条、AC 快照 SHA 绑定、Go-Live 邮箱 OTP 内存清零及登出后清 CSRF 全部安全契约。

#### Scenario: Portal 模块化后全部安全守护与浏览器 E2E 通过
- **WHEN** 执行 `test_portal_static.py`、`test_portal_otp_ui.py` 与 `tests/e2e/` 浏览器 E2E
- **THEN** 全部静态源码安全守护、OTP 流程与 7/7 Chrome 端到端测试 MUST 100% 通过。
