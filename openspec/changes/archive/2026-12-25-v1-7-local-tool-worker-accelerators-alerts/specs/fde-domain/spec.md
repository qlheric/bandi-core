## ADDED Requirements

### Requirement: 私有化本地模型受控只读工具循环（v1.7.0）
本地隔离执行器（`v2/fde/local_executor.py`）MUST 在保留既有单轮对话兼容的基础上，提供囚禁于指定只读工作区的 OpenAI-compatible 多轮 `tool_calls` 执行能力，硬防路径逃逸、敏感文件读取、越权写工具与无限循环。

#### Scenario: 多轮只读工具调用产结构化回执并拦截越界与写工具
- **WHEN** 通过 `run_local_readonly_tool_loop` 在只读工作区内执行多轮 `list_files` / `read_file` / `search_text` / `check_json_file` 调用
- **THEN** 仅允许访问工作区内部非敏感文件，产出带 `readonly_only=true`、相对路径工具调用轨迹与 64 位 `output_sha256` 的结果；遇到路径穿越（`../` 或符号链接逃逸）、`.env`/密钥文件读取、未在白名单内的写/shell 工具或超过 `max_steps` 时 MUST fail-closed 拦截且不产生副作用。

### Requirement: 深度双只读诊断加速器与自动去 PII 导入（v1.7.0）
`v2/fde/index_advisor.py` 与 `v2/fde/sla_triage_accelerator.py` MUST 支持现场常见的脱敏导出格式（`pg_stat_statements` CSV/JSON 与 Nginx/Envoy/KV/JSONL 访问日志流），在自动去 PII 与只读守卫下给出写放大/存储上限权衡与 SLA 漂移诊断，且始终保持诚实 L3 边界。

#### Scenario: pg_stat_statements 排序与访问日志流去 PII 诊断
- **WHEN** 导入脱敏 `pg_stat_statements` CSV/JSON 或 Nginx/Envoy/JSONL 访问日志流
- **THEN** 索引顾问 MUST 拒绝写/DDL 语句、对高频慢查询按 I/O 收益与写放大惩罚排序并标注是否满足存储上限；SLA 排障器 MUST 自动剥离 IP、邮箱与 query 敏感参数并泛化路径 ID 后输出 P50/P95/P99 漂移与故障聚类；两者输出均 MUST 保持 `readonly_only=true`、`l3_acceptance=false`、`dba_reviewed=false`。

### Requirement: 多渠道脱敏通知与 SSRF 防护（v1.7.0）
`v2/portal/notifier.py` MUST 在保持既有飞书通知 100% 兼容的前提下，扩展支持企业微信、钉钉与通用脱敏 JSON Webhook，并对目标地址执行 HTTPS 与元数据 IP 拦截，保持严格 fail-open。

#### Scenario: 多渠道并行脱敏发送与 SSRF/异常隔离
- **WHEN** 配置飞书/企微/钉钉/通用 Webhook 环境变量并触发通知
- **THEN** 适配器 MUST 仅发送脱敏白名单元数据、拒绝 `169.254.0.0/16` 与非安全公网 HTTP 地址，且任一通道失败或超时均 MUST fail-open 不影响主业务流程。
