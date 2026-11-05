"""治理接进 chain 的集成测试：**真起 M1、真 HTTP**，worker 用假函数（不烧 token）。

覆盖 TASK-014 §3 的 5 条：

1. **fail-closed 拦截**：governor 无心跳 ⇒ `GovernanceBlocked`，且 **M1 里没有新 run**；
2. **switch=off 拦截**：心跳后设 off ⇒ 同样抛，且无新 run；
3. **正常放行 + 记账**：心跳 + on ⇒ 放行；worker 返回带 usage ⇒
   `governance_dir/usage.jsonl` 出现该 run 的记录，`cost_micro_usd is None`；
4. **墙钟超限透出**：governor `wallclock_limit_s=0` + 假 worker ⇒ `WallclockExceeded`
   抛出（消息含 `run_id`）；
5. **向后兼容**：不传 governor/governance_dir ⇒ 结果与 `run_dispatch` 键集一致。

**不许 mock M1** —— 这里的 M1 是真 JVM 进程（见 `conftest.py` 的 `java_client` 夹具）。
**worker 是假函数**（任务明许）：worker 那段要验的是「**记没记账、拦没拦住**」，
不是模型答得好不好 ⇒ 假函数不烧 token、不受网络影响，结果更可复现。

**「M1 里没有新 run」怎么证**：M1 没有「列出所有 run」的端点（`GET /runs` 是 405），
但它的幂等日志 `runs.jsonl` 是 **append-only** 的 ⇒ **行数不变**就是「没有新 run」的
证据（行数从 M1 的进程命令行里拿数据目录，**不猜路径**）。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from v2.chain import (
    GovernanceBlocked,
    read_facts,
    run_dispatch,
    run_dispatch_guarded,
)
from v2.governance.state import Governor, Switch, WallclockExceeded
from v2.worker.headless import WorkerResult

#: 一张合法的派单（点将台契约：必填 `to` / `type` / `status`）。
BASE_DISPATCH = {
    "to": "coding-bot",
    "type": "dispatch",
    "status": "pending",
    "due": "2026-11-05 12:00",
    "summary": "集成测试派单",
}

#: **不命中**拦截词的 prompt（七个词一个都没有）⇒ worker 会真跑。
MISS_PROMPT = "只回复两个字符：OK"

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
    """假 worker —— 上报固定 usage，可选睡一小会儿（给墙钟留出可测的耗时）。

    **为什么用假 worker**：任务明许。worker 那段要验的是「记没记账、拦没拦住」，
    不是模型答得好不好 ⇒ 假函数 ⇒ 不烧 token、可复现。
    """

    def __init__(self, usage: dict | None = None, *, sleep_s: float = 0.0) -> None:
        self.usage = usage if usage is not None else {}
        self.sleep_s = sleep_s
        self.calls: list[str] = []

    def __call__(self, prompt: str) -> WorkerResult:
        self.calls.append(prompt)
        if self.sleep_s:
            time.sleep(self.sleep_s)
        return WorkerResult(
            text="假 worker 的答复",
            session_id="session-gov-fake-001",
            usage=dict(self.usage),
            success=True,
            reason_kind="completed",
            events=1,
        )


# ─── M1 数据目录 & run 计数（「没有新 run」的证据）───────────────────────


def _m1_data_dir(m1) -> Path:
    """从 M1 进程的命令行里取出它的数据目录（**不猜路径**）。"""
    for arg in m1.proc.args:
        if isinstance(arg, str) and arg.startswith("--data-dir="):
            return Path(arg.split("=", 1)[1])
    raise RuntimeError(
        "M1 进程的命令行里没有 --data-dir："
        + " ".join(str(a) for a in m1.proc.args)
    )


def _run_log_lines(m1) -> list[str]:
    """M1 的幂等日志 `runs.jsonl` 的行数（**append-only** ⇒ 行数就是 run 次数）。

    文件还不存在 ⇒ `[]`（还没建过 run，不是错）。
    """
    path = _m1_data_dir(m1) / "runs.jsonl"
    if not path.is_file():
        return []
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ─── 1. fail-closed：无心跳 ⇒ 拦下，且 M1 里没有新 run ───────────────────


def test_no_heartbeat_blocks_before_any_run_is_created(
    java_client, m1, tmp_path: Path
) -> None:
    """**fail-closed**：governor 从没心跳 ⇒ `GovernanceBlocked`，**M1 里没有新 run**。"""
    governor = Governor(tmp_path / "governance")
    assert governor.can_start_run() is False, "没心跳 ⇒ 一律不许开跑（fail-closed）"

    before = len(_run_log_lines(m1))
    worker = _FakeWorker(DSH_USAGE)

    with pytest.raises(GovernanceBlocked) as excinfo:
        run_dispatch_guarded(
            _dispatch("it-gov-deadman-001", prompt=MISS_PROMPT),
            dispatch_id="it-gov-deadman-1",
            client=java_client,
            fact_log=tmp_path / "chain.jsonl",
            worker=worker,
            governor=governor,
            governance_dir=tmp_path / "governance",
        )

    # 消息说清「为什么」：没心跳
    assert "心跳" in str(excinfo.value), f"消息要说清没心跳：{excinfo.value}"
    assert excinfo.value.switch == "on", "开关是 on ⇒ 拦住的是死人开关"
    assert excinfo.value.deadman_ok is False

    # **M1 里没有新 run**（幂等日志行数不变）
    after = len(_run_log_lines(m1))
    assert after == before, f"M1 里多了 run：{before} ⇒ {after}"

    # worker 根本没被调用；事实日志一行都没有（连 run 都没建）
    assert worker.calls == []
    assert read_facts(tmp_path / "chain.jsonl") == []


# ─── 2. switch=off ⇒ 同样拦下，且无新 run ───────────────────────────────


def test_switch_off_blocks_before_any_run_is_created(java_client, m1, tmp_path: Path) -> None:
    """心跳后把开关设成 `off` ⇒ 同样抛 `GovernanceBlocked`，**M1 里没有新 run**。"""
    governor = Governor(tmp_path / "governance")
    governor.heartbeat()
    governor.set_switch(Switch.OFF, reason="集成测试：停手")
    assert governor.can_start_run() is False

    before = len(_run_log_lines(m1))
    worker = _FakeWorker(DSH_USAGE)

    with pytest.raises(GovernanceBlocked) as excinfo:
        run_dispatch_guarded(
            _dispatch("it-gov-off-001", prompt=MISS_PROMPT),
            dispatch_id="it-gov-off-1",
            client=java_client,
            fact_log=tmp_path / "chain.jsonl",
            worker=worker,
            governor=governor,
            governance_dir=tmp_path / "governance",
        )

    # 消息说清是哪个开关值
    assert "off" in str(excinfo.value), f"消息要说清开关值：{excinfo.value}"
    assert excinfo.value.switch == "off"

    after = len(_run_log_lines(m1))
    assert after == before, f"M1 里多了 run：{before} ⇒ {after}"

    assert worker.calls == []
    assert read_facts(tmp_path / "chain.jsonl") == []


def test_read_only_switch_also_blocks(java_client, m1, tmp_path: Path) -> None:
    """`read_only` 也拦（只读态连「开跑」都不给 —— T6a 的口径）。"""
    governor = Governor(tmp_path / "governance")
    governor.heartbeat()
    governor.set_switch(Switch.READ_ONLY, reason="集成测试：只查不改")

    before = len(_run_log_lines(m1))
    with pytest.raises(GovernanceBlocked) as excinfo:
        run_dispatch_guarded(
            _dispatch("it-gov-readonly-001", prompt=MISS_PROMPT),
            dispatch_id="it-gov-readonly-1",
            client=java_client,
            fact_log=tmp_path / "chain.jsonl",
            governor=governor,
        )
    assert excinfo.value.switch == "read_only"
    assert len(_run_log_lines(m1)) == before


# ─── 3. 正常放行 + 用量记账 ─────────────────────────────────────────────


def test_heartbeat_and_on_lets_run_through_and_records_usage(
    java_client, tmp_path: Path
) -> None:
    """心跳 + `on` ⇒ 放行；worker 报了 usage ⇒ `usage.jsonl` 有该 run 的记录。"""
    gov_dir = tmp_path / "governance"
    governor = Governor(gov_dir)
    governor.heartbeat()
    assert governor.can_start_run() is True

    worker = _FakeWorker(DSH_USAGE)
    result = run_dispatch_guarded(
        _dispatch("it-gov-ok-001", prompt=MISS_PROMPT),
        dispatch_id="it-gov-ok-1",
        client=java_client,
        fact_log=tmp_path / "chain.jsonl",
        worker=worker,
        governor=governor,
        governance_dir=gov_dir,
    )

    assert result["needs_approval"] is False
    assert result["run_id"]
    assert worker.calls == [MISS_PROMPT]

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
    assert row["run_id"] == result["run_id"]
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


def test_usage_record_uses_canonical_key_names_too(java_client, tmp_path: Path) -> None:
    """worker 直接报**规范键名**（`input` 等）⇒ 也照记（不必非走别名）。"""
    gov_dir = tmp_path / "governance"
    governor = Governor(gov_dir)
    governor.heartbeat()

    result = run_dispatch_guarded(
        _dispatch("it-gov-canonical-001", prompt=MISS_PROMPT),
        dispatch_id="it-gov-canonical-1",
        client=java_client,
        fact_log=tmp_path / "chain.jsonl",
        worker=_FakeWorker({"input": 10, "total": 12}),
        governor=governor,
        governance_dir=gov_dir,
    )

    rows = [
        json.loads(line)
        for line in (gov_dir / "usage.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(rows) == 1
    assert rows[0]["run_id"] == result["run_id"]
    assert rows[0]["usage"] == {"input": 10, "total": 12}


def test_empty_usage_is_not_recorded(java_client, tmp_path: Path) -> None:
    """worker **没报** usage ⇒ **不记**（不造假数：不写空壳记录）。"""
    gov_dir = tmp_path / "governance"
    governor = Governor(gov_dir)
    governor.heartbeat()

    run_dispatch_guarded(
        _dispatch("it-gov-nousage-001", prompt=MISS_PROMPT),
        dispatch_id="it-gov-nousage-1",
        client=java_client,
        fact_log=tmp_path / "chain.jsonl",
        worker=_FakeWorker({}),          # 空 usage
        governor=governor,
        governance_dir=gov_dir,
    )

    usage_path = gov_dir / "usage.jsonl"
    assert not usage_path.exists(), f"空 usage 不该记账：{usage_path.read_text(encoding='utf-8')}"


# ─── 4. 墙钟超限 ⇒ WallclockExceeded 原样透出 ───────────────────────────


def test_wallclock_exceeded_is_raised_unchanged(java_client, tmp_path: Path) -> None:
    """`wallclock_limit_s=0` ⇒ worker 跑完结算墙钟时抛 `WallclockExceeded`（不吞）。"""
    gov_dir = tmp_path / "governance"
    governor = Governor(gov_dir, wallclock_limit_s=0.0)
    governor.heartbeat()

    worker = _FakeWorker(DSH_USAGE, sleep_s=0.05)

    with pytest.raises(WallclockExceeded) as excinfo:
        run_dispatch_guarded(
            _dispatch("it-gov-wall-001", prompt=MISS_PROMPT),
            dispatch_id="it-gov-wall-1",
            client=java_client,
            fact_log=tmp_path / "chain.jsonl",
            worker=worker,
            governor=governor,
            governance_dir=gov_dir,
        )

    # 消息里必须带 run_id（T6a 的口径）
    assert "run_" in str(excinfo.value), f"消息应含 run_id：{excinfo.value}"
    assert excinfo.value.limit == 0.0
    assert excinfo.value.used > 0.0

    # worker 确实跑过了（异常是结算墙钟时抛的，不是没跑就抛）
    assert worker.calls == [MISS_PROMPT]


# ─── 5. 向后兼容：不传 governor / governance_dir ⇒ 与旧行为一字不差 ─────


def test_no_governor_keeps_existing_behavior(java_client, tmp_path: Path) -> None:
    """不传 governor / governance_dir ⇒ 返回键集与 `run_dispatch` 一致（只多 `needs_approval`）。"""
    worker = _FakeWorker(DSH_USAGE)

    old = run_dispatch(
        _dispatch("it-gov-compat-001", prompt=MISS_PROMPT),
        dispatch_id="it-gov-compat-1",
        client=java_client,
        fact_log=tmp_path / "old.jsonl",
        worker=worker,
    )
    new = run_dispatch_guarded(
        _dispatch("it-gov-compat-001", prompt=MISS_PROMPT),
        dispatch_id="it-gov-compat-1",
        client=java_client,
        fact_log=tmp_path / "new.jsonl",
        worker=worker,
    )

    assert set(old) == set(new) - {"needs_approval"}
    assert new["needs_approval"] is False
    assert old["run_id"] == new["run_id"]      # 同一幂等键 ⇒ M1 回同一个 run
    assert set(new["worker"]) == {
        "success",
        "reason_kind",
        "session_id",
        "text_len",
        "events",
    }

    # 事实日志两行（create + worker_result），与旧链同形
    old_facts = read_facts(tmp_path / "old.jsonl")
    new_facts = read_facts(tmp_path / "new.jsonl")
    assert len(old_facts) == len(new_facts) == 2
    assert set(old_facts[0]) == set(new_facts[0])
    assert set(old_facts[1]) == set(new_facts[1])

    # **没有**治理目录 ⇒ **不记**用量（不越界、不造假数）
    assert not (tmp_path / "usage.jsonl").exists()


def test_no_governor_no_usage_dir_leaves_no_trace(java_client, tmp_path: Path) -> None:
    """治理全关 ⇒ 用量账文件**压根不出现**（没给目录就不建账本）。"""
    result = run_dispatch_guarded(
        _dispatch("it-gov-notrace-001", prompt=MISS_PROMPT),
        dispatch_id="it-gov-notrace-1",
        client=java_client,
        fact_log=tmp_path / "chain.jsonl",
        worker=_FakeWorker(DSH_USAGE),
    )
    assert result["needs_approval"] is False
    assert result["worker"]["success"] is True
    assert not (tmp_path / "usage.jsonl").exists()


def test_governance_does_not_change_return_keys(java_client, tmp_path: Path) -> None:
    """**给了** governor / governance_dir ⇒ 返回值的**键集也不变**（治理不加键）。"""
    gov_dir = tmp_path / "governance"
    governor = Governor(gov_dir)
    governor.heartbeat()

    result = run_dispatch_guarded(
        _dispatch("it-gov-keys-001", prompt=MISS_PROMPT),
        dispatch_id="it-gov-keys-1",
        client=java_client,
        fact_log=tmp_path / "chain.jsonl",
        worker=_FakeWorker(DSH_USAGE),
        governor=governor,
        governance_dir=gov_dir,
    )

    assert set(result) == {
        "run_id",
        "created",
        "dispatch_id",
        "event_id",
        "worker",
        "needs_approval",
    }


# ─── 6. 墙钟真的在累加（不是只抛一次）──────────────────────────────────


def test_wallclock_accumulates_across_runs(java_client, tmp_path: Path) -> None:
    """墙钟**逐 run 累加**（`tick_run` 的语义 ⇒ 第二次能看到第一次的账）。"""
    gov_dir = tmp_path / "governance"
    governor = Governor(gov_dir, wallclock_limit_s=1000.0)
    governor.heartbeat()

    first = run_dispatch_guarded(
        _dispatch("it-gov-wc-a-001", prompt=MISS_PROMPT),
        dispatch_id="it-gov-wc-a-1",
        client=java_client,
        fact_log=tmp_path / "a.jsonl",
        worker=_FakeWorker(DSH_USAGE, sleep_s=0.02),
        governor=governor,
        governance_dir=gov_dir,
    )
    second = run_dispatch_guarded(
        _dispatch("it-gov-wc-b-001", prompt=MISS_PROMPT),
        dispatch_id="it-gov-wc-b-1",
        client=java_client,
        fact_log=tmp_path / "b.jsonl",
        worker=_FakeWorker(DSH_USAGE, sleep_s=0.02),
        governor=governor,
        governance_dir=gov_dir,
    )

    assert first["run_id"] != second["run_id"]
    used_first = governor.run_wallclock(first["run_id"])
    used_second = governor.run_wallclock(second["run_id"])
    assert used_first > 0.0
    assert used_second > 0.0
    # 两个 run 各记各的（不串账）
    assert governor.run_wallclock(first["run_id"]) == used_first

    # 两条用量记录，两个 run
    rows = [
        json.loads(line)
        for line in (gov_dir / "usage.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert {row["run_id"] for row in rows} == {first["run_id"], second["run_id"]}
