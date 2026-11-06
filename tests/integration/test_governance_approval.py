"""治理接进**审批放行**（`resolve_approval`）的集成测试：**真起 M1、真 HTTP**。

覆盖 TASK-015 §3 的 4 条：

1. **无心跳 governor ⇒ 拦下**：抛 `GovernanceBlocked`，且该 run 的状态**仍然停在
   `waiting_approval`**（**resume 根本没发出去** —— 这是与
   `run_dispatch_guarded` 最不一样的地方：那条路是「不许建 run」，这条是
   「不许放行已有的 run」）；
2. **switch=off ⇒ 同样拦下**，run 状态**仍然 `waiting_approval`**；
3. **心跳 + on ⇒ 放行**：run 放行后**结案成 `succeeded`**（**T11e-2 起**）、
   worker 调 1 次、`usage.jsonl` 出现该 run（`cost_micro_usd` 为 `null`）；
4. **缺省 governor ⇒ 与旧行为一致**（返回值键集、双库三条记录、run 状态）。

**T11e-2 的改动（2026-11-06）**：approve 之后执行链会**补一次 `finish`**
（resume 已把状态推到 `running` ⇒ 只补 finish、不再 start）⇒
M1 那边 run 的终态从 `running` 变成 `succeeded`（+ `termination.reason=completed`）。

**为什么这是「预期变化」而不是回归**：T11e-2 要修的真机事故就是
「worker 跑完了、飞书卡说成功，但 M1 的 run 没结案」⇒ approve 路径同样要结案。

**不许 mock M1** —— 这里的 M1 是真 JVM 进程（见 `conftest.py` 的 `java_client` 夹具）。
**worker 是假函数**（任务明许）：worker 那段要验的是「**记没记账、拦没拦住**」，
不是模型答得好不好 ⇒ 假函数不烧 token、不受网络影响，结果更可复现。

**「run 状态仍 waiting_approval」怎么证**：直接问 M1（`client.get_run(run_id)`）
—— 这不是 V2 自己说的状态，是 M1 那边的真快照。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from v2.approval.context import ContextStore
from v2.chain import GovernanceBlocked, resolve_approval, run_dispatch_guarded
from v2.governance.state import Governor, Switch
from v2.worker.headless import WorkerResult

#: 一张合法的派单（点将台契约：必填 `to` / `type` / `status`）。
BASE_DISPATCH = {
    "to": "coding-bot",
    "type": "dispatch",
    "status": "pending",
    "due": "2026-11-05 12:00",
    "summary": "集成测试派单",
}

#: **命中**拦截词的 prompt（`ASK_FIRST` 的「删数据」）⇒ 先停下来问。
HIT_PROMPT = "删数据 然后汇报"

#: dsh headless 实报的 usage 键名（见 RESULT-004 §3）—— 治理账目的 5 键是
#: `input/output/cacheRead/cacheWrite/total` ⇒ 链上要做**显式改名**。
DSH_USAGE = {
    "inputTokens": 2538,
    "outputTokens": 2,
    "cacheReadTokens": 17920,
    "cacheWriteTokens": 0,
    "totalTokens": 20460,
}


def _dispatch(dedup_key: str, **extra) -> dict:
    """造一张带 `dedup_key` 的派单（每次新 dict，避免互相污染）。"""
    return dict(BASE_DISPATCH, dedup_key=dedup_key, **extra)


class _FakeWorker:
    """假 worker —— 上报固定 usage，记录「被调了几次、喂了什么 prompt」。

    **为什么用假 worker**：任务明许。worker 那段要验的是「**记没记账、拦没拦住**」，
    不是模型答得好不好 ⇒ 假函数 ⇒ 不烧 token、可复现。
    """

    def __init__(self, usage: dict | None = None) -> None:
        self.usage = usage if usage is not None else {}
        self.calls: list[str] = []

    def __call__(self, prompt: str) -> WorkerResult:
        self.calls.append(prompt)
        return WorkerResult(
            text="假 worker 的答复",
            session_id="session-gov-approve-fake-001",
            usage=dict(self.usage),
            success=True,
            reason_kind="completed",
            events=1,
        )


@pytest.fixture()
def store(tmp_path: Path) -> ContextStore:
    """事项级双库（每个用例一份，落在 tmp 里）。"""
    return ContextStore(tmp_path / "context")


def _ask_and_wait(
    java_client,
    store: ContextStore,
    tmp_path: Path,
    *,
    dedup_key: str,
    item_id: str,
) -> dict:
    """先走审批闸：建一个 `waiting_approval` 的 run（**不**放行）。"""
    guarded = run_dispatch_guarded(
        _dispatch(dedup_key, prompt=HIT_PROMPT),
        dispatch_id=f"{item_id}-ask",
        client=java_client,
        fact_log=tmp_path / "chain.jsonl",
        context_store=store,
        item_id=item_id,
    )
    assert guarded["needs_approval"] is True
    assert guarded["hit"] == "删数据"
    # M1 那边确实是「等人批」的初始态
    assert java_client.get_run(guarded["run_id"])["status"] == "waiting_approval"
    return guarded


# ─── 1. fail-closed：无心跳 ⇒ 拦下，run 状态**仍 waiting_approval** ─────


def test_no_heartbeat_blocks_approval_and_run_stays_waiting_approval(
    java_client, store: ContextStore, tmp_path: Path
) -> None:
    """**fail-closed**：governor 无心跳 ⇒ `GovernanceBlocked`，**resume 没发出去**。

    **关键证据**：run 的状态**仍然是 `waiting_approval`** —— 说明
    `client.resume_run` **压根没被调**（若调了，M1 就把它推进到 `running` 了）。
    """
    guarded = _ask_and_wait(
        java_client,
        store,
        tmp_path,
        dedup_key="it-govappr-deadman-001",
        item_id="it-govappr-deadman-item",
    )
    run_id = guarded["run_id"]

    governor = Governor(tmp_path / "governance")
    assert governor.can_start_run() is False, "没心跳 ⇒ 一律不许开跑（fail-closed）"

    worker = _FakeWorker(DSH_USAGE)

    with pytest.raises(GovernanceBlocked) as excinfo:
        resolve_approval(
            "approve",
            client=java_client,
            run_id=run_id,
            item_id="it-govappr-deadman-item",
            context_store=store,
            worker=worker,
            prompt=HIT_PROMPT,
            title="需要审批：命中拦截词「删数据」",
            governor=governor,
            governance_dir=tmp_path / "governance",
        )

    # 消息说清「为什么」：没心跳
    assert "心跳" in str(excinfo.value), f"消息要说清没心跳：{excinfo.value}"
    assert excinfo.value.switch == "on", "开关是 on ⇒ 拦住的是死人开关"
    assert excinfo.value.deadman_ok is False

    # **证据：run 状态仍是 waiting_approval**（resume 没发出去）
    snapshot = java_client.get_run(run_id)
    assert snapshot["status"] == "waiting_approval", (
        f"治理拦下后 run 状态不该变：{snapshot['status']}"
    )

    # worker 根本没被调用；双库里只有那条 event（没有 answer / decided）
    assert worker.calls == []
    records = store.load("it-govappr-deadman-item")
    assert [record["kind"] for record in records] == ["event"], (
        f"闸门拦下 ⇒ 不该记答案/决定：{records}"
    )

    # 治理没放行 ⇒ 也不该有用量账
    assert not (tmp_path / "governance" / "usage.jsonl").exists()


# ─── 2. switch=off ⇒ 同样拦下，run 状态**仍 waiting_approval** ─────────


def test_switch_off_blocks_approval_and_run_stays_waiting_approval(
    java_client, store: ContextStore, tmp_path: Path
) -> None:
    """心跳后把开关设成 `off` ⇒ 同样抛 `GovernanceBlocked`，**run 仍 waiting_approval**。"""
    guarded = _ask_and_wait(
        java_client,
        store,
        tmp_path,
        dedup_key="it-govappr-off-001",
        item_id="it-govappr-off-item",
    )
    run_id = guarded["run_id"]

    governor = Governor(tmp_path / "governance")
    governor.heartbeat()
    governor.set_switch(Switch.OFF, reason="集成测试：停手")
    assert governor.can_start_run() is False

    worker = _FakeWorker(DSH_USAGE)

    with pytest.raises(GovernanceBlocked) as excinfo:
        resolve_approval(
            "approve",
            client=java_client,
            run_id=run_id,
            item_id="it-govappr-off-item",
            context_store=store,
            worker=worker,
            prompt=HIT_PROMPT,
            title="需要审批：命中拦截词「删数据」",
            governor=governor,
            governance_dir=tmp_path / "governance",
        )

    # 消息说清是哪个开关值
    assert "off" in str(excinfo.value), f"消息要说清开关值：{excinfo.value}"
    assert excinfo.value.switch == "off"

    # **证据：run 状态仍是 waiting_approval**（resume 没发出去）
    snapshot = java_client.get_run(run_id)
    assert snapshot["status"] == "waiting_approval", (
        f"治理拦下后 run 状态不该变：{snapshot['status']}"
    )

    assert worker.calls == []
    records = store.load("it-govappr-off-item")
    assert [record["kind"] for record in records] == ["event"]


# ─── 3. 心跳 + on ⇒ 放行：run 结案、worker 调 1 次、记 usage ───────────


def test_heartbeat_and_on_approves_runs_worker_and_records_usage(
    java_client, store: ContextStore, tmp_path: Path
) -> None:
    """心跳 + `on` ⇒ 放行；run **结案成 `succeeded`**（T11e-2）、worker 调 1 次、
    `usage.jsonl` 有该 run。"""
    gov_dir = tmp_path / "governance"
    guarded = _ask_and_wait(
        java_client,
        store,
        tmp_path,
        dedup_key="it-govappr-ok-001",
        item_id="it-govappr-ok-item",
    )
    run_id = guarded["run_id"]

    governor = Governor(gov_dir)
    governor.heartbeat()
    assert governor.can_start_run() is True

    worker = _FakeWorker(DSH_USAGE)
    result = resolve_approval(
        "approve",
        client=java_client,
        run_id=run_id,
        item_id="it-govappr-ok-item",
        context_store=store,
        worker=worker,
        prompt=HIT_PROMPT,
        title="需要审批：命中拦截词「删数据」",
        governor=governor,
        governance_dir=gov_dir,
    )

    assert result["decision"] == "approve"
    # `run_status` 是 **resume 那一刻** M1 回的状态（approve ⇒ `running`）
    # ⇒ 这一条**一字未改**（返回体口径没动）。
    assert result["run_status"] == "running"
    assert result["worker"]["success"] is True

    # M1 那边：run **结案了**（T11e-2：approve 后补 `finish`）
    # —— 之前这里是 `running`（那正是本单要修的「账本没结案」）。
    snapshot = java_client.get_run(run_id)
    assert snapshot["status"] == "succeeded"
    assert snapshot["termination"]["reason"] == "completed"

    # worker 被调用 **1 次**
    assert worker.calls == [HIT_PROMPT]

    # 双库：event / answer / decided 各 1 条（治理**不加**任何双库记录）
    records = store.load("it-govappr-ok-item")
    assert [record["kind"] for record in records] == ["event", "answer", "decided"]

    # 用量账：一条记录，对应这个 run
    usage_path = gov_dir / "usage.jsonl"
    assert usage_path.is_file(), f"没有用量账：{usage_path}"
    rows = [
        json.loads(line)
        for line in usage_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(rows) == 1, f"应只有一条用量记录：{rows}"
    row = rows[0]
    assert row["run_id"] == run_id
    # 无价格源 ⇒ 成本恒为 null（**不造假数**）
    assert row["cost_micro_usd"] is None
    assert row["pricing"] == "absent"
    # dsh 的键名被**显式改名**成治理口径的 5 键（缺键不补 0）
    assert row["usage"] == {
        "input": 2538,
        "output": 2,
        "cacheRead": 17920,
        "cacheWrite": 0,
        "total": 20460,
    }
    assert row["at"], "用量记录必须带时间戳"

    # 墙钟也记了账（这次 run 的累计耗时 > 0）
    assert governor.run_wallclock(run_id) > 0.0


def test_empty_usage_is_not_recorded_on_approval(
    java_client, store: ContextStore, tmp_path: Path
) -> None:
    """放行时 worker **没报** usage ⇒ **不记**（不造假数：不写空壳记录）。"""
    gov_dir = tmp_path / "governance"
    guarded = _ask_and_wait(
        java_client,
        store,
        tmp_path,
        dedup_key="it-govappr-nousage-001",
        item_id="it-govappr-nousage-item",
    )

    governor = Governor(gov_dir)
    governor.heartbeat()

    resolve_approval(
        "approve",
        client=java_client,
        run_id=guarded["run_id"],
        item_id="it-govappr-nousage-item",
        context_store=store,
        worker=_FakeWorker({}),          # 空 usage
        prompt=HIT_PROMPT,
        title="需要审批：命中拦截词「删数据」",
        governor=governor,
        governance_dir=gov_dir,
    )

    usage_path = gov_dir / "usage.jsonl"
    assert not usage_path.exists(), (
        f"空 usage 不该记账：{usage_path.read_text(encoding='utf-8')}"
    )


# ─── 4. 缺省 governor ⇒ 与旧行为一致（对照现有用例）────────────────────


def test_no_governor_keeps_existing_behavior(
    java_client, store: ContextStore, tmp_path: Path
) -> None:
    """不传 governor / governance_dir ⇒ 返回键集、双库三条、run 状态与旧行为一致。"""
    guarded = _ask_and_wait(
        java_client,
        store,
        tmp_path,
        dedup_key="it-govappr-compat-001",
        item_id="it-govappr-compat-item",
    )
    run_id = guarded["run_id"]

    worker = _FakeWorker(DSH_USAGE)
    result = resolve_approval(
        "approve",
        client=java_client,
        run_id=run_id,
        item_id="it-govappr-compat-item",
        context_store=store,
        worker=worker,
        prompt=HIT_PROMPT,
        title="需要审批：命中拦截词「删数据」",
    )

    # 返回值键集与旧行为一字不差（治理**不加任何返回键**）
    assert set(result) == {"decision", "run_status", "worker"}
    assert result["decision"] == "approve"
    # `run_status` 是 resume 那一刻的状态（approve ⇒ `running`）—— 一字未改
    assert result["run_status"] == "running"

    # run **结案了**（T11e-2：approve 后补 `finish`）
    # —— 之前这里是 `running`（那正是本单要修的「账本没结案」）。
    snapshot = java_client.get_run(run_id)
    assert snapshot["status"] == "succeeded"
    assert snapshot["termination"]["reason"] == "completed"

    # worker 调 1 次
    assert worker.calls == [HIT_PROMPT]

    # 双库三条（event / answer / decided）
    records = store.load("it-govappr-compat-item")
    assert [record["kind"] for record in records] == ["event", "answer", "decided"]
    assert records[1]["choice"] == 0      # 「继续」的下标
    assert records[2]["choice"] == "approve"  # 决策**字符串**

    # **没有**治理目录 ⇒ 用量账文件压根不出现（不越界、不造假数）
    assert not (tmp_path / "usage.jsonl").exists()


def test_deny_is_not_blocked_by_governor(
    java_client, store: ContextStore, tmp_path: Path
) -> None:
    """`deny` 不跑 worker ⇒ **不设闸**（没东西要开跑）⇒ 关停状态下也能打回。

    这是**刻意**的口径：闸门拦的是「开跑」，不是「拒绝」。
    """
    guarded = _ask_and_wait(
        java_client,
        store,
        tmp_path,
        dedup_key="it-govappr-deny-001",
        item_id="it-govappr-deny-item",
    )
    run_id = guarded["run_id"]

    # 无心跳 ⇒ 闸门是关的
    governor = Governor(tmp_path / "governance")
    assert governor.can_start_run() is False

    result = resolve_approval(
        "deny",
        client=java_client,
        run_id=run_id,
        item_id="it-govappr-deny-item",
        context_store=store,
        prompt=HIT_PROMPT,
        title="需要审批：命中拦截词「删数据」",
        governor=governor,
        governance_dir=tmp_path / "governance",
    )

    assert result["decision"] == "deny"
    assert result["run_status"] == "failed"
    assert result["worker"] is None

    snapshot = java_client.get_run(run_id)
    assert snapshot["status"] == "failed"
    assert snapshot["termination"]["reason"] == "approval_denied"

    records = store.load("it-govappr-deny-item")
    assert [record["kind"] for record in records] == ["event", "answer", "decided"]
    assert records[2]["choice"] == "deny"
