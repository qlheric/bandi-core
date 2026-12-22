# 班底 FDE 专属版 v0.5.0 里程碑发布说明

> **里程碑 Tag**：`v0.5.0`（2026-12-23，基于 `v0.4.0` + `v0.5` + `v0.5-b` 私有化安全基础设施与 SDD 契约闭环）
> **定位**：企业级私有化部署安全基础设施与 SDD 机器可执行契约里程碑版本——补齐 D-045 OIDC/SSO 身份映射、受控密钥托管（Env / Docker-K8s Secret Volume / HashiCorp Vault KV2）、离线气隙部署包、D-047 一致性备份与独立沙箱恢复演练、Admin 只读安全态势与一键灾备演练，以及 Draft 2020-12 JSON Schema 自动化契约校验；全程不依赖真实客户试点，真实 L3 / 独立 DBA 签认仍保持诚实口径 `l3_acceptance=false`。

---

## 1. 自 `v0.4.0` 以来的核心交付

| 阶段 | 核心提交 | 交付内容 |
|---|---|---|
| **v0.5 企业私有化安全内核与 SDD 机器契约** | `d0cfd5f` | 新增 **OIDC/SSO 身份映射适配器**（`v2/fde/sso_oidc.py`，D-045，默认 `disabled` fail-closed；支持 `oidc_hs256` 常量时间验签、`iss`/`aud`/`exp`/`nbf` 强校验、硬防 `alg=none`、角色与 `engagement_scopes` 白名单映射，以及 `trusted_proxy` 共享密钥防伪造），接入 `v2/console/server.py` 读写鉴权链；新增 **受控密钥托管解析器**（`v2/fde/secret_provider.py`，D-045，`env` / `file` / `vault_kv2` 后端，fail-closed 零明文泄密，接入 `v2/console/auth.py` `BANDI_CONSOLE_TOKEN_FILE`）；新增 **离线气隙包与灾备恢复演练**（`v2/fde/airgap_ops.py` + `scripts/fde.py` `airgap-build`/`airgap-verify`/`backup-create`/`backup-drill`）；新增 **SDD 机器可执行 JSON Schema 契约**（`openspec/contracts/fde-api-v0.5.schema.json` + `test_fde_contract_schema_compliance.py` 含阴性对照）。 |
| **v0.5-b 安全态势可视化、真机 Docker SSO+Secret 联调与封版** | 本次封版提交 | 新增 `GET /api/fde/system/security-status`（完全脱敏态势诊断）与 `POST /api/fde/system/backup`（角色门禁仅 `fde_lead`/`tenant_admin`，自动生成一致性备份并在独立空沙箱跑恢复演练）；在 Admin 页 `TeamGovernancePanel.tsx` 新增 `SECURITY & BACKUP DRILL` 卡片（保持 `section.panel === 3` 守卫不变）；`deploy/Dockerfile` 打包 `openspec/contracts`；在本机 Docker 完成非 root 只读容器实测（`scripts/smoke_v05_sso_secret_docker.py`，仅挂载 `/run/secrets/console_token` + OIDC HS256 JWT + 跨项目 403 + 灾备演练 6/6 全通）；归档 OpenSpec 自动合并 +4 条新 Requirement 至 `openspec/specs/fde-domain/spec.md`。 |

---

## 2. 实测验证基线

| 检查项 | 命令 / 范围 | 实测结果 |
|---|---|---|
| 真机 Docker SSO + Secret 挂卷联调 | `scripts/smoke_v05_sso_secret_docker.py`（非 root、`--read-only`、`--cap-drop=ALL`） | **PASS（6/6）**：`token_source="secret_file"`、`sso_mode="oidc_hs256"`、`alg=none` 401、受限 JWT 跨项目 403、`auditor` 备份 403、主令牌一键备份与沙箱恢复演练 `drill_passed=true` |
| 离线气隙包 CLI 构建与独立验真 | `scripts/fde.py airgap-build` + `airgap-verify` | **PASS**：17 文件 / 212KB，SHA-256 验真通过且零 `.env`/客户数据 |
| v0.5 + JSON Schema + UI 守卫 + v0.4 + 全量 Chrome E2E | `pytest tests/unit/test_fde_v05_* tests/unit/test_fde_contract_schema_compliance.py tests/unit/test_fde_ui_admin.py tests/unit/test_fde_gates_ui.py tests/unit/test_fde_v04_* tests/e2e` | **PASS**：**57 passed**（含 **7/7** 真 Chrome 浏览器 E2E） |
| 契约指纹防漂移 / 凭据扫描 / 制度门禁 / 需求覆盖门 | `check_contract_drift.py` / `touchstone.py` / `verify.py --level policy` / `dev_gate.py --only requirements` | **ALL GREEN**：48/48 一致、0 凭据命中、5/5 制度门通过、变更文件 100% 需求覆盖 |
| 前端生产构建 | `fde-ui` `npm run build` | **PASS**（1.13s，零报错） |

---

## 3. 诚实已知限制与下一阶段方向

1. **真实客户 L3 仍保持诚实口径**：`l3_acceptance` 与 `dba_reviewed` 仍恒为 `false`（按老大当前阶段指示，暂不拿真实业务做交付试点）。
2. **OIDC 非对称签名（RS256/JWKS）**：当前纯标准库内核覆盖了 HS256 与企业内网受控反代（`trusted_proxy`）；若未来接公网多租户 IdP 的 RS256 JWKS 公钥轮换，可按需引入受控密码学依赖扩展验签器。
3. **下一阶段可选方向（v0.6）**：① `D-022 / D-024` 五岗位 AI 员工能力包路由与 Antigravity 候选员工评测晋级引擎；② 只读索引顾问能力深化（多表 JOIN 驱动表分析 + 隔离只读 PG 容器反事实 `EXPLAIN` 效果对比，仍严守只读不改真实库）。
