# Proposal: v0.2-d 只读 PG 采样入场包、数据生命周期与 Legal Hold、一键脱敏沉淀模板与私有化部署件

## Why

`v0.2.0` 里程碑已经打通 FDE 端到端交付闭环，但在迈向真实企业客户交付（v0.2-d / v0.3）时还剩 3 块高价值能力拼图：
1. **真实只读 PG 采样到 L3 入场包的脱敏转换（D-027）**：缺少把 PostgreSQL `EXPLAIN (FORMAT JSON)` + 表/索引元数据自动脱敏并转换为标准 `l3_replay` 五文件入场包的纯标准库转换器（同时默认 `dba_review.decision="pending"`、`l3_acceptance=False`，绝不伪造 DBA 批准）。
2. **私有化部署产物与数据生命周期治理（D-045 / D-047）**：缺少生产可用的容器化双监听隔离部署模板（18086 内部 Console + 18087 `portal-only`），以及 Engagement 级 Legal Hold 与受控彻底删除/脱敏存证账本。
3. **跨客户交付沉淀闭环（D-048 / D-049）**：Template Catalog 目前只能手工写 JSON + CLI 保存，缺少从已完成 Engagement 一键脱敏提取为 `pattern` 级模板草案的能力。

## What Changes

1. **新增 `v2/fde/pg_readonly_intake.py`**：
   - `validate_readonly_pg_target(host, port)`：强制禁止连接 `5432` / `55432` 生产/开发库默认端口；
   - `sanitize_sql_literals(sql)`：剥离/替换字符串与数字常量实现 SQL 文本脱敏；
   - `parse_pg_explain_plan(explain_json, tables)`：将真实 PostgreSQL `EXPLAIN (FORMAT JSON)` 计划树转为 `index_advisor` 标准节点；
   - `build_desensitized_intake_package(...)`：产出标准 5 文件入场包（含精确 SHA-256/bytes），默认 `dba_review.decision="pending"`、`l3_acceptance=False`。
2. **新增 `v2/fde/data_lifecycle.py`**：
   - Engagement 级 Legal Hold（`legal-hold.json`）读写，阻断未解除保全的项目清理；
   - `purge_engagement`：要求显式二次确认与原因，清理项目目录与导出目录并向 `deletion-ledger.jsonl` 追加脱敏删除存证。
3. **新增 `v2/fde/template_extract.py`**：
   - 从指定 Engagement 脱敏提取符合 `template_catalog.validate_template` 的 `pattern` 级模板草案（`level="pattern"`，绝不自动认证或升级），支持直接写入 `template_store` 并接入 `scripts/fde.py` 与 `POST /api/fde/engagements/{eid}/extract-template`。
4. **新增私有化部署标准产物（`deploy/` + `docs/self-hosted-deploy.md`）**：
   - `deploy/Dockerfile`、`deploy/docker-compose.yml`、`deploy/.env.example`（双监听 18086/18087 隔离、非 root、零内置密钥），并在 `.gitignore` 白名单放行 `!deploy/**`（仍排除 `deploy/.env`）。
5. **CLI、HTTP 路由、规格与测试同步**：接入 `scripts/fde.py` 与 `v2/console/fde_routes.py`，同步 OpenSpec 规格与 `docs/requirements-map.json`，补齐单测与全量门禁验证。
