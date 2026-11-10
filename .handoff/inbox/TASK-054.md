# TASK-054（V2；T19a）· Phase 2A+2B：控制台写操作安全底座 + 审批

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-11 00:30 脑验收：1000+4skip；401 硬；审批与飞书同路；worker 已接回；审计轮转已补） |
| _Boundary:_ | 改：`v2\console\server.py`、`v2\console\index.html`；新增 `v2\console\auth.py`、`v2\console\audit.py`、`v2\console\approvals.py`；测试 `tests\unit\test_console_auth.py`（新）、`test_console_audit.py`（新）、`test_console_approvals.py`（新）、`test_console_server.py`；`.handoff\outbox\RESULT-054.md` |
| _Depends:_ | Phase 1 控制台（TASK-053，已上线）；M1 `/runs/{id}/resume`；`v2.chain.resolve_approval`；`v2.approval.context.ContextStore` |
| 依据 | 老大 2026-11-10 批准 Phase 2；设计与安全口径见 `docs/console-ui-plan-v0.2-phase2.md`（**先读它**） |

## 1. 目标（只做 2A+2B，别做 2C/2D）

给控制台加**最小可用的写能力**：token 鉴权 + 审计 + 控制台内审批。其他写操作一律继续 501。

## 2. 2A 安全底座

### 2.1 `v2\console\auth.py`
- `load_or_create_token(path: Path) -> str`：不存在则 `secrets.token_hex(16)` 写入（`var\console\token`），返回；存在则读取；
- `require_token(headers, token) -> bool`：取 `X-Console-Token`，常量时间比较（`hmac.compare_digest`）；
- token **不写日志、不进响应**。

### 2.2 `v2\console\audit.py`
- `AuditLog(path)`（`var\console\audit.jsonl`）：
  - `append(action, *, actor, target, before=None, after=None, result, error=None, duration_ms=None) -> str`（返回 `audit_id`，uuid4）；
  - 每行 JSON（UTF-8，追加，行内无换行）；失败不抛崩（打 warning）；
  - `read(limit=100)`：倒序返回，**不含 token**；
- 所有写接口：**先写 start（result="started"）→ 执行 → 写 end（ok/error/denied）**，同一 `audit_id` 关联。

### 2.3 路由闸门（`server.py`）
- `POST/PUT/DELETE /api/**`：除 `POST /api/auth/check` 外，都必须过 token；失败 ⇒ 401 JSON `{error:{code:"unauthorized"}}` + 审计 denied；
- `POST /api/auth/check`：仅校验 token，返回 `{ok:true}` 或 401（供 UI 首次输入）；
- `GET /api/audit?limit=100`：只读返回审计记录。

## 3. 2B 审批

### 3.1 `v2\console\approvals.py`
- `list_pending(data_dir, m1_client) -> list[dict]`：
  - 读 `data_dir / "feishu-approvals.jsonl"`（含同目录 `*.bak` 近 7 天，复用 `v2.touch.rotation.read_fact_log_lines` 或 `read_jsonl_with_backups`）；
  - `approval_pending` 记录，排除已有 `approval_decided` 的 `(card_id,item_id)`；
  - 并集 M1 `GET /runs` 中 `status=="waiting_approval"` 的 run（按 run_id 去重；标注 `source="m1_only"` 当无本地卡）；
  - 每条补 `age_s`（now - created_epoch）与 `prompt_available`（`ContextStore(data_dir/"context").load(item_id)` 非空）；
- `resolve(card_id, decision, *, data_dir, m1_base_url, worker=None) -> dict`：
  1. 从记录里找 pending（找不到 ⇒ 抛 `ApprovalNotFound`）；已 decided ⇒ 返回 `{"already": True}`（幂等）；
  2. prompt = ContextStore 取正文；approve 且 prompt 空 ⇒ `worker=None` 并在返回里 `prompt_missing=True`（**不编**）；
  3. `M1Client(m1_base_url, stub=False)`；调 `v2.chain.resolve_approval(decision, client=..., run_id=..., item_id=..., context_store=..., worker=..., prompt=prompt or None, title=..., card_id=card_id)`；
  4. 追加 `approval_decided` 到 `feishu-approvals.jsonl`（**与网关同 schema**：`{"kind":"approval_decided","card_id":..,"item_id":..,"status":"approved"|"rejected","decided_at": iso}`）；
  5. 返回 `{decision, run_status, worker_summary, prompt_missing, already}`。

### 3.2 路由
- `GET /api/approvals`（只读）：`{items:[...], errors:[]}`；
- `POST /api/approvals/{card_id}/approve`、`POST /api/approvals/{card_id}/deny`：过 token；调 `approvals.resolve`；审计 start/end；409/404/400 原样透出（M1 的 409 不许吞）。

### 3.3 前端
- 驾驶舱新增「待审批」区：卡片显示标题/run_id/等待时长/来源；两个按钮「通过」「驳回」；
- 首次写操作若 401 ⇒ 弹出 token 输入框（localStorage 保存 `bandi.console.token`），输入后再试；
- 动作前 `confirm()` 二次确认（文案含 title）；完成后刷新列表；失败显示真实错误（含 M1 的 code）；
- 「调度」页底部加「最近写操作」表（GET /api/audit）。

## 4. 判据（贴真实输出）
1. **401 硬**：无/错 token 调 `POST /api/approvals/1/approve` ⇒ 401，`GET /api/audit` 有 denied 记录；GET `/api/approvals` 不受影响。
2. **幂等**：同一 card_id 连点两次 approve ⇒ 第二次 `already=true`，`resolve_approval` 只被调 **1 次**（monkeypatch 计数）。
3. **不编**：ContextStore 无正文时 approve ⇒ `prompt_missing=true` 且 worker 未被调用（计数 0）。
4. **deny 不跑 worker**：deny 后 worker 计数 0，M1 调用 decision="deny"。
5. **审计闭环**：每次写操作有 started + ok/error 两条（同 audit_id）；审计内容无 token。
6. **全量**：`pytest tests -q` 全绿（基线 927+4skip）；新增测试 ≥20 条。

## 5. 纪律
**先读** `docs/console-ui-plan-v0.2-phase2.md`；只做 2A+2B（2C/2D 的所有 POST 继续 501）；不改 M1/vendor/契约；不打印 token；不 commit/push/改 TASK 状态；回执写清：token 生成路径（不含值）、审计样例、幂等/不编/deny 的计数证据、新增测试名。
