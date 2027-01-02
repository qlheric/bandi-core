# Tasks: `v4.6.0` Phase 2 Bandi Harness 双轨主权执行核与前端 UX 重构

## 1. Layer 2 宪法限高主权执行核 `v2/harness/`
- [x] 1.1 创建 `v2/harness/__init__.py` 与 `v2/harness/abi.py`：定义 `EngineSession`、`Thread/Turn/Item` 事件协议、默认 4 项硬熔断配置（`max_steps=24` / `max_session_tokens=120000` / `max_wall_seconds=600` / `repeat_tool_call_stop=2`）与 R4 `outcome_unknown` 终态规范
- [x] 1.2 创建 `v2/harness/providers.py`：纯标准库 HTTP/SSE 实现 `OpenAI-Compatible` 与 `Anthropic Messages` 双协议流式传输，强制接入 `egress_guard.enforce_egress()` 与 Prefix-Cache 稳定前缀布局，凭据仅留宿主机传输层
- [x] 1.3 创建 `v2/harness/sandbox_pep.py`：公网 BYO-API 物理禁挂原 `workspace`（自动 `workspace_clone` 脱敏副本）、白名单剥离凭据子进程环境、无 Docker 命令级 PEP + 不可绕过 `prompt-user` HITL 审批
- [x] 1.4 创建 `v2/harness/tools.py`：实现精确 6 个工具原语（`read_file` / `edit_file` / `write_file` / `search_workspace` / `sandbox_shell` / `bandi_sense`），多语言混仓缺统一测脚本时 fail-closed 要求确认范围
- [x] 1.5 创建 `v2/harness/session_store.py` 与更新 `v2/fde/pg_repository.py`：长会话全量流进 `BlobStore`（`harness_transcripts` + SHA-256）、热 KV 会话头 `< 4 KiB` 且排除出 `scoped_read_batch`、Pin 区免疫 Compaction 与 Append-Only Checkpoint 分支派生
- [x] 1.6 创建 `v2/harness/loop.py`：实现无状态可恢复执行大脑环、4 项硬熔断、PEP 暂停/续跑、探索后丢弃沙箱并在全新洁净影子树重跑 `patch_sandbox` / `noncode_eval`（零信用继承，停在待独立四眼复核）

## 2. 原生 FastAPI Harness 路由、CLI 与可见文案门禁
- [x] 2.1 创建 `v2/fde/routes/harness.py` 并挂载至 `v2/fde/asgi_app.py`（零改 `http_app.py`/`fde_routes.py`），暴露会话启动/列表/详情/SSE 续传、PEP 审批裁决、Checkpoint 派生、中止请求与 `bandi_sense` 探测端点；同步版本号至 `4.6.0`
- [x] 2.2 在 `v2/bandi_cli.py` 新增 `bandi harness`（`sense` / `run` / `status`）纯 wheel 可用子命令
- [x] 2.3 创建 `scripts/check_visible_copy.py` 并接入 `scripts/verify.py` 架构边界门禁，核查可见文案零工单号、零裸内部码、零预填假绿、零高风险绝对词

## 3. `fde-ui` Harness Studio 与 8 铁律 UX 升级
- [x] 3.1 新增零依赖 `fde-ui/src/state/harnessJobStore.ts`（`useSyncExternalStore`，切页不断 SSE，静置零定时器零重渲染）与右下角 `<BackgroundJobPill>` 叶子组件
- [x] 3.2 升级 `fde-ui/src/App.tsx`：顶栏唯一「交付视图 / 专业视图」阅读密度切换（严格解耦后端 `governance_tier`），合并精简页头结构并挂载懒加载三栏 `HarnessStudioPanel`（左栏会话/Checkpoint、中栏折叠时间轴 + PEP 审批卡 + 单栏 Composer、右栏双态检查器与同屏四眼复核）

## 4. `fde-portal` 顶层双视角与纯内存审阅草稿袋
- [x] 4.1 提升 `fde-portal/src/App.tsx` 顶层 `boss_plain` / `tech_audit` 双视角状态，老板视图隐藏 3 字母码与英文内部枚举、审计视图保留完整 SHA-256 与 Part 11 三要素
- [x] 4.2 新增纯内存 `fde-portal/src/portalDraftBag.ts`（零 `localStorage` + `reconcileDraftOnRefresh` 并发刷新保未变 AC 批注），在 `portalRoutePages.tsx` 接入草稿袋与 `POST /api/portal/ac-approvals/batch` 原子批签（禁一键全选同意，有环境缺口必勾选诚实确认）

## 5. 全矩阵验证、真实浏览器 CDP、归档与 `v4.6.0`
- [x] 5.1 新增 `tests/unit/test_v46_harness_and_ux.py` 覆盖空白机无 Docker 全链路、L2/L3 本地端点、非代码交付、混仓 `bandi_sense` fail-closed、HA 热 KV `< 4 KiB` 与 `BlobStore` 分流、探索偷改测试影子树必红、4 项熔断、Pin 区 Compaction、子进程零 API Key、Portal `reconcileDraftOnRefresh` 与可见文案门禁阴性对照
- [x] 5.2 运行双前端构建与体积预算门禁、全量 `pytest`（含 `tests/conformance/` 12/12 与全部真实 Chrome CDP E2E）、全部硬仓库门禁、纯 wheel 隔离安装验证，归档 OpenSpec 变更并本地提交打 tag `v4.6.0`
