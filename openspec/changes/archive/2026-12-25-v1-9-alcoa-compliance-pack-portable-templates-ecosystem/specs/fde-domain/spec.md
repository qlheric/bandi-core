## ADDED Requirements

### Requirement: ALCOA+ 离线合规审计证据包导出与独立验真（v1.9.0）
系统 MUST 复用 `v2/fde/handover_bundle.py` 与 `v2/fde/handover_report.py` 既有安全原语，提供 `export_compliance_pack` 与 `verify_compliance_pack`（CLI `compliance-pack-export` / `export-compliance-pack` 与 `compliance-pack-verify`），输出零外链离线 HTML + 结构化 JSON + 逐文件 SHA-256 清单的 ALCOA+ 维度映射证据包。

#### Scenario: 离线导出、受众隔离与篡改必红验真
- **WHEN** 为任意 Engagement 导出 `alcoa_plus` 合规证据包并执行独立离线验真
- **THEN** 导出包 MUST 显式区分 `client`/`internal_review` 受众（默认 `client` 不含内部证据、明文邮箱、宿主机路径或 `task_catalog`），内含 ALCOA+ 九维映射矩阵且诚实标注 `regulatory_certification=false`、`l3_acceptance=false`、`dba_reviewed=false`；任意篡改 `compliance-report.html`、`compliance-evidence.json` 或 `events.jsonl` 字节、增删成员或 Zip Slip 路径时 `verify_compliance_pack` MUST fail-closed 判红。

### Requirement: 框架无关便携知识资产包导出与防伪造导入（v1.9.0）
`v2/fde/template_store.py` MUST 在零新增第三方依赖前提下提供 `export_template_pack` 与 `import_template_pack`（CLI `template-export` / `template-import`），实现跨气隙环境模板资产迁移并严格阻断 PII 注入、伪造 `certified_solution` 升格与版本覆盖。

#### Scenario: 资产包离线迁移强制降级与 PII/冲突拦截
- **WHEN** 导出模板库资产包（JSON + JSONL 机器真相 + Markdown 审阅视图 + SHA-256 清单）并在目标目录执行导入
- **THEN** 导入 MUST 先在内存完成整包 SHA-256、契约与 PII 全量校验再落盘；外部声明的任意高等级 MUST 强制降级为 `level="pattern"` 且外部复用证据 MUST NOT 计入本地晋升资格；遇同版本不同内容 MUST 按 `version_conflict` fail-closed 拒绝覆盖；同时 `airgap_ops.verify_and_restore_drill` MUST 校验备份恢复沙箱中 `external-receipts/raw/<sha>.json` 的磁盘字节哈希。
