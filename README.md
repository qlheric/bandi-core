**班底 Bandi · 专属 FDE 交付 OS 与 AI 员工执行内核（`v4.3.0` · 内核毕业封版）** —— 同时服务**乙方交付团队**与**甲方治理/采购方**的双视角企业级交付 OS：在 `v4.2.0` 之上完成 **《三平台无缝落地 × 跨文件自修 × 人机协同接管 × 三跨族封版终审》（`v4.3.0`）** 毕业封版，打通 **macOS Apple Silicon / Linux（含 SELinux）/ Windows 全三端真跨平台安装（`scripts/install.sh` / `install.ps1` + 非可编辑 wheel 独立 `bandi` CLI + GitHub Actions `macos-latest` 真机 CI）**、**1-Hop 跨文件 AST 聚焦切片与 6 语言离线 Docker TDRL 复仇闭环**、**不可变父子谱系 HITL 人工补丁接管 & 本地强模型升级（铁血四眼防自改自批、0 新状态机、0 新 PG 表）**、**`bandi apply-pack --git-branch --worktree` 全隔离防 RCE 安全 Git 分支落地**，通过 **Codex + Claude Code + DeepSeek Harness V4-Pro 三跨族 23/23 全项目独立红队终审清零** 与 **真机 RTX 5070 + Docker 2-Bug 跨文件复仇战 6/6 全绿**，并配套发布**企业项目技术标书**、**非技术老板白话讲解手册**与 **`v4.3.0` 内核封版交接卡**，且**崩了能续、重复不会扣两次钱、未验真绝不假绿**。

# 班底 · FDE 交付 OS 与执行内核（bandi-core）

> 本仓是**纯净企业级 FDE 交付 OS 与执行内核**（原名 Agentwork V2）：以 `dispatch ⇄ run` 翻译层、八步交付门禁与治理底座为核心，升级为面向 Forward Deployed Engineer（FDE）交付团队与受监管私有化客户现场的 **双视角动态工作台 FDE 交付 OS（`v4.3.0` · 内核毕业封版）**。
> 完整版本演进见 [`CHANGELOG.md`](CHANGELOG.md)；品牌名「班底」；协议层历史名「点将台」仅存于冻结契约（`vendor/djt-contract`，**不改**）。
> 商务与管理层入口：[`docs/bandi-fde-project-bid-v43.md`](docs/bandi-fde-project-bid-v43.md)（企业技术标书标准模板）· [`docs/bandi-fde-executive-briefing-v43.md`](docs/bandi-fde-executive-briefing-v43.md)（老板与非开发业务总监白话讲解手册）· [`docs/bandi-v43-kernel-freeze-and-phase-a-handoff.md`](docs/bandi-v43-kernel-freeze-and-phase-a-handoff.md)（封版交接卡）。
> 快速体验：离线双击打开 [`docs/showcase/index.html`](docs/showcase/index.html)（交互展示页与策略仿真台）或 [`docs/showcase/architecture.html`](docs/showcase/architecture.html)（全屏架构图谱），或按 [`docs/showcase/demo-playbook.md`](docs/showcase/demo-playbook.md) 运行 5 分钟零外部客户数据现场 Demo。

## 1. 定位与边界

品牌的制度与治理体系在 [`qlheric/bandi`](https://github.com/qlheric/bandi)；本仓 `qlheric/bandi-core` 承载执行内核、FDE 交付领域内核（`v2/fde/`）、客户验收 Portal（`v2/portal/`）、双前端工作台（`fde-ui/`、`fde-portal/`）与私有化运维制品（`deploy/`）。

**三条不可妥协的工程底座**：

| # | 核心层 | 职责边界 |
|:--|:--|:--|
| ① 翻译层 | `dispatch ⇄ run` 映射 + `M1Client` + 状态收敛 | 不造第二个 run 状态机（R1），只翻译与收敛 M1 权威语义 |
| ② 交付与安全门禁 | 八步 CI 门禁 + 三段 FDE 交付门禁（`client_approved`/`release_ready`/`operate_ready`）+ 8 项上线前 `preflight` | 强制数据密级 fail-closed（L2/L3 仅 `worker:local-*`）、跨模型家族评审 SoD、事件哈希链防篡改 |
| ③ FDE 全生命周期 OS | Discovery/ARD → Build/EvalRun → Client Portal 双签 → 气隙/备份演练 → Operate 巡检与模板沉淀 | 内部 Console（`18086`）与客户 Portal-only（`18087`）物理双监听隔离 |

**明确不做**：通用 agent 框架、第二个 run 状态机、多租户公有云 SaaS 平台、自动向客户生产库执行 DDL/DML、或用主观 LLM Judge 替代确定性硬门。

## 2. 当前版本与里程碑进度（`v4.3.0` · 内核毕业封版）

- **当前正式版本**：**`v4.3.1`**（2026-12-29，在 `v4.3.0` 内核毕业封版基础上完成 macOS Apple Silicon `smtplib` 显式 `local_hostname="localhost"` 防 Bonjour 60s 阻塞热修复与 `macos-parity` CI Python 3.12 锁定；`v4.3.0` 完成《三平台无缝落地 × 跨文件自修 × 人机协同接管 × 三跨族封版终审》Wave 1–3、Codex + Claude Code + DeepSeek Harness V4-Pro 三跨族 23/23 全项目红队终审清零、真机 RTX 5070 + Docker 2-Bug 跨文件复仇战 6/6 全绿与商业标书/白话讲解手册交付，完整记录见 [`CHANGELOG.md`](CHANGELOG.md)）。
- **最新里程碑跃迁（`v4.3.0` + `v4.2.0` + `v4.1.0` + `v4.0.0` + `v3.6.1` + `v3.6.0` + `v3.5.0` + `v3.4.1` + `v3.4.0` + `v3.3.0` + `v3.2.0` + `v3.1.0` + `v3.0.0`）**：
  - **`v4.3.0`（内核毕业封版 · macOS Apple Silicon / Linux / Windows 真跨平台 · 1-Hop 跨文件聚焦 · HITL 人工接管与模型升级 · `bandi apply-pack --git-branch` · 三跨族 23/23 终审 · 标书与白话讲解手册）**：
    - **Wave 1 · 真跨平台（macOS Apple Silicon / Linux / Windows）与非可编辑独立安装**：`v2/fde/patch_docker_runner.py` 新增 POSIX `0711` + 128-bit UUID 只读暂存挂载、SELinux enforcing 自动适配、OrbStack/Colima/Homebrew 自动探测、`unittest` 目录与无 `__init__.py` PEP 420 自动发现及 `try/finally` 容错清理；`v2/fde/local_executor.py` 新增容器桥接宿主机（`host.docker.internal` / `host.orb.internal`）DNS 校验 + HTTP 已校验 IP 钉死并阻断 AWS IPv6 IMDS (`fd00:ec2::/32`) 与 ULA；新增包内 `v2/bandi_cli.py`（拒信任意 CWD、`scripts/bandi.py --help` 导入 0 个 `v2.*`）、统一单源 `v2/fde/server_entry.py`（含 `InstanceLock`、端口校验、回环自动登录、`BANDI_UI_DIST`/`BANDI_PORTAL_DIST` 解析与优雅停机）、`v2/fde/runtime_probe.py`（脱敏回显、Apple Silicon MLX/Ollama 探测）、`scripts/install.sh`（LF）/ `scripts/install.ps1`、锁定 `uv.lock` 的 `deploy/Dockerfile` 及 GitHub Actions 真机 **`macos-latest`** CI 门禁；
    - **Wave 2 · 跨文件 1-Hop AST 聚焦、HITL 不可变接管与安全 Git 分支落地**：新增 `v2/fde/patch_multifile.py`（单文件 Fast-Path 0 开销，多文件失败自动 AST 展开 Python 导入 + 对齐 Rust `ranked_files` 抽取 1-Hop 精确源码）；新增 `v2/fde/patch_takeover.py` 派生不可变父子谱系子 run（0 新状态机、0 新 PG 表、强制重走影子树+Docker、统一 `run_id`、空 `patch_edits` 硬拒、升级覆写 `target_executor` 同步刷新模型家族、严守 L2/L3 仅 `worker:local-*` 与四眼防自改自批 `reviewer != dispatched_by != patch_author_actor`）；新增 `v2/fde/patch_git_apply.py` 与 `bandi apply-pack --git-branch [--worktree]`（Rust `bandi-edge v3.1.0` 离线验签前置 + Python/Rust 双引擎拦截 `mode 120000` 新建与改写符号链接 + 剥离全部 `GIT_*` 环境 + fail-closed 扫描拦截 `.git/config` 内 `core.fsmonitor`/`filter.*`/`include.path`/`extensions.worktreeConfig` + detached HEAD 与不误伤并发编辑的原子回滚 + 永不自动 `git push`）；双栈 ASGI/WSGI 路由同测齐平；
    - **Wave 3 · 零主包增量 UI、三跨族全项目红队终审（23/23 清零）、真机 2-Bug 复仇战与商业交付文档**：在懒加载 `PatchDiffViewer.tsx` 内置 HITL 人工接管与本地强模型升级抽屉、谱系/1-Hop 徽章及 `bandi apply-pack --git-branch --worktree` 命令指引（`fde-ui` 首包零增量 `<= 115 KiB`、`AcWorkerPanel.tsx` `542 < 550`、`fde-portal` `<= 85 KiB`、`0` `localStorage`）；同步 OpenAPI `4.3.0`、离线 Showcase `v4.3.0` 与本地 `G:\fde-workbench` 客户端（`44/44` 单测）；通过 **Codex（10/10）+ Claude Code（10/10）+ DeepSeek Harness V4-Pro（3/3）= 23/23 三跨族独立全项目红队终审清零**；真机 RTX 5070（`qwen3:8b`）+ Docker（`python:3.14-slim`）在 `v4.2.0` 曾失败的跨文件双 Bug 任务上 2 轮 TDRL / `76.07s` 同时修复双文件通过 **6/6 单测（`677 ms`）** → HITL 防自批 → Rust 离线验签 → Worktree 落地原仓 0 字节改动；正式交付企业标书 [`docs/bandi-fde-project-bid-v43.md`](docs/bandi-fde-project-bid-v43.md)、非技术老板白话讲解手册 [`docs/bandi-fde-executive-briefing-v43.md`](docs/bandi-fde-executive-briefing-v43.md) 与内核封版交接卡 [`docs/bandi-v43-kernel-freeze-and-phase-a-handoff.md`](docs/bandi-v43-kernel-freeze-and-phase-a-handoff.md)。
  - **`v4.2.0`（图谱自修 × 确定性防退化 × 双端减重协同 Wave 1–3 · Rust `bandi-edge v3.1.0` Repo-Map & 补丁包验真 · 6 语言离线 TDRL 与反作弊锁 · 黄金回归与 5 维盲态 Shadow-Diff · 53/53 HA · 双端拆瘦）**：
    - **Wave 1 · 补丁核拆瘦、Rust `bandi-edge v3.1.0` 图谱与多语言离线 TDRL 自修**：`patch_sandbox.py`（1,409 → 648 行）拆为 4 模块零破坏重导出；Rust `bandi-edge v3.1.0`（`572.5 KiB < 650 KiB` / 0 外部 crate / `#![forbid(unsafe_code)]` / `29/29` 离线单测）新增多核 `repo-map`（按被引用入度确定性排序注入项目级 KV-Cache 稳定前缀）与 `verify-patch-pack`；支持 6 种多语言非 root 只读 `--network=none` Docker 运行器（`unittest`/`pytest`/`node_test`/`npm_test`/`go_test`/`cargo_test`）+ 反作弊 `HARNESS-HIJACK-LOCK`/`TEST-FILE-LOCK` + 最多 2 轮有界 TDRL 自修；新增 SoD 门控可回滚离线补丁交接包 ZIP（`POST .../patch/handoff-pack`，含 `apply-safe.sh/.ps1` 哈希预检与自动回滚）；通过 **Claude Code** 10/10 独立红队清零；
    - **Wave 2 · 9 类确定性断言引擎、4 源失败沉淀黄金集、5 维盲态 Shadow-Diff 与 53/53 零共享盘 HA**：`v2/eval/runner.py` 扩展 6 类零 LLM 确定性断言（流式无截断、无损 `Decimal`、严格 `bool`/`int`、防 ReDoS 与轨迹防作弊）；新增 `v2/fde/golden_eval.py` 接入 `state_io` 达成 **53/53 = 100% 零共享盘 HA（0 新 PG 表）**，支持 4 源失败状态校验自动沉淀脱敏黄金用例、不可变 5 维盲态 Shadow-Diff 硬阻断（任一缺失基线或新增失败即 `REGRESSION_BLOCKED`）、巡检联动、双栈路由（`fde_routes.py` 保持 915 行）、惰性 `bandi golden`/`shadow-diff`（0 `v2.*` 预加载）与独立 `/api/portal/attestation` 实时重验交付铁证（审批快照 0 字节漂移）；通过 **Codex (`gpt-6.3-astra`)** 24/24 独立评审清零；
    - **Wave 3 · 双端减重协同、甲方 Before/After 铁证与三跨族/真机多语言盲盒 A/B**：`AcWorkerPanel.tsx` 拆瘦至 536 行（`< 550`），拆出 `AcBatchLauncher.tsx` / `AcJobStreamView.tsx` 并懒加载 `PatchDiffViewer` / `GoldenShadowEvalPanel`，贯通 `QuickDeliveryWizard` 4 步开干流并清理 6 个闲置 API（`fde-ui` 首包 `107.52 KiB <= 115 KiB`）；`fde-portal` 懒加载 `portalDeliveryProof.tsx` 展示 Before/After 升级对比与四眼已验真补丁卡（`App.tsx` 维持 595 行、首包 `82.21 KiB <= 85 KiB` gzip、零 `localStorage`）；通过 **DeepSeek Harness** 11/11 独立红队清零（三跨族合计 **45/45**）与真机 RTX 5070 `qwen3:8b` + `node:22-alpine`/`python:3.14-slim` 盲盒 A/B（`repo-map` 13–16ms + 75%–94.5% KV-Cache 命中；Node.js 对照组 92.5s 失败 → 治疗组 50.5s `5/5` 全绿并通过 Rust `verify-patch-pack` + `apply-safe.ps1`；Python 2-bug 任务诚实 fail-closed 零假绿；原仓 0 字节改动）；同步 OpenAPI `4.2.0`、CI 体积门禁、离线 Showcase 与本地 `G:\fde-workbench` 客户端（`43/43` 单测全绿）。
  - **`v4.1.0`（一线现场实战闭环 Wave 1–3 · 暗引擎点亮与零 WAL Token SSE · 无痕沙箱补丁提案 · Day-1 混合源摸底 · 真机 RTX 5070 + Docker 盲盒实战）**：
    - **Wave 1 · 核心模块化瘦身、零 WAL 实时 Token SSE 与 `v4.0` 6 大暗引擎全量点亮**：`ac_worker.py`（1,466 → 647 行）与 `worker_runtime.py`（1,510 → 1,331 行）零破坏 Facade 拆分；新增进程内有界 `TransientTokenHub` + `ThrottledTokenForwarder`（80ms 节流合并 + 跨片截留窗密钥/PII 脱敏 + `after_tseq` 去重 + **0 行 DB WAL 写放大**）；贯通 `enable_mcp_readonly_tools` 全链路策略钳制；在 `fde-ui` 点亮组合级只读副驾、DAG 批量 AC 扇出、实时 Token 流式终端、MCP 只读开关、EventBroker/分布式队列态势及 64 KiB 流式二进制诊断包下载；
    - **Wave 2 · 沙箱化可验证代码补丁提案引擎（`v2/fde/patch_sandbox.py` + `LocalPatchProposalAdapter` + `PatchDiffViewer.tsx`）**：`.git`-stripped 洁净临时影子树零污染原仓（拦截符号链接/NTFS Junction/敏感后缀），支持严格唯一匹配 SEARCH/REPLACE 与 1 次模型自修；Tier-0 零宿主机 RCE（AST 污点/别名/SQL/`AT-04`/`subprocess` 核验 + Rust 新增行 PII/注入扫描 + 符号影响面 + 可选 WASM）；Opt-In Tier-1 强隔离 Docker 单测（`--user 65534:65534 --network=none --read-only --cap-drop=ALL` + 镜像白名单 + 拒 `Ran 0 tests` 伪绿）；复用 `ac_run_artifacts` BlobStore（0 新增 PG 表）与读时 SHA-256 防篡改验真；同步修复 `fde-portal` SSE 探测 501 重试风暴；
    - **Wave 3 · Day-1 混合源只读现场摸底（`v2/fde/field_discovery.py` + `bandi discover` + `QuickDeliveryWizard`）与双红队盲盒真机实战**：`repo_intake` 扩至 5,000/10,000 文件并接入 Rust 多核符号摘要与子句绑定跨单位 SOP 指标冲突检测；四通道混合源只读摸底（代码/符号/SOP 冲突 + 无表头脏 CSV/JSONL 全行匿名化与单文件容错隔离 + `mode=ro&immutable=1` 零 `-wal`/`-shm` 副作用 SQLite Schema/行数 + 文档/代码提示注入告警），`apply=True` 加锁增量入账且**绝不自动锁版 ARD**；完成 Claude（16/16）+ DeepSeek Harness（13/13）共 29 项双跨族红队清零，并在 DSH 独立构建的医药冷链与财务对账盲盒遗留仓上一次性跑通真机 RTX 5070 `qwen3:8b` + 真 Docker `15/15` 单测通过 + 原仓 0 字节改动 + 四眼签收 + Rust 离线验签全闭环。
  - **`v4.0.0`（第一性原理百倍架构跃迁 Wave 1–3 · Rust `bandi-edge v3.0.0` 双隔离池 · 51 域 3 表批读 · 原生异步/事件总线/分布式队列 · 零 `motion` 门户与懒加载 `bandi` CLI）**：
    - **Wave 1 · 边缘加速与存储引擎重构**：Rust `bandi-edge v3.0.0`（0 外部 crate / `#![forbid(unsafe_code)]` / `521.5 KiB < 650 KiB` / 28 离线单测）新增长度前缀二进制 `serve-stdio` 物理双隔离池（`_SCAN_POOL` vs `_WASM_POOL`）与 5,000+ 文件多核 `search-workspace`/`list-symbols`/D-031 `hash-fingerprint`；51 域 HA 3 表批读 `scoped_read_batch` 将 `portfolio`/`detail` 由 `1,501–3,601 SQL` 压至 **`<= 3 SQL`**；File-First 全文件 SHA-256 锚定 `O(1)` 防篡改检查点（第 0 行篡改 100% fail-closed）与 PG 不可变触发器探测；分片锁 + CAS 16 次指数抖动退避；S3 Keep-Alive 连接池 + `cryptography` RS256 缓存 + `team_auth` O(1) 令牌索引；
    - **Wave 2 · 原生异步、事件总线、分布式执行与 AI 引擎提速**：新增 PgBouncer 安全 `EventBroker`（专用非池化 `PG LISTEN/NOTIFY` + 共享退避降级 + 断连 `resync` 零丢事件，空闲 SSE **0 次 DB 查询**、跨 Pod 推流 p99 `< 10 ms`）；核心热点路由迁入原生 FastAPI `APIRouter` 并支持 64 KiB 流式二进制 `support-bundle`/`verify-archive` 与有界派单线程池；`WorkerRuntime` 接通 Active-Active `SKIP LOCKED` 分布式队列（40 作业双 Pod 0 双领、跨 Pod 瞬时取消、R4 过期租约仅标 `interrupted` 绝不自动重试）与 Kahn 拓扑校验 DAG 批量 AC 扇出；`ac_worker` 构造项目级 100% 逐字节一致 KV-Cache 前缀、`local_executor` 策略收口接入 `mcp_readonly_host`/`wasm_sandbox_exec` + 单轮并发 `tool_calls` + Keep-Alive 复用 + `stream=True` SSE 流式回调；并行加速 `eval_evidence` 与 `operate_patrol`；
    - **Wave 3 · 单 RTT 首屏、组合只读副驾、双前端减重预压缩与统一懒加载 CLI**：新增 `GET /api/fde/bootstrap`、`GET /api/fde/engagements/{eid}/authority` 与 `POST /api/fde/portfolio/copilot/ask`（R3 硬拒写意图 + `engagement_scopes` 隔离）；双端静态资源接入 Vite 构建期 `.br`/`.gz` 预压缩 + `static_assets.py` 强 `ETag`/`304`/`immutable`；`fde-portal` 彻底移除 `motion` 并懒加载鉴权与请求面板，首包 gzip 由 `119.65 kB` 暴降至 **`84.08 kB`（`78.39 kB` `.br`）**（`App.tsx` 595 行 `< 600`）；`fde-ui` 分离 `react-vendor` 长缓存分包并接入单 RTT `/api/fde/bootstrap`（总首包 `109.61 kB` gzip）；统一懒加载 `scripts/fde.py` 与 `scripts/bandi.py`（`--help` 导入 **0 个 `v2.*` 模块**）并注册 `pyproject.toml` `bandi` 入口。
  - **`v3.6.1`（Wave 0 现网正确性止血 · 真 51/51 零共享盘 HA · 验证闭环加速 · `postNavCls 0.0016`）**：修复 ASGI Portal 流式上传 `PORTAL_UPLOAD_SCANNER` 符号失配 500 崩溃、`EMAIL_RE`/`_PII_EMAIL_RE` ReDoS、`external_receipts` HA 索引去重漏解包、`ac_worker`/`vendor_governance`/`change_quota_realism` HA 单事务原子化（根除非法 rollback 与孤儿事件）及 6 处 AT-04 静默吞错；消除 File-First `events.py` 双校验与 `worker_runtime.py` `O(M²)` 整文件重读；补齐 `capability_matrix` 与 `handover_drill` 接入 `state_io` / `pg_snapshot` 达成真实 **51/51** 零共享盘 HA；`touchstone.py` 剪枝构建目录（严守 `.agents/` 全扫）、接入 `pytest-xdist` 并行与 `conftest.py` 加速测试闭环；根治 `ListView` 与 `OpsObservabilityPanel` 布局抖动（CDP `firstPaintCls=0.0015`、`postNavCls=0.0016`）。
  - **`v3.6.0`（Plan A《真·零共享盘 × 边缘防注入 × 声明式减重》：49 域 100% 零共享盘 HA · Rust v2.3.0 瘦身与防注入 · 4 处大文件 Facade 减重 · Ops 观测升级）**：
    - **声明式状态抽象层与全 49 项持久化域 100% 零共享盘 HA（`v2/fde/state_io.py` + `v2/fde/pg_schema.py` + `v2/fde/pg_snapshot.py` + `v2/fde/airgap_ops.py` + 18 组持久化域模块）**：零新增 PostgreSQL 表（继续复用 `bandi-pg-ha/1.2` 5 张表），将全部剩余 18 组持久化域（`solution_manifest`、`data_opportunity`、`data_lifecycle`、`poc_shadow`、`value_operate`、`operate_patrol`、`change_quota_realism`、`context_ledger`、`vendor_governance`、`agent_routing`、`plugin_mount`、`eval_evidence`、`template_store` 含 `import_template_pack`、`template_lifecycle`、`discovery`、`index_review`、`external_receipts`、`ac_worker` + `worker_runtime`）统一接入双模读写与乐观锁 CAS；将重型原始载荷（`external_receipts_raw`、`ac_run_artifacts`、`portal_uploads`）卸载至 `BlobStore`（S3/MinIO SigV4 或本地）并强制 SHA-256 防篡改 fail-closed；同步打通全声明式 `bandi migrate`、D-047 `purge_engagement` S3/本地 Blob 彻底清理，以及 HA v2 逻辑备份/跨 S3 前缀真恢复闭环；
    - **Rust `bandi-edge v2.3.0` 体积瘦身与执行层间接提示注入防御（`rust/bandi-edge/src/injection_scan.rs` + `v2/fde/edge_bridge.py` + `v2/fde/docling_bridge.py` + `v2/fde/repo_intake.py` + `v2/fde/ac_worker.py` + `v2/fde/worker_runtime.py` + `v2/fde/otel_genai_metrics.py`）**：`Cargo.toml` 启用 `opt-level="s"/lto/codegen-units=1/strip/panic="abort"` 将原生零 crate 二进制体积由 `691.5 KiB` 压缩 39.3% 至 **`420.0 KiB`**（`26/26` 离线单测，`#![forbid(unsafe_code)]`）；新增双分级 `scan-injection`（Tier-1 隐藏 Unicode Tags / Bidi Override / 密集零宽 / 含反引号包裹形态的 LLM 围栏逃逸标签实时中和；Tier-2 严格动词形态告警不阻断；真实安全规范/中文 SOP/BOM/Emoji/`README.md` 保持 0 假阳性）+ 100% 同构纯 Python 回退（统一 `--max-bytes` 与 `truncated` 尾部中和），全面接线到 Docling 摄取、仓库考古、同步与异步 AC Worker 及 Prometheus `bandi_injection_scans_total`；
    - **前后端 4 处大文件零破坏 Facade 减重、Ops 观测台升级与 CI Node 24（`v2/fde/pg_schema.py` + `v2/fde/receipt_validators.py` + `fde-ui/src/{types,api}/*.ts` + `OpsObservabilityPanel.tsx` + `.github/workflows/ci.yml`）**：`external_receipts.py` 拆出 `receipt_validators.py`、`pg_repository.py` 拆出 `pg_schema.py`、`fde-ui/src/types.ts`（2,025 → 792 行）与 `api.ts`（1,606 → 680 行）拆出 4×2 领域子模块且主入口 100% 重导出、0 Schema 漂移、`fde-ui` 主包降至 **`109.65 kB` gzip**；`OpsObservabilityPanel` 新增 49/49 全域 HA 零共享盘覆盖矩阵卡与执行层防注入态势卡；CI 升级 `astral-sh/setup-uv@v10.4.2` 全面消除 Node 20 弃用告警；通过 **14/14 真 Docker PG16 + 全新 S3 前缀 DR 零共享盘混沌压测**、Chromium CDP 审计（`postNavCls=0.0444 < 0.05`、390px 零溢出）与 Claude + DeepSeek Harness 双模型红队审查（10 项核实缺陷 100% 闭环）。
  - **`v3.5.0`（Plan A《真闭环 × 无损迁恢 × 零抖动双模》：16 域无损迁恢 · MCP 四眼审批 · Part 11 周期留痕复核 & EU AI Act · 极薄 A2A · 零抖动双模）**：
    - **模块化减重与 16 域 `File-First → HA` 无损迁移 + 三道硬锁真恢复（`v2/fde/pg_snapshot.py` + `v2/fde/pg_repository.py` + `v2/fde/airgap_ops.py` + `scripts/bandi.py`）**：从 `pg_repository.py` 抽离快照与迁恢内核（减重 ~408 行）；新增 `bandi migrate`（`--source-data-dir` / `--target-dsn-env` / `--target-data-dir` / `--dry-run`，拒绝命令行明文 DSN、`--dry-run` 严格零 DDL 只读检查，全量迁移含 `go-live-packet.json`、Portal 快照/上传元数据与 `.bin` 本地字节镜像、`.mcp-invocations.jsonl` 历史流水、操作员与事件哈希链）与 `bandi restore`（三道硬锁：File 隔离沙箱前置验真防 HA 宿主串读 + 目标非空硬拦截无覆盖开关 + 先落冷产物/上传字节再单 ACID 事务提交 + 迁后逐项目复验，支持 `v2→PG/SQLite-HA`、`v1→PG/SQLite-HA`、`v1→File`）；
    - **MCP 2026 Elicitation 四眼审批单事务闭环（`v2/fde/mcp_streamable_http.py` + `v2/fde/pg_repository.py` + `v2/console/fde_routes_governance.py`）**：新增 `POST /api/fde/system/mcp-proposals/{proposal_id}/decide`，仅授权 `fde_lead`/`tenant_admin` 且受 `engagement_scopes` 隔离；HA 模式通过 `append_validated_event_with_document` 在单一 ACID 事务内同时完成 CAS 防重放、Four-Eyes SoD（邮箱与 `operator_id` 双重防自批）、标准 `signoff.recorded` 写入与 `decision_event_id` 锚定，严守 `mutated_delivery_state=False`（零绕过 PEP）；同步升级 `MCP_SERVER_VERSION="3.5.0"`；
    - **21 CFR Part 11 周期性留痕复核、EU AI Act Annex IV 诚实映射与双引擎密码学验真（`v2/fde/ledger_review.py` + `v2/fde/http_app.py` + `v2/fde/handover_bundle.py` + `rust/bandi-edge/src/zip_verify.rs`）**：新增 `GET/POST /api/fde/engagements/{eid}/trail-reviews`（放行独立只读 `reviewer` 与 `fde_lead`/`tenant_admin`，禁止空链或损坏链签认、单事务防并发区间重叠、绑定已鉴权身份指纹防冒名），在 ALCOA+ 合规证据包内嵌入 `part11_trail_reviews` 与 `eu_ai_act_annex_iv_crosswalk`（诚实锁死 `regulatory_certification=false`）；Python 与 Rust **`bandi-edge v2.2.1`**（0 外部 crate / `#![forbid(unsafe_code)]` / `691.5 KiB < 750 KB`，`22/22` 离线单测）同步核验唯一 `event_id`、`event_type=="signoff.recorded"`、`ev_seq > event_seq_to`、`event_head_hash` 精确匹配链上 `seq_to` 哈希、严格非负整数范围及嵌套 `regulatory_certification=false`；
    - **极薄只读 A2A 名片与任务投影（`v2/fde/asgi_app.py` + `v2/fde/mcp_streamable_http.py`）**：开放 `GET /.well-known/agent-card.json`（`portal_only=True` 物理 404，零客户名/项目号/路径泄露）与强鉴权 `GET /api/fde/a2a/tasks/{eid}/{run_id}` + MCP `tasks/get`（纯只读投影 `WorkerRuntime`，严守 R1 零第二状态机）；
    - **双前端零抖动闭环、离线 Showcase `v3.5.0` 与双红队实战验证（`fde-ui/` + `docs/showcase/` + `scripts/stress_v35_migrate_restore_mcp_a2a_chaos.py` + `scripts/v35_visual_cdp_audit.mjs`）**：`OpsObservabilityPanel`（新增 Part 11 留痕复核 & A2A 名片 Tab、内联 MCP 四眼审批、请求序号防切项目竞态覆盖与固定高度槽位 `.ops-pane-shell`）与 `AttentionInboxView`（直呈待审提案并显式暴露读错绝不伪装 0 条）将 `GlobalGovernanceView` `postNavCls` 由 `0.2575` 压至 **`0.029`**（主包 `110.63 kB` gzip）；同步离线 `docs/showcase/{index,architecture}.html` 至 `v3.5.0`（静态+动态零外链）；通过 12/12 真 Docker PG16 迁恢与混沌压测、Chromium CDP 视觉/移动端审计与 Claude + DeepSeek Harness 双模型对抗性红队审查（13+12 项实证缺陷 100% 闭环）。
  - **`v3.4.0`（Plan A《磐石灾备 × 无界 MCP × 零门槛双模工作台》：PG-HA 逻辑灾备 · 异步 SIEM · MCP 2026 无状态+Elicitation · Rust v2.2.0 · 双前端运维中心）**：
    - **PostgreSQL Active-Active 分页流式逻辑快照与隔离沙箱恢复演练（`v2/fde/pg_repository.py` + `v2/fde/airgap_ops.py` + `deploy/helm/bandi-fde/`）**：在 `REPEATABLE READ` 单只读快照事务内按主键游标分批流式导出 4 张核心表（`bandi_ha_logical_backup/2.0`，恒定低内存防 1Gi Pod OOM），强制排除 `browser_auth`/`portal_session`/`portal_invite`/`portal_otp`/`mcp_session`/`oidc_state` 易失凭据命名空间与 `.sessions/`/`blobs/` 目录；沙箱演练强制校验 `format_version` 严防降级绕过、实际解压字节数防 Zip Bomb、逐行外层列与 `event_payload_json` 一致性、`table_counts` 精确对齐及事件哈希链真验签；Helm 保持 `storageBackend: "file"` 零破坏默认并提供 `values-ha-postgres.yaml`（PG + S3 + 持久化备份 PVC + `cronjobs-net` / PG 5432 / S3 9000 `NetworkPolicy` + `BANDI_SUPPORT_BUNDLE_HMAC_KEY` + 模板级 fail-closed 护栏）；
    - **异步有界 SIEM Webhook 队列（`v2/fde/siem_sink.py` + `v2/fde/otel_genai_metrics.py`）**：后台守护线程消费有界队列，慢速/黑洞接收端零阻塞主请求延迟，拦截 301/302/307/308 重定向防 SSRF，失败指标暴露至 Prometheus `/metrics`（`bandi_siem_webhook_events_total`）；
    - **MCP 2026 双模无状态核心与受 PEP 门控 Elicitation（`v2/fde/mcp_streamable_http.py` + `v2/fde/asgi_app.py` + `v2/fde/sso_oidc.py`）**：原生支持无状态直调（`X-Bandi-Mcp-Mode: stateless`）并兼容有状态会话，严格校验 `Mcp-Method`/`Mcp-Name` 防路由头走私，实施严格 RFC 8707 `aud` 受众隔离（Console JWT 默认不可跨访 MCP），新增 `bandi_propose_delivery_action`（诚实 `readOnlyHint=false`、写角色 403 + 20/min 429 限流、零改交付态、返回 `input_required` Elicitation 表单）；
    - **零外部 crate 原生 Rust `bandi-edge v2.2.0` 与统一 `scripts/bandi.py` CLI（`rust/bandi-edge/` + `v2/fde/edge_bridge.py` + `v2/console/fde_routes_governance.py`）**：保持 **0 外部 crate / `#![forbid(unsafe_code)]` / `< 750 KB`**（实测 `664 KiB`，22/22 离线单测通过），新增 RFC 2104 HMAC-SHA256 诊断包签名（防 32 KiB 截断窗跨界 PEM 泄露与无界读内存）、离线备份验真 `verify-backup`（含降级拦截、外层列校验与 `table_counts` 核对）与恒定内存流式 `scan-log`（支持非 UTF-8 与超长行有界读取）；暴露 `POST /api/fde/system/support-bundle`（固定签名键防环境变量名 oracle）与 `POST /api/fde/system/verify-archive`（lead/admin 门禁 + 并发信号量 + WriteLog）；新增 `scripts/bandi.py` 统一 `up --profile solo|enterprise` / `doctor` / `backup --drill` / `verify`；
    - **双前端运维中心、业务白话与移动端深修（`fde-ui/` + `fde-portal/`）**：`fde-ui`（主包 `110.01 kB` gzip）新增懒加载 `OpsObservabilityPanel.tsx`（一键贯通 HA 灾备演练、MCP 2026 审计与待审提案、Rust 签名诊断包下载与浏览器端离线归档验真、系统索引重建）、`plainLanguage.ts` 业务白话模式与 `AcWorkerPanel.tsx` 真 SSE 断点续流 + 页签隐藏暂停（零重复轮询/双 toast）；`fde-portal`（主包 `103.75 kB` gzip，`App.tsx` `596` 行 `< 600`，零 `localStorage`）补齐 390px 移动端零横向溢出与触控体验；通过真机 Docker PG16 10 场景混沌实战（`10/10`）、Headless Chromium CDP 视觉/移动端审计（`ok: true`）与 Claude + DSH 双模型红队交叉审查 16 项实证缺陷全闭环。
  - **`v3.3.0`（Plan A《清障减重 × 磐石加压》：历史清障瘦身 · PG 连接池与 HA 加固 · MCP 企业化 · Rust 边缘运维工具 · 药企 Part 11/CSA）**：
    - **历史遗留正式清障退役与 AST 防回归守卫**：将 38 套 FDE/Portal 单元与 E2E 测试全部迁离 `v2.console.server` 至纯净 `v2.fde.http_app`，正式退役 `v2/touch/`（飞书适配器）、35 个旧控制台模块与静态旧 UI、15 个旧脚本、58 个纯遗留单测与 `[legacy-feishu]` 依赖（共计 126 文件 / ~50,500+ 行），保留最小 `v2/bridge/` + `v2/chain.py` 维持 100% 冻结契约（`48/48`）与 `conformance`（`12/12`）零破坏；CI 合并为单高速通道并挂入 `audit_legacy_retirement.py --check-retired-clean` AST 静态防回归守卫；
    - **PostgreSQL Active-Active 连接池、复合索引、TTL 清理、Portal CAS 与 12 处 HA 漏网清零（`v2/fde/pg_repository.py` + `v2/portal/*` + `v2/fde/*`）**：可选 `[postgres]` 依赖接入 `psycopg-pool>=3.2`（`min=1, max=8`，事务级参数化 `statement_timeout`、释放前干净回滚、`PoolTimeout` 计数与 Prometheus 连接池指标），升级 64 位咨询锁 `hashtextextended`，Schema 幂等演进至 `bandi-pg-ha/1.2` 新增 `lookup_hash` / `expires_at` 列、`fillfactor=85` 与复合索引，实现 Portal 会话/快照 O(1) 查找、有界 TTL 清理与快照/CR/审批哨兵 CAS 并发防护，并彻底清除全仓 12 处 `engagement.json.is_file()` 本地磁盘漏网；
    - **企业级 MCP Streamable HTTP（`v2/fde/mcp_streamable_http.py` + `v2/fde/asgi_app.py`）**：新增 RFC 9728 `GET /.well-known/oauth-protected-resource`（`portal_only` 404 隔离）与 `401 WWW-Authenticate: Bearer resource_metadata=...`，MCP 会话增加 `expires_at` 与 TTL 清理，新增 `NO_CONTENT` 脱敏调用留痕与 `GET /api/fde/system/mcp-invocations`（操作员鉴权 + `engagement_scopes` 过滤）；
    - **零外部 crate 原生 Rust `bandi-edge v2.1.0`（`rust/bandi-edge/` + `v2/fde/edge_bridge.py` + `v2/fde/preflight.py`）**：保持 **0 外部 crate / `#![forbid(unsafe_code)]` / `< 600 KB`**（实测 `567 KiB`），新增现场开箱诊断 `bandi-edge doctor`（接入零落盘 `preflight` 与 `/api/fde/system/ha-status`）与脱敏支持诊断包 `bandi-edge support-bundle`（纯安全 Rust CRC-32 STORE ZIP + fail-closed 排除 `.env`/`*.key`/`*.pem`/`raw/`/`uploads/` 并逐行擦除 PII/密钥）；
    - **药企 21 CFR Part 11 §11.50 电子签名技术控制、FDA CSA 风险分级与双前端协同**：AC/Go-Live 签认新增受校验 `signature_meaning` 枚举与签署人显示名三要素显现（合规证据包与离线 HTML 诚实标注 `regulatory_certification=false` 且兼容 PG HA 导出）；`AcceptanceCriterion` 新增向后兼容 `csa_risk_tier`（`direct_gxp_high` / `indirect_medium` / `support_low`）；`fde-portal`（主包 `103.74 kB` gzip，`App.tsx` `596` 行 < 600）与 `fde-ui`（主包 `109.35 kB` gzip，零 `localStorage`，懒加载 HA 连接池与边缘体检态势面板）同步上线。
  - **`v3.2.0`（Plan A Stage 2：非技术双擎 · 确定性 FDE 副驾 · 客户门户实时 SSE · 遗留测试并行分片）**：
    - **离线零幻觉确定性 FDE 副驾（`v2/fde/copilot_engine.py` + `POST /api/fde/engagements/{eid}/copilot/ask` + `FdeCopilotDrawer.tsx`）**：纯只读气隙可用（零云端 LLM 依赖，L1/L2/L3 涉密内网 100% 离线运行），覆盖阻塞排查、AC 缺口盘点、老板/客户简报草稿、离线交接验签与可用只读工具 6 类诊断，每条回答附结构化证据引用（`citations`）；铁守 R3 遇到“帮我批准/放行/删除/关闭铁箍”等写意图时硬拒直写并返回 `requires_human_confirm=True` 人工导航动作，输入落盘前脱敏并记录 OTel GenAI 低基数计数；
    - **非技术「引导 / 专家」双模式视图（`fde-ui/src/App.tsx` + `OverviewView.tsx`）**：新增顶栏一键切换（零 `localStorage` 内存会话态，严守浏览器零落盘红线），引导模式保留主线任务条、门禁健康卡与高频快捷入口并将次级工程面板静默折叠为 `calm` 态（保留 DOM 兼容性与零 CLS），专家模式一键展开全量治理模块；
    - **Client Portal 实时 SSE 状态流与审计师离线验签指引（`GET /api/portal/stream` + `usePortalStream.ts` + `portalPages.tsx`）**：基于客户可见快照/审批/变更单/上传扫描指纹实时推送 `event: ready` / `event: update`（兼容 File 与 Active-Active HA，定期复核会话防撤销僵尸连接，弱网自动指数退避并平滑降级 30s 静默轮询）；验收证据页内嵌原生 `<details>` 审计师断网验真命令指引（`bandi-edge verify-bundle`），`fde-portal/src/App.tsx` 保持 `< 600` 行；
    - **遗留测试并行分片与 AST 精确迁移台账（`pyproject.toml` + `.github/workflows/ci.yml` + `scripts/audit_legacy_retirement.py --migration-ledger`）**：零修改 50+ 历史测试文件、零丢测将 `tests/unit/` 100% 精准切分为核心 FDE/Portal (`-m "not legacy"`) 与历史 M1/飞书兼容 (`-m legacy`) 双并行 CI Job，并提供基于 Python AST 导入分析的逐文件迁移台账为后续 `v3.3` 安全归档铺路。
  - **`v3.1.0`（Plan A Stage 1：真·生产闭环 · 容器内置 Rust · 标准只读 MCP Streamable HTTP · OTel GenAI）**：
    - **6 大核心热状态收敛接入 Active-Active 仓储 + 跨 Pod SSE 追流（`v2/fde/store.py` / `api.py` / `events.py` / `portal_events.py` / `browser_auth.py` / `governance_tier.py` / `worker_runtime.py` / `asgi_app.py` / `v2/portal/store.py`）**：启用 `BANDI_STORAGE_BACKEND=postgres` 时核心读写全部走 `PostgresStateRepository` 并旁路每 Pod 本地 SQLite 缓存，新增第 5 张表 `bandi_run_events` 支持 Pod A 跑工单、Pod B 实时推送 SSE，双后端契约同测与真 Docker PG16 实跑证明多副本 0 脑裂；
    - **极薄大文件 `BlobStore`（`v2/fde/blob_store.py`）**：默认本地/Shared RWX PVC，可选纯标准库 AWS SigV4 S3/MinIO 兼容对象存储（零 `boto3` 依赖，默认拦截未授权公网与明文 HTTP），避免 25 MiB 上传件或交接 ZIP 灌爆 PostgreSQL WAL；
    - **容器内置 Rust `bandi-edge` 与一键全栈 HA Compose（`deploy/Dockerfile` / `deploy/docker-compose.ha.yml` / `deploy/prometheus.yml`）**：`Dockerfile` 新增 0-crate 离线 `rust-builder` 阶段将 `bandi-edge` 预置到 `/app/bin/bandi-edge`；新增 HA 叠层编排一键拉起 PG16 + 双副本 Console + Portal + 可选 `--profile docling` / `--profile observability`；同步升级 GitHub Actions 至 Node 24 主版本；
    - **标准只读 MCP Streamable HTTP (`POST /mcp`) 与 OpenTelemetry GenAI `/metrics`（`v2/fde/mcp_streamable_http.py` / `v2/fde/otel_genai_metrics.py`）**：四重安全闸门（`portal_only` 404 / Origin 防 DNS Rebinding / 操作员与项目 Scope 鉴权 + `Mcp-Session-Id` 绑定 / 纯只读与密级钳制）开放 6 大只读受控工具；`/metrics` 按 `otel-genai/1.28`（`NO_CONTENT` 隐私默认）暴露 `gen_ai.*`、`bandi_mcp_*`、`bandi_wasm_*`、`bandi_storage_*` 低基数指标。
  - **`v3.0.0`（「磐石 × 利刃」收官：PostgreSQL Active-Active 真多活 · Rust 零导入 WASM 真沙箱 · 遗留退役只读盘点）**：
    - **零外部 crate 原生 Rust 燃料计量 WASM 沙箱（`rust/bandi-edge` v2.0.0 + `v2/fde/wasm_sandbox.py`）**：在 `bandi-edge`（`475 KB`、`#![forbid(unsafe_code)]`、零第三方 crate、支持气隙 `--offline` 构建）内原生实现 WebAssembly 1.0 MVP 二进制解码器与指令燃料计量解释器（`wasm-inspect` / `wasm-exec`），硬拒绝任何宿主导入（`forbidden_import`）、零文件系统/零网络、有界线性内存（`<= 4 MiB` 逐访问越界检查）与指令燃料熔断（防死循环 `fuel_exhausted`），并接入 `mcp_readonly_host`（第 5 工具 `wasm_sandbox_exec`）与 `fde-ui` 只读工具抽屉；二进制缺失时严格 fail-closed 绝不降级宿主机 `exec()`；
    - **可选 PostgreSQL Active-Active 多副本仓储与 `SKIP LOCKED` 分布式队列（`v2/fde/pg_repository.py` + `v2/fde/repository.py` + `deploy/k8s/overlays/ha-postgres/`）**：通过 `BANDI_STORAGE_BACKEND=postgres` + `BANDI_POSTGRES_DSN` 一键开启真多活（默认仍为零数据库 `FileStateRepository`），提供带乐观锁的 `bandi_kv_documents`、`SELECT ... FOR UPDATE` 严序零分叉 `bandi_event_chain`、`FOR UPDATE SKIP LOCKED` 无双领/跨 Pod 取消/租约回收 `bandi_distributed_jobs` 与无损迁出 File-First 离线 ALCOA+ 验真能力；新增 `GET /api/fde/system/ha-status` 与 K8s Active-Active 2 副本 RollingUpdate Overlay；
    - **历史 M1/飞书遗留层只读退役清点（`scripts/audit_legacy_retirement.py`）**：只读量化 42% 遗留面（文件数/字节/行数及锚定契约测试），严格遵守零破坏性删除底线，待正式签认修订 `AGENTS.md` 后再于独立 PR 归档。
  - **`v2.5.0`（「磐石 × 利刃」Rust 边缘单二进制 · 只读 MCP 宿主 · Docling 桥接 · 双规模治理与 3 步开干向导）**：
    - **零外部 crate 原生 Rust 边缘单二进制（`rust/bandi-edge` + `v2/fde/edge_bridge.py`）**：`#![forbid(unsafe_code)]`、零 PyO3/FFI、零第三方 crate，编译产出 `< 500 KB`（实测 `404 KB`）单文件可执行程序，支持气隙离线验证 `fde-handover-bundle-v1` 与 ALCOA+ `fde-compliance-pack-v1` ZIP（内置纯安全 Rust FIPS 180-4 SHA-256、RFC 1951 DEFLATE 解压、CRC-32、防 Zip Slip/Bomb、`events.jsonl` 加密哈希链与零外链 HTML 校验）、流式 CJK 紧贴 PII/密钥/宿主机路径扫描与流式 CSV 预检（诚实 `sampled_only`）；未编译或无二进制环境 100% 透明回退纯 Python 标准库；
    - **策略收口只读 MCP 宿主与可选 MIT Docling 桥接（`v2/fde/mcp_readonly_host.py` + `v2/fde/docling_bridge.py` + `v2/console/fde_routes_v25.py`）**：提供 4 项严格路径囚禁与策略钳制的只读工具（`edge_pii_csv_scan`、`readonly_sqlite_inspect` `?mode=ro` + `PRAGMA query_only=ON` 拦截一切写/DDL SQL、`readonly_git_inspect`、`readonly_docling_parse`），每次执行自动生成规范 `ToolReceipt v1.0`（`command_digest` + `artifact_sha256`）；文档解析优先对接可选本地 MIT Docling Sidecar（`BANDI_DOCLING_URL`，L2/L3 严禁外发公网）并内置纯标准库 `.docx`/`.xlsx`/`.pptx`/`.pdf`/`.md`/`.csv` 防 XXE/Zip Bomb 脱敏回退解析与上下文台账一键入账；
    - **双规模自适应治理档位与非开发 3 步开干向导（`v2/fde/governance_tier.py` + `QuickDeliveryWizard.tsx` + `ReadonlyToolsDrawer.tsx`）**：支持 `solo_fast`（小团队四铁箍极速版）与 `enterprise_strict`（企业严控双人四眼版）随时切换，内核硬编码锁死四条不可豁免铁箍（L2/L3 密级断路 / 禁写生产库 / SHA-256 不可变证据链 / 落盘前 PII 脱敏）；`fde-ui` 懒加载新增「3 步开干向导」与「隔离只读工具沙箱」抽屉，主包仅 `108.91 kB` gzip。
  - **`v2.4.0`（「磐石 × 利刃」企业级安全基座 · 现代 Python ASGI · 双前端体验质变）**：
    - **全仓安全原语统一与 P0 缺陷清零**：新增 `v2/fde/security_primitives.py` 统一 CJK 紧贴手机号/密钥/无锚点路径脱敏与 `BANDI_CA_BUNDLE` 企业自签 CA + 私网代理隔离（`ProxyHandler({})`），同步修清 `GET /api/fde/engagements/{eid}/plugins` `NameError`、写流水真实操作人归属、全路由超限 413 防 Keep-Alive 污染、Keep-Alive 空闲排空解耦、主令牌文件热重载、流式 `search_text` 降内存与 `v2/fde/observability_lite.py` 斩断对旧 `v2.console.tasks`/`policy` 耦合；
    - **企业安全高可用基础设施**：新增 `v2/fde/rate_limit.py`（认证/邀请兑换 429 滑动窗口限流）、`v2/fde/siem_sink.py`（可选脱敏 JSONL/Webhook fail-open SIEM 导出）、Windows 文件锁退避与有界超时、精确指纹收窄 + O(1) 增量索引 `upsert_engagement_index`、`v2/fde/repository.py`（`StateRepository` 薄接缝）以及 K8s/Helm `portal replicas: 2` + `preStop` 优雅排空；
    - **现代 Python ASGI 运行时与零 `localStorage` 认证（`v2/fde/asgi_app.py` + `v2/fde/browser_auth.py` + `ES256`）**：默认由 `Uvicorn + FastAPI` 驱动，提供流式 64 KiB 分块 Multipart 上传（`POST /api/portal/uploads/stream`，峰值内存 < 2 MiB）、选择性 GZip、原生真 SSE 作业事件流（`GET .../jobs/{run_id}/stream`）、浏览器归档 ZIP 下载（`POST .../handover-bundle/download`）、OpenAPI 3.1（`GET /api/fde/openapi.json`）、`HttpOnly` 会话 Cookie + `X-FDE-CSRF`、企业 OIDC Auth Code + PKCE (`S256`) + `ES256` 验签与本机一次性回环一键引导链接；
    - **双前端 P0 修复、路由级懒加载与全界面闭环**：`fde-ui` 补齐 `--ink-dim`/`.error-banner`/820px 响应式网格，经 `React.lazy` 路由拆分将主包由 `158.38 kB` 压至 **`108.61 kB` gzip**，新增搜索筛选条、纯 SVG 遥测图、一键 ZIP 下载与 `GovernanceExtrasPanel`（补齐 `EvalRun`、`Patrol Config`、`L3 独立复核`、`变更额度协商` UI）；`fde-portal` 切换流式上传、新增三重护栏 Go-Live 驳回、修复 401 死循环、CR 二次确认弹窗与中文化高管证明卡（`App.tsx` 保持 `595` 行 < 600，`101.77 kB` gzip）。
  - **`v2.3.0`（私有化本地模型 L3 实测闭环 · 双前端治理可见性 · 独立 Portal 脱敏证明）**：
    - **本地 OpenAI-compatible 推理模型标准化适配（`v2/fde/local_executor.py` + `v2/fde/ac_worker.py`）**：纯标准库支持 `<think>...</think>` 思考块自动剥离与 `BANDI_LOCAL_LLM_REASONING_EFFORT`（`none|low|medium|high`）透传（零 `ollama` Python 依赖），并在本机单卡 RTX 5070 8GB（`qwen3:8b`）跑通真实 `ac-ai-review --require-llm`（8 份 Rubric 注入、`max_steps=4` 多步只读循环）与 32 题药企封存盲测对拍（裸跑 `12/32=37.50%`/5 红线 → 搭配外骨骼 ToolForge 2 件 AST 只读微工具升至 `27/32=84.38%`/**0 红线**）；
    - **双前端轻量高价值治理可见性（`fde-ui` + `fde-portal`）**：`fde-ui` 新增 `PluginMountPanel.tsx`（可插拔能力包快照哈希、`requires_local_only` 隔离锁、`ToolReceipt` 验真账与损坏/未信任阻断告警）、升级 `AcWorkerPanel.tsx`（展示 `verifier_mode`、`applied_rubric_ids` 与 `plugin_drift_between_exec_and_review` 漂移徽章）与 `VendorGovernancePanel.tsx`（支持 `ToolReceipt v1.0` 导入与挂载态显示），懒加载重型面板确保主包 `158.38 kB` gzip（≤ `163.02 kB` 预算）；
    - **Client Portal 独立脱敏只读治理证明（`GET /api/portal/attestation`）**：严格独立于 `GET /api/portal/engagement`（客户审批快照 SHA 100% 零漂移），仅暴露能力包 ID/版本/`content_sha256`/`requires_local_only`、合规口径与脱敏回执聚合计数，严禁泄露内部 Rubric 正文、宿主机路径或供应商治理域；`fde-portal` 主包 `100.78 kB` gzip（≤ `107.17 kB` 预算），三方 Schema 契约同步锁入 `plugin_mount` 可选子域（`72/72` 需求追溯全覆盖）。
  - **`v2.2.0`（内核最小三槽位 · 可插拔能力包底座）**：
    - **Slot 2 · 内核四眼信任白名单与单入口不可变插件快照（`v2/fde/plugin_mount.py`）**：内核侧独立维护 `trusted-plugins.json`（强制 `reviewed_by != actor` 四眼登记）、单锁不可变 `plugins/snapshots/<sha>.json` + 原子 `plugins/active-mount.json`（彻底免疫 UI 保存 `SolutionManifest` 覆写），单调收紧 `requires_local_only`（统一接管 `dispatch_bridge`、`worker_spi` 与 `worker_runtime` 入队/启动双重复核）、物理工具白名单钳制（`local_executor` schema+执行双拦截）、3 档 Rubric 字节上限（3 KB / 12 KB / 16 KB）与四眼卸载保留历史快照；
    - **Slot 1 · `ToolReceipt v1.0` 防伪通用工具回执（`v2/fde/external_receipts.py`）**：落盘 `raw/` 前执行严格 JSON（禁重复键）与递归键+值 PII/密钥/宿主机路径硬拦截、规范 `command_digest` 重算、结构化 `negative_control` 对照、`WARN→unverified` / `BLOCK→rejected` 阻断发布、以及导入时绑定快照冻结（卸载/升级后历史回执不假崩）；
    - **Slot 3 · `ac_worker` `system_prompt` 通道 Rubric 注入与显式 `ac-ai-review`**：已挂载 Rubric 经独立 `system_prompt` 通道注入（绝不混入 `<untrusted_artifact>` 用户消息），新增 `scripts/fde.py ac-ai-review [--require-llm]`、记录 `execution_bundle_sha256` vs `review_bundle_sha256` 漂移检测，并同步接入 `handover_bundle` ALCOA+ 导出验真、`airgap_ops` 备份恢复演练、`GET /api/fde/engagements/<eid>/plugins` 与 CI 八步需求门（`71/71` 100% 覆盖）；
  - **`v2.1.0`（Phase 0–3 深度战略升级）**：
    - **双前端动态模块重塑与全中文人话体系**：彻底根除 `1Hz` 整树重渲染与跨项目串草稿；拆出全局「待我处理」注意力收件箱、全局治理域与项目内 4 动态工位（空客暗舱 `<WorkspaceModule>` + 航空 MEL 门禁分栏 + WHO 三道必勾清单 + 右侧 `SlideOverSheet` 抽屉表单 + `ToastHost`）；`fde-portal` 补齐原生 `<dialog>` 签认二次确认与真实文件拖拽上传；新增只读 `GET /api/fde/allowed-workspaces` 脱敏白名单工作区接口；
    - **双端统一动效语言与 Node CDP 量化门禁**：离线精确锁版接入 `motion@12.43.0`（`LazyMotion` `domAnimation` + `strict` + `<MotionConfig reducedMotion="user">`），覆盖 9 类状态变化动效；`fde-ui` 主包 gzip `155.69 KiB`（≤ 163.02 KiB 预算）、`fde-portal` 主包 gzip `97.05 KiB`（≤ 107.17 KiB 预算，590 行）；真机 Chrome Node CDP 实测 `fde-ui` CLS `0.000018` / P95 `2.8ms`，`fde-portal` CLS `0.000299` / P95 `4.2ms`，空闲重渲染 `0`，`prefers-reduced-motion` 生效；
    - **有界异步 `WorkerRuntime` + 可插拔 `Worker SPI` + 三大闭环**：落地与 HTTP 线程池物理隔离的有界 `v2/fde/worker_runtime.py`（`ac-runs/{run_id}.job.json` + 单调递增 `events.jsonl` + 锁内原子取消与子进程树清理 + 重启孤儿 `interrupted` 恢复 + 有界短长轮询 `wait_ms ≤ 4000` 响应 `drain_event` ≤50ms 退出）与标准可插拔 `v2/fde/worker_spi.py`（L2/L3 入口 fail-closed 硬拒）；端到端打通 **① 只读自动考古生成双态事实与 ARD 草案（绝不自动锁版）**、**② 折叠 Transcript 卡 + 真·跨模型家族只读 AI 实审（`review-artifact.md` + SHA-256 + `events.jsonl` 独立 target）+ 拆分式 AI/人类四眼徽章**、**③ HTMLParser 零外链 CSP 注入 + `<iframe srcDoc sandbox="allow-scripts">` 离线安全原型试看与反馈一键沉淀**。
  - **`v2.0.0`**：新增独立侧挂四层业务上下文与三态台账（`v2/fde/context_ledger.py`）、严格只读零抄表仓库摄取引擎（`v2/fde/repo_intake.py` + `fde intake-repo`）与上下文约束 AC 级 AI 员工执行复核晋升闭环（`v2/fde/ac_worker.py`）。
  - **`v1.11.0`**：架构减肥与 `D-041` 终局剪脐带——抽出零前 FDE 1.0 遗留依赖的独立 FDE + Portal 运行时（`v2/fde/http_app.py` + `scripts/fde_server.py`），合规证据包 `export-compliance-pack` 与 `verify_l3_acceptance_file` 实时联动并加固防伪验真。
  - **`v1.10.0`**：补齐带 SoD 与证据哈希绑定的双轨 L3 独立复核签认入口（`db_replay` / `domain_replay`），双前端升级原生 `<dialog>` 模态体系与甲方采管全 UI 闭环 + `.json` 本地文件直传。
- **全仓实测基准**：本仓持续执行单元测试、契约一致性（`48/48`）、`tests/conformance/`、`tests/integration/`、真机 Chrome E2E、双前端 gzip 预算、Rust 离线单测、隔离 Docker PG16 多进程混沌加压实战、Headless Chromium CDP 视觉/移动端审计与八步安全门禁；最新 `v4.1.0` 完整验证记录见 [`CHANGELOG.md`](CHANGELOG.md)。

| 里程碑 | 核心交付能力 |
|---|---|
| `v0.1.0` | 执行引擎 T0–T10、飞书触达、Portal 显式发布与双签 OTP、事件账内核、Template Catalog 契约与只读存储 |
| `v0.2.0` | FDE 生产写入内核与统一 CLI（`scripts/fde.py`）、`SolutionManifest`、Task↔AC 追溯、离线可验真交接包、只读 PG 入场、Legal Hold & Purge、容器化 |
| `v0.3.0` | 多 FDE 团队命名操作员 RBAC（D-012/D-013）、POC Contract 与 ShadowRun 硬门（D-006/D-044）、Docker 双容器实测 |
| `v0.4.0` | `Data Opportunity Map`（D-029）、七维记分卡与 30/60/90d 复盘、四段灰度防跳段（D-046）、操作员 `engagement_scopes` 隔离、10% 变更配额与真实度阶梯 |
| `v0.5.0` | OIDC/SSO 身份映射（HS256 / 受信任代理）、受控密钥托管（Env / Secret File / Vault KV2）、气隙离线打包验真、一致性备份与独立空沙箱恢复演练 |
| `v0.6.0` | 五岗位 AI 员工能力包路由与评测晋级引擎（D-022/D-024）、多表 JOIN 计划下推与隔离沙箱反事实 EXPLAIN 对比（D-026/D-028） |
| `v0.7.0` | 首轮双跨族安全与架构收敛：防提权/身份绑定/只读 SQL 白名单/防自审与 SHA-256 绑定/`portal→fde` 统一锁序消死锁/三段 `delivery_gates` |
| `v0.8.0` | D-023 五岗位能力包与 SuperBrain 只读指针挂载、`/api/dispatch` 路由真派单接线（Draft 拦截 + L2/L3 仅 `worker:local-*`）、版本化不可变 `EvalRun` 账本与失败聚类/回归对比 |
| `v0.9.0` | 多项目经营驾驶舱（`GET /api/fde/portfolio`，scope 隔离 + 单项目故障隔离）、Operate 自动回归巡检调度与脱敏告警、模板不可变版本演进与人审单步升格 |
| `v1.0.0-rc` → **`v1.0.0` GA** | 8 项确定性一键交付与严格私有化预检（`fde.py preflight`）、`fde-api-v1.0.schema.json` 稳定契约、私有化运维总册、终审双跨族全量 P0/P1/P2 清零（显式 executor 冲突 409、只读白名单、EvalRun 非 PASS/未绑定拒晋级、截断套件回归检测、空 scope fail-closed、巡检先原子落账后通知、模板 CAS 防分叉与两阶段复核、预检零假绿） |
| `v1.1.0` | 私有化本地 OpenAI-compatible 隔离执行器桥（`v2/fde/local_executor.py` 接入 `ConsoleApp._make_job_worker`，SSRF/公网/元数据/`ollama:*` 硬阻断 + 只读 `local-probe`）、纯标准库 OIDC `RS256` + 离线/私网 JWKS 与 `kid` 轮换、Vault KV2/File 启动期主令牌与 SSO 密钥桥接、两阶段模板复核与 EvalRun 补登证据 HTTP/CLI/UI/预检全对齐 |
| `v1.2.0` | 云原生探针（`/healthz` / `/readyz` / `/portal/healthz`）与强鉴权脱敏 Prometheus `/metrics`、PSS Restricted K8s/Helm 基线（Default-Deny `NetworkPolicy` + 巡检/备份 `CronJob`）、离线供应链审计与 GitHub Actions CI、零破坏结构瘦身（`server.py` / `fde_routes.py` / `scripts/fde.py` / `AdminView.tsx`）、D-031 可丢弃 SQLite 只读索引投影与 `BANDI_STRICT_CLOUD_DATA_LEVEL=1` 策略收口 |
| `v1.3.0` | 零外部客户数据 15 步内部 Shadow Dogfooding 全链路自举验证、单文件零外链防 XSS 防篡改（SHA-256）离线 HTML 客户交付报告（HTTP/CLI/UI）、第二个内置只读 SLA 排障加速器与诚实 `pattern` 模板种子、ClamAV `clamdscan --fdpass` 与纯标准库 TCP `clamd` `zINSTREAM` 守护进程加速 |
| `v1.4.0` | 离线零外链交互展示页（`docs/showcase/index.html`，含策略仿真台与 15 步自举账本）、独立可探索 SVG 架构图谱（`docs/showcase/architecture.html`）、一键零外部数据 5 分钟 Demo 沙箱（`fde demo-prepare` + `demo-playbook.md`）与开源安全/协作治理包（`SECURITY.md`、`CONTRIBUTING.md`） |
| `v1.5.0` | 双前端沉稳浅金属质感换代（枪铁导轨 × 雾面钛灰面板、去 CRT 扫描线、纯内存深枪铁暗色切换）、`fde-ui` `NextActionBar` 阶段下一动作牵引条与 `Ctrl+K` `CommandPalette` 快捷检索、`fde-portal/src/App.tsx` 模块化瘦身（`1,024 → 571` 行）与商业双签中英双标导航 |
| `v1.6.0` | 有界线程池 HTTP 运行时（`v2/console/http_runtime.py`）与 `SIGTERM` 优雅排空（`/readyz` & `/portal/readyz` 503 摘流）、`v2/portal/http_api.py` 抽离瘦身（`1,115 → 871` 行）、三方 Schema 契约一致性守卫（`check_fde_schema_sync.py`）与 100 项目规模/并发锁序/R4 压测（D-031 索引提速 60.8×–70.8×） |
| `v1.7.0` | 本地模型囚禁只读多步工具循环（`local_readonly_tools.py` + `local_executor.py` + `fde local-tool-run`，4 只读工具 + 路径/密钥/写工具硬拒 + 步数/token 熔断）、`pg_stat_statements` CSV/JSON 写放大与存储上限排序（`fde index-stat-analyze`）、Nginx/Envoy/KV/JSONL 自动去 PII 访问日志排障、飞书/企微/钉钉/通用多渠道 SSRF 脱敏告警（`notifier.py`）与全仓 3,593 单测零失败收敛 |
| `v1.8.0` | 独立双视角配置（`operating-profile.json` 零侵入 `engagement.json`）、买方冻结基准登记与外部只读回执三态验真（`DataQualityReceipt v1.0` & `VendorEvalReceipt v1.0` 真实契约复算 + PII/`task_catalog` 剥离）、轻量供应商准入治理（防串台 + SoD 独立裁决 + `events.jsonl` 兼容 + 独立 `vendor_gate` 零回归）、可选子域三方 Schema 守卫与 `VendorGovernancePanel` |
| `v1.9.0` | ALCOA+ 单文件离线合规证据包、框架无关便携知识资产包（JSON+JSONL+Markdown+SHA-256，PII 拦截 + 强制降级 `pattern`）与备份演练外部回执核验 |
| `v2.0.0` | 四层业务上下文与三态台账、零抄表只读仓库摄取引擎（`fde intake-repo`）与上下文约束 AC 级 AI 员工执行复核晋升闭环 |
| `v2.1.0` | 双前端动态模块指挥舱重塑（全局待办收件箱 + 4 工位 + 右抽屉 + 全中文人话）、双端统一 `motion/react` `LazyMotion` 动效与 Node CDP CLS/P95 量化门禁、有界异步 `WorkerRuntime` + 可插拔 `Worker SPI` + 折叠 Transcript + 真跨家族只读 AI 实审 + 离线安全 HTML 原型沙箱试看 |
| **`v2.2.0`** | 内核最小三槽位可插拔能力包底座（四眼信任登记 + 不可变插件快照挂载 + 物理工具白名单钳制、`ToolReceipt v1.0` 落盘前 PII 拦截与绑定冻结、`ac_worker` `system_prompt` 通道 Rubric 注入与显式 `ac-ai-review`）、ALCOA+/备份演练联动与 CI 八步需求门（`71/71`） |

### 诚实边界声明（如实）

- **当前阶段未做真实客户业务试点**：所有 L3 真实度相关指标保持完全诚实口径——**`l3_acceptance=false`**、**`dba_reviewed=false`**、**`l3_real_acceptance_count=0`**，绝不跳级、绝不假绿。
- **反事实 EXPLAIN 仅在隔离沙箱运行**：只读评估优化器计划与成本变化，不替代真实生产脱敏回放与独立 DBA 复核，且强制拦截 5432/55432 生产/开发端口，严禁系统自动向生产库执行 DDL/DML。
- **私有化客户现场落地前**：必须按 [`docs/fde-privatization-operations-handbook.md`](docs/fde-privatization-operations-handbook.md) 配置 `BANDI_CONSOLE_TOKEN_FILE` / OIDC SSO、执行气隙离线验真并通过 `fde.py preflight --strict-privatization` 硬门。

## 3. FDE 交付 OS 核心能力一览

- **五岗位能力包与真派单路由（D-022 / D-023 / D-024）**：固定 `fde_lead` / `discovery_ard` / `builder` / `independent_reviewer` / `ops_handover` 五岗位；`independent_reviewer` 强制只读白名单、`readonly_only=True` 硬筛选与跨模型家族回避；`L2/L3` 仅放行 `worker:local-*` 本地隔离执行器（遵循 TASK-059 永久禁用 `ollama:*`），显式 `executor` 冲突返回 `409 executor_conflict`，排队执行前再次复核注册表 `active` 状态。
- **确定性版本化 `EvalRun` 与证据/晋级闭环（D-022 / D-028 / D-038）**：基于 `v2/eval/runner.py` 冻结断言执行，产出不可变 JSON + 原子 `index.jsonl` + 64 位磁盘字节 SHA-256；支持失败聚类、基线回归与截断套件检测；自动转锚定内部 Evidence 或凭实测全通且绑定 `target_agent_id` 的 `EvalRun` 晋级候选员工。
- **多项目经营驾驶舱与 Operate 自动巡检（D-011 / D-012 / D-035 / D-037 / D-041）**：`GET /api/fde/portfolio` 按操作员 `engagement_scopes` 严格隔离汇总三段交付门禁、风险计数与 `P0 > P1 > P2` 行动队列；`v2/fde/operate_patrol.py` 支持工作区囚禁、账本完整性校验、先原子落盘后 fail-open 脱敏告警与批量授权巡检。
- **双面物理隔离 Client Portal（18086 vs 18087）**：内部工作台 `/fde/` 强鉴权 + RBAC + 项目范围隔离；客户 Portal `--portal-only` 仅读显式发布的不可变快照，支持一次性邀请链接、Go-Live 业务/风控双签 OTP、CR 风险分档与隔离上传（ClamAV 可选，fail-closed）。
- **不可变模板演进与两阶段复核（D-048 / D-049）**：通过 `v2/fde/template_lifecycle.py` 与 `/api/fde/catalog-lifecycle/{reuse,feedback,review,promote}` 演进只读模板库；强制无前导零 SemVer、最新基线 CAS 防分叉、NFKC 白名单匿名 `customer_ref` 与 PII 过滤、复用证据去重、契约硬门及两阶段独立复核凭证。
- **私有化安全与一键预检（D-045 / D-047）**：OIDC `RS256`（离线/私网 JWKS + `kid` 轮换）/ `HS256` / 受信任代理认证、Env / Secret File / Vault KV2 启动期统一密钥桥接、气隙离线构建与验真、按 `portal.lock → .fde.lock` 锁序的一致性备份与空沙箱恢复演练、`fde.py preflight --strict-privatization --probe-local-llm` 分级预检与本地推理端点只读探针（不满足退出码 `2`）。

## 4. 快速开始

```powershell
# 0) 环境：Python 3.12+（推荐 uv 管理虚拟环境）、Node.js 22+、pwsh 7
uv sync --locked

# 1) 运行一键交付预检（私有化上线加 --strict-privatization，有 fail 项返回退出码 2）
uv run python scripts/fde.py --json preflight
uv run python scripts/fde.py --data-dir var --json preflight --strict-privatization

# 2) 两级验收与红线/契约检查
uv run python scripts/verify.py --level policy
uv run python scripts/check_contract_drift.py
uv run python scripts/touchstone.py

# 3) 构建双前端（fde-ui 内部工作台 & fde-portal 客户验收端）
Push-Location fde-ui; npm run build; Pop-Location
Push-Location fde-portal; npm run build; Pop-Location

# 4) 启动独立纯净 FDE 工作台（只绑 127.0.0.1:18086）与客户 Portal-only（只绑 127.0.0.1:18087）
uv run python scripts/fde_server.py --no-open
uv run python scripts/fde_server.py --portal-only --port 18087 --no-open

# 5) 或使用非 root 只读双容器编排部署（参考 deploy/.env.example 与私有化运维总册）
docker compose -f deploy/docker-compose.yml up -d
```

- 单元测试：`uv run pytest tests/unit/ -q`；浏览器 E2E：`uv run pytest tests/e2e/ -q`。
- 统一 FDE CLI 帮助：`uv run python scripts/fde.py --help`（覆盖立项/激活/ARD/证据/交接包/备份演练/员工路由/EvalRun/经营台/巡检/模板演进/预检）。
- 完整私有化部署、灾备演练与回滚步骤见 [`docs/fde-privatization-operations-handbook.md`](docs/fde-privatization-operations-handbook.md)。

## 5. 文档导航

| 主题 | 文档 |
|---|---|
| **`v1.9.0` ALCOA+ 离线合规证据包、框架无关便携知识资产包与生态同步发布说明** | [`docs/release-v1.9.0.md`](docs/release-v1.9.0.md) |
| **`v1.8.0` 双视角配置、外部只读回执验真与轻量供应商准入治理发布说明** | [`docs/release-v1.8.0.md`](docs/release-v1.8.0.md) |
| **`v1.7.0` 受控只读工具循环、深度双只读加速器与多渠道脱敏告警发布说明** | [`docs/release-v1.7.0.md`](docs/release-v1.7.0.md) |
| **`v1.6.0` 有界并发运行时、Portal 瘦身、Schema 守卫与 100 项目压测发布说明** | [`docs/release-v1.6.0.md`](docs/release-v1.6.0.md) |
| **`v1.5.0` 双前端沉稳浅金属视觉换代、阶段牵引与 Portal 模块化发布说明** | [`docs/release-v1.5.0.md`](docs/release-v1.5.0.md) |
| **`v1.4.0` 离线交互展示页、架构探索图、Demo 沙箱与开源治理发布说明** | [`docs/release-v1.4.0.md`](docs/release-v1.4.0.md) |
| **离线交互展示页 / 全屏架构图谱 / 5 分钟现场 Demo 剧本** | [`docs/showcase/index.html`](docs/showcase/index.html)、[`docs/showcase/architecture.html`](docs/showcase/architecture.html)、[`docs/showcase/demo-playbook.md`](docs/showcase/demo-playbook.md) |
| **开源安全策略与贡献指南** | [`SECURITY.md`](SECURITY.md)、[`CONTRIBUTING.md`](CONTRIBUTING.md) |
| **`v1.3.0` 内部自举验证、离线 HTML 报告、双只读加速器与 clamd 加速发布说明** | [`docs/release-v1.3.0.md`](docs/release-v1.3.0.md) |
| **`v1.2.0` 私有化工业运维、结构瘦身与 D-031 索引发布说明** | [`docs/release-v1.2.0.md`](docs/release-v1.2.0.md) |
| **`v1.1.0` 生产可执行与企业接入发布说明** | [`docs/release-v1.1.0.md`](docs/release-v1.1.0.md) |
| **`v1.0.0` GA 正式版发布说明与双跨族终审清零表** | [`docs/release-v1.0.0.md`](docs/release-v1.0.0.md) |
| **私有化部署、灾备演练与回滚运维总册（v1.3.0）** | [`docs/fde-privatization-operations-handbook.md`](docs/fde-privatization-operations-handbook.md) |
| **SDD API 契约（v1.0 稳定版）与 OpenSpec 活规格** | [`openspec/contracts/fde-api-v1.0.schema.json`](openspec/contracts/fde-api-v1.0.schema.json)、[`openspec/specs/fde-domain/spec.md`](openspec/specs/fde-domain/spec.md) |
| 历史里程碑发布说明 | `docs/release-v0.1.0.md` ～ `docs/release-v1.0.0-rc.md` |
| FDE / Portal 运维、安全边界、管理台 | [`docs/fde-portal-runbook.md`](docs/fde-portal-runbook.md)、[`docs/fde-gates-api.md`](docs/fde-gates-api.md) |
| Template Catalog 契约 / 存储与 CLI | [`docs/fde-template-catalog-contract.md`](docs/fde-template-catalog-contract.md)、[`docs/fde-template-catalog-store.md`](docs/fde-template-catalog-store.md) |
| 事件账内核 / Portal 接入 | [`docs/fde-event-ledger-kernel.md`](docs/fde-event-ledger-kernel.md)、[`docs/fde-event-ledger-portal.md`](docs/fde-event-ledger-portal.md) |
| SMTP / 扫描器 / 索引顾问 / 模拟 PostgreSQL | [`docs/fde-mail-adapter.md`](docs/fde-mail-adapter.md)、[`docs/fde-scanner-adapter.md`](docs/fde-scanner-adapter.md)、[`docs/fde-index-advisor-experiment.md`](docs/fde-index-advisor-experiment.md) |
| 交付门禁 / 飞书触达 / 装配 / 契约提案 | [`docs/delivery-gate.md`](docs/delivery-gate.md)、[`docs/feishu-touch.md`](docs/feishu-touch.md)、[`docs/备用机装配步骤.md`](docs/备用机装配步骤.md)、[`docs/contract-proposal.md`](docs/contract-proposal.md) |
| 文档总入口 | [`docs/README.md`](docs/README.md) |

## 6. 目录结构

```
vendor/              五份契约的只读冻结件（48 文件与 FREEZE.sha256 一致，不手改）
openspec/            SDD 活规格（specs/fde-domain）、历史变更归档（changes/archive）与 API Schema 契约（contracts/fde-api-v1.0.schema.json）
deploy/              非 root 只读双容器 Dockerfile、docker-compose.yml 与 .env.example
scripts/             fde.py（统一 FDE CLI）、console.py、dev_gate.py、verify.py、check_contract_drift.py、
                     touchstone.py、delivery_gate.py、feishu_gateway.py、smoke_v06_counterfactual_pg_docker.py 等
v2/bridge/           dispatch ⇄ run 映射 + M1 客户端（真 HTTP / resume / 幂等键）
v2/chain.py          一条链：dispatch → run → worker → 事实日志；审批闸 + 治理闸
v2/eval/             只读确定性 eval runner（冻结断言与路径安全防护）
v2/knowledge/        SuperBrain 只读知识源与指针挂载
v2/console/          内部 Console 服务（server.py + fde_routes{,_common,_delivery,_governance,_operations}.py）
v2/fde/              FDE 领域内核：writer / api / events / fs_lock / team_auth / sso_oidc / secret_provider /
                     agent_routing / capability_packs / dispatch_bridge / eval_evidence / portfolio /
                     operate_patrol / template_catalog / template_store / template_lifecycle /
                     solution_manifest / handover_bundle / handover_report / airgap_ops / poc_shadow /
                     data_opportunity / value_operate / change_quota_realism / pg_readonly_intake /
                     index_advisor / counterfactual_pg / sla_triage_accelerator / shadow_dogfood /
                     index_cache / local_executor / local_readonly_tools / external_receipts /
                     vendor_governance / preflight
v2/portal/           客户 Portal API + 邀请 / 快照 / 审批 / OTP / CR / 多渠道脱敏通知 / 上传隔离（scanner + clamd_scanner）
fde-ui/              内部 FDE 工作台前端（React + TypeScript + Vite）
fde-portal/          客户验收 Portal 前端（React + TypeScript + Vite）
docs/                release-v1.9.0.md、私有化运维总册、离线展示页与架构图、requirements-map.json、signoff.json 等
tests/               3,601 unit tests + 7 Chrome E2E + conformance + integration
```

## 7. 运行账轮转（T17a）

飞书网关两个**只追加**账本按大小原子轮转（`os.replace`）：

| 账本 | 文件 | 阈值 | 备份保留 |
|:--|:--|:--|:--|
| 去重表 | `var/feishu-events.jsonl` | 8 MB | 7 天 |
| 审批状态账 | `var/feishu-approvals.jsonl` | 2 MB | 7 天 |

轮转后重启仍连同 `.bak` 一并加载判重（T17c），确保同一事件重投不会重复派单。

## 8. 红线与治理

| # | 红线 |
|:--|:--|
| R1 | **不得有第二个 run 状态机**：`run.status` 只许出现在 `v2/bridge/` 与只读展示处 |
| R2 | 不得自己实现 run 级幂等 / 预算扣减 / 审计链 —— 只在 `bridge/` 里调 M1 |
| R3 | 危险动作必须经 M1 的 PEP（按 `capability_tier` 过滤 + 审批 ask/card） |
| R4 | `outcome_unknown` **禁自动重试**（副作用账本检出执行中失联 ⇒ 标 unknown + 审计） |
| R5 | skills 不得自写重试 / 自宣布超时 |
| R6 | 判 Agent 成败只许看 `turn_end.reason.kind`，**禁用「stderr 非空 = 失败」** |

机器可核：`python scripts/verify.py --level policy` 检查 R1/R2/R6 + 回执完整性 + 凭据零命中。

## 9. 命名说明与关联仓库

- **对外品牌**：班底（Bandi）—— 给老板的 AI 员工经营系统与专属 FDE 交付 OS。
- **本仓**：`qlheric/bandi-core`（FDE 交付 OS 与执行内核）；**制度 / 产品仓**：[`qlheric/bandi`](https://github.com/qlheric/bandi)。
- **协议层历史名**：点将台（`vendor/djt-contract` 为冻结契约，保留不改）。
- 对外契约提案：[`docs/contract-proposal.md`](docs/contract-proposal.md) · 公开仓 [agent-run-semantics-contract](https://github.com/qlheric/agent-run-semantics-contract) · 回应入口 [Issue #1](https://github.com/qlheric/agent-run-semantics-contract/issues/1)。

## 10. 凭据纪律

所有密钥与凭据均通过环境变量、只读挂载文件（`BANDI_CONSOLE_TOKEN_FILE` / `BANDI_SSO_HS256_SECRET_FILE`）或受控 Vault KV2 注入，**绝不写入代码、日志、提交、交接包、预检报告或聊天记录**；`scripts/touchstone.py` 与 `scripts/verify.py --level policy` 可随时机器复验。
