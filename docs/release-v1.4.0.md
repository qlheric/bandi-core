# Bandi FDE v1.4.0 发布说明

> **发布日期**：2026-12-25 · **基于**：`v1.3.0`（`539b47d`）
> **主题**：离线零外链交互产品展示页、全屏可探索 SVG 架构图谱、一键零外部数据 5 分钟现场 Demo 沙箱与开源安全/协作治理包

---

## 1. 核心变更一览

### 1.1 离线零外链交互展示页（`docs/showcase/index.html`）
- **纯离线气隙可用**：零外部 CDN、零 Google Fonts 外链、零第三方追踪脚本，断网环境双击即完整渲染，桌面（1440px）与移动视口（320 / 375 / 414 / 768px）零横向滚动溢出。
- **真实数据与互动能力**：
  - 顶部实测台账全部源自仓内可复现命令，明确保持 `zero_external_customer_data=true`、`l3_acceptance=false`、`dba_reviewed=false`、`l3_real_acceptance_count=0` 诚实口径；
  - **双面物理隔离拓扑简图**（可开关数据流示踪，尊重 `prefers-reduced-motion`）与 **五岗位 × 数据密级 × 执行器策略仿真台**（还原 `D-007`、`TASK-059`、`BANDI_STRICT_CLOUD_DATA_LEVEL=1` 与 `D-023` 跨家族独立评审回避规则）；
  - **15 步零外部客户数据内部 Shadow Dogfooding 交互式交付账本**（按 5 阶段筛选，点击查看每步领域模块、硬门禁、实测输出与 CLI 命令）；
  - **客户可见白名单 vs 内部隔离面边界对照**、双只读内置加速器展示与 4 步可一键复制的 5 分钟现场 Demo 命令。

### 1.2 独立全屏可探索 SVG 架构图谱（`docs/showcase/architecture.html`）
- 覆盖 5 大架构分区（内部控制面 `18086` / 客户 Portal-only `18087` / 执行与本地推理 / 文件真源与锁序 / 私有化运维与门禁）共 18 个可点击架构节点；
- 支持缩放（`55%–165%`）、5 层聚焦高亮、亮/暗画布切换、点击节点即时查看源码路径/安全红线/环境变量，以及一键导出纯矢量 `.svg` 文件。

### 1.3 一键零外部客户数据 5 分钟 Demo 沙箱与现场剧本
- 新增 `scripts/demo_v14_sandbox.py` 并在 `scripts/fde_cli/ops_cmds.py` 接入 `fde demo-prepare --sandbox <EMPTY_DIR> [--summary-out <JSON>]`；
  - 在隔离空沙箱中一键完成 15 步内部自举、独立验真离线 HTML 交付报告（64 位 SHA-256）与离线 ZIP 交接包，可选导出零本机路径、零邮箱、零密钥的脱敏摘要 JSON；
  - 非空目录触发 `sandbox_not_empty` fail-closed 保护，绝不覆盖生产数据目录。
- 新增 `docs/showcase/demo-playbook.md`：提供 0:00–5:00 逐分钟演示脚本、预期输出与 6 个客户高频安全质疑的标准应答速查表。

### 1.4 仓库级开源安全与协作治理包
- 新增 `SECURITY.md`（fail-closed 安全设计红线、支持版本线与 Private Vulnerability Reporting 漏洞披露流程）与 `CONTRIBUTING.md`（OpenSpec SDD 变更流程、R1–R6 红线、`uv` 开发环境与提交前必跑门禁），并在 `.gitignore` 白名单精准放行。

---

## 2. 实测验证证据（2026-12-25）

- **全套 FDE 单元测试回归**（`tests/unit/test_fde_*.py`，含新增 `test_fde_v14_showcase_demo_oss.py` 3/3）：**1,535 passed, 0 failed**（承接 `v1.3.0` 全仓 3,578 单测基线，`v2/`/`fde-ui/`/`fde-portal/` 零改动）；
- **一键 Demo 沙箱实跑**（`uv run python scripts/demo_v14_sandbox.py`）：**15/15 PASS**，64 位 `html_report_sha256` 与 `handover_bundle` 双独立验真通过，脱敏摘要零本机路径/零邮箱；
- **真机无头 Chrome 桌面/移动渲染与交互自验**：在 `1440×900`、`375×812`、`320×680` 下分别实测 `docs/showcase/index.html` 与 `docs/showcase/architecture.html`，0 JS 错误、0 水平溢出、所有交互断言与截图视觉验收通过；
- **真机 Chrome E2E**（`uv run pytest tests/e2e/ -q`）：**7 passed, 0 failed**；
- **全套门禁**：`verify.py --level policy` **5/5**、`check_contract_drift.py` **48/48**、`touchstone.py` **0 命中**、`check_supply_chain.py` **5/5**、`fde.py preflight` **ready=true (exit 0)**、`dev_gate.py --only requirements` **GREEN**；
- **OpenSpec 活规格**：`2026-12-25-v1-4-showcase-demo-playbook-oss-pack` 已严格校验并归档合并至 `openspec/specs/fde-domain/spec.md`。

---

## 3. 诚实边界声明

- 展示页、架构图与 Demo 沙箱全程零外部客户数据，零外部网络资产加载，严格保持 **`l3_acceptance=false`**、**`dba_reviewed=false`**、**`l3_real_acceptance_count=0`**。
- 零新增第三方 Python/npm 运行依赖。
