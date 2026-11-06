"""把 worker 接进链的集成测试：**真起 M1 + 真跑 headless**，**不许 mock**。

覆盖 TASK-005 §2.2 的两条主用例：

1. **端到端一条链**：dispatch ⇒ 起真 run ⇒ worker 真跑 prompt ⇒ 事实日志**两行**；
2. **失败不吞**：worker 真失败 ⇒ `success=false` **如实返回**，chain **不抛异常**。

**T11e-2 追加**：执行链把 M1 的状态也推进了（worker 前 `start`、worker 后 `finish`）
⇒ 本文件多验三条**真 M1** 的账本事实：

3. worker 成功 ⇒ M1 那边 run 真的落到 `succeeded` + `termination.reason=completed`
   （这正是 T11e-2 要修的「飞书卡说成功、M1 账本没结案」）；
4. worker 真失败 ⇒ M1 那边 run 落到 `failed` + `termination.reason=tool_error`；
5. M1 的**审计链**里有 `run_started` + `run_finished` 两条（判据 2 的原文要求）。

**不许 mock 的理由**：仓规「真跑才算数；mock 不算」。
M1 是真 JVM 进程（`conftest.py` 的 `java_client` 夹具），headless 是真调一次模型。

**成本控制**：本模块的**正例共享一次真实调用**（模块级夹具），
失败路径那次在 boot 阶段就挂（profile 不存在）⇒ 很便宜。

**凭据**：key 从 `G:\\DSH-Home\\.credentials.yaml` 的 `refs.DEEPSEEK_API_KEY` 读，
**只放进子进程环境变量**，**绝不打印、绝不写进任何文件**。
取不到 ⇒ **skip 并写明原因**（不许假绿）。
"""

from __future__ import annotations

import functools
import json
import os
import re
import urllib.request
from pathlib import Path

import pytest

from v2.chain import read_facts, run_dispatch
from v2.worker import headless
from v2.worker.headless import run_headless

#: DSH 凭据文件（**只读**；key 只在内存里过一道，不落盘、不打印）。
CREDENTIALS = Path(os.environ.get("DSH_CREDENTIALS", r"G:\DSH-Home\.credentials.yaml"))

#: dsh CLI 路径（可覆盖）。
DSH_CLI = Path(os.environ.get("DSH_CLI", headless.DEFAULT_DSH_CLI))

#: 真跑一次给多少秒。
RUN_TIMEOUT_S = 300.0

#: 一张合法的派单（点将台契约：必填 `to` / `type` / `status`）。
#: `status` 必须是 `pending` —— `mapping.provisional_run_request` 只允许 pending 开新 run。
#: `prompt` 是 T3c 新增的那条来源（显式参数 → `dispatch["prompt"]` → `dispatch["title"]`）。
BASE_DISPATCH = {
    "to": "coding-bot",
    "type": "dispatch",
    "status": "pending",
    "due": "2026-11-05 12:00",
    "summary": "集成测试派单",
    "prompt": "只回复两个字符：OK",
}


def _dispatch(dedup_key: str, **extra) -> dict:
    """造一张带 `dedup_key` 的派单（每次新 dict，避免互相污染）。"""
    return dict(BASE_DISPATCH, dedup_key=dedup_key, **extra)


def _read_api_key() -> str | None:
    """从凭据文件里取 `refs.DEEPSEEK_API_KEY`；取不到返回 `None`。

    **只做最小解析**（不引 PyYAML —— 本仓 `.venv` 里没有）：
    找 `DEEPSEEK_API_KEY:` 那一行，取冒号后的值，去掉引号。

    **返回值只流向子进程的环境变量** —— 本函数不打印、不写盘。
    """
    try:
        text = CREDENTIALS.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = re.search(r"^\s*DEEPSEEK_API_KEY:\s*(.+?)\s*$", text, re.MULTILINE)
    if not match:
        return None
    value = match.group(1).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value or None


def _require_runtime() -> dict[str, str]:
    """检查运行前提（dsh 在、key 在）；不满足就 **skip 并写明原因**。"""
    if not DSH_CLI.exists():
        pytest.skip(f"dsh CLI 不存在：{DSH_CLI}（可设环境变量 DSH_CLI 覆盖）")
    key = _read_api_key()
    if not key:
        pytest.skip(
            f"取不到 DEEPSEEK_API_KEY（凭据文件 {CREDENTIALS} 的 refs.DEEPSEEK_API_KEY）"
            " ⇒ 无权发真实请求，按纪律 skip（不许假绿）"
        )
    return {"DEEPSEEK_API_KEY": key}


@pytest.fixture(scope="module")
def live_env() -> dict[str, str]:
    """模块级夹具：真实运行环境变量（含 key）。**只在内存里**，不落盘、不打印。"""
    return _require_runtime()


@pytest.fixture(scope="module")
def live_worker(live_env: dict[str, str]):
    """模块级夹具：一份**带凭据**的 `run_headless`（全场共享，避免重复烧 token）。

    返回值满足 chain 要求的签名：`Callable[[str], WorkerResult]`（只收 prompt）。
    """
    return functools.partial(run_headless, timeout_s=RUN_TIMEOUT_S, env_extra=live_env)


# ─── 1. 端到端一条链（真 M1 + 真 headless）───────────────────────────────


def test_chain_runs_worker_end_to_end(java_client, live_worker, tmp_path: Path) -> None:
    """**一条链真跑完**：起 run ⇒ worker 真跑 ⇒ 事实日志**两行**。"""
    fact_log = tmp_path / "chain.jsonl"
    result = run_dispatch(
        _dispatch("it-chain-worker-001"),
        dispatch_id="t3c-1",
        client=java_client,
        fact_log=fact_log,
        worker=live_worker,
    )

    # ① 起 run 那步（T3a 的既有行为，一字未改）
    assert result["run_id"], "run_id 应非空"
    assert result["created"] is True, "首次起 run 应 created=true"
    assert result["dispatch_id"] == "t3c-1"
    assert result["event_id"] == "t3c-1"

    # ② worker 那步（T3c 新增）
    assert "worker" in result, "给了 worker 就该返回 worker 段"
    worker = result["worker"]
    assert set(worker) == {"success", "reason_kind", "session_id", "text_len", "events"}
    assert worker["success"] is True, (
        f"worker 应成功，实际 success={worker['success']} reason_kind={worker['reason_kind']!r}"
    )
    assert worker["reason_kind"] == "completed", "R6：成功只看 reason.kind"
    assert worker["session_id"], "session_id 应非空"
    assert worker["text_len"] > 0, "最终文本应有长度"
    assert worker["events"] > 0, "应至少收到一条事件"

    # ③ 事实日志**两行**：create + worker_result
    facts = read_facts(fact_log)
    assert len(facts) == 2, f"应有两条事实，实际 {facts}"
    create_row, worker_row = facts

    assert set(create_row) == {
        "ts",
        "dispatch_id",
        "run_id",
        "created",
        "event_id",
        "dedup_key",
    }
    assert create_row["run_id"] == result["run_id"]
    assert create_row["created"] is True

    assert set(worker_row) == {
        "ts",
        "dispatch_id",
        "run_id",
        "terminal",
        "success",
        "reason_kind",
        "session_id",
        "events",
        # T11e-2 起多这一段：M1 状态推进的结果（**挂在 worker 行上**，
        # 不另起一行 ⇒ 「行数 = 2」这个既有约定不变）。
        "m1_state",
    }
    assert worker_row["terminal"] == "worker_result"
    assert worker_row["success"] is True
    assert worker_row["reason_kind"] == "completed"
    assert worker_row["run_id"] == result["run_id"], "两行应是同一个 run"
    assert worker_row["dispatch_id"] == "t3c-1"
    assert worker_row["session_id"] == worker["session_id"]

    # T11e-2：M1 状态推进的结果（**可核** —— 能对着 M1 的快照核）
    assert worker_row["m1_state"] == {
        "stage": "m1_state",
        "ok": True,
        "final_status": "succeeded",
        "reason": "completed",
    }


# ─── 1b. T11e-2：M1 的账本真的结案了（真 M1）─────────────────────────────


def test_m1_run_reaches_succeeded_after_worker(java_client, live_worker) -> None:
    """**T11e-2 的正例**：worker 跑完 ⇒ M1 那边 run 真的落到 `succeeded`。

    **这就是本单要修的真机事故**：worker 跑完了、飞书卡说「成功」，
    但 M1 的 run 还停在 `created` ⇒ 账本与卡片对不上。

    **真 M1 断言**（不是 mock）：跑完直接 `GET /runs/{id}` 看账本。
    """
    result = run_dispatch(
        _dispatch("it-chain-worker-finish-001"),
        dispatch_id="t11e2-succeeded-1",
        client=java_client,
        fact_log=Path("var") / "t11e2-succeeded-chain.jsonl",
        worker=live_worker,
    )

    snapshot = java_client.get_run(result["run_id"])
    assert snapshot["status"] == "succeeded", (
        f"worker 跑完 ⇒ M1 的 run 该是 succeeded，实际 {snapshot['status']!r}"
    )
    assert snapshot["termination"]["reason"] == "completed"


def test_m1_run_reaches_failed_on_worker_failure(java_client, live_env) -> None:
    """**T11e-2 的反例**：worker 真失败 ⇒ M1 那边 run 落到 `failed/tool_error`。

    **失败也要结案** —— 不许让 run 永远停在 `running`（那是个没人管的孤儿 run）。
    """
    failing_worker = functools.partial(
        run_headless,
        profile="headless-does-not-exist",
        timeout_s=120.0,
        env_extra=live_env,
    )

    result = run_dispatch(
        _dispatch("it-chain-worker-failfinish-001"),
        dispatch_id="t11e2-failed-1",
        client=java_client,
        fact_log=Path("var") / "t11e2-failed-chain.jsonl",
        worker=failing_worker,
    )

    snapshot = java_client.get_run(result["run_id"])
    assert snapshot["status"] == "failed", (
        f"worker 失败 ⇒ M1 的 run 该是 failed，实际 {snapshot['status']!r}"
    )
    assert snapshot["termination"]["reason"] == "tool_error"


def test_m1_audit_contains_run_started_and_run_finished(
    java_client, live_worker, tmp_path: Path
) -> None:
    """**T11e-2 判据 2**：M1 的审计链里有 `run_started` + `run_finished` 两条。

    **为什么单独验审计**：状态快照能说「现在是 succeeded」，但**说不了
    「是怎么走过去的」** ⇒ 审计链才是那条「可读出的推进轨迹」
    （契约语义 6：状态推进要可读出）。

    **真 M1 断言**（不是 mock）：直接读 `GET /runs/{id}/audit`。
    """
    result = run_dispatch(
        _dispatch("it-chain-worker-audit-001"),
        dispatch_id="t11e2-audit-1",
        client=java_client,
        fact_log=tmp_path / "chain.jsonl",
        worker=live_worker,
    )
    run_id = result["run_id"]

    with urllib.request.urlopen(
        f"{java_client.base_url}/runs/{run_id}/audit", timeout=10
    ) as resp:
        body = json.loads(resp.read().decode("utf-8"))

    types = [entry["type"] for entry in body["entries"]]
    assert "run_created" in types, types
    assert "run_started" in types, f"审计里该有 run_started：{types}"
    assert "run_finished" in types, f"审计里该有 run_finished：{types}"
    # 审计链本身还是好的（能验 ⇒ 没被写坏）
    assert body["verify"]["ok"] is True, body["verify"]


# ─── 2. 失败不吞（真失败，不 mock）──────────────────────────────────────


def test_worker_failure_is_reported_and_not_raised(java_client, live_env, tmp_path: Path) -> None:
    """worker 真失败（profile 不存在）⇒ `success=false`、**chain 不抛异常**。"""
    fact_log = tmp_path / "chain.jsonl"
    failing_worker = functools.partial(
        run_headless,
        profile="headless-does-not-exist",
        timeout_s=120.0,
        env_extra=live_env,
    )

    result = run_dispatch(
        _dispatch("it-chain-worker-fail-001"),
        dispatch_id="t3c-fail-1",
        client=java_client,
        fact_log=fact_log,
        worker=failing_worker,
    )

    # 起 run 那步照样成功（worker 失败**不**回滚 run）
    assert result["run_id"]
    assert result["created"] is True

    # worker 失败**如实返回**，不抛
    assert result["worker"]["success"] is False
    assert result["worker"]["reason_kind"] == "", "没 turn_end 事件 ⇒ reason_kind 为空"

    # 事实日志仍是**两行**，第二行 success=false
    facts = read_facts(fact_log)
    assert len(facts) == 2
    assert facts[1]["terminal"] == "worker_result"
    assert facts[1]["success"] is False
    assert facts[1]["reason_kind"] == ""

    # T11e-2：M1 那边也结案了（failed/tool_error），不是停在 running
    assert facts[1]["m1_state"]["ok"] is True
    assert facts[1]["m1_state"]["final_status"] == "failed"
    assert facts[1]["m1_state"]["reason"] == "tool_error"


# ─── 3. 向后兼容 & prompt 取值（便宜，不烧 token）───────────────────────


def test_worker_none_keeps_old_behavior(tmp_path: Path) -> None:
    """`worker=None` ⇒ 行为与 T3a **完全一致**：返回值只有 4 键、事实日志只有 1 行。"""
    from v2.bridge.client import M1Client

    fact_log = tmp_path / "chain.jsonl"
    result = run_dispatch(
        _dispatch("it-chain-worker-none-001"),
        dispatch_id="t3c-none-1",
        client=M1Client(stub=True),
        fact_log=fact_log,
    )

    assert set(result) == {"run_id", "created", "dispatch_id", "event_id"}
    assert "worker" not in result, "没给 worker 就不该有 worker 段"

    facts = read_facts(fact_log)
    assert len(facts) == 1, "没给 worker 就只落一行事实"
    assert set(facts[0]) == {
        "ts",
        "dispatch_id",
        "run_id",
        "created",
        "event_id",
        "dedup_key",
    }


def test_missing_prompt_raises_value_error(tmp_path: Path) -> None:
    """三处都没有 prompt ⇒ `ValueError`（**不许编一个空 prompt 去跑**）。"""
    from v2.bridge.client import M1Client

    dispatch = _dispatch("it-chain-worker-noprompt-001")
    dispatch.pop("prompt")

    with pytest.raises(ValueError):
        run_dispatch(
            dispatch,
            dispatch_id="t3c-noprompt-1",
            client=M1Client(stub=True),
            fact_log=tmp_path / "chain.jsonl",
            worker=lambda _prompt: pytest.fail("不该真的跑 worker"),
        )


def test_prompt_priority_prefers_explicit_argument(tmp_path: Path) -> None:
    """prompt 优先级：显式参数 > `dispatch["prompt"]` > `dispatch["title"]`。"""
    from v2.bridge.client import M1Client

    seen: list[str] = []

    def _spy(prompt: str):
        seen.append(prompt)
        return headless.WorkerResult(success=True, reason_kind="completed")

    # ① 显式参数赢
    run_dispatch(
        _dispatch("it-chain-worker-prio-a", title="标题"),
        dispatch_id="t3c-prio-a",
        client=M1Client(stub=True),
        fact_log=tmp_path / "a.jsonl",
        worker=_spy,
        prompt="显式的",
    )
    assert seen == ["显式的"]

    # ② 退到 dispatch["prompt"]
    run_dispatch(
        _dispatch("it-chain-worker-prio-b", title="标题"),
        dispatch_id="t3c-prio-b",
        client=M1Client(stub=True),
        fact_log=tmp_path / "b.jsonl",
        worker=_spy,
    )
    assert seen[-1] == "只回复两个字符：OK"

    # ③ 再退到 dispatch["title"]
    dispatch = _dispatch("it-chain-worker-prio-c")
    dispatch.pop("prompt")
    dispatch["title"] = "用标题当 prompt"
    run_dispatch(
        dispatch,
        dispatch_id="t3c-prio-c",
        client=M1Client(stub=True),
        fact_log=tmp_path / "c.jsonl",
        worker=_spy,
    )
    assert seen[-1] == "用标题当 prompt"


# ─── 4. R6 回归：chain 不许拿错误输出流 / 退出码判成败 ───────────────────


def test_r6_no_stderr_or_returncode_verdict_in_chain() -> None:
    """**R6 回归**：`v2/chain.py` 里不许出现「拿错误输出流 / 退出码判成败」。

    判法：读 `v2/chain.py` 的源码文本，断言它**不**出现 `stderr` 与 `returncode`。
    成败判据只许是 worker 自述的 `reason.kind`（worker 自己已经判好了）。
    """
    from v2 import chain as chain_module

    source = Path(chain_module.__file__).read_text(encoding="utf-8")
    assert "stderr" not in source, "chain 不许拿错误输出流判成败（R6）"
    assert "returncode" not in source, "退出码不许参与判成败（R6）"
