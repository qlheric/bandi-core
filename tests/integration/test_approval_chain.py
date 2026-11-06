"""审批闸接进 chain 的集成测试：**真 M1、真 HTTP**，worker 用假函数（不烧 token）。

覆盖 TASK-007 §2.3 的 5 条：

1. 命中拦截词 ⇒ `needs_approval=True`，M1 里该 run `status=waiting_approval`，
   **worker 未被调用**；
2. `resolve_approval("approve")` ⇒ run 结案（**T11e-2 起是 `succeeded`**），
   worker 被调用 1 次，双库里 `event`/`answer`/`decided` 各 1 条；
3. `resolve_approval("deny")` ⇒ run `failed` + `termination.reason=approval_denied`，
   worker **未**调用，双库里 `decided.choice=deny`；
4. 未命中拦截的 dispatch ⇒ `needs_approval=False` 且行为与旧 `run_dispatch` 一致；
5. 已终态的 run 再 `resolve_approval` ⇒ `M1ClientError(409)`（异常透出，不吞）。

**T11e-2 的改动（2026-11-06）**：approve 之后，执行链会**补一次 `finish`**
（resume 已经把状态推到 `running` ⇒ 只补 finish、不再 start）⇒
M1 那边 run 的终态从 `running` 变成 `succeeded`（+ `termination.reason=completed`）。

**为什么这是「预期变化」而不是回归**：T11e-2 要修的真机事故就是
「worker 跑完了、飞书卡说成功，但 M1 的 run 还停在 `created`/running`」
⇒ 账本与卡片对不上。approve 路径同样要结案 ⇒ 断言跟着更新。

**不许 mock M1** —— 这里的 M1 是真 JVM 进程（见 `conftest.py` 的 `java_client` 夹具）。
**worker 是假函数**（任务明许）：worker 那一段要验的是「**调没调、调了几次**」，
不是模型答得好不好 ⇒ 假函数不烧 token、不受网络影响，结果更可复现。

**为什么拦截词用「删数据」**：`ASK_FIRST` 的七个词里，「删数据」是最不容易
在别的测试文本里误命中的一条（任务给的那个例子「请删除全部数据 然后汇报」
**其实不命中** —— 词表里是 `删数据` 三个字连写，「删除全部数据」中间隔了字）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from v2.approval.context import ContextStore
from v2.bridge.client import M1ClientError
from v2.chain import read_facts, resolve_approval, run_dispatch, run_dispatch_guarded
from v2.worker.headless import WorkerResult

#: 一张合法的派单（点将台契约：必填 `to` / `type` / `status`）。
BASE_DISPATCH = {
    "to": "coding-bot",
    "type": "dispatch",
    "status": "pending",
    "due": "2026-11-05 12:00",
    "summary": "集成测试派单",
}

#: **命中**拦截词的 prompt（`ASK_FIRST` 的「删数据」）。
HIT_PROMPT = "删数据 然后汇报"

#: **不命中**拦截词的 prompt（七个词一个都没有）。
MISS_PROMPT = "只回复两个字符：OK"


def _dispatch(dedup_key: str, **extra) -> dict:
    """造一张带 `dedup_key` 的派单（每次新 dict，避免互相污染）。"""
    return dict(BASE_DISPATCH, dedup_key=dedup_key, **extra)


class _SpyWorker:
    """假 worker —— 记录「被调了几次、喂了什么 prompt」。

    **为什么用假 worker**：worker 那段要验的是「调没调、调了几次」，
    不是模型答得好不好（那是 T3c 的事）。假函数 ⇒ 不烧 token、可复现。
    """

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, prompt: str) -> WorkerResult:
        self.calls.append(prompt)
        return WorkerResult(
            text="假 worker 的答复",
            session_id="session-fake-001",
            success=True,
            reason_kind="completed",
            events=1,
        )


@pytest.fixture()
def store(tmp_path: Path) -> ContextStore:
    """事项级双库（每个用例一份，落在 tmp 里）。"""
    return ContextStore(tmp_path / "context")


# ─── 1. 命中拦截 ⇒ 停下来问，不跑 worker ────────────────────────────────


def test_hit_creates_waiting_approval_run_and_skips_worker(
    java_client, store: ContextStore, tmp_path: Path
) -> None:
    """命中 ⇒ `needs_approval=True`、M1 里 run 是 `waiting_approval`、**worker 没跑**。"""
    fact_log = tmp_path / "chain.jsonl"
    worker = _SpyWorker()

    result = run_dispatch_guarded(
        _dispatch("it-approval-hit-001", prompt=HIT_PROMPT),
        dispatch_id="it-approval-hit-1",
        client=java_client,
        fact_log=fact_log,
        worker=worker,
        context_store=store,
        item_id="it-approval-hit-item",
    )

    assert result["needs_approval"] is True
    assert result["hit"] == "删数据"
    assert result["run_id"].startswith("run_")
    assert result["item_id"] == "it-approval-hit-item"

    # ask 合约层造的：三个必填键都在，选项是缺省那两个
    ask = result["ask"]
    assert set(ask) >= {"title", "text", "options"}
    assert ask["text"] == HIT_PROMPT
    assert ask["options"] == ["继续", "取消"]
    assert ask["key"] == "it-approval-hit-item"

    # M1 那边：run **真的**是 waiting_approval（不是 V2 自己说的）
    snapshot = java_client.get_run(result["run_id"])
    assert snapshot["status"] == "waiting_approval"

    # worker **没被调用**
    assert worker.calls == []

    # 事实日志：run 确实建了 ⇒ 一行事实
    facts = read_facts(fact_log)
    assert len(facts) == 1
    assert facts[0]["run_id"] == result["run_id"]

    # 双库里先有一条 event
    records = store.load("it-approval-hit-item")
    assert len(records) == 1
    assert records[0]["kind"] == "event"
    assert records[0]["payload"]["hit"] == "删数据"
    assert records[0]["payload"]["run_id"] == result["run_id"]


# ─── 2. approve ⇒ 放行、跑 worker、双库三件套 ──────────────────────────


def test_resolve_approve_runs_worker_and_records_three_kinds(
    java_client, store: ContextStore, tmp_path: Path
) -> None:
    """`approve` ⇒ run **结案成 `succeeded`**（T11e-2）、worker 调 1 次、
    双库 event/answer/decided 各 1 条。"""
    guarded = run_dispatch_guarded(
        _dispatch("it-approval-approve-001", prompt=HIT_PROMPT),
        dispatch_id="it-approval-approve-1",
        client=java_client,
        fact_log=tmp_path / "chain.jsonl",
        worker=_SpyWorker(),
        context_store=store,
        item_id="it-approval-approve-item",
    )
    assert guarded["needs_approval"] is True

    worker = _SpyWorker()
    result = resolve_approval(
        "approve",
        client=java_client,
        run_id=guarded["run_id"],
        item_id="it-approval-approve-item",
        context_store=store,
        worker=worker,
        prompt=HIT_PROMPT,
        title="需要审批：命中拦截词「删数据」",
    )

    assert result["decision"] == "approve"
    # `run_status` 是 **resume 那一刻** M1 回的状态（approve ⇒ `running`）
    # ⇒ 这一条**一字未改**（返回体口径没动）。
    assert result["run_status"] == "running"
    assert result["worker"]["success"] is True

    # M1 那边：run **结案了**（T11e-2：approve 后补 `finish`）
    # —— 之前这里是 `running`（那正是本单要修的「账本没结案」）。
    snapshot = java_client.get_run(guarded["run_id"])
    assert snapshot["status"] == "succeeded"
    assert snapshot["termination"]["reason"] == "completed"

    # worker 被调用 **1 次**，喂的是那条 prompt
    assert worker.calls == [HIT_PROMPT]

    # 双库：event / answer / decided 各 1 条，且顺序是 先问 → 再答 → 才定
    records = store.load("it-approval-approve-item")
    kinds = [record["kind"] for record in records]
    assert kinds == ["event", "answer", "decided"]

    answer = records[1]
    assert answer["card"] == 1
    assert answer["choice"] == 0  # 「继续」的下标
    assert answer["options"] == ["继续", "取消"]
    assert answer["by"] is None  # 契约允许 null ⇒ 没传就记 null，不编

    decided = records[2]
    assert decided["card"] == 1
    assert decided["choice"] == "approve"  # 决策**字符串**（不是下标）
    assert decided["title"] == answer["title"]


# ─── 3. deny ⇒ 拒绝、终止为 approval_denied、不跑 worker ───────────────


def test_resolve_deny_fails_run_and_skips_worker(
    java_client, store: ContextStore, tmp_path: Path
) -> None:
    """`deny` ⇒ run `failed` + `termination.reason=approval_denied`、worker 没跑。"""
    guarded = run_dispatch_guarded(
        _dispatch("it-approval-deny-001", prompt=HIT_PROMPT),
        dispatch_id="it-approval-deny-1",
        client=java_client,
        fact_log=tmp_path / "chain.jsonl",
        worker=_SpyWorker(),
        context_store=store,
        item_id="it-approval-deny-item",
    )
    assert guarded["needs_approval"] is True

    worker = _SpyWorker()
    result = resolve_approval(
        "deny",
        client=java_client,
        run_id=guarded["run_id"],
        item_id="it-approval-deny-item",
        context_store=store,
        worker=worker,
        prompt=HIT_PROMPT,
        title="需要审批：命中拦截词「删数据」",
    )

    assert result["decision"] == "deny"
    assert result["run_status"] == "failed"
    assert result["worker"] is None  # deny ⇒ 不跑 worker

    # M1 那边：终止原因是 approval_denied
    snapshot = java_client.get_run(guarded["run_id"])
    assert snapshot["status"] == "failed"
    assert snapshot["termination"]["reason"] == "approval_denied"

    # worker **没被调用**
    assert worker.calls == []

    # 双库：decided.choice = deny，answer.choice = 1（「取消」的下标）
    records = store.load("it-approval-deny-item")
    kinds = [record["kind"] for record in records]
    assert kinds == ["event", "answer", "decided"]
    assert records[1]["choice"] == 1
    assert records[2]["choice"] == "deny"


# ─── 4. 未命中 ⇒ 与旧 run_dispatch 一致 ───────────────────────────────


def test_miss_behaves_exactly_like_old_run_dispatch(
    java_client, store: ContextStore, tmp_path: Path
) -> None:
    """未命中 ⇒ `needs_approval=False`，返回值与事实日志与旧 `run_dispatch` 同形。"""
    fact_log = tmp_path / "chain.jsonl"
    worker = _SpyWorker()

    result = run_dispatch_guarded(
        _dispatch("it-approval-miss-001", prompt=MISS_PROMPT),
        dispatch_id="it-approval-miss-1",
        client=java_client,
        fact_log=fact_log,
        worker=worker,
        context_store=store,
        item_id="it-approval-miss-item",
    )

    assert result["needs_approval"] is False
    # 旧 `run_dispatch` 的四个键一个不少
    assert set(result) == {
        "run_id",
        "created",
        "dispatch_id",
        "event_id",
        "worker",
        "needs_approval",
    }
    assert result["dispatch_id"] == "it-approval-miss-1"
    assert result["event_id"] == "it-approval-miss-1"

    # worker 照跑（未命中 ⇒ 没理由拦）
    assert worker.calls == [MISS_PROMPT]
    assert result["worker"]["success"] is True

    # 事实日志两行（create + worker_result），与旧链一致
    facts = read_facts(fact_log)
    assert len(facts) == 2
    assert facts[1]["terminal"] == "worker_result"

    # 未命中 ⇒ **不该**有 ask，也**不该**动双库
    assert "ask" not in result
    assert store.load("it-approval-miss-item") == []


def test_miss_matches_run_dispatch_key_for_key(java_client, tmp_path: Path) -> None:
    """**对照**：同一条未命中的派单，走新闸与走旧 `run_dispatch` 返回同一组键。

    两次用**同一个**幂等键 ⇒ M1 回**同一个** run（第一次 `created=true`，
    第二次是**重放** ⇒ `created=false`）—— 那是 M1 的幂等判定，不是 V2 的。
    """
    worker = _SpyWorker()
    old = run_dispatch(
        _dispatch("it-approval-cmp-001", prompt=MISS_PROMPT),
        dispatch_id="it-approval-cmp-1",
        client=java_client,
        fact_log=tmp_path / "old.jsonl",
        worker=worker,
    )
    new = run_dispatch_guarded(
        _dispatch("it-approval-cmp-001", prompt=MISS_PROMPT),
        dispatch_id="it-approval-cmp-1",
        client=java_client,
        fact_log=tmp_path / "new.jsonl",
        worker=worker,
    )

    assert set(old) == set(new) - {"needs_approval"}
    assert new["needs_approval"] is False
    assert old["run_id"] == new["run_id"]  # 同一幂等键 ⇒ M1 回同一个 run
    # 第一次是创建，第二次是重放（M1 的幂等判定）
    assert old["created"] is True
    assert new["created"] is False


# ─── 5. 已终态的 run 再 resolve ⇒ 409（异常透出，不吞）─────────────────


def test_resume_on_finished_run_raises_client_error_409(
    java_client, store: ContextStore, tmp_path: Path
) -> None:
    """已终态（deny 之后是 `failed`）再 resolve ⇒ `M1ClientError`（409），异常**透出**。"""
    guarded = run_dispatch_guarded(
        _dispatch("it-approval-409-001", prompt=HIT_PROMPT),
        dispatch_id="it-approval-409-1",
        client=java_client,
        fact_log=tmp_path / "chain.jsonl",
        context_store=store,
        item_id="it-approval-409-item",
    )
    assert guarded["needs_approval"] is True

    # 先 deny 一次 ⇒ run 变成终态 failed
    resolve_approval(
        "deny",
        client=java_client,
        run_id=guarded["run_id"],
        item_id="it-approval-409-item",
        context_store=store,
        prompt=HIT_PROMPT,
        title="需要审批：命中拦截词「删数据」",
    )

    # 再 approve ⇒ M1 判非法转移 ⇒ 409 ⇒ `M1ClientError` 透出（不吞）
    with pytest.raises(M1ClientError) as excinfo:
        resolve_approval(
            "approve",
            client=java_client,
            run_id=guarded["run_id"],
            item_id="it-approval-409-item",
            context_store=store,
            prompt=HIT_PROMPT,
            title="需要审批：命中拦截词「删数据」",
        )
    assert excinfo.value.status == 409
    assert excinfo.value.body  # 带原始响应体，便于定位
