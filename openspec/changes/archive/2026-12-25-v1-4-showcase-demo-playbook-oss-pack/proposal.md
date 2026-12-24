# Proposal: v1.4.0 Open-Source Showcase, Explorable Architecture, Zero-Customer Demo Playbook & OSS Governance Pack

## Why
`v1.0.0`–`v1.3.0` 已补齐 FDE 交付 OS 的核心控制面、本地隔离执行桥、企业 OIDC RS256/JWKS、PSS Restricted K8s/Helm 基线、D-031 可丢弃 SQLite 只读索引、ClamAV 守护进程加速、单文件离线 HTML 交付报告与 15 步零外部客户数据内部自举。但在对外开源展示、客户售前/技术架构评审以及 5 分钟免配置实机演示场景下，仍缺少：
1. 一份**离线自包含、零外部 CDN/字体外链、数据全部源自仓内真实验证结果**的交互式产品展示页与可探索 SVG 架构图；
2. 一条**零外部客户数据的一键沙箱 Demo 准备命令**（`scripts/demo_v14_sandbox.py` / `fde demo-prepare`）与标准化 5 分钟现场演示剧本；
3. 仓库级开源安全与协作治理件（`SECURITY.md`、`CONTRIBUTING.md`）以及统一 Release 展示准备。

## What Changes
1. **一键零外部客户数据 Demo 沙箱引擎**：新增 `scripts/demo_v14_sandbox.py` 并在 `scripts/fde_cli/ops_cmds.py` 暴露 `fde demo-prepare`，基于 `v2/fde/shadow_dogfood.py` 在隔离空沙箱中一键生成完整 15 步自举数据、已验真离线 HTML 交付报告、已验真离线 ZIP 归档包与脱敏摘要 JSON；强制非空目录 fail-closed，严格保持 `zero_external_customer_data=true`、`l3_acceptance=false`、`dba_reviewed=false`、`l3_real_acceptance_count=0`。
2. **离线自包含交互展示页与可探索架构图**：
   - `docs/showcase/index.html`：明亮工业编辑风、零外链/零外部脚本/零追踪、内置双面隔离架构与五岗位策略规则模拟器、15 步自举交互时间轴、交付物边界对照、5 分钟 Demo 剧本与诚实边界声明，桌面与 320/375/414/768px 移动端零横向溢出。
   - `docs/showcase/architecture.html`：独立可探索 SVG 系统架构图（支持缩放/重置、暗亮切换、分层高亮与 SVG 导出，零外链离线可用）。
3. **5 分钟标准演示剧本与开源治理件**：
   - 新增 `docs/showcase/demo-playbook.md`、`SECURITY.md`、`CONTRIBUTING.md`（在 `.gitignore` 白名单精准放行根级治理件）。
   - 同步 `docs/release-v1.4.0.md`、`README.md`、`docs/README.md`、`docs/requirements-map.json`、`docs/signoff.json`。

## Non-Goals
- 不引入任何外部 CDN 资源、第三方分析脚本或新增 Python/npm 运行依赖；
- 不引入任何真实外部客户业务数据或伪造客户案例/L3 验收指标；
- 不改动 `vendor/**` 冻结契约与核心 `v2/` 运行时状态机。
