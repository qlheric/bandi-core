# Proposal: Bandi FDE v1.3.0 — 内部自举 Shadow Dogfooding、单文件离线 HTML 交付报告、第二只读加速器模板与 ClamAV 守护进程提速

## Why
`v1.2.0` 已具备完整的 K8s/Helm 私有化运维底座、探针/脱敏指标、D-031 只读索引与云派发硬策略，但在高质感客户交付物、跨场景模板复用验证、零冷启动病毒扫描与自身全链路自举演练方面仍有四项高价值补齐项：
1. **缺少离线可读的高管/客户验收报告**：`handover-export` 产出机器验真 ZIP 包，但客户业务 DRI、风控与高管需要一份离线双击即可打开/打印 PDF 的单文件自包含 HTML 交付与验收报告（零外链、严格脱敏、防 XSS、内置 SHA-256 指纹）。
2. **Portal 上传病毒扫描冷启动慢**：`clamscan` 每次上传冷启动加载官方病毒库耗时长达 10–15s，生产高并发场景急需支持常驻 `clamdscan --fdpass` 守护进程 CLI 模式与纯标准库 TCP `clamd` `zINSTREAM` 协议直连模式（继续严守 fail-closed 与防 SSRF 红线）。
3. **只读加速器模板种类单一**：目前仅围绕只读 PostgreSQL 索引顾问，缺少面向企业运维与 SLA 漂移诊断的第二类内置只读诊断引擎与模板种子（遵守 D-048 / D-049 诚实原则：初始按 `pattern` 草案落盘并由 `evaluate_template` 真实评估，绝不伪造客户复用）。
4. **缺少零外部数据的内部 Shadow Dogfooding 全链路自举演练**：需要一套以 `bandi-core` 自身为交付对象的隔离全链路自举剧本，在不引入任何外部客户数据、保持 `l3_acceptance=false / dba_reviewed=false` 的前提下，每次发版一键实跑全生命周期全部核心组件（立项→激活→DataOpp→ARD→门禁→Manifest→POC→EvalRun→Shadow/Canary→Scorecard→Portal发布→HTML报告→交接包验真→SQLite索引对账→备份恢复演练→巡检→Preflight）。

## What Changes
1. **ClamAV 守护进程提速（`v2/portal/scanner.py` + `v2/portal/clamd_scanner.py` + `v2/portal/http_api.py`）**：
   - `v2/portal/scanner.py` 保持全部现有静态卫生与 `safe_config_status` 契约，新增 `mode="clamdscan"`（通过 `PORTAL_SCANNER_MODE=clamdscan` 或识别 `clamdscan` 可执行名自动附加 `--fdpass`）；
   - 新增独立纯标准库模块 `v2/portal/clamd_scanner.py` 实现 TCP `clamd` `zINSTREAM` / `zPING` 协议（默认仅放行回环，显式 `PORTAL_SCANNER_CLAMD_ALLOW_PRIVATE_NET=1` 放行 RFC1918 私网，严禁公网与 `169.254.0.0/16` 元数据地址，所有异常一律 fail-closed）；接入 `http_api._scanner`。
2. **单文件离线 HTML 客户交付与验收报告（`v2/fde/handover_report.py` + HTTP + CLI + fde-ui）**：
   - 新增纯标准库 `v2/fde/handover_report.py`：遵循与交接包同等脱敏边界（排除 `visibility="internal"` 证据、邮箱、令牌、OTP、绝对路径），全量 `html.escape` 防 XSS、纯内联样式零外链、含报告正文 SHA-256 指纹与诚实 `l3_acceptance=false / dba_reviewed=false` 声明；坏 Manifest 或坏事件账 fail-closed 拒绝导出；
   - 接入 `GET /api/fde/engagements/{eid}/handover-report`（受内部读鉴权与 `engagement_scopes` 保护，只读零写盘）、CLI `fde handover-report <eid> --out <file.html>` 与 `fde-ui` 作战台下载按钮。
3. **第二个内置只读诊断引擎与模板种子（`v2/fde/sla_triage_accelerator.py` + CLI）**：
   - 提供纯标准库只读日志与 SLA 漂移诊断引擎（`analyze_sla_logs`，脱敏采样输入、识别延迟分位漂移/错误爆发/超时集群、输出只读止血与回滚检查清单，严禁执行任何生产写动作）；
   - 提供内置双只读模板目录种子构造器（`pg-readonly-index-advisor` 与 `readonly-log-sla-triage`）及 CLI `fde template-seed-builtins`（初始强制 `level="pattern"`，绝不伪造客户复用记录）。
4. **零外部数据的内部 Shadow Dogfooding 全链路自举演练（`v2/fde/shadow_dogfood.py` + `scripts/smoke_v13_internal_dogfood.py` + CLI）**：
   - 新增隔离目录全链路自举内核 `run_internal_shadow_dogfood(repo_root, sandbox_dir)` 与 CLI `fde dogfood-run`，一键走通 15 个 FDE 核心闭环步骤并输出机器可读诊断报告，全程零真实客户数据且 `l3_acceptance=false / dba_reviewed=false`。

## Impact
- 零新增第三方运行依赖（纯 Python 标准库）。
- 100% 保持现有 `test_portal_scanner.py`、`test_portal_scanner_integration.py`、`test_fde_ui_admin.py`、`verify.py` R1/R2/R6、`check_contract_drift.py`、`touchstone.py` 与 `check_supply_chain.py` 全绿。
- 严格保持诚实边界：`l3_acceptance=false`、`dba_reviewed=false`、`l3_real_acceptance_count=0`。
