# Design: `v4.6.0` Phase 2 Bandi Harness 双轨主权执行核与前端 UX 重构

## Context

`v4.5.1` 已关闭全部 6 个 P0 漏洞、落地单事务原子批签 `POST /api/portal/ac-approvals/batch`、完成纯 wheel CLI 收口并释放双端首包预算（`fde-ui: 102,409 B`、`fde-portal: 80,865 B`）。本变更在此稳固地基上实施已批复的方案 C（双轨主权 Harness）：保留班底 L0/L1 护城河不变，新增宪法限高的独立 Layer 2 包 `v2/harness/`，并将 `fde-ui` 与 `fde-portal` 升级为符合 8 大 UX 铁律的 Harness Studio 与老板极简草稿袋验收台。

## Goals / Non-Goals

**Goals**
- `v2/harness/` 总核心代码 `<= 1,500` 行、精确 `6` 个工具原语、零新增 `pyproject.toml` 核心三方依赖；
- 通过空白 Windows 非 Docker 实测：自动脱敏隔离副本 + 剥离凭据子进程 + 命令 PEP + `prompt-user` HITL + 硬熔断 + 洁净影子树 `patch_sandbox` / `noncode_eval` 零信任重验；
- `BlobStore` 分流长会话 transcript，热 KV 会话头 `< 4 KiB` 且被 `pg_repository.scoped_read_batch` 显式排除；
- `fde-ui` 新增跨页不断流 `harnessJobStore.ts`、顶栏单一阅读密度切换（严格解耦后端权限）与懒加载三栏 `HarnessStudioPanel`；
- `fde-portal` 提升顶层老板/审计双视角、新增纯内存草稿袋 + `reconcileDraftOnRefresh` 并对接 `POST /api/portal/ac-approvals/batch`；
- 新增 `scripts/check_visible_copy.py` 接入 `scripts/verify.py` 架构边界检查。

**Non-Goals**
- 轨道 2 的隔离外部 ACP 适配器留给 `v4.7.0`；
- 不新增核心 Python/NPM 第三方依赖，不改动 `vendor/**` 与 `tests/conformance/` 12/12；
- 不改动现有 64 域 `PERSISTENT_STATE_REGISTRY` 计数契约（Harness 会话头复用已登记 `worker_job` 命名空间，doc_key 前缀 `harness:`，长会话流走 `BlobStore` 命名空间 `harness_transcripts`）。

## Key Decisions

1. **存储复用与 HA 零 OOM 隔离**
   - 会话摘要头（`< 4 KiB`）复用 `state_io` 已登记的 `worker_job` 域（`doc_key = f"harness:{eid}:{session_id}"`，File-First 落 `<engagement>/harness-sessions/<session_id>.header.json`），从而保持 64 域注册表守恒；
   - 在 `v2/fde/pg_repository.py` 的 `scoped_read_batch` 批量预加载查询中增加对 `harness:` 前缀键（或 `harness_transcripts`）的排除，确保列表/详情查询零拉取会话大对象；
   - 全量事件流 JSONL 与大 `tool_result` 仅经 `state_io.put_verified_blob` / `get_verified_blob` 写入 `BlobStore`（`blob_namespace = "harness_transcripts"`），每次读取重算 SHA-256。
2. **空白机安全隔离与命令 PEP**
   - 公网 BYO-API（非本地回环/RFC1918 端点）强制先过 `egress_guard.enforce_egress(channel="external_llm")`，并自动调用 `workspace_clone.clone_clean_workspace` 拷贝脱敏副本至临时沙箱目录，物理禁止直接挂载原 `workspace`；
   - 子进程环境通过 `_sanitized_subprocess_env()` 仅保留最小白名单（`PATH`/`SYSTEMROOT`/`TEMP`/`TMP`/`PATHEXT`/`LANG`/`PYTHONUTF8`），彻底剥离全部 `*_KEY`/`*_TOKEN`/`*_SECRET`/`*_PASSWORD`/`BANDI_*` 凭据变量（并由 `verify.py HARNESS_CAP` 静态检查禁止任何 `env=os.environ` 裸传）；
   - 命令级 PEP 将 shell 命令分为三档：`allow`（受限只读检查与白名单单测命令）、`prompt_user`（联网工具 `curl/wget/ssh`、写/删/改 git 历史、包安装、未知命令——挂起会话产出 `permission_request` 等待人类现时放行/拒绝）、`deny`（明显逃逸/路径穿越/读密钥文件）。
3. **无状态可恢复执行环与零信任洁净影子树重验**
   - `loop.py` 严格按 `max_steps=24`、`max_session_tokens=120,000`（`>=75%` 发软警告事件，`>=100%` 立即硬停）、`max_wall_seconds=600`、`repeat_tool_call_stop=2` 熔断；
   - 当上下文消息字符/估算 token 超过压缩阈值时，自动执行 Pin-Safe Compaction：系统提示 + `pinned_context`（ARD AC + 确认事实 + 红线）永远原样保留，仅摘要中间工具轮次并写入含 `summary_sha256` 的 `compaction_event`；
   - 探索结束后，提取沙箱与基线之间的受控变更集（仅编辑允许的非越界文件），**丢弃探索沙箱及其测试声称**，在全新洁净影子树调用 `patch_sandbox.run_patch_proposal_pipeline`（代码交付）或 `noncode_eval.evaluate_noncode_pilot_suite`（非代码交付），并将结果交付至待独立四眼复核状态。
4. **双前端零回归预算策略**
   - `fde-ui`：`HarnessStudioPanel.tsx` 与 `api/harness.ts` 全部通过 `React.lazy` 拆为独立分包，`harnessJobStore.ts`（~40 行）+ 顶栏阅读密度开关保持主包增量 `< 2 KB`，守住 `fde-ui <= 110 KB`（CI 上限 `117,760 B`）与 5 秒静置 `0` 非时钟重渲染；
   - `fde-portal`：`portalDraftBag.ts` 拆入懒加载 `portalRoutePages.tsx` 分包，顶层 `boss_plain` / `tech_audit` 切换与 `PortalTopbar` 仅增 `< 1 KB`，守住 `fde-portal <= 84 KB`（`test_v40` `85,000 B` / CI `87,040 B`）与 `CLS < 0.02`。
5. **可见文案门禁（无误报精准口径）**
   - `scripts/check_visible_copy.py` 仅扫描用户可见面（前端 JSX/TSX 文本节点与可见文案常量、`bandi --help`、`harness_driver` 输出），允许技术测试 ID（`data-testid`）、注释、历史兼容常量与明确标注的“技术诊断详情”字段，阻断真正的内部工单号（`D-xxx`/`B-xxx`）、`按需懒加载`、预填假绿参数与绝对化夸大词（`零幻觉`/`零误报`）。

## Risks / Trade-offs

- **核心行数约束**：`v2/harness/` 必须控制在 `<= 1,500` 行内且覆盖双协议流式、PEP、熔断、Compaction、Checkpoint 与洁净重验。对策：复用已有 L0/L1 模块（`egress_guard`、`workspace_clone`、`patch_sandbox`、`noncode_eval`、`state_io`），绝不重复造轮子。
- **既有 E2E 与静态测试兼容**：`fde-ui` 与 `fde-portal` 拥有 5 个真 Chrome E2E 与大量静态守护单测。对策：保留所有既有路由/testid/按钮契约，以增量升级与懒加载新分包方式落地 Harness Studio 与 Portal 草稿袋，避免破坏任何既有 E2E 路径。
