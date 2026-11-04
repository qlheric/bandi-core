"""一条 dispatch 的**最小端到端链**：派单 ⇒ 事件 ⇒ 起 M1 run ⇒（可选）worker 真跑 ⇒ 落本地事实日志。

本模块是 T3a 的「一条链真跑」+ T3c 的「把 worker 接进链」+ T4b-2a 的「审批闸接进链」
+ T4b-2b 的「审批闭环用真实卡片 ID」：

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
  审批后的状态推进**也是 M1 的活**（`POST /runs/{id}/resume`）——
  V2 只把决策原样送过去，然后**如实收下** M1 回的快照。
* **R6**：本模块**不**用「进程有没有往错误流写东西」判成败 ——
  成败只看 M1 的 HTTP 响应（`created` 与 `run_id`）与 **worker 自述的 `reason_kind`**。

**关于 M1 状态**：`POST /runs/{id}/resume` 端点（M1 侧 `fe2fe94`）已就位，
所以本模块**可以**通过它把「人工决定」送进 M1 ⇒ 由 M1 推进状态
（`waiting_approval → running` 或 `→ failed(approval_denied)`）。
但**推进规则本身仍是 M1 的**：本模块**不解释** `status`、不判转移合法性、
不吞 M1 的 409/404/400（异常原样透出，调用方自己决定怎么办）。

**为什么事实日志在 V2 本地**：M1 侧有 run 生命周期、预算、审计三本账（那是 M1 的）；
V2 侧只需要一条**自己的**事实流水（「这张派单在什么时候被映射成了哪个 run」、
「worker 跑完报了什么」），用来对账与复盘。它是**追加式**的，只记事实，不做判定。
"""

from __future__ import annotations

import datetime as _dt
import json
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .approval.ask import build_ask
from .approval.context import ContextStore
from .approval.interception import needs_ask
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

#: ask 卡片的**缺省选项**（`build_ask` 要求 2–5 个；审批就俩：继续 / 取消）。
DEFAULT_ASK_OPTIONS: tuple[str, ...] = ("继续", "取消")

#: 双库里 `card` 字段的**缺省**卡片号。
#:
#: **为什么是 1**：契约只要求 `card >= 1`（整数），且卡片编号从 1 起
#: （`$defs/context-answer` 的 `card` 是 `integer, minimum: 1`）。
#:
#: **没有双库 / 没有事项 id 时**（`context_store` 为 `None` 或 `item_id` 为空）
#: ⇒ 没有「这个事项已经发过几张卡」的事实可查 ⇒ 退回 `1`
#: （与 T4b-2a 的行为**一字不差**，向后兼容）。
#:
#: 有双库时 ⇒ 走 `ContextStore.next_card_id(item_id)`：**已出现的最大卡号 + 1**
#: ⇒ 同一个事项反复拦截 ⇒ 卡号**递增**（第 1 张、第 2 张……）。
DEFAULT_CARD_ID = 1

#: `approve` / `deny` 在 ask 选项里的下标（`DEFAULT_ASK_OPTIONS` 的口径）。
#:
#: `choice` 是**选项下标**（整数，契约 `$defs/context-answer` 的 `choice`），
#: `decided.choice` 是**决策字符串**（`"approve"` / `"deny"`）—— 两者不是一回事，
#: 故意分开记：前者答的是「点了第几个」，后者答的是「批还是不批」。
CHOICE_INDEX: dict[str, int] = {"approve": 0, "deny": 1}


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


def _next_card_id(
    context_store: ContextStore | None,
    item_id: str | None,
) -> int:
    """这个事项**下一张卡**的编号（没有双库 ⇒ 退回 `1`）。

    * 有 `context_store` 且有 `item_id` ⇒ `context_store.next_card_id(item_id)`
      （**只读**：已出现的最大卡号 + 1；一件卡都没有 ⇒ 1）；
    * 否则 ⇒ `DEFAULT_CARD_ID`（`1`）—— **向后兼容**：
      没有双库就没有「发过几张卡」的事实可查。
    """
    if context_store is None or not item_id:
        return DEFAULT_CARD_ID
    return context_store.next_card_id(item_id)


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

    **不写 M1 状态**：本函数**不写回**任何 run 状态、**不假装** run 已经完成。
    它只如实记事实。（要推进状态走 T4b-2a 的 `run_dispatch_guarded` / `resolve_approval`。）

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


# ─── 审批闸（T4b-2a）──────────────────────────────────────────────────────


def _ask_title(dispatch: Mapping[str, Any], hit: str) -> str:
    """审批问句的标题（短、给人看）。

    优先用派单自己的标题（`title` / `summary`）⇒ 问句与派单对得上；
    都没有 ⇒ 用命中词兜底（至少让人知道「为什么被拦下来了」）。
    """
    for key in ("title", "summary"):
        value = dispatch.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return f"需要审批：命中拦截词「{hit}」"


def run_dispatch_guarded(
    dispatch: Mapping[str, Any],
    *,
    dispatch_id: str,
    client: M1Client,
    fact_log: Path | None = None,
    worker: Callable[[str], WorkerResult] | None = None,
    prompt: str | None = None,
    context_store: ContextStore | None = None,
    ask_options: Sequence[str] | None = None,
    item_id: str | None = None,
) -> dict[str, Any]:
    """**带审批闸**地跑一条派单（向后兼容：没命中 ⇒ 与 `run_dispatch` 完全一致）。

    流程：

    1. 定 prompt（`_resolve_prompt`：显式参数 → `dispatch["prompt"]` → `dispatch["title"]`；
       三处都没有 ⇒ `ValueError`）；
    2. `hit = needs_ask(prompt)` —— **拦截判定的唯一入口**（本函数**不**自己写字表）；
    3. **命中** ⇒
       - 用 `client.start_run(..., require_approval=True)` 建 run
         （M1 侧把它建成初始态 `waiting_approval` —— 状态推进是 M1 的活，R1/R2）；
       - **分配卡片号** `card_id = _next_card_id(context_store, item_id)`
         （有双库 ⇒ 该事项已出现的最大卡号 + 1；没有 ⇒ 退回 `1`）；
       - `ask = build_ask(title=…, text=…, options=ask_options or ["继续","取消"], key=item_id)`；
       - `context_store` 非空 ⇒ `append_event(item_id, {"text","hit","run_id","card"}, at)`；
       - **不跑 worker**（人工还没决定 ⇒ 没资格开跑）；
       - 返回 `{"needs_approval": True, "ask", "card_id", "run_id", "item_id", "hit"}`；
    4. **未命中** ⇒ 与 `run_dispatch` **完全一致**（含 worker 行为与事实日志），
       返回值额外带一个 `"needs_approval": False`。

    **关于 `card_id` 放在返回体的哪一层**：放在**返回体的顶层**（`result["card_id"]`），
    **不放进 `ask` 里** —— `ask` 的形状是契约 `$defs/ask`
    （`additionalProperties: false` ⇒ 多一个 `card_id` 就**不合契约**）。
    卡片号属于「V2 这一层的编排信息」，不是 ask 卡片自身的字段。

    **原 `run_dispatch` 一个字都没改**（T3a/T3c 的行为与断言一字不差）——
    本函数是**独立的**新入口。

    :param dispatch: 派单 frontmatter（dict）。
    :param dispatch_id: 派单文件 id。
    :param client: M1 客户端（真 HTTP 模式才有真审批闸；stub 模式下
        `require_approval` 不会真的建出 `waiting_approval` 的 run —— stub 是假快照）。
    :param fact_log: 事实日志路径；缺省 `var/chain.jsonl`。
    :param worker: 「跑一条 prompt」的函数；命中拦截时**不会**被调用。
    :param prompt: 显式 prompt；缺省则从 `dispatch["prompt"]` / `dispatch["title"]` 取。
    :param context_store: 事项级双库（`v2.approval.context.ContextStore`）；
        给了就记一条 event（**只给 `item_id` 时**才有意义）。
    :param ask_options: ask 的选项；缺省 `["继续", "取消"]`。
    :param item_id: 事项 id（双库用）；也会作为 ask 的 `key`。
    """
    text = _resolve_prompt(dispatch, prompt)

    # 拦截判定的**唯一入口**（不许在这里自己抄一份词表）。
    hit = needs_ask(text)
    if hit is None:
        # 未命中 ⇒ 与原 `run_dispatch` 一字不差（只是多带一个 needs_approval=False）。
        outcome = run_dispatch(
            dispatch,
            dispatch_id=dispatch_id,
            client=client,
            fact_log=fact_log,
            worker=worker,
            prompt=text,
        )
        outcome["needs_approval"] = False
        return outcome

    # ─── 命中 ⇒ 先问一句，不跑 worker ──────────────────────────────────────
    event = event_from_dispatch(dispatch, dispatch_id=dispatch_id)
    request = mapping.provisional_run_request(
        dispatch,
        dispatch_id=dispatch_id,
        dedup_key=event.dedup_key,
    )
    result = client.start_run(request, require_approval=True)
    run_id = result["run_id"]
    created = bool(result.get("created", False))

    # 事实日志：run **确实建了** ⇒ 这是事实，照记（与未命中路径同一套字段）。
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

    # 卡片号：**在写 event 之前**分配（`next_card_id` 只读双库 ⇒ 顺序无关，
    # 但先算出来才能把它一起写进 event）。
    card_id = _next_card_id(context_store, item_id)

    options = list(ask_options) if ask_options is not None else list(DEFAULT_ASK_OPTIONS)
    ask = build_ask(
        title=_ask_title(dispatch, hit),
        text=text,
        options=options,
        key=item_id,
    )

    if context_store is not None and item_id:
        context_store.append_event(
            item_id,
            {"text": text, "hit": hit, "run_id": run_id, "card": card_id},
            _now_iso(),
        )

    # **不跑 worker** —— 人工还没决定。
    return {
        "needs_approval": True,
        "ask": ask,
        "card_id": card_id,
        "run_id": run_id,
        "item_id": item_id,
        "hit": hit,
    }


def resolve_approval(
    decision: str,
    *,
    client: M1Client,
    run_id: str,
    item_id: str,
    context_store: ContextStore,
    worker: Callable[[str], WorkerResult] | None = None,
    prompt: str | None = None,
    title: str | None = None,
    about: str | None = None,
    ask_options: Sequence[str] | None = None,
    by: str | None = None,
    card_id: int = DEFAULT_CARD_ID,
    dispatch_id: str | None = None,
    fact_log: Path | None = None,
) -> dict[str, Any]:
    """把**人工决定**接上去：调 M1 `resume` + 记双库 + （approve 时）跑 worker。

    步骤：

    1. `snap = client.resume_run(run_id, decision)` ——
       **M1 推进状态**（approve ⇒ `running`；deny ⇒ `failed(approval_denied)`）。
       M1 回 409/404/400 ⇒ `M1ClientError` **原样透出，不吞**。
    2. `context_store.append_answer(item_id, card=card_id, title=…, options=…, choice=…,
       text=None, about=…, by=…, at=…)` —— 答的是「点了第几个」；
    3. `context_store.append_decided(item_id, card=card_id, title=…, choice=decision, at=…)`
       —— 定的是「批还是不批」（**决策字符串**，与上面的下标不是一回事）；
    4. `decision == "approve"` 且 `worker` 非空 ⇒ 跑 worker（prompt 用传入的 `prompt`）；
       `deny` ⇒ **不跑** worker；
    5. 返回 `{"decision", "run_status", "worker"}`（deny 时 `worker` 为 `None`）。

    **顺序有意义**：先 resume（拿到 M1 的真实结论）再落双库 ⇒ 双库里记的
    `decided` 一定对应 M1 那边**已经生效**的决定。

    **卡片号 `card_id`**：写入 `answer` / `decided` 两行的 `card` 字段。
    缺省 `DEFAULT_CARD_ID`（`1`）—— **向后兼容**（不传 = 现在的行为）。
    想让第 N 张卡就传第 N 张（`run_dispatch_guarded` 返回的 `card_id`）。

    :param decision: `"approve"` 或 `"deny"`（别的值 ⇒ 本地 `ValueError`）。
    :param client: M1 客户端（真 HTTP 模式）。
    :param run_id: 要续跑的 run。
    :param item_id: 事项 id（双库用）。
    :param context_store: 事项级双库。
    :param worker: 「跑一条 prompt」的函数；deny 时不调用。
    :param prompt: 交给 worker 的 prompt（**必填语义**：approve 时没 prompt
        就跑不了 worker ⇒ `ValueError`，不许编）。
    :param title: ask/answer 的标题；缺省用 `prompt`。
    :param about: answer 的 `about`；缺省用 `prompt`。
    :param ask_options: answer 记的选项；缺省 `["继续", "取消"]`。
    :param by: 谁批的（契约允许 `null` ⇒ 缺省 `None`，**不编**）。
    :param card_id: 卡片号（缺省 `1`）；写进 `answer` / `decided` 的 `card`。
    :param dispatch_id / fact_log: 给了就把 worker 那步也落进事实日志
        （缺省 ⇒ **不落**：本函数不知道 dispatch 上下文，宁可不猜）。
    """
    if decision not in CHOICE_INDEX:
        raise ValueError(
            f"decision 只能是 {' / '.join(CHOICE_INDEX)}，实际 {decision!r}"
        )

    # ① M1 推进状态（失败原样透出）。
    snapshot = client.resume_run(run_id, decision)
    run_status = snapshot.get("status")

    options = list(ask_options) if ask_options is not None else list(DEFAULT_ASK_OPTIONS)
    card_title = title if (isinstance(title, str) and title.strip()) else (prompt or "")
    if not card_title.strip():
        raise ValueError("记双库要有标题：给 title 或 prompt（不许记一条没标题的答案）")
    card_about = about if isinstance(about, str) and about.strip() else (prompt or card_title)

    at = _now_iso()
    # ② 答：choice 是**选项下标**（0=继续 / 1=取消）。
    context_store.append_answer(
        item_id,
        card=card_id,
        title=card_title,
        options=options,
        choice=CHOICE_INDEX[decision],
        text=None,
        about=card_about,
        by=by,
        at=at,
    )
    # ③ 定：choice 是**决策字符串**。
    context_store.append_decided(
        item_id,
        card=card_id,
        title=card_title,
        choice=decision,
        at=at,
    )

    worker_outcome: dict[str, Any] | None = None
    # ④ approve 且有 worker ⇒ 真跑一遍。
    if decision == "approve" and worker is not None:
        if prompt is None or not str(prompt).strip():
            raise ValueError("approve 之后要跑 worker 就必须有 prompt（不许编）")
        worker_result = worker(str(prompt))
        worker_outcome = {
            "success": bool(worker_result.success),
            "reason_kind": worker_result.reason_kind,
            "session_id": worker_result.session_id,
            "text_len": len(worker_result.text or ""),
            "events": worker_result.events,
        }
        if dispatch_id is not None:
            log_path = Path(fact_log) if fact_log is not None else DEFAULT_FACT_LOG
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

    # ⑤ 结论。
    return {
        "decision": decision,
        "run_status": run_status,
        "worker": worker_outcome,
    }
