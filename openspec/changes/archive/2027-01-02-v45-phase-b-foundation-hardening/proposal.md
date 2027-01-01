# Proposal

## Why

在 `stock-tool` 二期（Phase B，2027-01-02）对未修改源码的 `bandi-core v4.4.1`（`cc0798e`）端到端实盘交付中，虽然 `v4.4.1` 彻底消灭了 20% 临时胶水脚本并一次跑通离线 Go-Live 双签，但也真实暴露出 17 项地基级缺陷（`B-001`～`B-017`），包括两项 P1 高危硬伤（`B-007`：`bandi deliver/takeover --docker` 缺环境变量时静默跳过容器测试却返回 `completed` 的假绿洞；`B-015`：`bandi gate-branch --receipts-dir` 验真通过的全量镜像与冷开回执无法原生落盘为受验 `Evidence`，导致客户门户 `HON` 卡永久假红）以及 7 项 P2 现场阻塞（离线双签入口埋在页底且禁止预签 `risk` 码、32 MB 通用上限误杀 GB 级只读 SQLite 雷达、混编仓锁文件选错、`.gitignore` 排除 `dist/` 致 `build_dist` 必挂、`/portal/portal/` 拼错、工作台缺 `Pre-Cutover 5 项门禁卡` 面板、`HON` 披露与历史证据摩擦）和 8 项 P3 打磨项。在 `v4.6` 共同设计并装入内置 BYO-API 执行引擎（路线 X）前，必须先通过 `v4.5` 将这 17 项地基缺陷一次性清零并配齐红灯回归用例。

## What Changes

- **P1 止血（`B-007` / `B-015`）**：
  - `bandi deliver --docker` 与 `bandi takeover --docker` 强制视为开启 Tier-1 断网非 root 容器测试（自动启用无需额外手设 `BANDI_PATCH_DOCKER_VERIFIER=1`），并在容器不可用、镜像缺失或 0 测试执行时严格 fail-closed（非零退出码、`status="failed"`），彻底封堵静默降级假绿洞；
  - 为 `bandi gate-branch` 新增 `--record-evidence --engagement <eid> --ac <ac_id>`（含可复用的服务层 `record_gate_branch_evidence`），同步收紧外部受信回执校验（强制必填 40 位 `head_sha` 精确匹配当前候选提交、可选校验原始产物文件 `artifact_sha256` 完整性），在服务端客观派生 `_runner_verified=True` 与三态来源标识（`verification_source`: `bandi_docker_runner` / `external_probe_receipt` / `self_declared`）落盘 `Evidence`，彻底打通门户 `HON` 卡真实转绿且防自搓 JSON 刷绿；
- **P2 现场与门户闭环（`B-017` / `B-005` / `B-003` / `B-009` / `B-010` / `B-011` / `B-012` / `B-016`）**：
  - `fde-portal` `04` 顶部 `GOL` 卡片在未配 SMTP 时直接内联展示 `OFF` 离线核验码 / 离线 TOTP 双签表单并去掉误导红字；`v2/portal/accounts.py:issue_offline_go_live_code` 允许同快照预先签发 `business` 与 `risk` 离线核验码，仅在核验提交时严格校验先 `business` 后 `risk` 顺序（`B-017`）；
  - `v2/fde/intake_radar.py` 对 `.db/.sqlite/.sqlite3` 只读元数据扫描豁免 32 MB 整文件上限，改为限制表数上限与查询超时且不做整文件 SHA-256 读盘（`B-005`）；
  - `v2/fde/verifier_scaffold.py` 将 `dep_lock_check` 锁文件选择与检测出的 `runner` 强绑定（`B-003`）；`gate_branch.py` 与 `verifier_scaffold.py` 扩展 `build_dist` 支持受信外部构建回执（`receipts_dir/build_dist.json`）并在目标仓 `.gitignore` 排除 `dist/` 时不再生成必挂快照内检查（`B-009`）；
  - `scripts/fde_portal_admin.py` `_build_invite_url` 剥离末尾 `/portal` 防双路径 `/portal/portal/`（`B-010`）；
  - `fde-ui` 在发布与管理视图新增只读 `Pre-Cutover 5 项门禁卡` 状态面板（复用后端权威 `pre-cutover` 数据，严守首包预算 `<= 117,760 B`）（`B-011`）；
  - `exec_brief.py` / `evidence_fidelity.py` / `writer.py` / `portalPages.tsx` / `PortalBossExtras.tsx` / `admin.py` 补齐 `B-012` 与 `B-016`：`HON` 明确区分“运行器/受信探针实证”与“人工自报”、统一客户可见与内部留痕证据计数、对 `explicit_unverified_gaps` 做标点/空白归一化去重、`release_preview` 输出残留“待执行/待复跑/TODO”客户可见旧证据提醒、`evidence-add --ref <本地文件>` 自动算 64 位 SHA-256、`EVD` 表 `SHA-256` 列 `title` 显示完整 64 位哈希；
- **P3 细节打磨（`B-001` / `B-002` / `B-004` / `B-006` / `B-008` / `B-013` / `B-014`）**：
  - 统一 `bandi --help` 与 `bandi up` 启动横幅版本号至包内统一版本常量（`v4.5.0`）（`B-001` / `B-006`）；
  - `validate_container_tmp_env` 白名单放行 `sqlite:////tmp/<safe-path>`（禁 `..`/凭据/query）测试连接串（`B-002`）；
  - `eng create` 新增 `--activate` 开关，传齐 4 项准入材料时一步创建并激活（`B-004`）；
  - `patch_tier0_ast.py` `DP-02-PII` 与 `DP-02-PATH-WARN` 精确报告实际命中行号而非首行 `:1`（`B-008`）；
  - `fde-ui` 顶栏与侧栏防裁切/换行响应式修复（`B-013`）及 `fde-portal` `CLS` 表格 `条款号` 列加 `white-space: nowrap`（`B-014`）。

## Capabilities

### New Capabilities
<!-- 本次为 17 项地基缺陷清零与既有能力契约加固，不引入新顶级能力域 -->

### Modified Capabilities
- `active-harness-driver`: 强化 `bandi deliver / takeover --docker` 显式意图自动启用并 fail-closed 阻断静默跳过（`B-007`）。
- `branch-verification-gate`: 强化 `gate-branch` 受信回执必填 `head_sha`、新增 `--record-evidence` 客观落盘受验 `Evidence`（`B-015`），修正混编仓 `dep_lock_check` 绑定（`B-003`）、`build_dist` 支持受信外部构建回执（`B-009`）、放行 `sqlite:////tmp/` 容器安全连接串（`B-002`）及 Tier-0 PII/路径精确命中行号（`B-008`）。
- `evidence-fidelity`: 扩展向后兼容可选 `verification_source` 三态溯源标识、归一化去重 `explicit_unverified_gaps`、支持 `gate-branch` 受验外部探针回执落盘 `_runner_verified=True`（`B-015`/`B-012`/`B-016`）。
- `field-intake-and-precutover`: SQLite 只读元数据摸底豁免 32 MB 整文件大小上限（`B-005`），并在 `fde-ui` 补齐 `Pre-Cutover 5 项门禁卡` 只读状态面板（`B-011`）。
- `portal-boss-experience`: `HON` 明确区分“运行器/探针实证”与“人工自报”并分列客户可见与全量计数、发布预览提示过期“待执行”客户可见旧证据、`EVD` 表 `SHA-256` 完整 64 位提示与 `CLS` 条款号 `nowrap`（`B-012`/`B-014`/`B-016`）。
- `client-portal`: 无 SMTP 时顶部 `GOL` 卡片直接内联 `OFF` 离线核验码 / TOTP 双签表单，允许同快照预签 `business` 与 `risk` 离线核验码且提交核验时严格保序（`B-017`），并规范化邀请链接路径拼接防 `/portal/portal/`（`B-010`）。
- `ui-and-cli-ergonomics`: 统一 CLI/ASGI 版本常量（`B-001`/`B-006`）、`eng create --activate` 一步激活（`B-004`）、`evidence-add --ref` 本地文件自动算 SHA-256（`B-012`）与 `fde-ui` 顶栏/侧栏响应式防裁切（`B-013`）。

## Impact

- **后端受影响文件**：`v2/bandi_cli.py`、`v2/bandi_cli_harness.py`、`v2/bandi_cli_layer3.py`、`v2/fde/server_entry.py`、`v2/fde/asgi_app.py`、`v2/fde/patch_docker_runner.py`、`v2/fde/patch_tier0_ast.py`、`v2/fde/verifier_scaffold.py`、`v2/fde/gate_branch.py`、`v2/fde/evidence_fidelity.py`、`v2/fde/intake_radar.py`、`v2/fde/exec_brief.py`、`v2/fde/writer.py`、`v2/fde/ac_worker.py`、`v2/portal/accounts.py`、`v2/portal/admin.py`、`scripts/fde_cli/core_cmds.py`、`scripts/fde_portal_admin.py`。
- **前端受影响文件**：`fde-ui/src/views/AdminView.tsx`、`fde-ui/src/components/ReleasePanel.tsx`、`fde-ui/src/api.ts`、`fde-ui/src/types.ts`、`fde-ui/src/styles.css`、`fde-portal/src/App.tsx`、`fde-portal/src/PortalAccountPanel.tsx`、`fde-portal/src/PortalBossExtras.tsx`、`fde-portal/src/portalPages.tsx`、`fde-portal/src/portalRequestsPanels.tsx`、`fde-portal/src/types.ts`。
- **硬边界零破坏**：`vendor/**` 五份只读契约 0 改动；不触碰现役外部进程；守住 6 个核心文件行数红线与 `fde-ui <= 117,760 B`、`fde-portal <= 87,040 B` 首包预算；严守 R1/R2/R3/R4/R6。
