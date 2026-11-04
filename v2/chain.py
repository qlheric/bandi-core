"""一条 dispatch 的**最小端到端链**：派单 ⇒ 事件 ⇒ 起 M1 run ⇒（可选）worker 真跑 ⇒ 落本地事实日志。

本模块是 T3a 的「一条链真跑」+ T3c 的「把 worker 接进链」：

    dispatch（派单 frontmatter）
      → Event（T1 的 `event_from_dispatch` 适配器）
      → run 请求（T1 的 `mapping.provisional_run_request`）
      → M1 真 HTTP（`v2/bridge/client.py`，`stub=False`）
      → worker 真跑 prompt（T3b 的 `v2/worker/headless.py`，**可选**）
      → 本地 append-only 事实日志（JSONL，默认 `var/chain.jsonl`）

**分工纪律**：

* **R2**：幂等、预算、审计链**全部是 M1 的活**。本模块**不判重、不建幂等表** ——
  它只负责把 `mapping` 派生的那个键**原样**送进 M1，然后**如实记录** M1 回的
  `run_id` 与 `created`。同键重跑命中同一个 run，是 **M1** 的行为，不是 V2 的。
  （本模块连那个键的**字段名**都不写死 —— 键由 `mapping` 产出、由 `client` 取用。）
* **R1**：本模块**不是** run 状态机 —— 它不推进任何状态、不解释 `status`。
* **R6**：本模块**不**用「进程有没有往错误流写东西」判成败 ——
  成败只看 M1 的 HTTP 响应（`created` 与 `run_id`）与 **worker 自述的 `reason_kind`**。

**关于 M1 状态（本模块刻意不做的事）**：
M1 目前**没有完成 / resume 端点**（那要等 T4）⇒ 本模块**不写回任何 M1 状态**、
**不假装 run 已经完成**。它只把 worker 的结果**如实记进本地事实日志**。
run 在 M1 那边处于什么状态，**只有 M1 知道**。

**为什么事实日志在 V2 本地**：M1 侧有 run 生命周期、预算、审计三本账（那是 M1 的）；
V2 侧只需要一条**自己的**事实流水（「这张派单在什么时候被映射成了哪个 run」、
「worker 跑完报了什么」），用来对账与复盘。它是**追加式**的，只记事实，不做判定。
"""

from __future__ import annotations

import datetime as _dt
import json
from pathlib import Path
from typing import Any, Callable, Mapping

from .bridge import mapping
from .bridge.client import M1Client
from .domain.event import event_from_dispatch
from .worker.headless import WorkerResult

#: 事实日志的默认位置。`var/` 在本仓 `.gitignore` 里（运行产物，不入库）。
DEFAULT_FACT_LOG = Path("var") / "chain.jsonl"

#: 事实日志的**第一行**（起 run 那一步）的字段（**追加式**，只记事实）。
FACT_FIELDS = ("ts", "dispatch_id", "run_id", "created", "event_id", "dedup_key")

#: 事实日志的**第二行**（worker 跑完那一步）的字段。
#:
#: 与第一行**形状不同** ⇒ 单独一套字段名；`terminal` 标明这行是哪个阶段的事实。
WORKER_FACT_FIELDS = (
    "ts",
    "dispatch_id",
    "run_id",
    "terminal",
    "success",
    "reason_kind",
    "session_id",
    "events",
)

#: worker 结果行里 `terminal` 的取值（**固定**字面量，不是枚举推断）。
TERMINAL_WORKER_RESULT = "worker_result"


def _now_iso() -> str:
    """当前时刻（秒级 ISO 8601，本地时区）。"""
    return _dt.datetime.now().isoformat(timespec="seconds")


def append_fact(
    fact_log: Path,
    record: Mapping[str, Any],
    *,
    fields: tuple[str, ...] = FACT_FIELDS,
) -> dict[str, Any]:
    """往事实日志**追加**一行（JSONL，UTF-8，追加模式）。

    * 父目录不存在就建；
    * **只追加**，不重写既有行（append-only）；
    * `fields` 缺省是**起 run 那行**的字段（`FACT_FIELDS`）；worker 那行用
      `WORKER_FACT_FIELDS` ⇒ 两行形状不同、互不污染；
    * 返回落盘的那一行（含 `ts`）。
    """
    row: dict[str, Any] = {"ts": _now_iso()}
    row.update({key: record.get(key) for key in fields if key != "ts"})
    fact_log.parent.mkdir(parents=True, exist_ok=True)
    with fact_log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def read_facts(fact_log: Path) -> list[dict[str, Any]]:
    """读回事实日志（每行一个 JSON 对象；空行跳过）。"""
    if not fact_log.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in fact_log.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def _resolve_prompt(dispatch: Mapping[str, Any], prompt: str | None) -> str:
    """定出这条派单要交给 worker 的 prompt 文本。

    优先级（简报 §2.1）：**显式参数 → `dispatch["prompt"]` → `dispatch["title"]`**。

    三处都没有 ⇒ `ValueError` —— **不许编一个空 prompt 去跑**
    （空 prompt 会真的调一次模型、烧一次 token，还可能让 agent 自己瞎编一个答复）。

    空串 / 全空白**不算**「给了」 ⇒ 继续往下一个来源找。
    """
    if prompt is not None and str(prompt).strip():
        return str(prompt)

    for key in ("prompt", "title"):
        value = dispatch.get(key)
        if isinstance(value, str) and value.strip():
            return value

    raise ValueError(
        "这条派单没有 prompt：显式参数、dispatch['prompt']、dispatch['title'] 都没有。"
        "（不许编一个空 prompt 去跑 worker）"
    )


def run_dispatch(
    dispatch: Mapping[str, Any],
    *,
    dispatch_id: str,
    client: M1Client,
    fact_log: Path | None = None,
    worker: Callable[[str], WorkerResult] | None = None,
    prompt: str | None = None,
) -> dict[str, Any]:
    """跑一条派单：起一个 run（可选地让 worker 真跑一遍）并把结果落进事实日志。

    步骤（T3a + T3c）：

    1. `event_from_dispatch(dispatch, dispatch_id=…)` ⇒ `Event`（复用 T1 的适配器）；
    2. `mapping.provisional_run_request(dispatch, dispatch_id=…, dedup_key=…)`
       ⇒ run 请求 —— 其中那个键就是**唯一的**幂等键；
    3. `client.start_run(...)` ⇒ `run_id` 与 `created`；
    4. 往事实日志**追加第一行** `{ts, dispatch_id, run_id, created, event_id, dedup_key}`；
    5. **若给了 `worker`**：定出 prompt（见 `_resolve_prompt`）⇒ `worker(prompt)` ⇒
       往事实日志**追加第二行** `{ts, dispatch_id, run_id, terminal, success, reason_kind,
       session_id, events}`；
    6. 返回 `{"run_id", "created", "dispatch_id", "event_id"}`；
       **若跑了 worker**，再**加一个** `"worker"` 键
       （`{success, reason_kind, session_id, text_len, events}`）。

    **同键重跑**：第二次调用时 M1 会回**同一个** `run_id` 且 `created=false`
    —— 那是 M1 的判定，V2 这边**不查表、不判重**（R2）。

    **不写 M1 状态**：M1 目前**没有完成 / resume 端点**（T4 才做）⇒ 本函数
    **不写回**任何 run 状态、**不假装** run 已经完成。它只如实记事实。

    **失败不吞**：worker 跑失败（`success=false`）**不抛异常** —— 结果如实返回，
    事实日志也如实写 `success=false`。成败判据**只有** worker 自述的
    `turn_end.reason.kind`（R6；本模块**不**看错误输出流、**不**看进程退出码）。

    :param dispatch: 派单 frontmatter（dict）。
    :param dispatch_id: 派单文件 id（事件 id 与键的兜底来源）。
    :param client: M1 客户端（真 HTTP 模式 ⇒ `M1Client(url, stub=False)`）。
    :param fact_log: 事实日志路径；缺省 `var/chain.jsonl`。
    :param worker: 「跑一条 prompt」的函数（如 `v2.worker.headless.run_headless`）。
        **缺省 `None` ⇒ 行为与 T3a 完全一致**（不起 worker、只落第一行事实）。
    :param prompt: 显式 prompt；缺省则从 `dispatch["prompt"]` / `dispatch["title"]` 取。
    """
    event = event_from_dispatch(dispatch, dispatch_id=dispatch_id)
    request = mapping.provisional_run_request(
        dispatch,
        dispatch_id=dispatch_id,
        dedup_key=event.dedup_key,
    )

    # 键由 mapping 派生、client 取用 —— 本层**不碰**幂等语义（R2）。
    result = client.start_run(request)
    run_id = result["run_id"]
    created = bool(result.get("created", False))

    log_path = Path(fact_log) if fact_log is not None else DEFAULT_FACT_LOG
    append_fact(
        log_path,
        {
            "dispatch_id": dispatch_id,
            "run_id": run_id,
            "created": created,
            "event_id": event.id,
            "dedup_key": event.dedup_key,
        },
    )

    outcome: dict[str, Any] = {
        "run_id": run_id,
        "created": created,
        "dispatch_id": dispatch_id,
        "event_id": event.id,
    }

    # ─── worker 那一步（可选）──────────────────────────────────────────────
    if worker is None:
        # 缺省 ⇒ 与 T3a **一字不差**的行为（不返回 `worker` 键）。
        return outcome

    text = _resolve_prompt(dispatch, prompt)
    # R6：成败**只**由 worker 自述的 reason.kind 决定（worker 自己判好了）。
    # 本模块**不**读错误输出流、**不**拿进程退出码参与判成败。
    worker_result = worker(text)

    append_fact(
        log_path,
        {
            "dispatch_id": dispatch_id,
            "run_id": run_id,
            "terminal": TERMINAL_WORKER_RESULT,
            "success": bool(worker_result.success),
            "reason_kind": worker_result.reason_kind,
            "session_id": worker_result.session_id,
            "events": worker_result.events,
        },
        fields=WORKER_FACT_FIELDS,
    )

    outcome["worker"] = {
        "success": bool(worker_result.success),
        "reason_kind": worker_result.reason_kind,
        "session_id": worker_result.session_id,
        "text_len": len(worker_result.text or ""),
        "events": worker_result.events,
    }
    return outcome
