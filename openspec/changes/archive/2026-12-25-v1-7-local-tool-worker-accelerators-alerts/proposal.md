# Proposal: v1.7.0 受控只读工具循环、深度双加速器与多渠道脱敏通知

## 为什么做（Why）
在 `v1.5.0`（沉稳浅金属双前端与流程牵引）与 `v1.6.0`（有界并发运行时、Portal 瘦身、三方 Schema 守卫与 100 项目压测）之后，FDE 交付 OS 的底座与交互已具备生产稳定性，但在核心生产力与企业集成上仍有三处可显著拔高之处：
1. **本地隔离执行器仅有单轮对话**：`v2/fde/local_executor.py` 目前只支持单轮 `POST /chat/completions`，私有化现场的 L2/L3 排查任务无法在受控隔离目录内自动读取/检索上下文文件并产出可审计工具调用证据。
2. **双只读加速器输入门槛偏高**：`index_advisor.py` 与 `sla_triage_accelerator.py` 目前主要接收手工构造的 JSON，尚未直接支持现场最常见的脱敏 `pg_stat_statements` CSV/JSON（含写放大与存储上限权衡）以及原始 Nginx/Envoy/JSONL 访问日志流自动去 PII 解析。
3. **企业告警通道仅支持飞书**：`v2/portal/notifier.py` 目前只适配 `PORTAL_FEISHU_WEBHOOK_URL`，私有化企业现场常见的企业微信（WeCom）、钉钉（DingTalk）与通用脱敏 Webhook 尚未原生覆盖，且需要补齐 webhook SSRF/元数据 IP 防护。

## 改动内容（What Changes）
1. **受控只读多步工具循环（`v2/fde/local_executor.py` + CLI `fde local-tool-run`）**：
   - 新增 `run_local_readonly_tool_loop(...)`，支持 OpenAI-compatible `tools` / `tool_calls` 多轮交互，仅暴露 4 个囚禁在工作区内的纯只读工具（`list_files`、`read_file`、`search_text`、`check_json_file`）；
   - 强制拦截路径越界（`../`、绝对路径、符号链接逃逸）、敏感文件（`.env*`/`*.key`/`*.pem`/`*secret*`）、越权写/shell 工具调用，并设 `max_steps` / `total_timeout_s` / `max_total_tokens` 熔断器；
   - 输出带 `readonly_only=True`、相对路径工具调用轨迹与 64 位 `output_sha256` 的结构化回执，并向后兼容接入 `make_local_worker`（由 `BANDI_LOCAL_LLM_READONLY_TOOLS=1` 或显式参数启用）。
2. **双只读加速器深化（`v2/fde/index_advisor.py`、`v2/fde/sla_triage_accelerator.py` + CLI）**：
   - `index_advisor.py` 新增 `parse_pg_stat_statements_text` 与 `analyze_pg_stat_statements`：支持脱敏 `pg_stat_statements` CSV/JSON 导入、字面量/PII 脱敏、写/DDL 拒绝、写放大惩罚与存储上限标注（`within_storage_limit`），新增 CLI `fde index-stat-analyze`；
   - `sla_triage_accelerator.py` 新增 `parse_desensitized_access_logs` 与 `analyze_sla_log_streams`：支持 Nginx/Envoy/KV/JSONL 日志流解析，自动剥离 IP/邮箱/查询串与路径数字/UUID 泛化并喂给 `analyze_sla_logs`，扩展 CLI `fde sla-triage --baseline-log/--current-log`；
   - 所有输出严格保持 `readonly_only=True`、`l3_acceptance=False`、`dba_reviewed=False`。
3. **多渠道脱敏通知适配器（`v2/portal/notifier.py`）**：
   - 在 100% 兼容 `PORTAL_FEISHU_WEBHOOK_URL` 与 `NOTIFY_SENDER` 基础上，新增企微（`PORTAL_WECOM_WEBHOOK_URL`）、钉钉（`PORTAL_DINGTALK_WEBHOOK_URL`）与通用脱敏 JSON Webhook（`PORTAL_GENERIC_WEBHOOK_URL`）；
   - 强化 Webhook URL 校验（公网强制 `https://`、硬拒 `169.254.0.0/16` 与元数据地址及内嵌凭据）与事件字段 PII 二次擦除，保持严格 fail-open；新增 `notify_ops_alert` 供超时审批/巡检告警复用。
4. **文档、配置模板与回归验证**：
   - 同步 `deploy/.env.example`、`docs/fde-privatization-operations-handbook.md`、`docs/release-v1.7.0.md`、`docs/requirements-map.json`、`docs/signoff.json`、`README.md`、`docs/README.md`、`docs/showcase/index.html`；
   - 新增 `tests/unit/test_fde_v17_local_tools_accelerators_alerts.py` 并跑通全仓回归。

## 明确不做（Non-Goals）
- 绝不在本地工具循环中开放任何写文件、执行 shell 命令或访问工作区外部路径的能力；
- 绝不引入第三方依赖，全部基于 Python 3.12 标准库；
- 绝不连接真实客户生产库或修改 `l3_acceptance=false` / `dba_reviewed=false` / `l3_real_acceptance_count=0` 的诚实边界。
