"""端到端链的集成测试：**一条 dispatch ⇒ 事件 ⇒ 真 HTTP 起 run ⇒ 落事实日志**。

覆盖 TASK-003 §3.3 的第 2、3 条：

2. `chain.run_dispatch` 第一次 ⇒ `created=true`；同 dispatch_id/dedup_key 第二次 ⇒
   **同一 run_id** 且 `created=false`；
3. 不同 `dedup_key` ⇒ 不同 run_id。

**不许 mock** —— 这里的 M1 是真 JVM 进程（见 `conftest.py`）。

**R2 纪律的验证点**：V2 侧**没有**幂等表。同键第二次拿到同一个 run_id，
是 **M1** 的判定 —— V2 只是把同一个键原样送了过去。
"""

from __future__ import annotations

import json
from pathlib import Path

from v2.chain import read_facts, run_dispatch

#: 一张合法的派单（点将台契约：必填 `to` / `type` / `status`）。
#: `status` 必须是 `pending` —— `mapping.provisional_run_request` 只允许 pending 开新 run。
BASE_DISPATCH = {
    "to": "coding-bot",
    "type": "dispatch",
    "status": "pending",
    "due": "2026-11-05 12:00",
    "summary": "集成测试派单",
}


def _dispatch(dedup_key: str) -> dict:
    """造一张带 `dedup_key` 的派单（每次新 dict，避免互相污染）。"""
    return dict(BASE_DISPATCH, dedup_key=dedup_key)


def test_run_dispatch_first_call_creates_run(java_client, tmp_path: Path) -> None:
    """第一次 ⇒ `created=true`，事实日志落一行。"""
    fact_log = tmp_path / "chain.jsonl"
    result = run_dispatch(
        _dispatch("it-chain-first-001"),
        dispatch_id="dispatch-it-001",
        client=java_client,
        fact_log=fact_log,
    )

    assert set(result) == {"run_id", "created", "dispatch_id", "event_id"}
    assert result["created"] is True
    assert result["dispatch_id"] == "dispatch-it-001"
    assert result["event_id"] == "dispatch-it-001"
    assert result["run_id"].startswith("run_")

    facts = read_facts(fact_log)
    assert len(facts) == 1
    assert facts[0]["run_id"] == result["run_id"]
    assert facts[0]["created"] is True
    assert facts[0]["dedup_key"] == "it-chain-first-001"
    assert facts[0]["dispatch_id"] == "dispatch-it-001"
    assert facts[0]["event_id"] == "dispatch-it-001"
    assert facts[0]["ts"]


def test_same_dedup_key_twice_hits_same_run(java_client, tmp_path: Path) -> None:
    """**端到端幂等**：同 dedup_key 第二次 ⇒ 同一 run_id 且 `created=false`。"""
    fact_log = tmp_path / "chain.jsonl"
    dispatch = _dispatch("it-chain-idem-001")

    first = run_dispatch(
        dispatch, dispatch_id="dispatch-it-idem", client=java_client, fact_log=fact_log
    )
    second = run_dispatch(
        dispatch, dispatch_id="dispatch-it-idem", client=java_client, fact_log=fact_log
    )

    assert first["created"] is True
    assert second["created"] is False
    assert first["run_id"] == second["run_id"]

    facts = read_facts(fact_log)
    assert len(facts) == 2, "两次调用都该落事实（append-only）"
    assert facts[0]["run_id"] == facts[1]["run_id"]


def test_different_dedup_keys_produce_different_runs(java_client, tmp_path: Path) -> None:
    """不同 dedup_key ⇒ 不同 run_id（幂等键不是「全局一个单」）。"""
    fact_log = tmp_path / "chain.jsonl"
    first = run_dispatch(
        _dispatch("it-chain-diff-a"),
        dispatch_id="dispatch-it-diff-a",
        client=java_client,
        fact_log=fact_log,
    )
    second = run_dispatch(
        _dispatch("it-chain-diff-b"),
        dispatch_id="dispatch-it-diff-b",
        client=java_client,
        fact_log=fact_log,
    )
    assert first["run_id"] != second["run_id"]
    assert first["created"] and second["created"]


def test_fact_log_is_append_only_jsonl(java_client, tmp_path: Path) -> None:
    """事实日志是 **JSONL、逐行追加**（不是覆盖写）。"""
    fact_log = tmp_path / "chain.jsonl"
    for index in range(3):
        run_dispatch(
            _dispatch(f"it-chain-append-{index}"),
            dispatch_id=f"dispatch-it-append-{index}",
            client=java_client,
            fact_log=fact_log,
        )

    raw = fact_log.read_text(encoding="utf-8")
    lines = [line for line in raw.splitlines() if line.strip()]
    assert len(lines) == 3
    for line in lines:
        row = json.loads(line)  # 每行独立可解析
        assert set(row) == {"ts", "dispatch_id", "run_id", "created", "event_id", "dedup_key"}


def test_run_dispatch_without_explicit_fact_log_uses_default(tmp_path, monkeypatch) -> None:
    """不给 `fact_log` ⇒ 落默认位置 `var/chain.jsonl`（本单把 cwd 换到 tmp 目录再验）。"""
    from v2 import chain as chain_module

    monkeypatch.chdir(tmp_path)
    assert chain_module.DEFAULT_FACT_LOG == Path("var") / "chain.jsonl"

    # 用 stub 客户端即可（这一条只验「默认路径」这件事，不重复端到端幂等）
    from v2.bridge.client import M1Client

    stub_client = M1Client(stub=True)
    result = run_dispatch(
        _dispatch("it-chain-default-001"),
        dispatch_id="dispatch-it-default",
        client=stub_client,
    )
    assert result["run_id"].startswith("stub-")

    default_log = tmp_path / "var" / "chain.jsonl"
    assert default_log.exists(), "默认事实日志没落到 var/chain.jsonl"
    facts = read_facts(default_log)
    assert len(facts) == 1
    assert facts[0]["dispatch_id"] == "dispatch-it-default"
