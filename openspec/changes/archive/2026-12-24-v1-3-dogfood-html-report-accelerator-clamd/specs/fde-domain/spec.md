## ADDED Requirements

### Requirement: ClamAV Daemon Acceleration via clamdscan and clamd INSTREAM (v1.3.0 · D-045)
Portal 上传扫描器 MUST 在保持 `v2/portal/scanner.py` 原有 `clamscan` 行为与静态卫生约束不变的前提下支持 `clamdscan --fdpass` 守护进程模式（通过 `PORTAL_SCANNER_MODE=clamdscan` 或识别 `clamdscan` 可执行名），并 MUST 通过独立纯标准库模块 `v2/portal/clamd_scanner.py` 支持 TCP `clamd` `zINSTREAM` 协议直连与 `zPING` 探活；`clamd` 地址校验 MUST 默认仅放行回环（仅显式允许私网时放行 RFC1918）且硬拦截公网与 `169.254.0.0/16` 元数据地址，所有连接、超时或协议异常均 MUST fail-closed。

#### Scenario: clamdscan fdpass and loopback clamd INSTREAM scan clean, infected, and reject unsafe targets
- **WHEN** 配置 `PORTAL_SCANNER_MODE=clamdscan` 构造命令，或配置回环 `PORTAL_SCANNER_CLAMD_ADDR` 扫描干净/染毒文件，或配置公网/云元数据 `clamd` 地址
- **THEN** `clamdscan` 命令 MUST 包含 `--fdpass`，回环 `zINSTREAM` MUST 准确返回 `"clean"` / `"rejected"` 且无子进程冷启动开销，公网或元数据地址 MUST fail-closed 拒绝并返回 `invalid_config`。

### Requirement: Offline Single-File Desensitized HTML Handover Report (v1.3.0 · D-036 / D-038)
系统 MUST 通过 `v2/fde/handover_report.py`、受鉴权只读端点 `GET /api/fde/engagements/{eid}/handover-report` 与 CLI `handover-report` 导出纯内联零外链单文件 HTML 客户交付与验收报告；报告 MUST 仅包含白名单客户可见信息（排除 `visibility="internal"` 证据、邮箱、密钥、OTP 与服务器绝对路径），全量执行 HTML 转义防 XSS、附带报告内容 SHA-256 指纹与诚实 `l3_acceptance`/`dba_reviewed` 声明，在 `SolutionManifest` 或 `events.jsonl` 损坏时 MUST fail-closed 拒绝生成。

#### Scenario: HTML handover report strips internal evidence, escapes XSS, and blocks corrupt state
- **WHEN** 对包含内部证据、潜在 HTML/Script 注入字符与客户可见证据的 Engagement 导出离线 HTML 报告，或在 `events.jsonl` 被篡改后尝试导出
- **THEN** 正常导出的单文件 HTML MUST 不含任何外部 URL/内部证据/未转义 `<script>` 标签并带有效 64 位 SHA-256 指纹；损坏状态 MUST 被 fail-closed 拒绝。

### Requirement: Second Built-In Read-Only Accelerator Template and SLA Triage Engine (v1.3.0 · D-048 / D-049)
系统 MUST 通过 `v2/fde/sla_triage_accelerator.py` 提供第二类内置只读诊断能力（日志与 SLA 漂移只读诊断引擎 `analyze_sla_logs`，脱敏采样输入并输出延迟漂移、错误聚类与只读回滚/止血检查清单，严禁执行生产写操作）及内置模板目录种子（`pg-readonly-index-advisor` 与 `readonly-log-sla-triage`）；种子入库 MUST 严格遵守 D-048/D-049 诚实原则，以 `level="pattern"` 草案保存且绝不伪造客户复用证据。

#### Scenario: Read-only SLA triage detects latency drift and seeds honest pattern templates
- **WHEN** 向 `analyze_sla_logs` 输入含基线与漂移期延迟/错误的脱敏日志样本，并执行 `seed_builtin_templates`
- **THEN** 引擎 MUST 确定性检出 SLA 漂移与根因聚类且返回 `readonly_only=true`，种子模板 MUST 以 `level="pattern"` 与空 `reuse_evidence` 通过 `template_catalog.validate_template`。

### Requirement: Zero-External-Data Internal Shadow Dogfooding Harness (v1.3.0 · D-019)
系统 MUST 通过 `v2/fde/shadow_dogfood.py`、CLI `dogfood-run` 与脚本 `scripts/smoke_v13_internal_dogfood.py` 提供基于 `bandi-core` 自身、零外部客户数据的隔离全链路 Shadow Dogfooding 自举演练；单次演练 MUST 在独立沙箱目录完整验证立项激活、Data Opportunity、ARD 锁定、三门禁、SolutionManifest、POC、EvalRun、Shadow/Canary 灰度、七维记分卡、Portal 快照发布、离线 HTML 报告、交接包验真、D-031 索引对账、备份恢复演练、Operate 巡检与 Preflight，且 MUST 诚实维持 `l3_acceptance=false` 与 `dba_reviewed=false`。

#### Scenario: Internal shadow dogfood completes all lifecycle stages cleanly without touching production data
- **WHEN** 在独立沙箱目录运行 `run_internal_shadow_dogfood` 或 `fde dogfood-run --sandbox <dir> --json`
- **THEN** 全部演练步骤 MUST 返回 `passed=true`，离线报告/交接包/备份沙箱演练/SQLite 索引对账全通过，且报告显式确认 `zero_external_customer_data=true`、`l3_acceptance=false`、`dba_reviewed=false`。
