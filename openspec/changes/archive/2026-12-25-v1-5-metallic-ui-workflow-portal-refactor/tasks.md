# Tasks: v1.5.0 Brushed Metallic UI Upgrade, Guided Next-Action Workflow, Command Palette & Client Portal Modularization

- [x] 1. 建档 `v1.5.0` OpenSpec 变更并通过 `openspec validate --strict` 校验
- [x] 2. 升级 `fde-ui/src/styles.css` 为沉稳浅金属质感主题（去 CRT 扫描线、提可读字阶、支持内存切换深枪铁暗色），落地 `NextActionBar.tsx` 与 `CommandPalette.tsx` 并接入 `fde-ui/src/App.tsx`
- [x] 3. 拆解 `fde-portal/src/App.tsx` 至 `portalHelpers.ts` / `portalPages.tsx`（守住全部静态安全与 OTP 契约），同步升级 `fde-portal/src/styles.css` 为沉稳金属商业双签门户与内存主题切换
- [x] 4. 补齐 `tests/unit/test_fde_v15_metallic_ui_workflow_portal.py` 静态/构建/主题安全测试，执行双前端构建、真机 Chrome 桌面/移动渲染截图视觉对比验收与 7/7 Chrome E2E 回归
- [x] 5. 同步 `docs/release-v1.5.0.md`、`README.md`、`docs/README.md`、`docs/requirements-map.json`、`docs/signoff.json`，归档 OpenSpec 并本地封板 `v1.5.0`
