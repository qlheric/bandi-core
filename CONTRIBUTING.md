# Contributing to bandi-core · 贡献与工程协作指南

欢迎参与 **班底（Bandi）FDE 交付 OS 与执行内核（`bandi-core`）** 的共建。本仓库遵循 **OpenSpec 规格驱动开发（SDD）** 与 **八步确定性质量门禁**，所有改动以可复现验证证据为准。

## 1. 本地开发环境

- **环境要求**：Python 3.12+（使用 [`uv`](https://docs.astral.sh/uv/) 管理虚拟环境与锁文件）、Node.js 22+、Git；可选 Docker Desktop（用于隔离 PG16 反事实烟雾测试）与本机 Chrome（用于浏览器 E2E）。
- **初始化**：

```bash
uv sync --locked
```

- **双前端本地构建**：

```bash
cd fde-ui && npm ci && npm run build
cd ../fde-portal && npm ci && npm run build
```

## 2. 工程红线（必读，CI 与 `verify.py` 强制拦截）

1. **R1**：不得在 `v2/bridge/` 之外构造第二个 `run.status` 状态机；
2. **R2**：不得在 `v2/bridge/` 之外自造 run 级幂等/预算/审计链；
3. **R3 / R4 / R5**：危险动作必须经 PEP 审批闸；`outcome_unknown` 禁自动重试；skills 不得自写重试/自宣布超时；
4. **R6**：判 Agent 成败只看 `turn_end.reason.kind`，禁用「stderr 非空 = 失败」；
5. **冻结契约只读**：`vendor/**` 为只读冻结件，任何改动须保持 `scripts/check_contract_drift.py` 48/48 一致；
6. **凭据零落仓**：`.gitignore` 为全排除+白名单制；严禁在代码、测试、文档、配置或提交记录中写入真实密钥、令牌、连接串或真实客户数据；
7. **诚实边界**：不得虚构客户试点或篡改 `l3_acceptance=false`、`dba_reviewed=false` 口径。

## 3. 规格驱动变更流程（OpenSpec SDD）

功能与架构级改动需走 OpenSpec 闭环（本仓永久关闭 OpenSpec 遥测，请附带 `OPENSPEC_TELEMETRY=0`）：

1. 在 `openspec/changes/<YYYY-MM-DD-change-name>/` 下建档 `.openspec.yaml`、`proposal.md`、`tasks.md` 与 `specs/<domain>/spec.md`；
2. 执行 `OPENSPEC_TELEMETRY=0 openspec validate <change-name> --strict` 确认规格合法；
3. 编写实现代码与对应正例/负例红队单测（修 bug 必须带回归用例）；
4. 更新 `docs/requirements-map.json` 将新增/修改文件与 `testIds` 纳入追溯映射；
5. 全部验收绿灯后，执行 `OPENSPEC_TELEMETRY=0 openspec archive <change-name> --yes` 合并回 `openspec/specs/`。

## 4. 提交前必跑质量门禁

```bash
# 1) 政策红线 + 冻结契约 + 凭据扫描 + 供应链安全基线
uv run python scripts/verify.py --level policy
uv run python scripts/check_contract_drift.py
uv run python scripts/touchstone.py
uv run python scripts/check_supply_chain.py

# 2) 全仓单元测试（含红队负例）与 15 步零外部数据自举烟雾
uv run pytest tests/unit/ -q
uv run python scripts/smoke_v13_internal_dogfood.py

# 3) 真机 Chrome E2E（请独占运行，避免与重型 pytest 争抢资源）
uv run pytest tests/e2e/ -q

# 4) 提交后需求追溯映射门禁（确保 exit 0 GREEN）
uv run python scripts/dev_gate.py --only requirements --map docs/requirements-map.json --scope changed --base HEAD~1
```

## 5. 依赖与风格约定

- 后端优先使用 Python 标准库，保持 `pyproject.toml` 与 `uv.lock` 最小化；新增任何第三方依赖前须在 PR/Proposal 中说明用途、许可证与替代方案。
- `v2/console/fde_routes.py` 保持 `< 1000` 行、`scripts/fde.py` 保持薄入口，新增命令按域归入 `scripts/fde_cli/`。
- `v2/portal/scanner.py` 维持纯子进程零网络静态卫生约束，任何网络逻辑请隔离至独立模块。
