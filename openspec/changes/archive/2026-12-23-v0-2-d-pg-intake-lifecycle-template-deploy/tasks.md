# Tasks: v0.2-d 只读 PG 采样入场包、数据生命周期、模板沉淀与私有化部署件

## 1. 只读 PG 采样脱敏转换器（D-027）
- [x] 1.1 新建 `v2/fde/pg_readonly_intake.py`（端口护栏、SQL 脱敏、EXPLAIN JSON 解析、5 文件入场包生成，默认 `dba_review.decision="pending"` 与 `l3_acceptance=False`）

## 2. 数据生命周期与 Legal Hold（D-047）
- [x] 2.1 新建 `v2/fde/data_lifecycle.py`（`set_legal_hold` / `get_legal_hold` / `purge_engagement` + `deletion-ledger.jsonl` 脱敏存证）

## 3. 一键脱敏沉淀 Template Catalog `pattern` 模板（D-048 / D-049）
- [x] 3.1 新建 `v2/fde/template_extract.py`（脱敏剥离客户身份、`level="pattern"` 强约束、对接 `template_store.save_template`）
- [x] 3.2 接入 `scripts/fde.py`（`pg-intake-build` / `legal-hold` / `purge` / `template-extract`）与 `v2/console/fde_routes.py`（`POST .../legal-hold` / `POST .../extract-template`）

## 4. 私有化部署产物（D-045）
- [x] 4.1 新建 `deploy/Dockerfile`、`deploy/docker-compose.yml`、`deploy/.env.example` 与 `docs/self-hosted-deploy.md`，更新 `.gitignore` 白名单

## 5. 规格同步与全量验证
- [x] 5.1 同步 `openspec/specs/{fde-domain,index-advisor}/spec.md` 与 `docs/requirements-map.json`
- [x] 5.2 新增综合单测 `tests/unit/test_fde_v02d_intake_lifecycle_template_deploy.py`，跑完门禁 + 单测 + E2E 并推送
