# 班底控制台 Phase 2（受控写操作）· 设计与安全口径 v0.2

> 状态：老大 2026-11-10 **已批准进入 Phase 2**。Phase 1（只读）已上线并验收。
> 原则：**能看清 → 再能改**；每次写操作都有"鉴权 + 审计 + 可回滚"三件套，审批永远只有一套真相（M1 状态机 + 同一 ContextStore）。

## 一、范围（四个小步，按此顺序）

| 步 | 能力 | 依赖 | 风险 |
|---|---|---|---|
| **2A 安全底座** | 本地 token 鉴权（所有写接口）、审计 JSONL、配置快照/回滚工具、审计查询只读接口 | Phase 1 | 低（先建闸） |
| **2B 审批** | 控制台列出待审批卡 → 通过/驳回；复用 `v2.chain.resolve_approval` + 同一 `ContextStore`，与飞书点按完全同一条路 | 2A | 中（写 M1 状态 + 可能跑 worker） |
| **2C 执行器切换** | 选择"派活默认执行器"（Claude 手 profile / 飞书 worker profile / 会话模型展示），写前快照、写后审计、可回滚 | 2A | 中高（改配置） |
| **2D 派活** | 控制台提交任务 → 指定执行器 → 异步执行 + 进度/结果 | 2A/2C | 中（长任务、超时） |

## 二、鉴权（2A）

- 首次启动生成 `var/console/token`（32 hex，`secrets.token_hex(16)`；文件权限尽量收窄）；**不回显**，只在 UI 要求输入一次。
- 所有 `POST/PUT/DELETE /api/**` 必须带请求头 `X-Console-Token: <token>`；缺失/错误 ⇒ **401**，并写审计（`result=denied`）。
- GET 只读接口保持无鉴权（本机回环），但**不得返回凭据**。
- token 轮换：删文件后重启即生成新 token（旧 UI 会 401，重新输入）。

## 三、审计（2A）

`var/console/audit.jsonl`（追加，每行一个 JSON，含 fsync 尽力而为）：

```json
{"ts":"2026-11-10T22:30:00+08:00","action":"approval.approve","actor":"console-token",
 "target":{"card_id":1,"run_id":"run_x"},"before":{"status":"waiting_approval"},
 "after":{"status":"running"},"result":"ok","error":null,"duration_ms":812}
```

- 失败也要记（`result=denied/error`，`error` 写原因，**不写 token**）。
- `GET /api/audit?limit=100` 只读返回最近记录（**不含任何 secret**）。
- UI 在"调度"页下方展示最近 20 条写操作（时间/动作/目标/结果）。

## 四、审批（2B）

### 数据
- 待审批来源（**并集，去重 by run_id**）：
  1. `var/feishu-approvals.jsonl` 的 `approval_pending` 记录，且没有对应 `approval_decided`（按 card_id+item_id 匹配）；
  2. M1 `GET /runs` 里 `status == waiting_approval` 的 run（无本地记录时照示，标注"无本地审批卡"）。
- 每条：`{card_id, item_id, run_id, title, created_at, age_s, prompt_available, source}`。

### 动作
`POST /api/approvals/{card_id}/approve` / `.../deny`（body 可带 `run_id`，缺省从记录取）：
1. 鉴权；2. 查记录（找不到 ⇒ 404）；3. 若已 decided ⇒ **200 幂等返回**（不重复调用 M1/worker）；
4. `prompt = ContextStore(data_dir/"context").load(item_id)` 取正文；**取不到正文 ⇒ approve 时不许编 prompt**（可 resume 但不跑 worker，并在响应里明说）；
5. `resolve_approval(decision, client=M1Client(m1_base_url), run_id, item_id, context_store, worker=可选 headless worker, prompt=..., title=..., card_id=...)`；
6. 成功后追加 `approval_decided` 记录（与网关同 schema）、写审计；
7. 返回 `{decision, run_status, worker_summary, audit_id}`。

### 幂等与竞态
- 先查本地 decided；再靠 M1 的 409（`waiting_approval` 才能 resume）兜底；
- worker 只在 approve 且 prompt 非空时跑；deny 绝不跑；
- 审计记录**先写"开始"再写"结果"**（同一条更新式或两条 start/end，二选一，必须可对账）。

## 五、执行器切换（2C）

- 注册表 `var/console/executors.json`：`{"default_hand_profile":"allow-14","default_worker_profile":"headless","default_session_model":"（展示用）"}`，由 console 读写；**不直接改 DSH/Claude 原配置**（避免坏掉没人修）。
- 若将来要让切换真正影响派单，由 dispatcher 读这份注册表；本轮 console 只负责"登记 + 展示 + 快照 + 审计 + 回滚"。
- 写前把旧文件复制到 `var/console/snapshots/<ts>-executors.json`；`POST /api/rollback/{snapshot}` 恢复并审计。

## 六、派活（2D，最后做）

- `POST /api/dispatch` `{prompt, executor}`：执行器来自注册表（`hand:<profile>` / `worker:<profile>`）；异步任务，返回 `job_id`；
- `GET /api/jobs/{id}`：状态/开始时间/输出摘要；禁止在请求线程里同步跑长任务；
- 审计：提交、开始、结束各一条；失败原因原样记录。

## 七、验收判据（每步都要）

1. **401 硬**：无 token/错 token 的写请求全部 401，且审计有 denied 记录；GET 不受影响。
2. **幂等**：同一审批点两次只执行一次（第二次 200 返回 already decided，M1 只 resume 一次）。
3. **不编**：prompt 取不到时 approve 响应明确写"无正文，未跑 worker"；不伪造结果。
4. **可回滚**：配置写前有快照；rollback 后文件逐字节等于快照。
5. **审计闭环**：每次写操作都有 start/end 两态可对账，不含 secret。
6. **全量**：`pytest tests -q` 全绿；新增测试覆盖上述五条。
