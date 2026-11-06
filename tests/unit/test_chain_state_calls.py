"""M1 状态推进接进执行链的单元测试（T11e-2 / TASK-027）。

覆盖 TASK-027 §2.3 的 10 条：

1. 有 worker：调用序列 = `start → worker → finish`（假客户端记录顺序）；
2. worker 成功 ⇒ `finish(succeeded, completed)`；
3. worker 超时 ⇒ `finish(failed, deadline_exceeded)`；
4. worker 其他失败 ⇒ `finish(failed, tool_error)`；
5. 无 worker ⇒ **没有** start/finish 调用（回归）；
6. `start` 抛 `M1ClientError` ⇒ worker 仍跑、结果照返、事实日志有 `ok:false`；
7. `finish` 抛错 ⇒ 同上（结果不丢）；
8. 审批 approve 路径 ⇒ **只 finish、不 start**（resume 已把状态推到 `running`）；
9. 审批 deny ⇒ **不 finish**（M1 自己已结案）；
10. `detail` 超 500 字被截断（断言长度）。

**为什么这里用假客户端**：本单要验的是「**链有没有按顺序调、调了什么参数**」——
那是编排逻辑，不该烧真模型；真 M1 的端点行为由 M1 仓自己的 198 条测试负责
（本仓 `tests/integration/test_chain_worker.py` 那几条是**真 M1**的端到端验证）。
这是仓规「真跑才算数」的**分工**，不是偷懒：编排层验编排，传输层验传输。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from v2.approval.context import ContextStore
from v2.bridge.client import M1ClientError
from v2.chain import (
    M1_DETAIL_MAX,
    M1_DETAIL_SAFE_MAX,
    _detail_for_worker,
    read_facts,
    resolve_approval,
    run_dispatch,
)
from v2.worker.headless import WorkerResult

#: 一张合法的派单（点将台契约：必填 `to` / `type` / `status`）。
BASE_DISPATCH = {
    "to": "coding-bot",
    "type": "dispatch",
    "status": "pending",
    "due": "2026-11-05 12:00",
    "summary": "状态推进单测派单",
    "prompt": "只回复两个字符：OK",
}


def _dispatch(dedup_key: str, **extra) -> dict:
    """造一张带 `dedup_key` 的派单（每次新 dict，避免互相污染）。"""
    return dict(BASE_DISPATCH, dedup_key=dedup_key, **extra)


class FakeM1Client:
    """假 M1 客户端 —— **记录调用顺序与参数**，不碰网络。

    **为什么它够用**：本单验的是「链调了什么、调的顺序对不对」——
    M1 端点自身的语义（409/400/幂等）由 M1 仓自己测。

    * `calls` —— 按发生顺序记的调用名（`"start_run"` / `"start_execution"` /
      `"finish_execution"` / `"resume_run"`）；
    * `finish_calls` —— 每次 `finish_execution` 的参数（`status` / `reason` /
      `detail` / `usage`）；
    * `start_error` / `finish_error` —— 抛异常用（模拟 M1 挂了）。
    """

    def __init__(
        self,
        *,
        start_error: Exception | None = None,
        finish_error: Exception | None = None,
        finish_errors: list[Exception | None] | None = None,
    ) -> None:
        self.calls: list[str] = []
        self.finish_calls: list[dict] = []
        self.start_error = start_error
        self.finish_error = finish_error
        #: **按次**抛的 finish 错误（T11h 的 400 兜底要靠它演「第一次 400、
        #: 第二次成功」）；`None` 表示那次不抛。优先于 `finish_error`。
        self.finish_errors = list(finish_errors) if finish_errors else []
        self.run_id = "run_fake_001"

    # ── M1 客户端那几个方法（链只用到这些）──

    def start_run(self, spec, *, idempotency_key=None, require_approval=False):
        self.calls.append("start_run")
        return {"run_id": self.run_id, "created": True}

    def start_execution(self, run_id: str) -> dict:
        self.calls.append("start_execution")
        if self.start_error is not None:
            raise self.start_error
        return {"run_id": run_id, "status": "running"}

    def finish_execution(self, run_id: str, *, status, reason, detail=None, usage=None):
        self.calls.append("finish_execution")
        self.finish_calls.append(
            {
                "run_id": run_id,
                "status": status,
                "reason": reason,
                "detail": detail,
                "usage": usage,
            }
        )
        if self.finish_errors:
            error = self.finish_errors.pop(0)
            if error is not None:
                raise error
        elif self.finish_error is not None:
            raise self.finish_error
        return {
            "run_id": run_id,
            "status": status,
            "termination": {"reason": reason},
        }

    def resume_run(self, run_id: str, decision: str | None = None) -> dict:
        self.calls.append("resume_run")
        if decision == "approve":
            # M1 的 approve：状态推进到 `running`（T11e-2 的关键前提）。
            return {"run_id": run_id, "status": "running"}
        # deny：M1 自己把 run 结成 `failed(approval_denied)`。
        return {
            "run_id": run_id,
            "status": "failed",
            "termination": {"reason": "approval_denied"},
        }


class RecordingWorker:
    """假 worker —— 记录被调了几次、喂了什么 prompt，返回固定结果。"""

    def __init__(
        self,
        *,
        success: bool = True,
        reason_kind: str = "completed",
        text: str = "答复",
        usage: dict | None = None,
    ) -> None:
        self.success = success
        self.reason_kind = reason_kind
        self.text = text
        self.usage = usage if usage is not None else {}
        self.calls: list[str] = []

    def __call__(self, prompt: str) -> WorkerResult:
        self.calls.append(prompt)
        return WorkerResult(
            text=self.text,
            session_id="session-fake-001",
            usage=dict(self.usage),
            success=self.success,
            reason_kind=self.reason_kind,
            events=1,
        )


# ─── 1. 调用顺序：start → worker → finish ───────────────────────────────


def test_call_order_is_start_then_worker_then_finish(tmp_path: Path) -> None:
    """有 worker ⇒ 调用序列必须是 `start_run → start_execution → worker → finish_execution`。

    **worker 夹在 start 与 finish 中间**是本单的核心语义：
    M1 的 run 必须在**执行期间**是 `running`（不许跑完了还是 `created`）。
    """
    client = FakeM1Client()
    order: list[str] = []

    def _worker(prompt: str) -> WorkerResult:
        order.append("worker")
        return WorkerResult(text="答复", success=True, reason_kind="completed", events=1)

    class _OrderClient(FakeM1Client):
        def start_execution(self, run_id):
            order.append("start")
            return super().start_execution(run_id)

        def finish_execution(self, run_id, *, status, reason, detail=None, usage=None):
            order.append("finish")
            return super().finish_execution(
                run_id, status=status, reason=reason, detail=detail, usage=usage
            )

    client = _OrderClient()
    run_dispatch(
        _dispatch("unit-state-order-001"),
        dispatch_id="unit-state-order-1",
        client=client,
        fact_log=tmp_path / "chain.jsonl",
        worker=_worker,
    )

    assert order == ["start", "worker", "finish"], order
    # 客户端那边看到的也是同一个顺序（start_run 在最前）
    assert client.calls == [
        "start_run",
        "start_execution",
        "finish_execution",
    ], client.calls


# ─── 2~4. worker 结果 ⇒ finish 的口径 ───────────────────────────────────


def test_worker_success_finishes_with_succeeded_completed(tmp_path: Path) -> None:
    """worker 成功（`reason_kind="completed"`）⇒ `finish(succeeded, completed)`。"""
    client = FakeM1Client()
    run_dispatch(
        _dispatch("unit-state-success-001"),
        dispatch_id="unit-state-success-1",
        client=client,
        fact_log=tmp_path / "chain.jsonl",
        worker=RecordingWorker(success=True, reason_kind="completed"),
    )

    assert len(client.finish_calls) == 1
    call = client.finish_calls[0]
    assert call["status"] == "succeeded"
    assert call["reason"] == "completed"


def test_worker_timeout_finishes_with_failed_deadline_exceeded(tmp_path: Path) -> None:
    """worker 超时 ⇒ `finish(failed, deadline_exceeded)`。

    **为什么不报 `tool_error`**：超时不是「工具坏了」——
    M1 的 `error.code` 要能说准是超时（`deadline_exceeded`）还是工具失败
    （`tool_failed`）⇒ 混报会让 M1 的错误码说谎。
    """
    client = FakeM1Client()
    run_dispatch(
        _dispatch("unit-state-timeout-001"),
        dispatch_id="unit-state-timeout-1",
        client=client,
        fact_log=tmp_path / "chain.jsonl",
        worker=RecordingWorker(success=False, reason_kind="timeout"),
    )

    assert len(client.finish_calls) == 1
    call = client.finish_calls[0]
    assert call["status"] == "failed"
    assert call["reason"] == "deadline_exceeded"


def test_worker_other_failure_finishes_with_failed_tool_error(tmp_path: Path) -> None:
    """其余失败（既不是成功也不是超时）⇒ `finish(failed, tool_error)`。"""
    client = FakeM1Client()
    run_dispatch(
        _dispatch("unit-state-toolerr-001"),
        dispatch_id="unit-state-toolerr-1",
        client=client,
        fact_log=tmp_path / "chain.jsonl",
        worker=RecordingWorker(success=False, reason_kind="error"),
    )

    assert len(client.finish_calls) == 1
    call = client.finish_calls[0]
    assert call["status"] == "failed"
    assert call["reason"] == "tool_error"


def test_worker_without_reason_kind_finishes_with_tool_error(tmp_path: Path) -> None:
    """worker 没报 `reason_kind`（空串）⇒ 也是 `failed/tool_error`。

    （没拿到 `turn_end` 事件 ⇒ 什么都不知道 ⇒ 只能按「工具失败」结案。）
    """
    client = FakeM1Client()
    run_dispatch(
        _dispatch("unit-state-noreason-001"),
        dispatch_id="unit-state-noreason-1",
        client=client,
        fact_log=tmp_path / "chain.jsonl",
        worker=RecordingWorker(success=False, reason_kind=""),
    )

    call = client.finish_calls[0]
    assert call["status"] == "failed"
    assert call["reason"] == "tool_error"


# ─── 5. 无 worker ⇒ 不 start、不 finish（回归）─────────────────────────


def test_no_worker_means_no_start_and_no_finish(tmp_path: Path) -> None:
    """**没给 worker** ⇒ 既不 `start` 也不 `finish`（行为与 T3a 一字不差）。

    **为什么**：没 worker 就没人要跑 ⇒ run 停在 `created` 是**如实**的，
    不是「漏结案」。
    """
    client = FakeM1Client()
    result = run_dispatch(
        _dispatch("unit-state-noworker-001"),
        dispatch_id="unit-state-noworker-1",
        client=client,
        fact_log=tmp_path / "chain.jsonl",
    )

    assert client.calls == ["start_run"], client.calls
    assert client.finish_calls == []
    assert set(result) == {"run_id", "created", "dispatch_id", "event_id"}

    # 事实日志仍是一行（起 run 那行）
    facts = read_facts(tmp_path / "chain.jsonl")
    assert len(facts) == 1, facts


# ─── 6~7. start / finish 失败 ⇒ 业务结果不丢 ────────────────────────────


def test_start_failure_keeps_worker_result_and_logs_ok_false(tmp_path: Path) -> None:
    """`start` 抛 `M1ClientError` ⇒ worker 仍跑、结果照返、事实日志有 `ok:false`。"""
    client = FakeM1Client(
        start_error=M1ClientError("M1 挂了", status=503, body="boom")
    )
    worker = RecordingWorker(success=True, reason_kind="completed")

    result = run_dispatch(
        _dispatch("unit-state-startfail-001"),
        dispatch_id="unit-state-startfail-1",
        client=client,
        fact_log=tmp_path / "chain.jsonl",
        worker=worker,
    )

    # worker 照跑、结果照返
    assert worker.calls == ["只回复两个字符：OK"]
    assert result["worker"]["success"] is True
    assert result["worker"]["reason_kind"] == "completed"

    # 事实日志的 worker 行挂着一段 `m1_state`（ok:false + http_status）
    facts = read_facts(tmp_path / "chain.jsonl")
    assert len(facts) == 2, facts
    state = facts[1]["m1_state"]
    assert state["stage"] == "m1_state"
    assert state["ok"] is False
    assert state["http_status"] == 503
    assert "M1 挂了" in state["error"]


def test_finish_failure_keeps_worker_result_and_logs_ok_false(tmp_path: Path) -> None:
    """`finish` 抛错 ⇒ worker 的结果**不丢**（照常返回），事实日志 `ok:false`。"""
    client = FakeM1Client(
        finish_error=M1ClientError(
            "非法转移", status=409, body='{"error":{"code":"illegal_transition"}}'
        )
    )

    result = run_dispatch(
        _dispatch("unit-state-finishfail-001"),
        dispatch_id="unit-state-finishfail-1",
        client=client,
        fact_log=tmp_path / "chain.jsonl",
        worker=RecordingWorker(success=True, reason_kind="completed"),
    )

    # 业务结果照返（**不抛**）
    assert result["worker"]["success"] is True

    facts = read_facts(tmp_path / "chain.jsonl")
    state = facts[1]["m1_state"]
    assert state["ok"] is False
    assert state["http_status"] == 409
    # M1 的业务错误码被带出来（能定位是「转移非法」还是「已终态」）
    assert state["error_code"] == "illegal_transition"


def test_m1_state_is_recorded_on_success(tmp_path: Path) -> None:
    """成功 ⇒ 事实日志里那段 `m1_state` 是 `ok:true` + 最终状态（**可核**）。"""
    client = FakeM1Client()
    run_dispatch(
        _dispatch("unit-state-ok-001"),
        dispatch_id="unit-state-ok-1",
        client=client,
        fact_log=tmp_path / "chain.jsonl",
        worker=RecordingWorker(success=True, reason_kind="completed"),
    )

    facts = read_facts(tmp_path / "chain.jsonl")
    state = facts[1]["m1_state"]
    assert state == {
        "stage": "m1_state",
        "ok": True,
        "final_status": "succeeded",
        "reason": "completed",
    }


def test_fact_log_row_count_stays_two(tmp_path: Path) -> None:
    """**行数仍是 2**（建 run + worker 结果）—— `m1_state` 挂在 worker 行上，不另起一行。

    这是既有对外约定（`tests/integration/` 多处按行数断言）⇒ 不许被这一单改掉。
    """
    client = FakeM1Client()
    run_dispatch(
        _dispatch("unit-state-rows-001"),
        dispatch_id="unit-state-rows-1",
        client=client,
        fact_log=tmp_path / "chain.jsonl",
        worker=RecordingWorker(success=True, reason_kind="completed"),
    )

    facts = read_facts(tmp_path / "chain.jsonl")
    assert len(facts) == 2, facts
    assert facts[0]["terminal"] if "terminal" in facts[0] else True  # 第一行没有 terminal
    assert facts[1]["terminal"] == "worker_result"


# ─── 8~9. 审批路径：只 finish、不 start；deny 不 finish ─────────────────


def test_approval_approve_finishes_but_does_not_start(tmp_path: Path) -> None:
    """审批 approve ⇒ **只 `finish`、不 `start`**（resume 已把状态推到 `running`）。

    **为什么不能再 start**：M1 的 `start` 只允许从 `created` 发起
    （`waiting_approval` 上 start ⇒ 409）⇒ approve 之后再 start 必然失败。
    """
    client = FakeM1Client()
    store = ContextStore(tmp_path / "context")
    worker = RecordingWorker(success=True, reason_kind="completed")

    result = resolve_approval(
        "approve",
        client=client,
        run_id="run_fake_001",
        item_id="unit-state-approve-item",
        context_store=store,
        worker=worker,
        prompt="只回复两个字符：OK",
        title="需要审批",
        dispatch_id="unit-state-approve-1",
        fact_log=tmp_path / "chain.jsonl",
    )

    assert result["decision"] == "approve"
    assert worker.calls == ["只回复两个字符：OK"]

    # **没有** start_execution
    assert "start_execution" not in client.calls, client.calls
    assert client.calls == ["resume_run", "finish_execution"], client.calls
    assert len(client.finish_calls) == 1
    assert client.finish_calls[0]["status"] == "succeeded"
    assert client.finish_calls[0]["reason"] == "completed"

    # 事实日志里那行 worker 结果带 `m1_state`（ok:true）
    facts = read_facts(tmp_path / "chain.jsonl")
    assert facts[0]["m1_state"]["ok"] is True


def test_approval_deny_does_not_finish(tmp_path: Path) -> None:
    """审批 deny ⇒ **不 finish**（M1 自己已经把 run 结成 `failed(approval_denied)`）。"""
    client = FakeM1Client()
    store = ContextStore(tmp_path / "context")

    result = resolve_approval(
        "deny",
        client=client,
        run_id="run_fake_001",
        item_id="unit-state-deny-item",
        context_store=store,
        prompt="只回复两个字符：OK",
        title="需要审批",
        dispatch_id="unit-state-deny-1",
        fact_log=tmp_path / "chain.jsonl",
    )

    assert result["decision"] == "deny"
    assert result["worker"] is None
    assert "finish_execution" not in client.calls, client.calls
    assert client.calls == ["resume_run"], client.calls

    # 事实日志：deny 不跑 worker ⇒ 一行都没有
    assert read_facts(tmp_path / "chain.jsonl") == []


# ─── 10. detail 截断 ───────────────────────────────────────────────────


def test_detail_longer_than_limit_is_truncated(tmp_path: Path) -> None:
    """worker 文本超 500 字 ⇒ `detail` 被截到 `M1_DETAIL_MAX`（M1 侧超了会回 400）。"""
    client = FakeM1Client()
    long_text = "长" * (M1_DETAIL_MAX + 200)

    run_dispatch(
        _dispatch("unit-state-detail-001"),
        dispatch_id="unit-state-detail-1",
        client=client,
        fact_log=tmp_path / "chain.jsonl",
        worker=RecordingWorker(success=True, reason_kind="completed", text=long_text),
    )

    detail = client.finish_calls[0]["detail"]
    assert detail is not None
    # 本地安全上限（T11h）：**不许**再发一个会被 M1 判「超长」的 detail。
    assert len(detail) == M1_DETAIL_SAFE_MAX, len(detail)
    assert len(detail) <= M1_DETAIL_MAX, len(detail)
    assert detail.endswith("…"), "截断后应带省略号"


def test_detail_is_not_sent_when_worker_has_no_text(tmp_path: Path) -> None:
    """worker 没产出文本 ⇒ `detail` **不传**（没的东西不许编一个空串冒充）。"""
    client = FakeM1Client()

    run_dispatch(
        _dispatch("unit-state-nodetail-001"),
        dispatch_id="unit-state-nodetail-1",
        client=client,
        fact_log=tmp_path / "chain.jsonl",
        worker=RecordingWorker(success=True, reason_kind="completed", text=""),
    )

    assert client.finish_calls[0]["detail"] is None


def test_usage_is_translated_to_m1_four_dimensions(tmp_path: Path) -> None:
    """dsh 的 `totalTokens` ⇒ M1 的 `tokens`（**显式改名**，不猜）。

    **为什么不能原样透传**：M1 的 `usage` 读的是 `tokens` / `steps` /
    `tool_calls` / `cost_micro_usd` ⇒ 原样送 `totalTokens` ⇒ M1 一个键都读不到
    （缺省 0）⇒ 等于「上报了 0」= 造假数。
    """
    client = FakeM1Client()

    run_dispatch(
        _dispatch("unit-state-usage-001"),
        dispatch_id="unit-state-usage-1",
        client=client,
        fact_log=tmp_path / "chain.jsonl",
        worker=RecordingWorker(
            success=True,
            reason_kind="completed",
            usage={
                "inputTokens": 2538,
                "outputTokens": 2,
                "cacheReadTokens": 17920,
                "cacheWriteTokens": 0,
                "totalTokens": 20460,
            },
        ),
    )

    usage = client.finish_calls[0]["usage"]
    assert usage is not None
    assert usage["tokens"] == 20460
    # worker 没报 steps / tool_calls ⇒ **不编**（不发这两个键）
    assert "steps" not in usage
    assert "tool_calls" not in usage


def test_usage_absent_when_worker_reports_none(tmp_path: Path) -> None:
    """worker 没报 usage ⇒ `usage` **不传**（没上报 ≠ 上报 0）。"""
    client = FakeM1Client()

    run_dispatch(
        _dispatch("unit-state-nousage-001"),
        dispatch_id="unit-state-nousage-1",
        client=client,
        fact_log=tmp_path / "chain.jsonl",
        worker=RecordingWorker(success=True, reason_kind="completed", usage={}),
    )

    assert client.finish_calls[0]["usage"] is None


# ─── worker 自己炸了 ⇒ run 不许停在 `running`（孤儿 run）────────────────


def test_worker_raising_finishes_run_as_failed_then_reraises(tmp_path: Path) -> None:
    """worker 自己抛异常 ⇒ 先把 run 结成 `failed/tool_error`，再**原样**抛出去。

    **为什么**：worker 崩了但 run 还停在 `running` ⇒ M1 里留一个**永远没人管**
    的孤儿 run ⇒ 必须先结案。
    """
    client = FakeM1Client()

    def _boom(prompt: str) -> WorkerResult:
        raise RuntimeError("worker 炸了")

    with pytest.raises(RuntimeError, match="worker 炸了"):
        run_dispatch(
            _dispatch("unit-state-boom-001"),
            dispatch_id="unit-state-boom-1",
            client=client,
            fact_log=tmp_path / "chain.jsonl",
            worker=_boom,
        )

    assert len(client.finish_calls) == 1
    assert client.finish_calls[0]["status"] == "failed"
    assert client.finish_calls[0]["reason"] == "tool_error"


# ─── T11h（§2.1）：detail 的截断口径 ───────────────────────────────────


def test_detail_for_worker_truncates_to_safe_max() -> None:
    """超长文本 ⇒ `_detail_for_worker` 截到 ≤ `M1_DETAIL_SAFE_MAX` 且带省略号。

    **为什么留余量（480 而不是 500）**：M1 硬上限是 500，口径是 UTF-16
    ⇒ 宁可少报，不许卡死（真机事故：501 字 ⇒ 400 ⇒ run 卡在 `running`）。
    """
    out = _detail_for_worker("x" * 1000)
    assert out is not None
    assert len(out) <= M1_DETAIL_SAFE_MAX, len(out)
    assert out.endswith("…"), "截断后应带省略号"


def test_detail_for_worker_keeps_short_text_untouched() -> None:
    """短文本 ⇒ **原样返回**（不加省略号）。"""
    assert _detail_for_worker("short") == "short"


def test_detail_for_worker_none_returns_none() -> None:
    """`None` ⇒ 返回 `None`（不传 detail —— 没的东西不许编）。"""
    assert _detail_for_worker(None) is None


def test_detail_for_worker_blank_returns_none() -> None:
    """空串 / 纯空白 ⇒ 返回 `None`（同「没东西」）。"""
    assert _detail_for_worker("") is None
    assert _detail_for_worker("   \n ") is None


def test_detail_for_worker_counts_utf16_units_like_m1() -> None:
    """**回归真机事故**：M1 按 UTF-16 code unit 数「字」⇒ 非 BMP 字符算 2。

    纯按 Python 码点截 ⇒ 480 个 emoji 在 M1 那边是 960 ⇒ 还是 400
    ⇒ 截断必须按 **UTF-16** 口径算。
    """
    out = _detail_for_worker("\U0001f600" * 1000)
    assert out is not None
    assert len(out.encode("utf-16-le")) // 2 <= M1_DETAIL_SAFE_MAX
    assert out.endswith("…")


def test_detail_for_worker_never_exceeds_m1_hard_limit() -> None:
    """任何输入 ⇒ 发给 M1 的 detail 都不超过 M1 的硬上限（500 字）。

    **这是「不许再卡 running」的底线**：本地截过的 ⇒ M1 一定收得下。
    """
    for text in ("a" * 5000, "字" * 5000, "\U0001f600" * 5000, "a" * 499 + "\U0001f600"):
        out = _detail_for_worker(text)
        assert out is not None
        assert len(out) <= M1_DETAIL_MAX, len(out)
        assert len(out.encode("utf-16-le")) // 2 <= M1_DETAIL_MAX


def test_finish_detail_is_utf16_safe_for_emoji_text(tmp_path: Path) -> None:
    """真机那条路：worker 答复里带 emoji ⇒ 发给 M1 的 detail 仍**不超长**。"""
    client = FakeM1Client()

    run_dispatch(
        _dispatch("unit-state-emoji-001"),
        dispatch_id="unit-state-emoji-1",
        client=client,
        fact_log=tmp_path / "chain.jsonl",
        worker=RecordingWorker(
            success=True, reason_kind="completed", text="\U0001f600" * 1000
        ),
    )

    detail = client.finish_calls[0]["detail"]
    assert detail is not None
    # **按 M1 的口径**（UTF-16）算，而不是 Python 的码点
    assert len(detail.encode("utf-16-le")) // 2 <= M1_DETAIL_SAFE_MAX


# ─── T11h（§2.2）：finish 400 兜底 ─────────────────────────────────────


def test_finish_400_retries_once_without_detail_and_succeeds(tmp_path: Path) -> None:
    """finish 第一次 400 ⇒ **自动以 `detail=None` 重试** ⇒ 成功（事实日志可核）。"""
    client = FakeM1Client(
        finish_errors=[
            M1ClientError(
                "detail 超长", status=400, body='{"error":{"code":"bad_request"}}'
            ),
            None,
        ]
    )

    result = run_dispatch(
        _dispatch("unit-state-retry400-001"),
        dispatch_id="unit-state-retry400-1",
        client=client,
        fact_log=tmp_path / "chain.jsonl",
        worker=RecordingWorker(success=True, reason_kind="completed"),
    )

    # 重试过一次 ⇒ 两次 finish，第二次**不带 detail**
    assert len(client.finish_calls) == 2, client.finish_calls
    assert client.finish_calls[1]["detail"] is None
    assert client.finish_calls[1]["status"] == "succeeded"

    # 业务结果照返
    assert result["worker"]["success"] is True

    # 事实日志标了 `retried_without_detail`（**可核**）
    facts = read_facts(tmp_path / "chain.jsonl")
    state = facts[1]["m1_state"]
    assert state["ok"] is True
    assert state["retried_without_detail"] is True


def test_finish_409_is_not_retried(tmp_path: Path) -> None:
    """finish 回 409 ⇒ **不重试**（只调一次），业务结果照返。

    **为什么 409 不重试**：409 是状态机不允许（`illegal_transition` /
    `already_terminal`）⇒ 再发一次结果一样 ⇒ 重试无意义。
    """
    client = FakeM1Client(
        finish_error=M1ClientError(
            "非法转移", status=409, body='{"error":{"code":"illegal_transition"}}'
        )
    )

    result = run_dispatch(
        _dispatch("unit-state-finish409-001"),
        dispatch_id="unit-state-finish409-1",
        client=client,
        fact_log=tmp_path / "chain.jsonl",
        worker=RecordingWorker(success=True, reason_kind="completed"),
    )

    # **只调一次**
    assert len(client.finish_calls) == 1, client.finish_calls
    # 业务结果照返
    assert result["worker"]["success"] is True

    facts = read_facts(tmp_path / "chain.jsonl")
    state = facts[1]["m1_state"]
    assert state["ok"] is False
    assert state["http_status"] == 409


def test_finish_400_twice_logs_both_errors_and_keeps_result(tmp_path: Path) -> None:
    """两次都 400 ⇒ 事实日志带**两次**错误摘要，worker 的结果仍返回。"""
    client = FakeM1Client(
        finish_errors=[
            M1ClientError(
                "第一次 400", status=400, body='{"error":{"code":"bad_request"}}'
            ),
            M1ClientError(
                "第二次 400", status=400, body='{"error":{"code":"bad_request"}}'
            ),
        ]
    )

    result = run_dispatch(
        _dispatch("unit-state-retry400x2-001"),
        dispatch_id="unit-state-retry400x2-1",
        client=client,
        fact_log=tmp_path / "chain.jsonl",
        worker=RecordingWorker(success=True, reason_kind="completed"),
    )

    assert len(client.finish_calls) == 2, client.finish_calls
    # 业务结果仍返回（**不吞**）
    assert result["worker"]["success"] is True

    facts = read_facts(tmp_path / "chain.jsonl")
    state = facts[1]["m1_state"]
    assert state["ok"] is False
    assert state["attempts"] == 2
    assert len(state["errors"]) == 2, state
    assert "第一次 400" in state["errors"][0]["error"]
    assert "第二次 400" in state["errors"][1]["error"]
    assert state["errors"][1]["detail_removed"] is True


def test_finish_500_is_not_retried(tmp_path: Path) -> None:
    """finish 回 5xx ⇒ **不重试**（留给上层 —— R4：重试策略在链/调度层）。"""
    client = FakeM1Client(
        finish_error=M1ClientError("M1 挂了", status=503, body="boom")
    )

    run_dispatch(
        _dispatch("unit-state-finish503-001"),
        dispatch_id="unit-state-finish503-1",
        client=client,
        fact_log=tmp_path / "chain.jsonl",
        worker=RecordingWorker(success=True, reason_kind="completed"),
    )

    assert len(client.finish_calls) == 1, client.finish_calls
    facts = read_facts(tmp_path / "chain.jsonl")
    assert facts[1]["m1_state"]["http_status"] == 503
