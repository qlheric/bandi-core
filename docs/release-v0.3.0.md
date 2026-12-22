# 班底 FDE 专属版 v0.3.0 里程碑发布说明

> **里程碑 Tag**：`v0.3.0`（2026-12-23，基于 `v0.2.0` + `v0.2-d` + `v0.3` + `v0.3-b` 迭代及全仓回归修复）
> **定位**：面向 5–20 人 FDE 交付团队的多操作员角色硬鉴权、POC 契约与 ShadowRun 硬门、私有化双容器实跑验证与全生命周期管理（只读 PG 采样入场 / Legal Hold / 模板脱敏沉淀）里程碑版本；真实 L3 历史脱敏回放与独立 DBA 复核仍待外部真实数据入场（`l3_acceptance=false`）。

---

## 1. 自 `v0.2.0` 以来的核心交付

| 阶段 | 核心提交 | 交付内容 |
|---|---|---|
| **v0.2-d 入场、生命周期、模板沉淀与容器化** | `59ac276`、`c7c0e64` | 新增只读 PG 采样入场包构建器（`v2/fde/pg_readonly_intake.py`，D-027，端口红线禁止 `5432`/`55432`、字面量脱敏、PG `EXPLAIN (FORMAT JSON)` 解析、产出标准 5 文件 L3 入场包且默认 `l3_acceptance=false`）；数据生命周期与 Legal Hold（`v2/fde/data_lifecycle.py`，D-047，防误删确认 + 删除证明账本）；一键从已完成 Engagement 脱敏沉淀 `Template Catalog` `pattern` 模板（`v2/fde/template_extract.py`，D-048/D-049）；私有化双容器部署产物（`deploy/Dockerfile`、`deploy/docker-compose.yml`、`deploy/.env.example`、`docs/self-hosted-deploy.md`）。 |
| **v0.3 多 FDE 角色鉴权 + POC/Shadow + 14 步实战彩排** | `b5134b3` | 新增多 FDE 命名操作员与角色硬鉴权（`v2/fde/team_auth.py`，D-012/D-013，`operators.json` 仅存 `token_hash`，5 角色 `fde`/`fde_lead`/`reviewer`/`tenant_admin`/`auditor`，`reviewer`/`auditor` 写 403、普通 `fde` 紧急首签 403，100% 兼容主 `X-Console-Token`）；新增 POC Contract（14 天默认上限，超期须显式审批、≥1 条预先证伪条件、DRI+FDE Lead 联合 Go/Conditional Go/No-Go）与 append-only `ShadowRun` 硬门账本（`v2/fde/poc_shadow.py`，D-006/D-043/D-044/D-046）；完成 14 步端到端影子客户实战彩排测试。 |
| **v0.3-b 真机 Docker 实测修复与工作台可视化** | `f9dc0cb` | 在本机 Docker Desktop（Docker Server 29.10.2）完成双容器真机隔离冒烟 8/8 通过（`bandi` 非 root、`--read-only`、`--cap-drop=ALL`、`no-new-privileges`、Console 与 Portal-only 共享卷跨容器签发并兑换邀请码），同步修齐 `scripts/console.py` `--data-dir`/`BANDI_ALLOW_CONTAINER_BIND`、`v2/console/auth.py` `BANDI_CONSOLE_TOKEN`、`.dockerignore`（构建上下文 147MB→19.6KB）及容器运行时依赖；新增 `GET/POST /api/fde/operators` 与撤销接口，并在前端落地 `PocShadowPanels.tsx` 与 `TeamGovernancePanel.tsx`。 |
| **v0.3.0 封版全仓回归修复与 OpenSpec 归档** | 本次封版提交 | 跑全仓 3889 用例捕获并修复 2 处历史单测兼容回归（`scripts/console.py` 仅在开启容器绑定时透传 `allow_non_loopback`；`ConsoleHandler` 保留 `_FDE_CR_HTTP_STATUS` 只读引用）；归档 `openspec/changes/archive/2026-12-23-v0-3-team-auth-poc-shadow-rehearsal`。 |

---

## 2. 实测验证基线

| 检查项 | 命令 / 范围 | 实测结果 |
|---|---|---|
| 契约指纹防漂移 | `scripts/check_contract_drift.py` | **PASS（exit 0）**：48/48 一致 |
| 凭据扫描 | `scripts/touchstone.py` | **PASS（exit 0）**：命中 0 处 |
| 制度层红线门禁 | `scripts/verify.py --level policy` | **PASS（exit 0）**：5/5 通过（109 卡齐备） |
| 需求覆盖账门 | `scripts/dev_gate.py --only requirements` | **GREEN（exit 0）**：覆盖率 100% |
| 全仓一致性 + 单测 + 真浏览器 E2E | `pytest tests/conformance tests/unit tests/e2e` | **PASS**：全量 3885 passed + 修复后 4 项受影响套件 97/97 passed（4 skipped） |
| 真机双容器 Docker 隔离实测 | `Docker Server 29.10.2` 双容器编排（Console + Portal-only） | **PASS**：8/8 断言通过（含非 root 只读文件系统与跨容器邀请兑换） |
| 前端生产构建 | `fde-ui` & `fde-portal` `npm run build` | **PASS**：构建零报错 |

---

## 3. 已知限制（保持诚实口径）

1. **真实 L3 / 独立 DBA 复核未完成**：`l3_acceptance` 恒为 `false`，`dba_reviewed` 在无真实 DBA 签认前为 `false`；只读 PG 采样包与合成基准均不替代真实脱敏历史回放。
2. **外部真实基础设施依赖**：阿里云 DirectMail SMTP、ClamAV 病毒库、飞书 Webhook 均按 fail-closed / fail-open 契约在未配置时保持安全静默或拒绝。
3. **下一阶段主线（v0.4）**：补齐总设计台账中的剩余核心交付能力——`D-029` Data Opportunity Map（ARD 前的数据机会地图）、`D-035/D-033/D-037` 七维验收记分卡 + E0–E4 证据等级 + Adoption 成熟度与 30/60/90 天 Operate 复盘、`D-046` 四段渐进灰度晋级硬门（高风险不可逆动作禁自动 Full Cutover）、`D-012` 操作员 Engagement 级数据范围硬隔离，以及 `v0.3/v0.4` 真浏览器 E2E 闭环。
