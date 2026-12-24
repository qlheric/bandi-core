# Tasks: v1.4.0 Open-Source Showcase, Explorable Architecture, Zero-Customer Demo Playbook & OSS Governance Pack

- [x] 1. 创建 `v1.4.0` OpenSpec 变更并通过 `openspec validate --strict` 校验
- [x] 2. 落地一键零外部数据 Demo 沙箱生成器（`scripts/demo_v14_sandbox.py` + CLI `fde demo-prepare`）与开源安全/贡献治理件（`SECURITY.md`、`CONTRIBUTING.md`、`.gitignore` 白名单）
- [x] 3. 制作零外链离线交互展示页（`docs/showcase/index.html`）、独立可探索 SVG 架构图（`docs/showcase/architecture.html`）与 5 分钟标准演示剧本（`docs/showcase/demo-playbook.md`）
- [x] 4. 补齐 `tests/unit/test_fde_v14_showcase_demo_oss.py` 静态离线安全、脱敏与端到端沙箱测试，并用本机 Chrome 完成桌面（1440px）与移动端（375px）渲染及截图视觉自验
- [x] 5. 同步 `docs/release-v1.4.0.md`、`README.md`、`docs/README.md`、`docs/requirements-map.json`、`docs/signoff.json`，执行全量回归、Chrome E2E、PG16 烟雾与全套门禁，归档 OpenSpec 并本地封板 `v1.4.0`
