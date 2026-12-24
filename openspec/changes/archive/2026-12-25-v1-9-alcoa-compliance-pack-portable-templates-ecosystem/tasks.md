# Tasks: v1.9.0

- [x] 1. 在 `v2/fde/handover_bundle.py` 复用既有安全原语实现 `export_compliance_pack` 与 `verify_compliance_pack`（ALCOA+ 九维映射、受众隔离、全量 HTML+JSON+事件链 SHA-256 验真）
- [x] 2. 在 `v2/fde/template_store.py` 实现框架无关便携知识资产包 `export_template_pack` 与 `import_template_pack`（JSON+JSONL+Markdown+SHA-256，全量预校验、PII 拦截、强制降级 `pattern`、外部复用不计入晋升）
- [x] 3. 扩展 `v2/fde/airgap_ops.py:verify_and_restore_drill` 覆盖 `operating-profile.json`、`vendor-governance/*.json` 与 `external-receipts/raw/<sha>.json` 完整性核验
- [x] 4. 接线 CLI（`compliance-pack-export`/`export-compliance-pack`、`compliance-pack-verify`、`template-export`、`template-import`），更新 `scripts/demo_v14_sandbox.py`、`docs/showcase/index.html`、`README.md`、`docs/release-v1.9.0.md` 与运维总册（保持 `pyproject.toml`/`uv.lock` 零变更）
- [x] 5. 编写 `tests/unit/test_fde_v19_compliance_pack_template_portability.py` 覆盖全部正反例与 CLI/Demo 集成
- [x] 6. 运行全仓 3,600 单测、7/7 Chrome E2E、15 步自举、100 项目压测、PG16 冒烟、双前端构建与全部 6 项门禁，归档 OpenSpec 并本地封版 `v1.9.0`
