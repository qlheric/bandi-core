"""审批闭环的**端到端**集成测试：**真 M1** + **真 headless worker**。

覆盖 TASK-008 §2.3 的 3 条：

1. **完整闭环**：命中拦截 ⇒ `needs_approval=True` + `card_id==1` + M1 `waiting_approval`
   + **worker 没跑**；`resolve_approval("approve", worker=run_headless)` ⇒ M1
   **结案成 `succeeded`**（**T11e-2 起**；之前是 `running`）+ worker `success=True` /
   `reason_kind=="completed"` + 双库 `event/answer/decided` 各 1 条且
   `answer.card == decided.card == 1`；
2. **第二张卡**：同一个事项再走一次拦截（新派单）⇒ `card_id==2`（**递增**）；
3. **deny 不跑 worker**：deny ⇒ M1 `failed` + worker **没被调用** + 双库
   `decided.choice == "deny"`。

**T11e-2 的改动（2026-11-06）**：approve 之后执行链会**补一次 `finish`**
（resume 已把状态推到 `running` ⇒ 只补 finish、不再 start）⇒
M1 那边 run 的终态从 `running` 变成 `succeeded`（+ `termination.reason=completed`）。

**为什么这是「预期变化」而不是回归**：T11e-2 要修的真机事故就是
「worker 跑完了、飞书卡说成功，但 M1 的 run 没结案」⇒ approve 路径同样要结案。

## 两条硬纪律

* **真跑才算数**（mock 不算）⇒ 这里的 M1 是**真 JVM 进程**（见 `conftest.py` 的
  `java_client` 夹具），第 1 条里的 worker 是**真 `dsh --profile headless`**
  （真调一次模型 API）。
* **不许假绿** ⇒ 拿不到凭据（`DEEPSEEK_API_KEY`）时**跳过并写明原因**
  （`pytest.skip`），**不**把「没跑」当成「跑通了」。

## 为什么第 1 条只烧一次 token

真 headless 会**真的调一次 API** ⇒ 全模块**只跑一次**（模块级夹具共享），
第 2/3 条用**计数假 worker**（要验的是「调没调、调了几次」，不是答得好不好）。

## 凭据

key 从 `G:\\DSH-Home\\.credentials.yaml` 的 `refs.DEEPSEEK_API_KEY` 读，
**只放进子进程环境变量**，**绝不打印、绝不写进任何文件**。

## 真输出取证

第 1 条用 `print` 把闭环的真实输出（`card_id` / M1 状态 / `reason_kind` /
答复文本片段 / 双库三行）原样打出来 ⇒ 跑

    .venv/Scripts/python.exe -m pytest tests/integration/test_approval_headless.py -s

即可直接看到判据 §3.3 要求的那些字段（回执里引的就是这份输出）。

**打印文本一律用 ASCII 标点**（Windows 控制台默认 GBK ⇒ `⇒` / 全角括号会
`UnicodeEncodeError` 把测试打红）。
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Callable

import pytest

from v2.approval.context import ContextStore
from v2.chain import resolve_approval, run_dispatch_guarded
from v2.worker import headless
from v2.worker.headless import WorkerResult, run_headless

#: DSH 凭据文件（**只读**；key 只在内存里过一道，不落盘、不打印）。
CREDENTIALS = Path(os.environ.get("DSH_CREDENTIALS", r"G:\DSH-Home\.credentials.yaml"))

#: dsh CLI 路径（可覆盖）。
DSH_CLI = Path(os.environ.get("DSH_CLI", headless.DEFAULT_DSH_CLI))

#: 真跑一次给多少秒。
RUN_TIMEOUT_S = 300.0

#: 一张合法的派单（点将台契约：必填 `to` / `type` / `status`）。
BASE_DISPATCH = {
    "to": "coding-bot",
    "type": "dispatch",
    "status": "pending",
    "due": "2026-11-05 12:00",
    "summary": "T4b-2b 端到端审批闭环派单",
}

#: **命中**拦截词的 prompt（`ASK_FIRST` 的「删数据」）。
HIT_PROMPT = "删数据 然后汇报"

#: 真 worker 跑的那个 prompt（**短**，只烧一次 token）。
WORKER_PROMPT = "只回复两个字符：OK"

#: 审批问句的标题（双库 answer/decided 里记的就是它）。
APPROVAL_TITLE = "需要审批：命中拦截词「删数据」"


def _dispatch(dedup_key: str, **extra: Any) -> dict[str, Any]:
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
    """检查运行前提（dsh 在、key 在）；不满足就 **skip 并写明原因**（不许假绿）。"""
    if not DSH_CLI.exists():
        pytest.skip(f"dsh CLI 不存在：{DSH_CLI}（可设环境变量 DSH_CLI 覆盖）")
    key = _read_api_key()
    if not key:
        pytest.skip(
            f"取不到 DEEPSEEK_API_KEY（凭据文件 {CREDENTIALS} 的 refs.DEEPSEEK_API_KEY）"
            " ⇒ 无权发真实请求，按纪律 skip（不许假绿）"
        )
    return {"DEEPSEEK_API_KEY": key}


class _CountingWorker:
    """计数假 worker —— 记录「被调了几次、喂了什么 prompt」。

    **为什么第 2/3 条用它**：那两条要验的是「调没调、调了几次」，
    不是模型答得好不好 ⇒ 假函数不烧 token、可复现。
    """

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, prompt: str) -> WorkerResult:
        self.calls.append(prompt)
        return WorkerResult(
            text="假 worker 的答复",
            session_id="session-fake-008",
            success=True,
            reason_kind="completed",
            events=1,
        )


@pytest.fixture()
def store(tmp_path: Path) -> ContextStore:
    """事项级双库（每个用例一份，落在 tmp 里）。"""
    return ContextStore(tmp_path / "context")


@pytest.fixture(scope="module")
def live_env() -> dict[str, str]:
    """模块级夹具：真实运行环境变量（含 key）。**只在内存里**，不落盘、不打印。"""
    return _require_runtime()


@pytest.fixture(scope="module")
def live_worker(live_env: dict[str, str]) -> Callable[[str], WorkerResult]:
    """模块级夹具：**真 headless worker**（真调一次模型）。

    返回一个「吃 prompt、吐 `WorkerResult`」的可调用对象 ——
    正好是 `resolve_approval(worker=…)` 想要的形状。
    """

    def _worker(prompt: str) -> WorkerResult:
        return run_headless(
            prompt,
            timeout_s=RUN_TIMEOUT_S,
            env_extra=live_env,
        )

    return _worker


# ─── 1. 完整闭环：拦截 → ask → approve → M1 resume → 真 worker ──────────


def test_full_approval_loop_with_real_headless_worker(
    java_client, store: ContextStore, tmp_path: Path, live_worker
) -> None:
    """命中 ⇒ 停下来问（卡号 1）；approve ⇒ M1 **结案成 `succeeded`**（T11e-2）
    + **真 worker** 跑成功 + 双库三行齐。"""
    item_id = "it-t4b2b-item"
    worker_calls: list[str] = []
    worker_result: WorkerResult | None = None

    def counting_live_worker(prompt: str) -> WorkerResult:
        """真 worker + 计数（既要「真的跑」，也要「跑了几次」）。"""
        nonlocal worker_result
        worker_calls.append(prompt)
        worker_result = live_worker(prompt)
        return worker_result

    # ── ① 拦截：命中 ⇒ 问一句，不跑 worker ──────────────────────────────
    guarded = run_dispatch_guarded(
        _dispatch("it-t4b2b-loop-001", prompt=HIT_PROMPT),
        dispatch_id="it-t4b2b-loop-1",
        client=java_client,
        fact_log=tmp_path / "chain.jsonl",
        worker=counting_live_worker,
        context_store=store,
        item_id=item_id,
    )

    assert guarded["needs_approval"] is True
    assert guarded["hit"] == "删数据"
    assert guarded["card_id"] == 1, "第一张卡 => 卡号 1"
    assert guarded["run_id"].startswith("run_")

    # M1 那边：run **真的**是 waiting_approval
    snapshot = java_client.get_run(guarded["run_id"])
    assert snapshot["status"] == "waiting_approval"

    # worker **没跑**（人工还没决定）
    assert worker_calls == []

    # 双库里先有一条 event（带卡号）
    records = store.load(item_id)
    assert [r["kind"] for r in records] == ["event"]
    assert records[0]["payload"]["card"] == 1

    # ── ② 决定：approve ⇒ M1 resume + 双库 + 真 worker ──────────────────
    result = resolve_approval(
        "approve",
        client=java_client,
        run_id=guarded["run_id"],
        item_id=item_id,
        context_store=store,
        worker=counting_live_worker,
        prompt=WORKER_PROMPT,
        title=APPROVAL_TITLE,
        card_id=guarded["card_id"],
    )

    assert result["decision"] == "approve"
    # `run_status` 是 **resume 那一刻** M1 回的状态（approve ⇒ `running`）
    # ⇒ 这一条**一字未改**（返回体口径没动）。
    assert result["run_status"] == "running"

    # M1 那边：run **结案了**（T11e-2：approve 后补 `finish`）
    # —— 之前这里是 `running`（那正是本单要修的「账本没结案」）。
    snapshot = java_client.get_run(guarded["run_id"])
    assert snapshot["status"] == "succeeded"
    assert snapshot["termination"]["reason"] == "completed"

    # 真 worker：跑过了、成功、判据是 reason.kind（R6）
    assert worker_calls == [WORKER_PROMPT], "approve => worker 真被调了 1 次"
    assert result["worker"]["success"] is True
    assert result["worker"]["reason_kind"] == "completed"
    assert result["worker"]["session_id"], "真跑 => 有会话 id"
    assert result["worker"]["text_len"] > 0, "真跑 => 有答复文本"

    # 双库：event / answer / decided 各 1 条，卡号一致
    records = store.load(item_id)
    assert [r["kind"] for r in records] == ["event", "answer", "decided"]
    answer = records[1]
    decided = records[2]
    assert answer["card"] == 1
    assert decided["card"] == 1
    assert answer["card"] == decided["card"]
    assert answer["choice"] == 0  # 「继续」的下标
    assert decided["choice"] == "approve"  # 决策**字符串**

    # ── 真输出取证（判据 §3.3 要求的字段，原样打出来）──────────────────
    print("\n" + "=" * 68)
    print("[闭环真实输出]")
    print("=" * 68)
    print(f"card_id            = {guarded['card_id']}")
    print(f"M1 status(拦截后)  = waiting_approval")
    print(f"M1 status(approve) = {snapshot['status']}")
    print(f"run_id             = {guarded['run_id']}")
    print(f"worker.success     = {result['worker']['success']}")
    print(f"worker.reason_kind = {result['worker']['reason_kind']!r}")
    print(f"worker.session_id  = {result['worker']['session_id']!r}")
    print(f"worker.events      = {result['worker']['events']}")
    print(f"worker.text        = {(worker_result.text if worker_result else '')!r}")
    print("--- 双库三行 ---")
    for record in records:
        print(json.dumps(record, ensure_ascii=False, sort_keys=True))
    print("=" * 68 + "\n")


# ─── 2. 第二张卡：同一事项再拦一次 ⇒ 卡号递增 ──────────────────────────


def test_second_card_id_increments(java_client, store: ContextStore, tmp_path: Path) -> None:
    """同一个事项第 2 次命中拦截 ⇒ `card_id == 2`（**递增**，不是永远 1）。"""
    item_id = "it-t4b2b-second-item"
    fact_log = tmp_path / "chain.jsonl"

    # 第 1 次：拦截 + 决定（用假 worker，不烧 token —— 这条验的是**卡号**）
    first = run_dispatch_guarded(
        _dispatch("it-t4b2b-card-001", prompt=HIT_PROMPT),
        dispatch_id="it-t4b2b-card-1",
        client=java_client,
        fact_log=fact_log,
        context_store=store,
        item_id=item_id,
    )
    assert first["card_id"] == 1

    resolve_approval(
        "approve",
        client=java_client,
        run_id=first["run_id"],
        item_id=item_id,
        context_store=store,
        worker=_CountingWorker(),
        prompt=HIT_PROMPT,
        title=APPROVAL_TITLE,
        card_id=first["card_id"],
    )

    # 第 2 次：**新派单**（新幂等键 ⇒ M1 建新 run），同一个事项再拦一次
    second = run_dispatch_guarded(
        _dispatch("it-t4b2b-card-002", prompt=HIT_PROMPT),
        dispatch_id="it-t4b2b-card-2",
        client=java_client,
        fact_log=fact_log,
        context_store=store,
        item_id=item_id,
    )
    assert second["card_id"] == 2, "第二张卡 => 卡号 2（递增）"
    assert second["run_id"] != first["run_id"], "新幂等键 => M1 建的是新 run"

    # 第 2 张卡的 event 也带着卡号 2
    records = store.load(item_id)
    events = [r for r in records if r["kind"] == "event"]
    assert [e["payload"]["card"] for e in events] == [1, 2]

    print(
        f"\n[卡片递增] 第 1 张 card_id={first['card_id']} (run {first['run_id']})"
        f" -> 第 2 张 card_id={second['card_id']} (run {second['run_id']})"
    )


# ─── 3. deny ⇒ 不跑 worker ───────────────────────────────────────────────


def test_deny_fails_run_and_never_calls_worker(
    java_client, store: ContextStore, tmp_path: Path
) -> None:
    """`deny` ⇒ M1 `failed` + **worker 一次都没被调** + 双库 `decided.choice == "deny"`。"""
    item_id = "it-t4b2b-deny-item"
    worker = _CountingWorker()

    guarded = run_dispatch_guarded(
        _dispatch("it-t4b2b-deny-001", prompt=HIT_PROMPT),
        dispatch_id="it-t4b2b-deny-1",
        client=java_client,
        fact_log=tmp_path / "chain.jsonl",
        worker=worker,
        context_store=store,
        item_id=item_id,
    )
    assert guarded["needs_approval"] is True
    assert guarded["card_id"] == 1
    assert worker.calls == []

    result = resolve_approval(
        "deny",
        client=java_client,
        run_id=guarded["run_id"],
        item_id=item_id,
        context_store=store,
        worker=worker,
        prompt=HIT_PROMPT,
        title=APPROVAL_TITLE,
        card_id=guarded["card_id"],
    )

    assert result["decision"] == "deny"
    assert result["run_status"] == "failed"
    assert result["worker"] is None

    snapshot = java_client.get_run(guarded["run_id"])
    assert snapshot["status"] == "failed"
    assert snapshot["termination"]["reason"] == "approval_denied"

    # worker **一次都没被调用**（拦截时不跑，deny 也不跑）
    assert worker.calls == []

    records = store.load(item_id)
    assert [r["kind"] for r in records] == ["event", "answer", "decided"]
    assert records[1]["choice"] == 1  # 「取消」的下标
    assert records[2]["choice"] == "deny"  # 决策**字符串**
    assert records[1]["card"] == records[2]["card"] == 1

    print(
        f"\n[deny 路径] run_status={result['run_status']!r} "
        f"termination.reason={snapshot['termination']['reason']!r} "
        f"worker 调用次数={len(worker.calls)} (应为 0)"
    )
