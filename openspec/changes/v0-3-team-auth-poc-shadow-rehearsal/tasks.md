# Tasks: v0.3 多 FDE 命名身份鉴权、POC Contract / ShadowRun 与端到端实战彩排

## 1. 本机 Docker daemon 与 deploy/ 实测验证
- [x] 1.1 检查本机 Docker 29.9.2 / Compose v5.6.1，实测 `docker compose -f deploy/docker-compose.yml config --quiet` exit 0（注：本机 `com.docker.service` 为 `Stopped (Manual)`，非提权沙箱无法拉起 Windows 服务，待用户桌面启动 Docker Desktop 后执行 `docker build`）

## 2. 多 FDE 命名身份与角色硬鉴权（D-012 / D-013）
- [x] 2.1 新建 `v2/fde/team_auth.py`（命名操作员签发/列表/撤销、SHA-256 存哈希、常量时间解析、角色权限矩阵）
- [x] 2.2 接入 `v2/console/server.py`（`_check_read_token`/`_check_write_token` 兼容主令牌与操作员令牌，按角色强制 403 拦截）与 `v2/console/fde_routes.py`（`emergency-lead` 强制 `fde_lead`/`tenant_admin` 角色、真实 `actor` 写入流水）及 `scripts/fde.py`（`operator-add`/`operator-list`/`operator-revoke`）

## 3. POC Contract 与 ShadowRun 账本（D-006 / D-043 / D-044 / D-046）
- [x] 3.1 新建 `v2/fde/poc_shadow.py`（14 天硬时限/延期审批/证伪条件/联合决策 + append-only `shadow-runs.jsonl` 门禁派生）
- [x] 3.2 接入 `v2/fde/api.py`（`engagement_detail` 顶层只读 `poc_contract` 与 `shadow_summary`）、`v2/console/fde_routes.py` 与 `scripts/fde.py`

## 4. 端到端实战彩排、规格同步与全量验证
- [x] 4.1 同步 `openspec/specs/fde-domain/spec.md` 与 `docs/requirements-map.json`
- [x] 4.2 新增 `tests/unit/test_fde_v03_team_poc_shadow_rehearsal.py`（完整 14 步端到端彩排 + 多角色越权阴性对照），跑完门禁 + 单测 + E2E 并推送
