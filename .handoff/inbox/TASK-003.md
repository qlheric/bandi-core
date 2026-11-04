# TASK-003（V2 编号；= 交接件 **T3a**）· 真 HTTP M1Client + 一条链真跑

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-05 脑验收：全量 134 绿（118 基线不变红 + 16 集成真起 M1 JVM）；drift 0；R1/R2/R6 grep 干净；dev_up 两分支亲验（-CheckOnly ⇒ NOT READY/exit1；真启动 ⇒ `/healthz` 200）；回执 `RESULT-003a.md`） |
| _Boundary:_ | 只许**新建/修改**：`G:\Agentwork_v2\v2\bridge\client.py`、`G:\Agentwork_v2\v2\chain.py`（新建）、`G:\Agentwork_v2\tests\integration\**`（新建）、`G:\Agentwork_v2\scripts\dev_up.ps1`、`G:\Agentwork_v2\.handoff\outbox\RESULT-003a.md` |
| _Depends:_ | T1（`d7ee1c5`，118 测试绿）· T2（M1 `9a8ebc7`，23 测试绿；HTTP API 脑侧真跑 10/10） |
| 依据 | 交接件 §五 T3；`vendor/m1-contract/` 的 run 语义；M1 `java/control-plane` 的 HTTP 契约（见 M1 `RESULT-002b.md`） |

## 1. 目标（一句话）

把 V2 的 `M1Client` 从 stub 换成**真 HTTP**，并加一条 `v2/chain.py`：**一条 dispatch 派单 ⇒ Event ⇒ 真 HTTP 起 M1 run ⇒ 拿回 run_id 落本地事实日志**；同 `dedup_key` 重跑必须命中同一个 run（端到端幂等）。**不做 worker**（下一单 T3b）。

## 2. M1 HTTP 接口（已实测，照此对接；不许改 M1 代码）

```
GET  /healthz                          -> 200 {"ok":true}
POST /runs  {"idempotency_key": "..."} -> 200 {"run_id":"run_…","created":true|false}
GET  /runs/{run_id}                    -> 200 契约形状快照（字段：run_id/status/clock/idempotency_key/policy/budget/termination/error/audit/tools）
```
- 缺 `idempotency_key` ⇒ 400；未知 run ⇒ 404；`budget.max_cost_usd` 浮点 ⇒ 400（**整数 micro-USD**）。
- 起服务（本机实测可用；**端口必须显式设** `CONTROL_PLANE_PORT` 或 `--port=`，默认 18080 被别的项目占用，**用 18085**）：
  ```bash
  # 方式一：mvn exec:exec（推荐，classpath 由 maven 算）
  G:/develop/apache-maven-3.9.16/bin/mvn.cmd -q -f <M1仓>/java/control-plane/pom.xml exec:exec \
    -Dexec.executable=java -Dexec.args="-cp %classpath agentrun.controlplane.http.RunApiServer --port=18085 --data-dir=<临时目录>"
  ```
  起之前先用 `dependency:build-classpath` 或直接用 `exec:exec`；**M1 仓不在你的 `_Boundary:_` 内，只读、不许改**。

## 3. 要交付什么

### 3.1 `v2/bridge/client.py`（保留 stub 能力，新增真 HTTP）

- `M1Client(base_url="http://127.0.0.1:18085", *, stub=False, timeout_s=…)`：
  - `stub=True` 时**行为不变**（现有 `test_stub_run_snapshot_conforms_to_contract` 不许变红；默认值也别动）。
  - 真模式用**标准库 `urllib.request`**（禁止新增依赖）：
    - `start_run(spec, idempotency_key=...)` → `POST /runs`，返回 `{"run_id","created"}`（dict）；只发 M1 接受的字段（`idempotency_key` + 可选 `budget`），其它 V2 元数据**本地留存**不塞给 M1。
    - `get_run(run_id)` → `GET /runs/{id}`，返回契约快照 dict。
    - `resume_run(...)` → M1 当前**没有** resume 端点：显式 `raise NotImplementedError("M1 尚无 resume 端点（T4 再做）")`，不许假装成功。
    - HTTP 错误：4xx ⇒ `M1ClientError` 且带 status/body；连接失败 ⇒ `M1ClientError`（可重试语义留给调用方）。

### 3.2 `v2/chain.py`（新建）

`run_dispatch(dispatch: Mapping, *, dispatch_id: str, client: M1Client, fact_log: Path | None = None) -> dict`：
1. `Event.from_mapping(dispatch)`（复用 T1）；
2. `mapping.provisional_run_request(...)` 的 `idempotency_key` 作为**唯一幂等键**（V2 不自己判重，R2）；
3. `client.start_run(...)` 拿 `run_id`；
4. 写本地 **append-only 事实日志**（JSONL，默认 `var/chain.jsonl`）：`{ts, dispatch_id, run_id, created, event_id, dedup_key}`；
5. 返回 `{"run_id","created","dispatch_id","event_id"}`。
- 同 `dedup_key` 第二次调用 ⇒ M1 返回**同一 run_id**（`created=false`）；V2 侧**不许**自己做幂等表（R2）。

### 3.3 `tests/integration/`（真起 M1、真 HTTP；**不许 mock**）

至少 4 条：
1. 起真 M1（测试内 `subprocess` 启动 java，端口用**随机空闲端口**或 18086，等待 `/healthz`）→ `client.get_run` 不报错；结束后**必须杀进程**。
2. `chain.run_dispatch` 第一次 ⇒ `created=true`；**同 dispatch_id/dedup_key 第二次 ⇒ 同一 run_id 且 `created=false`**。
3. 不同 `dedup_key` ⇒ 不同 run_id。
4. 浮点预算/坏请求路径：`client.start_run` 收到 400 ⇒ `M1ClientError`（无需构造，可由 M1 侧拒绝；若 M1 不收 budget 就跳过这条，改测 404：`get_run("不存在")` ⇒ `M1ClientError`）。

### 3.4 `scripts/dev_up.ps1`（把骨架填成真的）

- 计算 M1 classpath（`mvn dependency:build-classpath` 或直接 `exec:exec`），**显式端口 18085**、数据目录 `$env:TEMP\m1-dev`；
- 起 M1 → 轮询 `/healthz` ≤30s → 打印 `READY`；`-CheckOnly` 只探测不启动；
- 退出时清理子进程（`try/finally`）；V2 自身暂不起服务（T4/T6 再补），脚本里如实说明。

## 4. 判据（写进回执）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 全量测试 | `.\.venv\Scripts\python.exe -m pytest tests -q` | 全绿（现有 118 不许变红） |
| 2 | 契约漂移 | `.\.venv\Scripts\python.exe scripts\check_contract_drift.py` | exit 0 |
| 3 | 端到端幂等（真 HTTP） | 集成测试 | 同 dedup_key 两跑同 run_id，`created` 1 真 1 假 |
| 4 | R2 红线 | grep `idempot|budget|audit` 在 `v2/**`（`bridge/` 外） | 零命中或只在注释 |
| 5 | R6 红线 | grep `stderr` 在 `v2/**` | 零命中 |
| 6 | dev_up 自证 | `pwsh -NoProfile -File scripts\dev_up.ps1 -CheckOnly` | 能报 READY/NOT READY，不假绿 |
| 7 | 回执七节 + 真实输出 | `RESULT-003.md` | 齐 |

## 5. 环境与纪律

- Python：`.venv/Scripts/python.exe`（V2 仓内）；**不新增依赖**（urllib 够用）。
- Java/Maven：`G:/develop/apache-maven-3.9.16/bin/mvn.cmd`、`java`（已开白名单）。
- 写文件用 `Write`；**先写代码再跑测试**，不要长时间只读不写（血账）。
- 不 commit/push；不改 `vendor/**`、M1 仓、点将台 vault；不改 `tests/conformance/test_mapping.py` 的既有断言。
- 端口冲突：默认 18080 被别的项目占用，**一律 18085 或随机端口**。

## 6. 回滚

只新增/改 V2 内文件：`git checkout -- v2/bridge/client.py scripts/dev_up.ps1` + 删 `v2/chain.py tests/integration/`。
