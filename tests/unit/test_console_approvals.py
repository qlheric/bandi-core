"""控制台审批的测试（TASK-054 / T19a · Phase 2B）。

## 用例清单

| # | 用例 | 覆盖判据 |
|---|------|---------|
| 1 | 本地账的 pending 出现在待审批列表里 | §3.1 |
| 2 | **已 decided 的不再出现** | §3.1 |
| 3 | M1 的 `waiting_approval` 也出现（`source="m1_only"`） | §3.1 |
| 4 | 本地与 M1 **按 run_id 去重** | §3.1 |
| 5 | `prompt_available` 反映双库里有没有正文 | §3.1 |
| 6 | `age_s` 算得出来；算不出来是 `None`（**不编**） | §3.1 |
| 7 | M1 列表不可用 ⇒ **不 500**，errors 里说清 | §3.1 |
| 8 | approve ⇒ 调 `resolve_approval` **一次** | 判据 2 |
| 9 | **同卡连点两次 ⇒ 第二次 `already=true`，只调一次** | 判据 2 |
| 10 | **无正文时 approve ⇒ `prompt_missing=true`，worker 计数 0** | 判据 3 |
| 11 | **deny ⇒ worker 计数 0**，decision 是 `"deny"` | 判据 4 |
| 12 | 成功 ⇒ 追加 `approval_decided`（**网关同 schema**） | §3.1 |
| 13 | 找不到卡 ⇒ `ApprovalNotFound` | §3.1 |
| 14 | 非法 decision ⇒ `ValueError` | §3.1 |
| 15 | M1 的 409 **原样透出**（不吞） | §3.2 |
| 16 | 走**真** `v2.chain.resolve_approval` 时参数对得上 | §3.1 |

## 测试纪律

* **不发真 HTTP** —— M1 客户端是假的（注入）；
* **`resolve_approval` 用 monkeypatch 计数** —— 判据 2/3/4 要的就是这个计数；
* **产物落 tmp** —— 不在真仓 `var/` 里留任何东西。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import approvals as approvals_mod  # noqa: E402


# ══════════════════════════ 假 M1 客户端 ══════════════════════════


class FakeM1:
    """假 M1 客户端（**不发真 HTTP**）。"""

    def __init__(self, listed: list[dict[str, Any]] | None = None) -> None:
        self.listed = listed
        self.resumed: list[tuple[str, str]] = []
        self.list_calls = 0

    def list_runs(self, *, limit: int = 50) -> list[dict[str, Any]] | None:
        self.list_calls += 1
        return self.listed

    def resume_run(self, run_id: str, decision: str | None = None) -> dict[str, Any]:
        self.resumed.append((run_id, str(decision)))
        return {"run_id": run_id, "status": "running" if decision == "approve" else "failed"}


# ══════════════════════════ 夹具 ══════════════════════════


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """运行产物目录（**在 tmp 里**）。"""
    root = tmp_path / "var"
    root.mkdir(parents=True, exist_ok=True)
    return root


def write_pending(
    data_dir: Path,
    *,
    card_id: int = 1,
    item_id: str = "item-1",
    run_id: str = "run_x",
    title: str = "要审批的活",
    created_epoch: float = 1_000_000.0,
) -> None:
    """往审批账里写一条 `approval_pending`（**与网关同 schema**）。"""
    path = approvals_mod.approval_state_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "kind": approvals_mod.KIND_PENDING,
        "card_id": card_id,
        "item_id": item_id,
        "run_id": run_id,
        "chat_id": "oc_x",
        "title": title,
        "status": "pending",
        "created_at": "2026-11-10T10:00:00+00:00",
        "created_epoch": created_epoch,
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def write_decided(
    data_dir: Path,
    *,
    card_id: int = 1,
    item_id: str = "item-1",
    status: str = "approved",
) -> None:
    """往审批账里写一条 `approval_decided`（**与网关同 schema**）。"""
    path = approvals_mod.approval_state_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "kind": approvals_mod.KIND_DECIDED,
        "card_id": card_id,
        "item_id": item_id,
        "status": status,
        "decided_at": "2026-11-10T10:05:00+00:00",
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def write_prompt(data_dir: Path, item_id: str, text: str) -> None:
    """往**双库**里写一条 event（正文就在这里）。"""
    store = approvals_mod.context_store_for(data_dir)
    store.append_event(item_id, {"text": text}, "2026-11-10T10:00:00+00:00")


# ══════════════════════════ 1. 列待审批 ══════════════════════════


def test_pending_appears_in_list(data_dir: Path) -> None:
    """判据 §3.1：本地账的 pending 出现在待审批列表里。"""
    write_pending(data_dir)
    items, errors = approvals_mod.list_pending(data_dir, None)
    assert errors == []
    assert len(items) == 1
    assert items[0]["card_id"] == 1
    assert items[0]["item_id"] == "item-1"
    assert items[0]["run_id"] == "run_x"
    assert items[0]["source"] == approvals_mod.SOURCE_LOCAL


def test_decided_card_disappears_from_list(data_dir: Path) -> None:
    """判据 §3.1：**已 decided 的不再出现**。"""
    write_pending(data_dir)
    write_decided(data_dir)
    items, _errors = approvals_mod.list_pending(data_dir, None)
    assert items == []


def test_m1_waiting_approval_appears_as_m1_only(data_dir: Path) -> None:
    """判据 §3.1：M1 的 `waiting_approval` 也出现（标注**无本地审批卡**）。"""
    client = FakeM1(listed=[{"run_id": "run_m1", "status": "waiting_approval"}])
    items, errors = approvals_mod.list_pending(data_dir, client)
    assert errors == []
    assert len(items) == 1
    assert items[0]["source"] == approvals_mod.SOURCE_M1_ONLY
    assert items[0]["card_id"] == 0
    assert items[0]["title"] == ""
    assert items[0]["age_s"] is None  # M1 快照里没有创建时刻 ⇒ **不编**


def test_m1_and_local_are_deduped_by_run_id(data_dir: Path) -> None:
    """判据 §3.1：本地与 M1 **按 run_id 去重**（同一件事不许显示两次）。"""
    write_pending(data_dir, run_id="run_x")
    client = FakeM1(
        listed=[
            {"run_id": "run_x", "status": "waiting_approval"},
            {"run_id": "run_other", "status": "waiting_approval"},
        ]
    )
    items, _errors = approvals_mod.list_pending(data_dir, client)
    run_ids = [item["run_id"] for item in items]
    assert sorted(run_ids) == ["run_other", "run_x"]
    assert len(run_ids) == len(set(run_ids))


def test_prompt_available_reflects_context_store(data_dir: Path) -> None:
    """判据 §3.1：`prompt_available` 反映双库里有没有正文。"""
    write_pending(data_dir, item_id="item-with")
    write_prompt(data_dir, "item-with", "去干这件事")
    write_pending(data_dir, card_id=2, item_id="item-without")

    items, _errors = approvals_mod.list_pending(data_dir, None)
    by_card = {item["card_id"]: item for item in items}
    assert by_card[1]["prompt_available"] is True
    assert by_card[2]["prompt_available"] is False


def test_age_s_is_computed_and_none_when_unknown(data_dir: Path) -> None:
    """判据 §3.1：`age_s` 算得出来；算不出来是 `None`（**不编**）。"""
    write_pending(data_dir, created_epoch=1_000_000.0)
    items, _errors = approvals_mod.list_pending(data_dir, None, now=1_000_060.0)
    assert items[0]["age_s"] == pytest.approx(60.0)

    write_pending(data_dir, card_id=2, item_id="item-2")
    path = approvals_mod.approval_state_path(data_dir)
    raw = path.read_text(encoding="utf-8")
    path.write_text(raw.replace('"created_epoch": 1000000.0', '"created_epoch": null'), encoding="utf-8")
    items, _errors = approvals_mod.list_pending(data_dir, None, now=1_000_060.0)
    assert items[0]["age_s"] is None


def test_m1_unavailable_is_reported_not_raised(data_dir: Path) -> None:
    """判据 §3.1：M1 列表不可用 ⇒ **不抛**，errors 里说清原因。"""
    client = FakeM1(listed=None)
    items, errors = approvals_mod.list_pending(data_dir, client)
    assert items == []
    assert errors and "不可用" in errors[0]


def test_m1_error_is_reported_not_raised(data_dir: Path) -> None:
    """判据 §3.1：M1 抛异常 ⇒ **不崩**（errors 里说清）。"""

    class Boom:
        def list_runs(self, *, limit: int = 50):
            raise RuntimeError("连不上")

    items, errors = approvals_mod.list_pending(data_dir, Boom())
    assert items == []
    assert errors and "连不上" in errors[0]


# ══════════════════════════ 2. 拍板 ══════════════════════════


@pytest.fixture
def counter(monkeypatch) -> dict[str, Any]:
    """把 `v2.chain.resolve_approval` 换成**计数版**（判据 2/3/4 要的就是它）。"""
    calls: list[dict[str, Any]] = []

    def _fake(decision: str, **kwargs: Any) -> dict[str, Any]:
        calls.append({"decision": decision, **kwargs})
        return {
            "decision": decision,
            "run_status": "running" if decision == "approve" else "failed",
            "worker": None,
        }

    from v2 import chain

    monkeypatch.setattr(chain, "resolve_approval", _fake)
    return {"calls": calls}


def test_approve_calls_resolve_once(data_dir: Path, counter) -> None:
    """判据 §3.1：approve ⇒ 调 `resolve_approval` **一次**。"""
    write_pending(data_dir)
    write_prompt(data_dir, "item-1", "去干这件事")
    outcome = approvals_mod.resolve(
        1,
        "approve",
        data_dir=data_dir,
        m1_base_url="http://127.0.0.1:1",
        client=FakeM1(),
    )
    assert outcome["decision"] == "approve"
    assert outcome["already"] is False
    assert len(counter["calls"]) == 1


def test_double_click_is_idempotent(data_dir: Path, counter) -> None:
    """判据 2：同卡连点两次 ⇒ 第二次 `already=true`，**只调一次**。"""
    write_pending(data_dir)
    write_prompt(data_dir, "item-1", "去干这件事")
    client = FakeM1()

    first = approvals_mod.resolve(
        1, "approve", data_dir=data_dir, m1_base_url="x", client=client
    )
    second = approvals_mod.resolve(
        1, "approve", data_dir=data_dir, m1_base_url="x", client=client
    )

    assert first["already"] is False
    assert second["already"] is True
    assert len(counter["calls"]) == 1, "resolve_approval 被调了不止一次"


def test_approve_without_prompt_does_not_run_worker(data_dir: Path, counter) -> None:
    """判据 3：双库里**没有正文** ⇒ `prompt_missing=true` 且 **worker 没被调用**。"""
    write_pending(data_dir)  # **不写正文**
    worker_calls: list[str] = []

    def _worker(prompt: str) -> Any:
        worker_calls.append(prompt)
        return None

    outcome = approvals_mod.resolve(
        1,
        "approve",
        data_dir=data_dir,
        m1_base_url="x",
        worker=_worker,
        client=FakeM1(),
    )
    assert outcome["prompt_missing"] is True
    assert worker_calls == [], "没有正文却跑了 worker（不许编 prompt）"
    # 传给 `resolve_approval` 的 worker 必须是 `None`。
    assert counter["calls"][0]["worker"] is None


def test_deny_never_runs_worker(data_dir: Path, counter) -> None:
    """判据 4：deny ⇒ **worker 计数 0**，decision 是 `"deny"`。"""
    write_pending(data_dir)
    write_prompt(data_dir, "item-1", "去干这件事")
    worker_calls: list[str] = []

    def _worker(prompt: str) -> Any:
        worker_calls.append(prompt)
        return None

    outcome = approvals_mod.resolve(
        1,
        "deny",
        data_dir=data_dir,
        m1_base_url="x",
        worker=_worker,
        client=FakeM1(),
    )
    assert outcome["decision"] == "deny"
    assert worker_calls == [], "deny 却跑了 worker"
    assert counter["calls"][0]["decision"] == "deny"
    assert counter["calls"][0]["worker"] is None


def test_success_appends_decided_record(data_dir: Path, counter) -> None:
    """判据 §3.1：成功 ⇒ 追加 `approval_decided`（**与网关同 schema**）。"""
    write_pending(data_dir)
    write_prompt(data_dir, "item-1", "去干这件事")
    approvals_mod.resolve(
        1, "approve", data_dir=data_dir, m1_base_url="x", client=FakeM1()
    )

    rows = approvals_mod.read_records(data_dir)
    decided = [row for row in rows if row["kind"] == approvals_mod.KIND_DECIDED]
    assert len(decided) == 1
    assert decided[0]["card_id"] == 1
    assert decided[0]["item_id"] == "item-1"
    assert decided[0]["status"] == "approved"
    assert "decided_at" in decided[0]


def test_deny_records_rejected_status(data_dir: Path, counter) -> None:
    """判据 §3.1：deny ⇒ 记 `rejected`（**与网关同 schema**）。"""
    write_pending(data_dir)
    approvals_mod.resolve(
        1, "deny", data_dir=data_dir, m1_base_url="x", client=FakeM1()
    )
    rows = approvals_mod.read_records(data_dir)
    decided = [row for row in rows if row["kind"] == approvals_mod.KIND_DECIDED]
    assert decided[0]["status"] == "rejected"


def test_same_card_id_in_another_item_is_not_treated_as_decided(
    data_dir: Path, counter
) -> None:
    """回归：**卡号按事项递增** ⇒ A 事项的「第 1 张卡」批过了，
    B 事项的「第 1 张卡」**不算拍过**（否则就是静默失败）。

    **这个 bug 是真踩出来的**：幂等最初只按 `card_id` 查 decided
    ⇒ 老大点「通过」没反应（因为被误判成「已经批过了」）。
    """
    # A 事项的第 1 张卡 —— 已拍板。
    write_pending(data_dir, card_id=1, item_id="item-a", run_id="run_a")
    write_prompt(data_dir, "item-a", "干 A")
    approvals_mod.resolve(
        1, "approve", data_dir=data_dir, m1_base_url="x", client=FakeM1()
    )

    # B 事项的第 1 张卡 —— **还没拍**（卡号撞上了）。
    write_pending(data_dir, card_id=1, item_id="item-b", run_id="run_b")
    write_prompt(data_dir, "item-b", "干 B")

    outcome = approvals_mod.resolve(
        1, "approve", data_dir=data_dir, m1_base_url="x", client=FakeM1()
    )
    assert outcome["already"] is False, "B 事项的卡被误判成「已经拍过了」"
    assert len(counter["calls"]) == 2, "只调了一次（第二次被吞了）"
    assert counter["calls"][1]["item_id"] == "item-b"


def test_decided_card_returns_already_not_404(data_dir: Path, counter) -> None:
    """回归：第二次点**同一张卡** ⇒ 返回 `already=True`（**不是 404**）。

    **为什么**：卡从待审批列表里消失了（已 decided）⇒
    若定位只查「还在等的」那些行 ⇒ 第二次点会得到 404，
    老大会以为「卡不见了」，而真相是「已经批过了」。
    """
    write_pending(data_dir)
    write_prompt(data_dir, "item-1", "去干这件事")
    first = approvals_mod.resolve(
        1, "approve", data_dir=data_dir, m1_base_url="x", client=FakeM1()
    )
    second = approvals_mod.resolve(
        1, "approve", data_dir=data_dir, m1_base_url="x", client=FakeM1()
    )
    assert first["already"] is False
    assert second["already"] is True
    assert len(counter["calls"]) == 1


def test_ambiguous_card_id_raises(data_dir: Path) -> None:
    """**同一卡号对多个事项且没给 run_id** ⇒ 409（不许猜）。"""
    write_pending(data_dir, card_id=1, item_id="item-a", run_id="run_a")
    write_pending(data_dir, card_id=1, item_id="item-b", run_id="run_b")
    with pytest.raises(approvals_mod.ApprovalAmbiguous):
        approvals_mod.resolve(
            1, "approve", data_dir=data_dir, m1_base_url="x", client=FakeM1()
        )


def test_run_id_disambiguates(data_dir: Path, counter) -> None:
    """给了 `run_id` ⇒ 能从多个同卡号里**挑出那一个**（不许猜 ⇒ 挑得出才做）。"""
    write_pending(data_dir, card_id=1, item_id="item-a", run_id="run_a")
    write_pending(data_dir, card_id=1, item_id="item-b", run_id="run_b")
    write_prompt(data_dir, "item-b", "干 B")
    outcome = approvals_mod.resolve(
        1,
        "approve",
        data_dir=data_dir,
        m1_base_url="x",
        run_id="run_b",
        client=FakeM1(),
    )
    assert outcome["already"] is False
    assert counter["calls"][0]["item_id"] == "item-b"


def test_unknown_card_raises_not_found(data_dir: Path) -> None:
    """判据 §3.1：找不到卡 ⇒ `ApprovalNotFound`。"""
    with pytest.raises(approvals_mod.ApprovalNotFound):
        approvals_mod.resolve(
            99, "approve", data_dir=data_dir, m1_base_url="x", client=FakeM1()
        )


def test_invalid_decision_raises_value_error(data_dir: Path) -> None:
    """判据 §3.1：非法 decision ⇒ `ValueError`（本地就拒，不去打扰 M1）。"""
    with pytest.raises(ValueError):
        approvals_mod.resolve(
            1, "maybe", data_dir=data_dir, m1_base_url="x", client=FakeM1()
        )


def test_m1_error_is_propagated(data_dir: Path, monkeypatch) -> None:
    """判据 §3.2：M1 的 409 **原样透出**（**不许吞**）。

    **为什么**：M1 回 409 = 「这个 run 现在不该 resume」⇒ 那是**真答案**，
    吞掉就等于骗老大说「批过了」。
    """
    from v2.bridge.client import M1ClientError
    from v2 import chain

    def _boom(decision: str, **kwargs: Any) -> dict[str, Any]:
        raise M1ClientError("非法状态转移", status=409, body='{"error":{"code":"illegal_transition"}}')

    monkeypatch.setattr(chain, "resolve_approval", _boom)
    write_pending(data_dir)
    with pytest.raises(M1ClientError) as excinfo:
        approvals_mod.resolve(
            1, "approve", data_dir=data_dir, m1_base_url="x", client=FakeM1()
        )
    assert excinfo.value.status == 409
    assert excinfo.value.error_code == "illegal_transition"


def test_real_chain_is_wired_correctly(data_dir: Path) -> None:
    """判据 §3.1：走**真** `v2.chain.resolve_approval` 时参数对得上。

    **为什么要真跑一次**：monkeypatch 只能证明「调用了几次」，
    证不了「参数传对了」（card_id / prompt / title / context_store）。
    """
    write_pending(data_dir)
    write_prompt(data_dir, "item-1", "去干这件事")
    client = FakeM1()
    outcome = approvals_mod.resolve(
        1, "approve", data_dir=data_dir, m1_base_url="x", client=client
    )
    assert outcome["already"] is False
    assert outcome["run_status"] == "running"
    assert client.resumed == [("run_x", "approve")]
    # 双库里多了 answer + decided 两条（**真链写的**）。
    store = approvals_mod.context_store_for(data_dir)
    kinds = [row["kind"] for row in store.load("item-1")]
    assert "answer" in kinds and "decided" in kinds

def test_m1_only_approval_by_run_id(data_dir: Path) -> None:
    """M1-only（本地无卡）：带 run_id 直接 resume M1；第二次按 run_id 幂等。"""
    calls: list[tuple[str, str]] = []

    class ResumeClient:
        def resume_run(self, run_id: str, decision: str) -> dict:
            calls.append((run_id, decision))
            return {"run_id": run_id, "status": "running" if decision == "approve" else "failed"}

    first = approvals_mod.resolve(
        0, "approve", data_dir=data_dir, m1_base_url="x",
        run_id="run_m1_only", client=ResumeClient(),
    )
    assert first["already"] is False
    assert first["prompt_missing"] is True
    assert first["run_status"] == "running"
    assert calls == [("run_m1_only", "approve")]

    second = approvals_mod.resolve(
        0, "deny", data_dir=data_dir, m1_base_url="x",
        run_id="run_m1_only", client=ResumeClient(),
    )
    assert second["already"] is True
    assert len(calls) == 1


def test_m1_only_requires_run_id(data_dir: Path) -> None:
    with pytest.raises(approvals_mod.ApprovalNotFound):
        approvals_mod.resolve(0, "approve", data_dir=data_dir, m1_base_url="x", client=FakeM1())
