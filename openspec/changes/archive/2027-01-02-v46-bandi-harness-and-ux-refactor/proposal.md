# Change: `v4.6.0` Phase 2 Bandi Harness 双轨主权执行核与前后端 8 铁律 UX 重构

## Why

完成 `v4.5.1` 止血、减法、原子批签与首包预算救援后，班底仍面临核心产品短板：在空白 Windows 笔记本（无 Docker、不依赖本机预装的外部 Agent）上仅凭安装班底本身，尚无法独立接收自然语言目标并端到端完成受控多轮执行、沙箱验证、四眼复核与客户原子批签；同时 `fde-ui` 仍存在 7 层叠罗汉页头、参数平铺与切页断流，而 `fde-portal` 尚未将老板白话/技术审计视角提升至顶层并接入内存草稿袋与 `POST /api/portal/ac-approvals/batch`。

## What Changes

1. **新增宪法限高的独立 Layer 2 包 `v2/harness/`（轨道 1 保底执行核）**：
   - 核心实现总量 `<= 1,500` 行、精确 `<= 6` 个工具原语（`read_file` / `edit_file` / `write_file` / `search_workspace` / `sandbox_shell` / `bandi_sense`）、零新增核心第三方依赖；
   - 基于 Python 标准库 HTTP/SSE 实现双线协议驱动（`OpenAI-Compatible` + `Anthropic Messages`），统一经 `egress_guard.enforce_egress()` 裁决出站，凭据仅驻宿主机传输层、物理剥离于沙箱子进程环境外；
   - 公网 BYO-API 物理禁挂原始 `workspace`（强制 `workspace_clone` 脱敏副本或隔离临时副本），无 Docker 时执行命令级 PEP + 不可绕过 `prompt-user` HITL 审批；内置 4 项硬熔断（`max_steps=24`、`max_session_tokens=120,000` [75% 提醒 / 100% 硬停]、`max_wall_seconds=600`、`repeat_tool_call_stop=2`）与 `outcome_unknown` 零自动重试（R4）；
   - 长会话原始 transcript 与 `tool_result` 仅落 `BlobStore`（SHA-256 验真），热 KV 仅存 `< 4 KiB` 会话头且排除在 `scoped_read_batch` 外；Compaction 永不压缩 Pin 区（ARD AC + 业务事实 + 红线）；Checkpoint 采用 append-only 派生新子轮次（零信用继承）；探索沙箱最终 diff/产物一律进全新洁净影子树经 `patch_sandbox` / `noncode_eval` 零信任重验并停在待独立四眼复核。
2. **新增原生 FastAPI 路由 `v2/fde/routes/harness.py` 与 `bandi harness` CLI 子命令**：
   - 挂载于 `v2/fde/asgi_app.py`（零改 `http_app.py` / `fde_routes.py`），提供会话启动、列表、断线续传 SSE、PEP `prompt-user` 现时批准/拒绝、Checkpoint 派生、中止请求与 `bandi_sense` 自动探测端点；
   - `bandi harness` 提供纯 wheel 可用的空白机执行、状态查询与能力探测 CLI。
3. **`fde-ui` Harness Studio 重构（8 大 UX 铁律）**：
   - 页头压减为 2 层，顶栏唯一「交付视图 / 专业视图」阅读密度切换（严格解耦不改后端 `governance_tier`/门禁）；
   - 新增零依赖跨页状态存储 `fde-ui/src/state/harnessJobStore.ts`（切页不断 SSE，静置零定时器零重渲染）；
   - 懒加载三栏 `HarnessStudioPanel`（左栏会话与 Checkpoint 树、中栏折叠只读步骤时间轴 + PEP 审批卡 + 单栏自然语言 Composer、右栏双态产物检查器与同屏四眼复核）；严守首包预算。
4. **`fde-portal` 顶层老板双视角与纯内存审阅草稿袋**：
   - 提升 `boss_plain` / `tech_audit` 至顶层切换；老板视图隐藏 3 字母码与内部英文枚举，审计视图保留完整 64 位 SHA-256 与 Part 11 三要素；
   - 新增纯内存审阅草稿袋（零 `localStorage`）+ `reconcileDraftOnRefresh`（并发刷新仅高亮已变 AC，保留未变 AC 批注），统一经 `POST /api/portal/ac-approvals/batch` 原子批签（禁一键全选同意）。
5. **静态可见文案门禁 `scripts/check_visible_copy.py`**：
   - 纳入 `scripts/verify.py` 架构边界检查，硬阻断前端可见文案与 CLI 帮助中的 `D-xxx/B-xxx`、裸内部错误码、预填未证实成功模板与高风险绝对化措辞。

## Capabilities

### New Capabilities
- `sovereign-harness-kernel`: 定义宪法限高（`<= 1,500` 行、`<= 6` 工具原语、零新增核心依赖）的 Layer 2 `v2/harness/` 执行核、空白机安全隔离与命令 PEP、硬熔断、BlobStore 长会话分流、Pin 区免疫 Compaction、Append-Only Checkpoint 派生及全新影子树零信任重验契约。

### Modified Capabilities
- `ui-and-cli-ergonomics`: 新增 `fde-ui` 顶栏阅读密度解耦切换、跨页不断流 `harnessJobStore`、三栏 Harness Studio 舞台、`bandi harness` CLI 与 `scripts/check_visible_copy.py` 静态可见文案门禁要求。
- `portal-boss-experience`: 新增顶层老板白话/审计双视角切换、纯内存审阅草稿袋（零 `localStorage`）、并发快照刷新 `reconcileDraftOnRefresh` 批注保留与前端原子批签对接要求。

## Impact

- 后端新增 `v2/harness/`（6 个核心模块 `<= 1,500` 行）、`v2/fde/routes/harness.py`、`scripts/check_visible_copy.py`，小幅更新 `v2/fde/asgi_app.py`、`v2/fde/pg_repository.py`、`v2/bandi_cli.py`、`scripts/verify.py`。
- 前端新增 `fde-ui/src/state/harnessJobStore.ts`、`fde-ui/src/components/HarnessStudioPanel.tsx`（懒加载）及 `fde-portal/src/portalDraftBag.ts`，更新 `fde-ui` 顶栏/工位与 `fde-portal` 顶层视角及验收页；零新增 `pyproject.toml` 核心依赖，零改动 `vendor/**` 与 `tests/conformance/`。
