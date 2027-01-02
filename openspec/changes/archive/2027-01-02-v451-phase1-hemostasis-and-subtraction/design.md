# Design: `v4.5.1` Phase 1 止血、减法、预算救援与原子批签

## Context

`bandi-core v4.5.0` 的全仓审计暴露 6 个 P0 级假绿/安全反转/TOCTOU 漏洞，且后端 3 个核心文件（`worker_runtime.py` 1348/1350、`ac_worker.py` 697/700、`http_app.py` 1493/1499）与前端首包（`fde-portal` 84,474/85,000 B）均触及硬天花板。本变更作为 `v4.6.0` Bandi Harness 新执行核与前端 Studio 重构前的**严格前置止血与减法闸门**，只做止血、减法、原子批签后端底座、可安装 CLI 收口与首包瘦身，不引入新核心三方依赖，不改动 `vendor/**` 五份只读契约。

## Goals / Non-Goals

**Goals**
- 清零 6 处 P0 自欺/假绿/安全反转/TOCTOU 漏洞 + 3 处实锤 Bug（`mcp_readonly_host`、`local_executor`、`styles.css`）。
- 后端释放 200+ 行核心文件余量，删除未登记 `_dispatch_jobs` 内存幽灵池，新增单事务原子批签 `POST /api/portal/ac-approvals/batch`。
- 前端通过 `api.ts` 拆 barrel 与 `portalPages.tsx` 按路由懒加载，把首包压回 `fde-ui <= 105 KB`、`fde-portal <= 82 KB`（实测 React 19.2 运行时基线为 `68.8 KB` gzip），并守住 CDP `postNavCls < 0.05` 与 5 秒零非时钟重渲染。
- 所有 `harness_driver` 推荐命令收口为纯 wheel 可安装的 `bandi` 正式子命令。
- 校准 `scripts/verify.py`，保留 `tests/conformance/` 12/12 完整并冻结历史契约参考包导入边界，消除 `importlib` 与注释藏旧文案等规则剧场。

**Non-Goals**
- 本变更不落地 `v2/harness/` 多轮执行核与 `fde-ui` 三栏 Harness Studio 全量重构（留给下一张 OpenSpec 变更 `v4.6.0`）。
- 不新增核心 `pyproject.toml` 第三方依赖，不改动 `vendor/**` 字节指纹。

## Key Decisions

1. **环境变量拆单义（过渡兼容 1 版）**
   - `egress_guard.py` 与 `console/policy.py`、`preflight.py` 统一使用：
     - `BANDI_ALLOW_APPROVED_CLOUD_L1`：显式 `0/false/off/none/deny` 时全局关闭公网出站；未设或 `1/true/on` 时按项目持久化 `code_egress_policy` 决定（默认 `strict_local_only`，仅 `L1 + approved_cloud_l1_only` 放行）。
     - `BANDI_REQUIRE_LOCAL_ONLY_STRICT`：`1/true/yes/on` 时启用严格私有化策略（关闭无归属任务未定级豁免，`preflight` 判 `pass`）。
   - 旧 `BANDI_STRICT_CLOUD_DATA_LEVEL` 仅在对应新变量未设置时回退解析，并经 `warnings.warn(..., DeprecationWarning)` / 日志显式提示弃用。
2. **真盲审三档分级与兼容边界**
   - `ac_worker_review.py` 在 `ai_review` 对象新增 `review_verification_tier`:
     - `cross_family_llm_blind`：实际完成跨模型家族 LLM 只读盲审且 `builder_family != verifier_family` → `cross_family_verified = True`；
     - `single_local_llm_only`：本地模型实审但无法确认跨家族独立模型 → `cross_family_verified = False`；
     - `structural_only`：零 LLM 或端点失败后的确定性结构核查 → `cross_family_verified = False`。
   - 盲审提示词彻底移除构建者名字/家族，将补丁 diff 与产物按 16,000 字符头尾+变更块窗口分块注入，避免 3000 字符机械截断丢失关键缺陷。
   - 对只依赖结构核查的老单测，按新语义显式校验 `review_verification_tier == "structural_only"` 与 `cross_family_verified is False`，并补真跨家族 LLM 盲审用例。
3. **Portal 单事务原子批签 `POST /api/portal/ac-approvals/batch`**
   - 载荷：`{ expected_snapshot_sha256, decisions: [{ ac_id, decision, comment }], honesty_gaps_acknowledged?: bool }`。
   - 校验：认证角色必须是 `client_approver`；`decisions` 非空、无重复 `ac_id`、所有 `ac_id` 属于当前已发布快照、每条显式为 `approved | rejected`（驳回必带理由）；快照存在 `honesty_banner_required=True` 且包含任意 `approved` 决定时，必须传 `honesty_gaps_acknowledged=True`；`expected_snapshot_sha256` 严格匹配当前发布快照（否则 `409 snapshot_stale`）。
   - 原子落盘：File 模式在同一 `process_file_lock` 内预校验全量后一次性原子写入所有审批与事件；PG16 HA 模式在单事务内批量追加，任一失败全回滚。
4. **前端首包瘦身与稳定性守卫**
   - `fde-ui/src/api.ts` 保留向后兼容导出面或改为细粒度模块按需引入，将 `QuickDeliveryWizard`、`PatchImportModal`、重型图表/审计抽屉改 `React.lazy` + 固定高度骨架；
   - `fde-portal/src/portalPages.tsx` 拆分为首屏轻核心（`Overview`）+ 懒加载子页（`Requirements/AC`、`Evidence`、`ChangeRequests`、`GoLive`、`Milestones`、`ExecBrief`），Suspense fallback 使用等高骨架，确保 `postNavCls < 0.05` 且零 `localStorage`/零 `console.*`/零外链。
5. **契约参考包冻结隔离（保护 `tests/conformance/` 12/12）**
   - 经代码复核，`v2/{approval,domain,gate,governance,scheduler}` 为 `tests/conformance/` 12 项契约测试直接导入，`v2/memory` 为 `scripts/memory*.py` 导入，`v2/knowledge` 为 `v2/fde/capability_packs.py` 导入。故保留目录不变，并在 `scripts/verify.py` 新增 AST 边界检查：禁止 `v2/fde/`、`v2/harness/`、`v2/portal/` 新增导入这 7 个冻结参考包。

## Risks / Trade-offs

- **旧字面量单测与历史 `cross_family_verified=True` 断言可能爆红**：已预先识别 8 类字面量单测与旧降级复核用例，将逐一升级为行为/安全语义断言并新增 6 项 P0 阴性对照，严禁删测试或用注释绕过。
- **前端拆分 chunk 引起懒加载闪烁/CLS**：所有懒加载路由与面板强制配等高占位骨架，并用无头 Chrome CDP 实测 `postNavCls < 0.05` 与 5 秒静态零重渲染。
