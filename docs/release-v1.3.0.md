# Bandi FDE v1.3.0 发布说明

> **发布日期**：2026-12-24 · **基于**：`v1.2.0`（`1bbf24e`）
> **主题**：零外部客户数据内部 Shadow Dogfooding（15 步全链路自举）、单文件离线防篡改 HTML 客户交付/验收报告、第二个内置只读诊断加速器与诚实 `pattern` 模板种子、ClamAV 守护进程加速（`clamdscan --fdpass` + 纯标准库 TCP `clamd` `zINSTREAM` 直连）

---

## 1. 核心变更一览

### 1.1 零外部客户数据内部 Shadow Dogfooding（`v2/fde/shadow_dogfood.py` + `scripts/smoke_v13_internal_dogfood.py`）
- 在完全隔离的空沙箱内让 `bandi-core` 对自身执行 **15 步端到端全生命周期自举验收**：
  1. D-003 准入立项与激活 → 2. Discovery / Capability / Handover 三门禁落盘 → 3. Data Opportunity Map 与 ARD v1 锁版 → 4. `SolutionManifest`（`tier=L0 v1.3.0`）→ 5. POC 14 天契约联合落定 `go` → 6. 确定性 `EvalRun` PASS 与锚定证据/GoLivePacket → 7. ShadowRun 四段灰度门（`current_max_stage=canary`）→ 8. 七维记分卡 + 只读 SLA 加速器 + 幂等双模板种子 → 9. Client Portal 显式发布快照 → 10. 单文件离线 HTML 交付报告独立验真 → 11. 离线交接 ZIP 归档独立验真 → 12. D-031 SQLite 只读索引投影一致性核对 → 13. 一致性备份与独立空沙箱恢复演练 → 14. Operate 自动回归巡检（`pass_rate=1.0`）→ 15. `preflight` 预检与 L3 诚实边界核查。
- **零外部客户数据、严防污染生产数据目录**：拒绝写入非空目录（`sandbox_not_empty` fail-closed），且硬性断言 `zero_external_customer_data=true`、`l3_acceptance=false`、`dba_reviewed=false`、`l3_real_acceptance_count=0`。
- 入口：`uv run python scripts/smoke_v13_internal_dogfood.py` 或 `uv run python scripts/fde.py dogfood-run --sandbox <EMPTY_DIR> --json`。

### 1.2 单文件离线 HTML 客户交付/验收报告（`v2/fde/handover_report.py`）
- 面向客户高管与审计归档场景生成**单文件自包含、零外部链接、零 `<script>`、全量 HTML 转义（抗 XSS）**的交付与验收报告；
- **严格客户面脱敏与防篡改**：
  - 仅导出 `visibility == "client"` 证据，自动剥离所有内部证据、原始文件系统路径与邮箱地址；
  - 报告头部嵌入 `<meta name="bandi-report-sha256" content="...">` 与底部哈希声明，任何单字节篡改均可被 `verify_handover_report_html` 离线检出；
  - 损坏的 `SolutionManifest` 或 `events.jsonl` 触发 fail-closed 错误，绝不生成“半截假绿报告”；
  - 显式如实展示 `l3_acceptance`、`dba_reviewed`、当前真实度阶梯与最大允许灰度阶段。
- **全通道打通**：
  - HTTP：`GET /api/fde/engagements/{engagement_id}/handover-report`（JSON 元数据 + HTML，加 `?format=html` 返回 `text/html` 附件下载，严格遵守 `engagement_scopes` 项目级隔离与 Portal-only 404）；
  - CLI：`fde handover-report <EID> --out <report.html>` 与 `fde handover-report-verify <report.html>`；
  - Web UI：`fde-ui` 项目概览页新增「导出离线 HTML 报告」一键下载按钮（`fde-ui/src/api.ts` + `OverviewView.tsx`）。

### 1.3 第二个内置只读诊断加速器与诚实 `pattern` 模板种子（`v2/fde/sla_triage_accelerator.py`）
- 新增只读日志/接口延迟与 SLA 排障分析引擎 `analyze_sla_logs`：
  - 基于纯确定性统计（P50/P95/P99 延迟漂移、5xx 错误率突刺、按错误签名/接口聚合的失败聚类），输出只读排障步骤清单；
  - 始终保持 `readonly_only=true`、`l3_acceptance=false`、`dba_reviewed=false`，绝不越界写客户系统；
- 提供幂等内置模板种子 `seed_builtin_templates`（覆盖 `pg-readonly-index-advisor` 与 `readonly-log-sla-triage` 两套只读加速器），严格落为 `level="pattern"` 且 `reuse_evidence=[]`，绝不伪造客户复用记录；
- CLI 入口：`fde sla-triage --input <samples.json>` 与 `fde template-seed-builtins`。

### 1.4 ClamAV 守护进程扫描加速（`v2/portal/scanner.py` + `v2/portal/clamd_scanner.py` + `v2/portal/http_api.py`）
- 解决生产环境 `clamscan` 每次上传约 13s 病毒库冷启动瓶颈，新增两条零第三方依赖、完全 fail-closed 的常驻守护进程通道：
  1. **`clamdscan --fdpass` 模式（`v2/portal/scanner.py`）**：支持 `PORTAL_SCANNER_MODE=clamdscan` 或按可执行文件名自动识别，附加 `--fdpass` 跨只读/非 root 容器透传文件描述符；完整保持 `safe_config_status()` 既有 6 字段固定契约与零网络静态卫生边界；
  2. **纯标准库 TCP `clamd` `zINSTREAM` 直连（`v2/portal/clamd_scanner.py`）**：零进程 fork，直连常驻 `clamd:3310`；默认仅允许回环地址（`127.0.0.1` / `::1` / `localhost`），显式设置 `PORTAL_SCANNER_CLAMD_ALLOW_PRIVATE_NET=1` 时仅放行 RFC1918 私网 IP 及受控内网服务名，永久硬拒绝公网 IP、`169.254.0.0/16` 云元数据与 IPv4-mapped IPv6 元数据地址；
- `v2/portal/http_api.py:_scanner` 在未配置 CLI 扫描器时自动回退解析 `PORTAL_SCANNER_CLAMD_ADDR`，任何非法配置或通信异常均 fail-closed 返回拒绝/失败且不回显服务端错误原文。

---

## 2. 实测验证证据（2026-12-24）

- **全仓 Python 单元测试**（`uv run pytest tests/unit/ -q`）：**3,578 passed, 0 failed, 4 skipped**（含新增 4 项 `v1.3.0` 全链路与红队单测，零回归）；
- **零外部数据内部 Shadow Dogfooding 烟雾**（`uv run python scripts/smoke_v13_internal_dogfood.py`）：**15/15 PASS**（`zero_external_customer_data=true`, `l3_acceptance=false`, `dba_reviewed=false`, `l3_real_acceptance_count=0`, `current_max_stage=canary`, `current_level=L2`）；
- **真机 Chrome 浏览器 E2E**（`uv run pytest tests/e2e/ -q`）：**7 passed, 0 failed**；
- **隔离 PG16 Docker 反事实联调**（`uv run python scripts/smoke_v06_counterfactual_pg_docker.py`）：**PASS**（port `56433`，`-81.88%` cost，`Seq Scan → Index Scan`，`l3_acceptance=false, dba_reviewed=false`）；
- **双前端生产构建**：`fde-ui`（42 modules）与 `fde-portal`（30 modules）均 0 错误；
- **全套门禁**：`verify.py --level policy` **5/5**、`check_contract_drift.py` **48/48**、`touchstone.py` **0 命中**、`check_supply_chain.py` **5/5**、`fde.py preflight` **ready=true (exit 0)**、`dev_gate.py --only requirements` **GREEN**；
- **OpenSpec 活规格**：`2026-12-24-v1-3-dogfood-html-report-accelerator-clamd` 已严格校验并归档合并至 `openspec/specs/fde-domain/spec.md`。

---

## 3. 诚实边界声明

- 本版本全程不接触任何真实外部客户数据或业务试点；所有 L3 相关口径始终保持 **`l3_acceptance=false`**、**`dba_reviewed=false`**、**`l3_real_acceptance_count=0`**。
- 内置双只读模板种子仅沉淀为 `level="pattern"` 且 `reuse_evidence=[]`，绝不虚构客户复用升级。
- 零新增第三方运行依赖（纯 Python 3.12 标准库 + 现有 React/Vite 依赖，`uv.lock` 与双前端锁文件零膨胀）。
