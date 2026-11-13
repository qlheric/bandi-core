"""控制台里的**待审批**（TASK-054 / T19a · Phase 2B）。

## 这一层负责什么

把「还在等人拍板的审批」**列出来**，并把「拍板」这个动作
**接回同一条路**（`v2.chain.resolve_approval` + 同一个 `ContextStore`）
—— 与飞书卡片点按**完全同一条路**，只是**入口不同**。

## 真相源只有一个

审批状态的真相在两个地方，本模块把它们**并起来**（去重 by `run_id`）：

1. **本地审批账** `var/feishu-approvals.jsonl`
   （网关写的：`approval_pending` / `approval_decided`，**含轮转备份**）；
2. **M1 的 run 列表** —— `status == "waiting_approval"` 的 run。

**为什么还要看 M1**：网关的账只记「**发过卡**的那些审批」；
若网关在发卡后崩了、或 run 是别的入口建的 ⇒ M1 那边还等着，
本地账里没有 ⇒ 只看本地账会**漏掉待审批**（老大在控制台上看不见它）。

**为什么不能只看 M1**：M1 的 run 快照里**没有标题、没有事项 id**
（`vendor/m1-contract/run_semantics.schema.json` 的 `$defs/run` 字段里没有）
⇒ 光看 M1 只能看到「有个 run 在等」，看不到「等的是啥」。

## 不编（这条最重要）

* **正文取不到就不跑 worker** —— `ContextStore` 里没有事项正文时，
  approve **只**把 M1 的状态推进（`waiting_approval → running`），
  **不跑 worker**，并在返回里明说 `prompt_missing=True`；
  **绝不编一个 prompt**（编出来的 prompt 会真的调一次模型、烧一次 token，
  还可能让 agent 瞎编一个答复 —— 见 `v2/chain.py` 的 `_resolve_prompt`）。
* **deny 绝不跑 worker**（拒绝了还干活 ⇒ 荒谬）。
* **M1 的 409 不许吞** —— 「这个 run 现在不该 resume」是**真答案**，
  吞掉就等于骗老大说「批过了」。

## 幂等：先认「是哪一条」，再判「拍过没有」

**顺序很重要**（这是 Phase 2 落下来时修的一个真 bug）：

1. **先找出这条审批是哪一个事项**（`card_id` + 可选 `run_id` / `item_id`）；
2. **再查这个 `(card_id, item_id)` 是不是已经拍过板** ⇒ 拍了就返回 `already=True`。

**为什么不能先查 decided**：卡片号是**按事项**递增的
（`ContextStore.next_card_id(item_id)`）⇒ **不同事项可能都有「第 1 张卡」**。
若先按 `card_id` 查 decided ⇒ A 事项批过了，B 事项的第 1 张卡会被
**误判成「已经拍过了」** ⇒ 老大点「通过」却什么也没发生（**静默失败**）。
⇒ 幂等键必须是 **`(card_id, item_id)`**，且**要先定位事项再查 decided**。

**为什么不用 run_id 当幂等键**：M1 的 run 快照里**没有事项 id**
（`$defs/run` 里没有）⇒ 光看 run_id 定不出「是哪个事项」。

## 三种「定不下来」的情形（都不许猜）

| 情形 | 结果 | HTTP |
|---|---|---|
| 找不到这条审批 | `ApprovalNotFound` | 404 |
| 同一 `card_id` 对应**多个**事项，且没给 `run_id` / `item_id` | `ApprovalAmbiguous` | 409 |
| M1 说这个 run 现在不该 resume（409） | `M1ClientError` **原样透出** | 409 |
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from v2.approval.context import ContextStore
from v2.touch import rotation

#: 本模块的日志器（**不打印任何凭据**）。
LOGGER = logging.getLogger("v2.console.approvals")

#: 审批账的**文件名**（与网关 `v2/touch/gateway.py` 同一口径）。
APPROVAL_STATE_FILENAME = "feishu-approvals.jsonl"

#: 审批账里两种记录的 `kind`。
KIND_PENDING = "approval_pending"
KIND_DECIDED = "approval_decided"

#: 「这条待审批的来源」的两种取值。
SOURCE_LOCAL = "local"          # 本地审批账有（网关发过卡）
SOURCE_M1_ONLY = "m1_only"      # 只有 M1 那边在等（**无本地审批卡**）

#: M1 那边「在等人批」的状态值（**照抄 M1 契约**，不自己发明）。
STATUS_WAITING_APPROVAL = "waiting_approval"

#: 决策值（**照抄 M1 契约的闭集**）。
DECISION_APPROVE = "approve"
DECISION_DENY = "deny"

#: 决策 → 审批账里 `approval_decided.status` 的取值（**网关同 schema**）。
DECIDED_STATUS: dict[str, str] = {
    DECISION_APPROVE: "approved",
    DECISION_DENY: "rejected",
}

#: 列表接口一次最多取多少条 run。
M1_LIST_LIMIT = 200

#: 「没有本地审批卡」的卡片号（**0** —— 契约里的 card 从 1 起 ⇒ 0 表示「没有」）。
CARD_ID_NONE = 0


class ApprovalNotFound(LookupError):
    """这张审批卡**查不到**（本地账里没有它）。

    ⇒ HTTP **404**。
    """


class ApprovalAmbiguous(LookupError):
    """同一张 `card_id` 对应**多个**事项 ⇒ 光给 card_id 定不下来。

    ⇒ HTTP **409**（调用方该补 `run_id` 或 `item_id`）。
    """


def _now_iso() -> str:
    """当前时刻（秒级 ISO 8601，带时区 ⇒ 解析回来不丢偏移）。"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _epoch_now() -> float:
    """当前 epoch 秒。"""
    return time.time()


def approval_state_path(data_dir: Path) -> Path:
    """审批账的位置（`data_dir/feishu-approvals.jsonl`）。"""
    return Path(data_dir) / APPROVAL_STATE_FILENAME


def context_store_for(data_dir: Path) -> ContextStore:
    """这个 `data_dir` 对应的**事项双库**（`data_dir/context`）。"""
    return ContextStore(Path(data_dir) / "context")


def read_records(data_dir: Path) -> list[dict[str, Any]]:
    """读审批账（**当前文件 + 近 7 天的轮转备份**）。

    * 文件不存在 ⇒ `[]`（还没写过，不是错）；
    * **坏行跳过**（一行脏数据不该让整份账读不出来）；
    * 读不出来（文件在但读不了）⇒ `[]` + 一条 warning
      （**不编**空账冒充「没有待审批」）。
    """
    path = approval_state_path(data_dir)
    try:
        return rotation.read_fact_log_lines(
            path, keep_days=rotation.DEFAULT_KEEP_DAYS
        )
    except rotation.FactLogUnavailable as exc:
        LOGGER.warning("读不到审批账（当作空）：%s（%s）", path, exc)
        return []
    except OSError as exc:
        LOGGER.warning("读不到审批账（当作空）：%s（%s）", path, exc)
        return []


def _is_pending(row: Mapping[str, Any]) -> bool:
    """这条记录是不是「还在等拍板」的 pending。"""
    if row.get("kind") != KIND_PENDING:
        return False
    return str(row.get("status") or "pending") == "pending"


def _card_of(row: Mapping[str, Any]) -> int | None:
    """这条记录里的卡片号（**取不到 ⇒ `None`**）。"""
    try:
        return int(row.get("card_id"))
    except (TypeError, ValueError):
        return None


def _decided_keys(rows: list[dict[str, Any]]) -> set[tuple[int, str]]:
    """已经拍过板的 `(card_id, item_id)` 集合。"""
    keys: set[tuple[int, str]] = set()
    for row in rows:
        if row.get("kind") != KIND_DECIDED:
            continue
        card = _card_of(row)
        if card is None:
            continue
        keys.add((card, str(row.get("item_id") or "")))
    return keys


def _pending_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """还在等拍板的 pending 行（**排除已 decided 的**）。"""
    decided = _decided_keys(rows)
    out: list[dict[str, Any]] = []
    for row in rows:
        if not _is_pending(row):
            continue
        card = _card_of(row)
        if card is None:
            continue
        if (card, str(row.get("item_id") or "")) in decided:
            continue
        out.append(dict(row))
    return out


def _prompt_for_item(store: ContextStore, item_id: str) -> str:
    """从**双库**里取这个事项的正文（审批放行后要交给 worker 的 prompt）。

    * 双库里派单时记过 `{"text": …}`（见 `v2/chain.py` 的
      `run_dispatch_guarded`）⇒ **不用**另存一份，也**不猜**；
    * 取不到 ⇒ 空串（调用方据此**不跑 worker** —— 不许编一个 prompt）。
    """
    if not item_id:
        return ""
    try:
        records = store.load(item_id)
    except (OSError, ValueError):
        return ""
    for record in records:
        if record.get("kind") != "event":
            continue
        payload = record.get("payload")
        if not isinstance(payload, Mapping):
            continue
        text = str(payload.get("text") or "")
        if text.strip():
            return text
    return ""


def _age_s(created_epoch: Any, now: float) -> float | None:
    """这条待审批等了多久（秒）—— **算不出来就 `None`**（不编）。"""
    try:
        created = float(created_epoch)
    except (TypeError, ValueError):
        return None
    delta = now - created
    if delta < 0:
        return 0.0
    return round(delta, 3)


def list_pending(
    data_dir: Path,
    m1_client: Any = None,
    *,
    now: float | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """列出**待审批**（并集）⇒ `(条目列表, 出错说明)`。

    条目形状：

    ```python
    {"card_id": 1, "item_id": "item-1", "run_id": "run_x", "title": "……",
     "created_at": "2026-11-10T…", "age_s": 123.4,
     "prompt_available": True, "source": "local"}
    ```

    * **本地账的 pending**（`source="local"`）—— 有卡号、有标题、有正文；
    * **M1 里 `waiting_approval` 的 run**（`source="m1_only"`）——
      **本地没卡** ⇒ `card_id=0`（表示「没有本地审批卡」）、
      `item_id=""`、`title=""`、`prompt_available=False`、
      `age_s=None`（M1 的快照里**没有创建时刻** ⇒ **不编**）；
    * **去重 by `run_id`** —— 同一条审批不会显示两次
      （本地有记录就以本地为准 —— 本地信息更全）。

    :param data_dir: 运行产物目录（`var/`）；
    :param m1_client: M1 客户端（**可为 `None`** ⇒ 不看 M1，只看本地账）；
    :param now: 当前 epoch 秒（**可注入** ⇒ 测得到、不用真等）。
    """
    stamp = float(now) if now is not None else _epoch_now()
    rows = read_records(data_dir)
    pending = _pending_rows(rows)
    store = context_store_for(data_dir)

    items: list[dict[str, Any]] = []
    seen_runs: set[str] = set()

    for row in pending:
        card = _card_of(row)
        if card is None:
            continue
        run_id = str(row.get("run_id") or "")
        item_id = str(row.get("item_id") or "")
        prompt = _prompt_for_item(store, item_id)
        items.append(
            {
                "card_id": card,
                "item_id": item_id,
                "run_id": run_id,
                "title": str(row.get("title") or ""),
                "created_at": str(row.get("created_at") or "") or None,
                "age_s": _age_s(row.get("created_epoch"), stamp),
                "prompt_available": bool(prompt.strip()),
                "prompt_preview": (prompt.strip()[:240] if prompt.strip() else None),
                "source": SOURCE_LOCAL,
            }
        )
        if run_id:
            seen_runs.add(run_id)

    # ── M1 那边还在等的 run（本地没卡的也要显示）─────────────────────────
    errors: list[str] = []
    if m1_client is not None:
        try:
            listed = m1_client.list_runs(limit=M1_LIST_LIMIT)
        except Exception as exc:  # noqa: BLE001 - M1 出错 ⇒ 只报出来，不崩
            listed = None
            errors.append(f"取 M1 的 run 列表失败：{type(exc).__name__}: {exc}")
        if listed is None:
            errors.append("M1 的 run 列表接口不可用（只看得到本地审批账里的卡）")
        else:
            for snapshot in listed:
                if not isinstance(snapshot, Mapping):
                    continue
                if str(snapshot.get("status") or "") != STATUS_WAITING_APPROVAL:
                    continue
                run_id = str(snapshot.get("run_id") or "")
                if not run_id or run_id in seen_runs:
                    continue
                seen_runs.add(run_id)
                items.append(
                    {
                        "card_id": CARD_ID_NONE,
                        "item_id": "",
                        "run_id": run_id,
                        "title": "",
                        "created_at": None,
                        "age_s": None,
                        "prompt_available": False,
                        "prompt_preview": None,
                        "source": SOURCE_M1_ONLY,
                    }
                )

    # 新的在前（本地账是追加式 ⇒ 末尾最新）。
    items.reverse()
    return items, errors


def _narrow(
    candidates: list[dict[str, Any]],
    *,
    run_id: str | None,
    item_id: str | None,
) -> list[dict[str, Any]]:
    """按 `run_id` / `item_id` 收窄候选（**收窄后为空就退回原集合**）。

    **为什么「为空就退回」**：给了 `run_id` 却**一个都不匹配** ⇒
    说明这个 `run_id` 不是这张卡的那条 ⇒ 宁可让调用方看到「多条/找不到」，
    也别悄悄换一个别的审批去拍。
    """
    if run_id:
        narrowed = [row for row in candidates if str(row.get("run_id") or "") == run_id]
        if narrowed:
            candidates = narrowed
    if item_id:
        narrowed = [row for row in candidates if str(row.get("item_id") or "") == item_id]
        if narrowed:
            candidates = narrowed
    return candidates


def _decided_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """已经拍过板的那几条记录（**原样**）。"""
    return [dict(row) for row in rows if row.get("kind") == KIND_DECIDED]


def _locate(
    rows: list[dict[str, Any]],
    card_id: int,
    *,
    run_id: str | None = None,
    item_id: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """定位这张审批卡 ⇒ `(那条记录, 是否已经拍过板)`。

    **两档找**（顺序有意义）：

    1. **还在等的** pending 行 ⇒ 没拍过；
    2. 找不到 ⇒ 去**已拍板**的那些行里找 ⇒ 找到了就是「已经拍过了」。

    **为什么第二档必需**：`_pending_rows` 会把已拍板的 pending 行排掉
    ⇒ 只查第一档的话，第二次点同一张卡会得到 **404**（而不是 `already=True`）
    ⇒ 老大会以为「卡不见了」，而真相是「已经批过了」。

    :raises ApprovalNotFound: 两档都没有；
    :raises ApprovalAmbiguous: 找到多条且没法区分（**不许猜**）。
    """
    waiting = _narrow(
        [row for row in _pending_rows(rows) if _card_of(row) == int(card_id)],
        run_id=run_id,
        item_id=item_id,
    )
    if len(waiting) == 1:
        return waiting[0], False
    if len(waiting) > 1:
        raise ApprovalAmbiguous(
            f"card_id={card_id} 对应多个事项（"
            + "、".join(str(row.get("item_id") or "") for row in waiting)
            + "）—— 请补 run_id 或 item_id"
        )

    decided = _narrow(
        [row for row in _decided_rows(rows) if _card_of(row) == int(card_id)],
        run_id=run_id,
        item_id=item_id,
    )
    if len(decided) == 1:
        return decided[0], True
    if len(decided) > 1:
        raise ApprovalAmbiguous(
            f"card_id={card_id} 对应多个已拍板的事项（"
            + "、".join(str(row.get("item_id") or "") for row in decided)
            + "）—— 请补 run_id 或 item_id"
        )
    raise ApprovalNotFound(f"没有这张审批卡：card_id={card_id}")


def _already_decided(
    rows: list[dict[str, Any]],
    card_id: int,
    item_id: str,
) -> bool:
    """**这个 `(card_id, item_id)`** 是不是已经拍过板。

    **为什么必须带 `item_id`**：卡片号**按事项**递增 ⇒ 不同事项可能都有
    「第 1 张卡」⇒ 只看 `card_id` 会把 B 事项的卡误判成「已拍过」
    （**静默失败**：老大点「通过」却什么也没发生）。
    """
    return (int(card_id), str(item_id)) in _decided_keys(rows)


def _append_decided(data_dir: Path, record: Mapping[str, Any]) -> None:
    """往审批账**追加**一条 `approval_decided`（**与网关同 schema**）。

    * 先轮转（超 2MB 就改名存档）—— 与网关同一口径；
    * 写盘失败 ⇒ **只记 warning**（审批已经生效了，账本可以补）。
    """
    path = approval_state_path(data_dir)
    try:
        rotation.rotate_if_needed(
            path,
            max_bytes=2 * 1024 * 1024,
            keep_days=rotation.DEFAULT_KEEP_DAYS,
            now=_epoch_now(),
        )
    except Exception as exc:  # noqa: BLE001 - 轮转失败不许丢当条记录
        LOGGER.warning("审批账轮转失败（继续写原文件）：%s（%s）", path, exc)

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(dict(record), ensure_ascii=False) + "\n")
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
    except OSError as exc:
        LOGGER.warning("写审批账失败（审批已生效，账本待补）：%s（%s）", path, exc)


def resolve(
    card_id: int,
    decision: str,
    *,
    data_dir: Path,
    m1_base_url: str,
    worker: Callable[[str], Any] | None = None,
    run_id: str | None = None,
    item_id: str | None = None,
    client: Any = None,
) -> dict[str, Any]:
    """拍板（通过 / 驳回）⇒ 返回结论。

    步骤（**顺序有意义**）：

    1. 查本地账里那条**还在等**的审批（找不到 ⇒ `ApprovalNotFound`；
       分不清 ⇒ `ApprovalAmbiguous`）；
    2. **这个 `(card_id, item_id)` 已经拍过板 ⇒ 返回 `already=True`**
       （**不调 M1、不跑 worker**）；
    3. 取正文（双库）；**approve 且正文为空 ⇒ 不跑 worker**（`prompt_missing=True`）；
    4. `v2.chain.resolve_approval(...)` —— **与飞书点按同一条路**；
    5. 成功后**追加**一条 `approval_decided`（**与网关同 schema**）；
    6. 返回 `{decision, run_status, worker_summary, prompt_missing, already}`。

    :param decision: `"approve"` / `"deny"`（别的值 ⇒ `ValueError`）；
    :param worker: 「跑一条 prompt」的函数（**可为 `None`** ⇒ 只推进状态，不跑活）；
    :param client: M1 客户端（**可注入** ⇒ 单测用假客户端，不发真 HTTP）。
    :raises ApprovalNotFound / ApprovalAmbiguous: 查不到 / 分不清；
    :raises v2.bridge.client.M1ClientError: M1 拒了（**原样透出，不吞**）。
    """
    if decision not in (DECISION_APPROVE, DECISION_DENY):
        raise ValueError(
            f"decision 只能是 {DECISION_APPROVE} / {DECISION_DENY}，实际 {decision!r}"
        )

    rows = read_records(data_dir)

    # ①-M1-only：本地没有卡（card_id=0），只有 M1 的 run_id。
    #    这种也允许拍板（否则控制台只能看不能动）；正文/worker 一律没有。
    if int(card_id) == CARD_ID_NONE:
        if not run_id:
            raise ApprovalNotFound("M1-only 审批必须带 run_id")
        for row in _decided_rows(rows):
            if _card_of(row) == CARD_ID_NONE and str(row.get("run_id") or "") == str(run_id):
                return {
                    "decision": decision,
                    "run_status": None,
                    "worker_summary": None,
                    "prompt_missing": True,
                    "already": True,
                }
        if client is None:
            from v2.bridge.client import M1Client

            client = M1Client(m1_base_url, stub=False)
        # M1-only **没有本地双库/卡号**（card 契约 minimum=1）⇒ 只调 M1 resume，
        # 不碰 ContextStore；否则 append_answer(card=0) 会触契约错误。
        snapshot = client.resume_run(str(run_id), decision)
        run_status = snapshot.get("status") if isinstance(snapshot, Mapping) else None
        _append_decided(
            data_dir,
            {
                "kind": KIND_DECIDED,
                "card_id": CARD_ID_NONE,
                "item_id": "",
                "run_id": str(run_id),
                "status": DECIDED_STATUS[decision],
                "decided_at": _now_iso(),
            },
        )
        return {
            "decision": decision,
            "run_status": run_status,
            "worker_summary": None,
            "prompt_missing": True,
            "already": False,
        }

    # ① 先**定位是哪一条审批**（不许只看卡号 —— 卡号按事项递增），
    #    同时拿到「是不是已经拍过板」。
    pending, already_decided = _locate(
        rows, card_id, run_id=run_id, item_id=item_id
    )
    resolved_item_id = str(pending.get("item_id") or "")
    resolved_run_id = str(pending.get("run_id") or "")

    # ② 已经拍过 ⇒ 幂等返回（**不调 M1、不跑 worker**）。
    if already_decided or _already_decided(rows, card_id, resolved_item_id):
        return {
            "decision": decision,
            "run_status": None,
            "worker_summary": None,
            "prompt_missing": False,
            "already": True,
        }

    store = context_store_for(data_dir)
    prompt = _prompt_for_item(store, resolved_item_id)
    prompt_missing = False
    effective_worker = worker
    if decision == DECISION_APPROVE:
        if not prompt.strip():
            # **不编 prompt** ⇒ 不跑 worker（只推进状态）。
            prompt_missing = True
            effective_worker = None
    else:
        # deny 绝不跑 worker。
        effective_worker = None

    if client is None:
        from v2.bridge.client import M1Client

        client = M1Client(m1_base_url, stub=False)

    # **按模块取**（不 `from ... import`）—— 单测 monkeypatch `v2.chain.resolve_approval`
    # 时才拦得住（`from` 会在 import 时把函数绑死）。
    from v2 import chain

    title = str(pending.get("title") or "").strip()
    if not title:
        title = prompt or "（双库里没有这个事项的正文）"

    outcome = chain.resolve_approval(
        decision,
        client=client,
        run_id=resolved_run_id,
        item_id=resolved_item_id,
        context_store=store,
        worker=effective_worker,
        prompt=prompt or None,
        title=title,
        card_id=int(card_id),
    )

    # 成功 ⇒ 记「已拍板」（**与网关同 schema**）。
    _append_decided(
        data_dir,
        {
            "kind": KIND_DECIDED,
            "card_id": int(card_id),
            "item_id": resolved_item_id,
            "status": DECIDED_STATUS[decision],
            "decided_at": _now_iso(),
        },
    )

    worker_outcome = outcome.get("worker") if isinstance(outcome, Mapping) else None
    return {
        "decision": str(outcome.get("decision") or decision),
        "run_status": outcome.get("run_status"),
        "worker_summary": (
            dict(worker_outcome) if isinstance(worker_outcome, Mapping) else None
        ),
        "prompt_missing": prompt_missing,
        "already": False,
    }


__all__ = [
    "APPROVAL_STATE_FILENAME",
    "ApprovalAmbiguous",
    "ApprovalNotFound",
    "CARD_ID_NONE",
    "DECIDED_STATUS",
    "DECISION_APPROVE",
    "DECISION_DENY",
    "KIND_DECIDED",
    "KIND_PENDING",
    "SOURCE_LOCAL",
    "SOURCE_M1_ONLY",
    "approval_state_path",
    "context_store_for",
    "list_pending",
    "read_records",
    "resolve",
]
