# bandi-core（班底 FDE）

面向驻场交付工程师（FDE）与私有化软件交付团队的**双轨主权交付 Harness 与客户验收工作台**（当前版本：`v4.10.0`）。

它解决一个很具体的工程问题：在金融、制造、医药、政企等私有化现场，项目不能靠“口头自测通过”和“演示库跑绿”交付，也不能在没有外部编码代理的空白电脑上瘫痪。`bandi-core` 一方面内置宪法限高的**轨道 1 主权执行核（`v2/harness/`，<= 1,500 行、6 原语、零新增核心依赖）**，空白机配 1 个兼容模型端点（本地 vLLM/Ollama 或 L1 审批 BYO-API）即可端到端跑完隔离修改、PEP 审批与洁净影子树验真；另一方面保留**轨道 2**（`bandi next` CLI / MCP / Skill），继续把强编码 Agent（Claude Code、Codex、Antigravity、DeepSeek Harness 等）接入同一条不可篡改证据链与四眼复核流水线。

- 完整版本变更记录见 [`CHANGELOG.md`](CHANGELOG.md)，文档总索引见 [`docs/README.md`](docs/README.md)。
- 品牌治理与制度仓位于 [`qlheric/bandi`](https://github.com/qlheric/bandi)；协议层历史名称「点将台」仅保留于冻结契约 `vendor/djt-contract/`（只读，不改）。

---

## 核心设计取舍

1. **双轨主权 Harness（既能自带发动机，也能托管外部强 Agent）**
   - **轨道 1（`v2/harness/`）**：`<= 1,500` 行、`<= 6` 原语（`read_file` / `edit_file` / `write_file` / `search_workspace` / `sandbox_shell` / `bandi_sense`）、纯标准库 HTTP/SSE 双协议（OpenAI-Compatible + Anthropic Messages）、公网 BYO-API 物理禁挂原工作区（强制 `workspace_clone` 脱敏副本）、子进程剥离全部密钥、命令级不可绕过 PEP、4 项默认硬熔断（24 步 / 120k Token / 600s / 连续 2 次重复调用停机）；探索沙箱零信用继承，收口必进全新洁净影子树重验并停在独立四眼复核。
   - **轨道 2（`v2/harness_track2/` + CLI/MCP）**：平行隔离托管本机 4 大强引擎——**Antigravity (`agy`)**、**Claude Code (`claude`)**、**Codex (`codex`)**、**DeepSeek Harness (`dsh`)**（`<= 1,000` 行、单向隔离零反向导入、严禁 `--dangerously-skip-permissions`、防套娃深度闸 `BANDI_TRACK2_DEPTH <= 1`、Windows 进程树防挂死哨兵）；统一在 `sanitized_clone` 隔离运行、产物回流全新洁净影子树重验，并打通异构只读**跨家族真盲审（`cross_family_llm_blind`）**。外部 Agent 也可继续经 `bandi next --json` 或 `POST /mcp` 协作。
2. **默认“防自欺”，强制披露未验证面**
   每条证据都带环境真伪元数据（`data_scale`、`surface`、`time_regime`、`dep_lock_verified`）；AI 盲审严格分三档（`cross_family_llm_blind` / `single_local_llm_only` / `structural_only`），绝不冒充跨家族实审。只要缺少全量数据或真机冷开首屏回执，客户门户和离线报告就会常驻《自测未覆盖与环境诚实披露卡》（接口异常时阻断签认，绝不吞错消失）。
3. **内外物理隔离与密级硬断路**
   - 内部工作台（`fde-ui`，默认 `127.0.0.1:18086`）只绑回环地址，顶栏收口为唯一「交付视图 / 专业视图」阅读密度切换（严格解耦后端 `governance_tier`），并按需懒加载三栏 Harness Studio 与跨页后台运行胶囊；
   - 客户验收端（`fde-portal`，`--portal-only`，默认 `18087`）顶层默认「老板白话」视角（隐藏 3 字母内部码与技术哈希，切「审计视图」显示完整 64 位 SHA-256 与 Part 11 三要素），提供纯内存审阅草稿袋（零 `localStorage` + 并发刷新自动保未变批注）与单事务原子批签 `POST /api/portal/ac-approvals/batch`；
   - L2/L3 敏感项目默认 `code_egress_policy=strict_local_only`，出口守卫统一拦截公网 LLM、元数据 SSRF 和外部副作用（使用无歧义单义开关 `BANDI_ALLOW_APPROVED_CLOUD_L1` 与 `BANDI_REQUIRE_LOCAL_ONLY_STRICT`）。
4. **单仓双模存储（零库起步，平滑切 HA）**
   小团队单机默认走 File-First（JSON/JSONL + 文件锁），零外部数据库依赖；企业多副本切 `BANDI_STORAGE_BACKEND=postgres`（PostgreSQL + S3/MinIO BlobStore），64/64 状态域零共享盘覆盖；长会话全量事件流仅落 `BlobStore`（SHA-256 验真），热 KV 会话头严格 `< 4 KiB` 且排除出批读。
5. **明确不做**
   不造第二个 `run` 状态机；不做多租户公有云 SaaS；不自动向客户生产数据库执行 DDL/DML；不提供“一键全部同意”式门户盲签；不用主观 LLM Judge 替代确定性验收门禁。

---

## 系统架构与模块分工

```text
FDE 工程师 / 外部编码 Agent (Claude Code · Codex · Antigravity · DSH)
        │  CLI (`bandi next / deliver / gate-branch`) · MCP (`POST /mcp`) · Skill
        ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ bandi-core (FastAPI/Uvicorn ASGI · v2/fde/ + v2/portal/)                │
│                                                                         │
│  [1] 驱动与交付核        harness_driver · ac_worker · worker_runtime    │
│  [2] 出口与验真核        egress_guard · gate_branch · patch_sandbox     │
│                         golden_eval · noncode_eval · evidence_fidelity  │
│  [3] 现场摸底与语义核    intake_radar · repo_intake · context_ledger     │
│                         semantics_feedback · pre_cutover · preflight    │
│  [4] 客户验收三分离      snapshots (不可变) | approvals/milestones/CR   │
│                         prototypes (CSP: sandbox) | exec_brief (离线)   │
└───────────┬──────────────────────────────────────────┬──────────────────┘
            │ subprocess / stdio                       │ state_io / blob
            ▼                                          ▼
┌───────────────────────────┐            ┌────────────────────────────────┐
│ rust/bandi-edge (0 crate) │            │ Storage & Verifiers            │
│ · 只读 doctor / 离线验签  │            │ · File-First (var/) 或 PG HA   │
│ · repo-map / PII & 注入扫 │            │ · 非 root 断网 Docker 验真容器 │
│ · 燃料计量 WASM 沙箱      │            │ · 双前端: fde-ui | fde-portal  │
└───────────────────────────┘            └────────────────────────────────┘
```

| 子系统 | 关键路径 | 职责 |
|---|---|---|
| **主权执行核（轨道 1）** | `v2/harness/{abi,providers,sandbox_pep,tools,session_store,loop}.py`, `v2/fde/routes/harness.py` | 宪法限高（<=1,500 行、6 原语、零新依赖）、OpenAI/Anthropic 原生双协议工具调用、空白机脱敏隔离与命令级 PEP、4 项熔断、BlobStore 长会话分流与 Append-Only 检查点派生 |
| **托管引擎层（轨道 2）** | `v2/harness_track2/{registry,runner,reviewer}.py` | 平行隔离托管 `agy`/`claude`/`codex`/`dsh`（<=1,000 行、零危险跳过开关、Windows 进程树防挂死哨兵、R4/R6 合规与跨家族只读盲审） |
| **主动式驱动与 CLI** | `v2/bandi_cli.py`, `v2/bandi_cli_harness.py`, `v2/bandi_cli_layer3.py`, `v2/fde/harness_driver.py`, `scripts/fde_cli/family_router.py` | 10 阶段状态推导（`bandi next`）、`bandi harness`（`sense`/`engines`/`run`/`status`/`decide`/`review`）、原生交付闭环、`bandi fde` 5 大命令族（99 条旧扁平别名向后兼容）、用户级无管理员自启（`bandi autostart`） |
| **沙箱、分支门禁与评测** | `v2/fde/gate_branch.py`, `v2/fde/patch_sandbox.py`, `v2/fde/patch_docker_runner.py`, `v2/fde/egress_guard.py`, `v2/fde/golden_eval.py`, `v2/fde/noncode_eval.py` | 非 root 断网 Docker 验真（6 语言）、锁定 `merge-base` 旧测试与 Commit SHA 的 `gate-branch`、切服黑窗、确定性断言与 5 维盲态 Shadow-Diff、非代码/Agent 试点评测 |
| **Rust 边缘工具** | `rust/bandi-edge/` (`#![forbid(unsafe_code)]`, 0 外部 crate), `v2/fde/edge_bridge.py` | 默认零写入 `doctor`（显式 `--probe-write` 才探写）、离线验签（交接包/合规包/补丁包/备份）、多核 `repo-map`、PII/注入扫描、燃料计量 WASM 沙箱；缺失二进制时透明回退纯 Python |
| **客户验收门户** | `v2/portal/`, `fde-portal/` | 不可变快照 / 签认与里程碑 / 沙箱原型三分离；邀请首次激活 + 口令/TOTP 自助续登；无 SMTP 离线 Go-Live 双签；FDE 代草 CR；`boss_plain` / `tech_audit` 双视角与零外链高管一页纸（`exec_brief`） |
| **摸底、语义与 Skill** | `v2/fde/intake_radar.py`, `v2/fde/repo_intake.py`, `v2/fde/semantics_feedback.py`, `v2/fde/pre_cutover.py`, `skills/` | 零明细抽样现场摸底雷达、四层上下文语义视图与三区人审回流飞轮、上线前 `pre-cutover` 必答门禁、内置驱动协议与 10 份领域 Playbook（`skills/fde-playbooks/`） |
| **M1 协议翻译核** | `v2/bridge/`, `v2/chain.py`, `vendor/` | `dispatch ⇄ run` 映射与冻结契约（48 文件 `FREEZE.sha256` 校验），确保 `v2/` 不出现第二套 run 状态机 |

---

## 快速开始

### 环境要求

- Python `3.12+`（推荐 [`uv`](https://docs.astral.sh/uv/)）
- Node.js `22+`（构建 `fde-ui` 与 `fde-portal`）
- 可选：Docker（用于 Tier-1 非 root 断网补丁/分支验真）、Rust 工具链（用于编译原生 `bandi-edge`，不装也可直接回退纯 Python）

### 安装与构建

```bash
# 1. 同步 Python 依赖（锁定版本）
uv sync --locked

# 2. 构建双前端
(cd fde-ui && npm ci && npm run build)
(cd fde-portal && npm ci && npm run build)

# 3. 可选：编译原生 Rust 边缘二进制（约 570 KiB，离线零外部 crate）
(cd rust/bandi-edge && cargo build --release)
```

> 独立安装脚本见 [`scripts/install.sh`](scripts/install.sh)（macOS / Linux）与 [`scripts/install.ps1`](scripts/install.ps1)（Windows）。容器编排见 [`deploy/docker-compose.yml`](deploy/docker-compose.yml) 与 [`deploy/docker-compose.ha.yml`](deploy/docker-compose.ha.yml)。

### 启动服务

```bash
# 单人/小微现场：同端口本地回环启动（127.0.0.1:18086），按需挂载工作区、本地模型与 Docker 验真
uv run bandi up --profile solo \
  --workspace /path/to/target-repo \
  --llm-url http://127.0.0.1:11434 \
  --enable-docker \
  --no-open

# 客户独立验收端（仅暴露 Portal，LAN/公网必须配齐 TLS / PORTAL_COOKIE_SECURE=1 / Host & Origin 白名单）
uv run bandi up --portal-only --lan --port 18087 --no-open
```

---

## 常用 CLI 速查

### 一线交付主链路（`bandi <subcommand>`）

| 命令 | 用途 |
|---|---|
| `bandi harness sense\|engines\|run\|followup\|status\|decide\|review\|promote\|export-pack` | 探测目标仓与本机 4 大轨道 2 引擎、在隔离沙箱启动轨道 1/2 引擎（`agy` 支持 `--transport acp_stdio` 持久多轮与交互 PEP 桥接，均支持 `--docker` Tier-1 容器真测）、同沙箱追问、审批 PEP、跨家族盲审、独立四眼晋升正式 `Evidence` 并导出离线补丁交接包 |
| `bandi init-noncode-suite --workspace <dir> --domain <...>` | 为非代码多行业工作区一键生成 24 条确定性试点与红线对抗套件（`.bandi/noncode-suite.json`，供 `bandi_sense` 自动发现与 `noncode_eval` 重验） |
| `bandi next --engagement <eid> --json` | 推导当前阶段下一必做动作、产物契约、阻塞原因与缺失的环境真伪标签 |
| `bandi radar --workspace <dir> --json` | 只读现场摸底（代码/SOP 隐患、SQLite 仅查 Schema 不抽明细行、立项 5 件套） |
| `bandi discover --workspace <dir>` | 仓库多语言符号、路由与 SOP 冲突扫描 |
| `bandi workspace-clone --src <dir> --dst <dir>` | 生成脱敏洁净工作区副本（剥离 `.git`/凭据/dump/fixtures PII） |
| `bandi egress-policy show\|set` | 查看或配置项目外发策略（默认 `strict_local_only`） |
| `bandi deliver / takeover / rework` | 导入补丁提案、HITL 人工接管或异构模型升级、客户打回重修 |
| `bandi pack-export / apply-pack` | 导出 SoD 门控可回滚补丁包；`--dry-run` 只读预检或 `--git-branch --worktree` 安全落地 |
| `bandi init-verifier --repo <dir>` | 探测目标仓依赖/锁文件并生成非 root 验证镜像 `Dockerfile.bandi-verifier` 与 `.bandi/verify.json`（含安全 `/tmp/*` 容器环境变量） |
| `bandi gate-branch --repo <dir>` | 断网非 root 容器分支验真（锁定 `merge-base` 旧测试、核验 `.bandi/verify.json` 与切服黑窗，支持 `--record-evidence` 客观落盘受验证据） |
| `bandi golden / shadow-diff` | 沉淀脱敏黄金用例、导入非代码试点评测包、运行 5 维盲态回归对比 |
| `bandi feedback / review-zone` | 记录运行反馈（守 R4 禁自动重试）并经三区人审回流黄金集 |
| `bandi pre-cutover` | 切服前必答门禁卡（Day-0 超管引导、强口令、Dry-Run 贯穿、守护就绪） |
| `bandi doctor [--probe-write]` | 环境与数据目录体检（默认严格零写入；加 `--probe-write` 才执行写删探针） |
| `bandi autostart install\|status\|uninstall\|cleanup-legacy` | 无管理员跨平台用户级自启管理与历史旧自启项清理 |
| `bandi migrate / restore` | File-First 与 PostgreSQL HA 之间的无损迁移与三锁隔离恢复 |

### 细粒度交付管理（`bandi fde` 5 大族）

`bandi fde --help` 默认按 5 个顶层族组织（全部 99 条历史扁平命令仍作为隐藏别名向后兼容，查全量可用 `bandi fde --list-all-commands`）：

- `eng`：立项、ARD、上下文台账、条款注册表、组合看板
- `ac`：AC 派单、证据、AI 复核、EvalRun、黄金集与 Shadow-Diff
- `portal`：快照发布、客户邀请、离线 Go-Live 核验码、CR、原型与高管简报
- `ops`：预检（`preflight`）、气隙打包、备份演练、巡检、索引顾问
- `admin`：操作员 RBAC、治理档位（`solo_fast` / `enterprise_strict`）、供应商与模板生命周期

---

## 本地验收与硬门禁

提交或交付前执行全套机器门禁：

```bash
# 1. 六项仓库硬门禁（含 R1-R6、FROZEN_BOUNDARY、HARNESS_CAP、VISIBLE_COPY）
uv run python scripts/verify.py --level policy
uv run python scripts/check_contract_drift.py
uv run python scripts/audit_legacy_retirement.py --check-retired-clean
uv run python scripts/check_fde_schema_sync.py
uv run python scripts/check_visible_copy.py
node scripts/check_frontend_budgets.mjs

# 2. 全量单元测试与契约一致性回归
uv run pytest -n auto tests/unit tests/conformance -q

# 3. Rust 边缘引擎离线单测（如有 Rust 环境）
(cd rust/bandi-edge && cargo test)
```

### 六条工程红线（`verify.py` 机器校验）

| 编号 | 规则 |
|---|---|
| **R1** | 不得实现第二个 `run` 状态机：`run.status` 只允许出现在 `v2/bridge/` 与只读投影处 |
| **R2** | 不得在 `v2/` 中自建 run 级幂等、预算扣减或审计链（`R2_KEYWORDS` 锁定 `idempot`/`budget`/`audit`） |
| **R3** | 危险动作必须经过 PEP（能力分级过滤 + 显式审批），禁止只读工具/副驾越权写交付态 |
| **R4** | `outcome_unknown` 或非可重放副作用严禁自动重试 |
| **R5** | Skills 不得自写重试循环或自宣布超时 |
| **R6** | 判定 Agent 成败只看 `turn_end.reason.kind`，严禁用 `stderr` 非空判失败 |

### 安全与边界声明

- **凭据零入库**：所有密钥与令牌仅通过环境变量、只读挂载文件（`BANDI_CONSOLE_TOKEN_FILE` 等）或 Vault KV2 注入，严禁进入代码、日志、交接包或 Git 提交。
- **合规与验真口径**：离线合规包固定标注 `regulatory_certification=false`（技术控制不等同第三方认证）；隔离沙箱反事实 `EXPLAIN` 不替代生产脱敏回放与独立 DBA 复核。

---

## 仓库目录结构

```text
v2/
  bandi_cli*.py        顶层惰性 `bandi` CLI（零预加载 v2 业务模块）
  bridge/, chain.py    M1 协议翻译核（dispatch ⇄ run）与契约衔接
  eval/                确定性断言评测内核（零 LLM Judge）
  fde/                 FDE 领域内核、ASGI/WSGI 服务、HA 存储、沙箱与门禁
  portal/              客户验收 Portal 后端（邀请/激活/审批/CR/原型/暴露守卫）
  console/             内部 FDE HTTP 路由分组模块
rust/bandi-edge/       零外部 crate 原生 Rust 边缘工具（doctor/验签/repo-map/扫描/WASM）
fde-ui/                内部 FDE 工作台前端（React + TypeScript + Vite）
fde-portal/            客户验收门户前端（React + TypeScript + Vite）
skills/                可移植 Agent 驱动协议、现场追问 Rubric 与 10 份领域 Playbook
scripts/               `fde.py` 家族路由、门禁脚本、跨平台安装脚本与运维工具
openspec/              OpenSpec 活规格（15 份主规格）、API Schema 与变更归档
deploy/                Dockerfile、docker-compose（单机/HA）与 K8s/Helm 基线
vendor/                5 份只读冻结契约（48 文件，禁止手改）
docs/                  运维手册、等价核验台账、标书/讲解模板与历史发布说明
tests/                 单元测试（3,276+）、契约一致性测试（conformance）与 E2E
```

---

## 关键文档

| 文档 | 内容 |
|---|---|
| [`CHANGELOG.md`](CHANGELOG.md) | 全版本变更总账（`v1.0.0` → `v4.4.1`） |
| [`docs/README.md`](docs/README.md) | 仓库文档总入口 |
| [`skills/bandi-harness-driver/SKILL.md`](skills/bandi-harness-driver/SKILL.md) | 外部强 Agent 反向驱动协议（`bandi next` 接入规范） |
| [`skills/bandi-field-discovery-and-cutover/SKILL.md`](skills/bandi-field-discovery-and-cutover/SKILL.md) | 四行业现场摸底追问 Rubric 与 Pre-Cutover 门禁指南 |
| [`docs/fde-privatization-operations-handbook.md`](docs/fde-privatization-operations-handbook.md) | 私有化部署、OIDC/SSO、气隙打包、灾备演练与回滚手册 |
| [`docs/fde-workbench-migration-equivalence-ledger.md`](docs/fde-workbench-migration-equivalence-ledger.md) | `G:\fde-workbench` 10 份 Skill 与子系统单仓收口核验台账 |
| [`openspec/contracts/fde-api-v1.0.schema.json`](openspec/contracts/fde-api-v1.0.schema.json) | FDE API 契约 Schema（受 `check_fde_schema_sync.py` 守卫） |
| [`SECURITY.md`](SECURITY.md) / [`CONTRIBUTING.md`](CONTRIBUTING.md) | 安全报告流程与协作规范 |
