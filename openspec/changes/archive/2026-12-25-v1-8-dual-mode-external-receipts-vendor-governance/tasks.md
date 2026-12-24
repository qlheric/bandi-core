# Tasks: v1.8.0

- [x] 1. 实现 `v2/fde/external_receipts.py`：买方冻结基准登记、不可变原始字节 SHA-256 落盘与读时重算、`DataQualityReceipt v1.0` & `VendorEvalReceipt v1.0` 真实契约校验/复算/三态判定与 PII/`task_catalog` 剥离
- [x] 2. 实现 `v2/fde/vendor_governance.py`：独立 `operating-profile.json`、供应商提交、不可改绑回执绑定、SoD 独立复核裁决（镜像复用 `events.jsonl` 合法事件）、独立 `vendor_gate` 评估
- [x] 3. 接线 `v2/fde/api.py`（`engagement_detail` 增量输出与 `vendor_gate_required` 门禁）、`v2/console/fde_routes_operations.py`（`/api/fde/engagements/{eid}/...` scope 隔离路由）与 `scripts/fde_cli/` 统一 CLI 子命令
- [x] 4. 升级 `openspec/contracts/fde-api-v1.0.schema.json`（仅增可选 `properties`）、`scripts/check_fde_schema_sync.py`（新增可选子域三方一致校验）与 `fde-ui`（`types.ts`、`api.ts`、`VendorGovernancePanel.tsx`）
- [x] 5. 编写 `tests/unit/test_fde_v18_dual_mode_receipts_vendor_governance.py`（使用真实 `zhclean`/`zh-agent-bench` 回执结构夹具与全部 8 项 P0 正反例、HTTP/CLI/旧项目零回归测试）
- [x] 6. 更新文档与元数据（`docs/release-v1.8.0.md`、`docs/requirements-map.json`、`docs/signoff.json`、`README.md`、`docs/README.md`），运行全套验证门禁并本地封版 `v1.8.0`
