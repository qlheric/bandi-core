# Bandi FDE v1.7.0 发布说明

> 发布日期：2026-12-25（本地封版，承接 `v1.6.0` `52147be` 与 `v1.5.0` `dc6eee4`）
> 诚实交付边界：`zero_external_customer_data=true`、`l3_acceptance=false`、`dba_reviewed=false`、`l3_real_acceptance_count=0`

## 1. 本版核心交付

1. **私有化本地模型受控只读多步工具循环（`v2/fde/local_readonly_tools.py` + `v2/fde/local_executor.py` + CLI `fde local-tool-run`）**：
   - 在 100% 保持既有单轮 `run_local_chat_completion` 向后兼容的基础上，新增 `run_local_readonly_tool_loop(...)`，支持 OpenAI-compatible `tools` / `tool_calls` 多轮受控检索；
   - 仅暴露 4 个囚禁于指定工作区内的纯只读工具：`list_files`、`read_file`、`search_text`、`check_json_file`；
   - 强安全红线：逐段校验符号链接防逃逸、拦截 `../` / 绝对路径 / Windows 盘符、拦截 `.env*` / `*.key` / `*.pem` / `*secret*` / `credentials*` 等敏感文件与 `.git`/`node_modules`/`.venv` 目录、遇到任何非白名单写/shell 工具立即 fail-closed 抛 `tool_not_allowed`；
   - 内置 `max_steps`（默认 6、上限 12）、`max_tool_bytes`、`max_total_tokens` 与总 wall-clock 超时四重熔断器，产出带 `readonly_only=true`、相对路径工具调用轨迹与 64 位 `output_sha256` 的结构化回执并写入 `.bandi/local-worker-output.md`；
   - 兼容接入 `make_local_worker`（由 `BANDI_LOCAL_LLM_READONLY_TOOLS=1` 或显式 `enable_readonly_tools=True` 开启）。
2. **深度双只读加速器导入（`v2/fde/index_advisor.py`、`v2/fde/sla_triage_accelerator.py` + CLI）**：
   - **索引顾问（`analyze_pg_stat_statements` + CLI `fde index-stat-analyze`）**：直接消费脱敏 `pg_stat_statements` CSV/JSON，自动擦除字面量/邮箱/IP 常量、沿用严格只读白名单拒绝写/DDL 语句、综合 I/O 压力与写放大惩罚（`existing_index_count` / `write_ratio`）排序，并按 `max_storage_mb` 标注 `within_storage_limit`；
   - **SLA 排障器（`parse_desensitized_access_logs` / `analyze_sla_log_streams` + CLI `fde sla-triage --baseline-log/--current-log`）**：自动识别并混合解析 Nginx/Envoy 访问日志、KV 结构化日志与 JSONL 日志流，自动剥离 IP/邮箱/Bearer 令牌/查询串并将路径数字 ID 与 UUID 泛化为 `:id`/`:uuid` 后接入确定性 P50/P95/P99 漂移诊断；
   - 两套加速器输出均严格保持 `readonly_only=true`、`l3_acceptance=false`、`dba_reviewed=false`。
3. **多渠道企业群脱敏通知与 SSRF 防护（`v2/portal/notifier.py`）**：
   - 在 100% 兼容 `PORTAL_FEISHU_WEBHOOK_URL` 与 `NOTIFY_SENDER` 基础上，原生支持企业微信（`PORTAL_WECOM_WEBHOOK_URL`）、钉钉（`PORTAL_DINGTALK_WEBHOOK_URL`）与通用脱敏 JSON Webhook（`PORTAL_GENERIC_WEBHOOK_URL`）；
   - 新增 `dispatch_desensitized_notification` 与 `notify_ops_alert`；强化 Webhook URL 校验（公网默认强制 `https://`，永久阻断 `169.254.0.0/16`、`::ffff:169.254.*`、`metadata.google.internal` 与内嵌凭据）与事件字段二次去 PII 擦除；单渠道异常严格 fail-open 不阻断其余渠道与主业务。
4. **全仓回归兼容性修复（同步修复 `v1.6.0` 三处边界兼容）**：
   - `BoundedConsoleHTTPServer` 改为继承 `ThreadingHTTPServer`（继续覆写 `process_request` 走有界线程池），恢复与 `super().handle_error` 猴补丁的 100% 兼容；
   - `scripts/console.py` 与 `install_graceful_signal_handlers` 对不含 `begin_drain`/`wait_for_drain` 的测试替身做安全守护；
   - `v2/portal/http_api.py:serve_static` 兼容不带 `.app` 属性的静态单测替身；同步消除两处历史测试跨秒/毫秒竞态。

## 2. 全仓验证证据（2026-12-25）

| 验收项 | 命令 | 结果 |
|---|---|---|
| 全仓单元测试 | `uv run pytest tests/unit/ -q` | **3,593 passed, 0 failed, 4 skipped**（8m01s） |
| 真机 Chrome E2E | `uv run pytest tests/e2e/ -q` | **7 passed, 0 failed**（25.56s） |
| 15 步内部 Shadow Dogfooding | `uv run python scripts/smoke_v13_internal_dogfood.py` | **15/15 PASS**（零外部客户数据） |
| 100 项目规模/并发/R4 压测 | `uv run python scripts/stress_v16_concurrency_recovery.py` | **PASS**（D-031 SQLite 索引 `16.57ms` vs 文件直读 `1,173.25ms` 提速 **70.8×**；6 线程并发 0 错 0 死锁；R4 正反例通过） |
| 隔离 PG16 Docker 反事实冒烟 | `uv run python scripts/smoke_v06_counterfactual_pg_docker.py` | **PASS**（port `56433`，`3334.85 → 604.58` `-81.87%` cost，`Seq Scan → Index Scan`） |
| 双前端生产构建 | `fde-ui` & `fde-portal` `npm run build` | `44 modules` & `32 modules`，均 0 错误 |
| 制度 / 冻结契约 / 红线 / 供应链 / Schema | `verify` / `check_contract_drift` / `touchstone` / `check_supply_chain` / `check_fde_schema_sync` | **5/5**、**48/48**、**0 命中**、**5/5**、**23/23 0 漂移** |
| 上线前预检 | `uv run python scripts/fde.py --json preflight` | **`ready=true`，exit 0**（pass=7, warn=2, fail=0, `l3_real_acceptance_count=0`） |
| OpenSpec 活规格 | `OPENSPEC_TELEMETRY=0 openspec archive ...` | 已校验通过并归档合并至主规格 |

## 3. 诚实边界与未做项

- 仍坚持**零外部客户数据**与 `l3_acceptance=false`、`dba_reviewed=false`、`l3_real_acceptance_count=0` 口径；
- 本地工具循环绝不开放写文件、命令执行或访问工作区外部路径；
- 全部能力基于 Python 3.12 标准库，零新增第三方依赖。
