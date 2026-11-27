"""控制台**派活**（TASK-056 / T19c · Phase 2D）与**派活排队**（TASK-057 / T20a）的测试。

## 用例清单（判据 §5 逐条对齐）

| # | 用例 | 覆盖判据 |
|---|------|---------|
| 1 | `hand:*` 执行器 ⇒ 400（文案说明走脑侧 TASK 卡） | 1 |
| 2 | prompt 超 4000 字 ⇒ 400 | 1 |
| 3 | prompt 为空 ⇒ 400 | 1 |
| 4 | 不认识的执行器形状 ⇒ 400 | 1 |
| 5 | worker profile 不在可选项里 ⇒ 400 | 1 |
| 6 | 缺省 executor ⇒ 用注册表里的默认 worker profile | 2 |
| 7 | 提交 ⇒ 202 + `status="queued"` | 2 |
| 8 | 后台线程真跑 ⇒ 状态流转 queued→running→ok | 2 |
| 9 | worker 失败 ⇒ `failed` + 真错误（不编） | 2 |
| 10 | 执行器抛异常 ⇒ `failed` + 真实异常信息 | 2 |
| 11 | 连派 3 条 ⇒ 位次 1/2/3（**不再 409**） | 1 |
| 12 | 实际按 FIFO 顺序执行（并发恒为 1） | 1 |
| 13 | 队列满 ⇒ 拒绝（`JobQueueFull` ⇒ 429），前面的不丢 | 2 |
| 14 | 活跑完 ⇒ 队列腾出位置 ⇒ 又能提交 | 2 |
| 15 | 列表里排队中的位次从 1 数起（正在跑的 ⇒ 0） | 1 |
| 16 | 取消排队中的活 ⇒ `failed(canceled_by_user)` | §2 |
| 17 | 取消未知 / 正在跑 / 已结束的 ⇒ 对应异常 | §2 |
| 18 | 重启 ⇒ 遗留 `queued` 变 `failed(queue_lost_on_restart)` | 3 |
| 19 | 重启恢复**幂等**（跑两次只写一次终态） | 3 |
| 20 | `jobs.jsonl` **不含完整 prompt**（只有预览 + sha256） | 4 |
| 21 | 流水不落完整 prompt 的 sha256 也对得上 | 4 |
| 22 | 任务列表按 job_id 归并（一个 job 只有一条最新状态） | 2 |
| 23 | 惰性超时判定（running 超过看门狗 ⇒ 显示 timeout） | 2 |

## 测试纪律

* **不真跑 dsh** —— 全部用**假 worker**（`worker_factory` 注入）
  ⇒ 单测离线可跑、秒级完成；
* **真机端到端**（真跑一条短 prompt）在回执里单独贴证据，**不塞进 pytest**
  （一条真活要几十秒，会拖垮整套测试）。
"""

from __future__ import annotations

import hashlib
import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import jobs as jobs_mod  # noqa: E402
from v2.console import router as router_mod  # noqa: E402


# ══════════════════════════ 假 worker ══════════════════════════


class FakeWorkerResult:
    """假 worker 结果（**形状与 `WorkerResult` 一致**）。"""

    def __init__(
        self,
        *,
        success: bool = True,
        reason_kind: str = "completed",
        text: str = "干完了。",
    ) -> None:
        self.success = success
        self.reason_kind = reason_kind
        self.text = text


def make_runner(
    tmp_path: Path,
    *,
    worker: Any = None,
    profiles: list[str] | None = None,
    default_profile: str = "headless",
    timeout_s: float = 360.0,
    on_finish: Any = None,
    max_queue: int = jobs_mod.MAX_QUEUE,
) -> jobs_mod.JobRunner:
    """造一个派活执行器（**假 worker** ⇒ 不真跑 dsh）。

    * `worker` —— 假 worker 函数（`prompt ⇒ 结果`）；**默认立刻成功**；
    * `profiles` —— 可用的 worker profile 名单（**缺省 `["headless"]`**）。
    """

    def _default_worker(prompt: str) -> Any:
        return FakeWorkerResult(success=True, text="干完了：" + prompt[:20])

    def _factory(executor: str) -> Any:
        if worker is None:
            return _default_worker
        return worker

    return jobs_mod.JobRunner(
        store=jobs_mod.JobStore(tmp_path / "console" / "jobs.jsonl"),
        worker_factory=_factory,
        profiles_fn=lambda: list(
            profiles if profiles is not None else ["headless"]
        ),
        default_profile_fn=lambda: default_profile,
        on_finish=on_finish,
        timeout_s=timeout_s,
        max_queue=max_queue,
    )


def wait_for_status(
    runner: jobs_mod.JobRunner,
    job_id: str,
    wanted: set[str],
    *,
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    """等一个 job 变成某个状态（**等不到就失败** —— 不许默默跳过）。"""
    deadline = time.monotonic() + timeout_s
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        job = runner.get(job_id)
        if job is not None:
            last = job
            if str(job.get("status")) in wanted:
                return job
        time.sleep(0.02)
    raise AssertionError(
        f"job {job_id} 在 {timeout_s} 秒内没进 {wanted}（最后状态：{last.get('status')!r}）"
    )


# ══════════════════════════ 1. 参数校验 ══════════════════════════


def test_hand_executor_is_rejected_with_handoff_message(tmp_path: Path) -> None:
    """判据 1：`hand:allow-14` ⇒ 400，文案**说明走脑侧 TASK 卡**。"""
    runner = make_runner(tmp_path)
    with pytest.raises(jobs_mod.JobInvalid) as excinfo:
        runner.submit("干点活", "hand:allow-14")
    message = str(excinfo.value)
    # **精确断言**（不是「含 TASK」就行）——
    # 删掉 hand 分支后消息会变成「执行器不认识：…」，那条消息**也含 TASK**
    # ⇒ 只断言「含 TASK」是**守不住的**。
    assert message == jobs_mod.HAND_REJECTION, message
    assert "TASK" in message, message
    assert "脑侧" in message, message


def test_prompt_over_4000_chars_is_rejected(tmp_path: Path) -> None:
    """判据 1：提示词超 4000 字 ⇒ 400。"""
    runner = make_runner(tmp_path)
    with pytest.raises(jobs_mod.JobInvalid) as excinfo:
        runner.submit("x" * 4001)
    assert "4000" in str(excinfo.value)


def test_empty_prompt_is_rejected(tmp_path: Path) -> None:
    """判据 1（补）：prompt 为空 ⇒ 400（不许派一条空活）。"""
    runner = make_runner(tmp_path)
    with pytest.raises(jobs_mod.JobInvalid):
        runner.submit("")


def test_unknown_executor_shape_is_rejected(tmp_path: Path) -> None:
    """判据 1（补）：不认识的执行器形状 ⇒ 400。"""
    runner = make_runner(tmp_path)
    with pytest.raises(jobs_mod.JobInvalid):
        runner.submit("干点活", "robot:xxx")


def test_worker_profile_not_in_options_is_rejected(tmp_path: Path) -> None:
    """判据 1（补）：profile 不在可选项里 ⇒ 400（写了也没法用）。"""
    runner = make_runner(tmp_path, profiles=["headless"])
    with pytest.raises(jobs_mod.JobInvalid) as excinfo:
        runner.submit("干点活", "worker:not-a-profile")
    assert "not-a-profile" in str(excinfo.value)


# ══════════════════════════ 2. 提交与执行 ══════════════════════════


def test_default_executor_uses_registry_profile(tmp_path: Path) -> None:
    """判据 2：executor 缺省 ⇒ 用**注册表里的默认 worker profile**。"""
    runner = make_runner(tmp_path, default_profile="headless")
    job = runner.submit("干点活")
    assert job["executor"] == "worker:headless"
    assert job["status"] == jobs_mod.STATUS_QUEUED


def test_submit_returns_queued_job(tmp_path: Path) -> None:
    """判据 2：提交 ⇒ 返回 `status="queued"` 的任务记录。"""
    runner = make_runner(tmp_path)
    job = runner.submit("干点活")
    assert job["job_id"]
    assert job["status"] == jobs_mod.STATUS_QUEUED
    assert job["executor"] == "worker:headless"
    assert job["trigger_reason"] == "manual"


def test_trigger_reason_is_kept_for_wakeup_attribution(tmp_path: Path) -> None:
    runner = make_runner(tmp_path)
    job = runner.submit("复查", fields={"trigger_reason": "recheck"})
    assert job["trigger_reason"] == "recheck"


def test_wait_state_distinguishes_running_from_timed_out() -> None:
    assert jobs_mod.wait_state({"status": jobs_mod.STATUS_RUNNING}) == "running"
    assert jobs_mod.wait_state({"status": jobs_mod.STATUS_TIMEOUT}) == "timed_out"
    assert jobs_mod.wait_state({"status": jobs_mod.STATUS_QUEUED}) == "queued"


def test_background_thread_actually_runs_the_worker(tmp_path: Path) -> None:
    """判据 2：**后台线程真跑** ⇒ 状态流转 queued→running→ok。

    * 假 worker 会被**真的调一次**（证明不是 mock 出来的状态）；
    * 终态是 `ok`，并带出 worker 的摘要。
    """
    calls: list[str] = []
    gate = threading.Event()

    def _worker(prompt: str) -> Any:
        calls.append(prompt)
        gate.wait(2.0)
        return FakeWorkerResult(success=True, text="真跑完了")

    runner = make_runner(tmp_path, worker=_worker)
    job = runner.submit("派一条活")
    # 提交是**异步**的 ⇒ 先看它确实进了 running。
    running = wait_for_status(runner, job["job_id"], {jobs_mod.STATUS_RUNNING})
    assert running["started_at"]
    gate.set()
    done = wait_for_status(runner, job["job_id"], {jobs_mod.STATUS_OK})

    assert calls == ["派一条活"], "worker 没被调"
    assert done["status"] == jobs_mod.STATUS_OK
    assert done["result_summary"] == "真跑完了"
    assert done["finished_at"]
    assert isinstance(done["duration_ms"], int)


def test_failed_worker_marks_job_failed_with_real_reason(tmp_path: Path) -> None:
    """判据 2（补）：worker 没干完 ⇒ `failed` + **真错误**（不编）。"""

    def _worker(prompt: str) -> Any:
        return FakeWorkerResult(success=False, reason_kind="error", text="半路断了")

    runner = make_runner(tmp_path, worker=_worker)
    job = runner.submit("会失败的活")
    done = wait_for_status(runner, job["job_id"], {jobs_mod.STATUS_FAILED})
    assert done["status"] == jobs_mod.STATUS_FAILED
    assert done["exit"] == "error"
    assert "error" in str(done["error"])


def test_worker_exception_marks_job_failed_with_exception_text(tmp_path: Path) -> None:
    """判据 2（补）：执行器抛异常 ⇒ `failed` + **真实异常信息**（不吞）。"""

    def _worker(prompt: str) -> Any:
        raise RuntimeError("dsh 起不来")

    runner = make_runner(tmp_path, worker=_worker)
    job = runner.submit("会炸的活")
    done = wait_for_status(runner, job["job_id"], {jobs_mod.STATUS_FAILED})
    assert done["status"] == jobs_mod.STATUS_FAILED
    assert "dsh 起不来" in str(done["error"])


def test_jobs_are_merged_by_job_id(tmp_path: Path) -> None:
    """判据 2（补）：流水里同一个 job 有多行 ⇒ **列表只出一条（最新状态）**。"""
    runner = make_runner(tmp_path)
    job = runner.submit("一条活")
    wait_for_status(runner, job["job_id"], {jobs_mod.STATUS_OK})
    listed = runner.list()
    ids = [item["job_id"] for item in listed]
    assert ids.count(job["job_id"]) == 1, listed


# ══════════════════════════ 3. 排队（FIFO，替代 409 busy）════════════


def test_three_submits_get_positions_1_2_3(tmp_path: Path) -> None:
    """判据 1：**连续提交 3 条 ⇒ 位次 1 / 2 / 3**（**不再 409**）。

    * worker 卡住 ⇒ 三条都还**没跑完** ⇒ 位次不会因为「前面开跑」而变；
    * **每条都是 `queued`**（没有一条被拒）。
    """
    gate = threading.Event()

    def _worker(prompt: str) -> Any:
        gate.wait(3.0)
        return FakeWorkerResult(success=True)

    runner = make_runner(tmp_path, worker=_worker)
    jobs = [runner.submit(f"第{n}条") for n in (1, 2, 3)]
    assert [job["position"] for job in jobs] == [1, 2, 3], jobs
    assert all(job["status"] == jobs_mod.STATUS_QUEUED for job in jobs)
    gate.set()


def test_queue_runs_in_fifo_order(tmp_path: Path) -> None:
    """判据 1：**实际按提交顺序执行**（job 完成顺序 = 提交顺序）。

    * worker 把跑过的 prompt 记下来；
    * **同一时刻只有 1 个在跑**（并发计数器断言）⇒ 不互踩。
    """
    order: list[str] = []
    live = 0
    peak = 0
    lock = threading.Lock()

    def _worker(prompt: str) -> Any:
        nonlocal live, peak
        with lock:
            live += 1
            peak = max(peak, live)
        try:
            time.sleep(0.02)
            order.append(prompt)
            return FakeWorkerResult(success=True)
        finally:
            with lock:
                live -= 1

    runner = make_runner(tmp_path, worker=_worker)
    jobs = [runner.submit(f"第{n}条") for n in (1, 2, 3)]
    for job in jobs:
        wait_for_status(runner, job["job_id"], {jobs_mod.STATUS_OK})
    assert order == ["第1条", "第2条", "第3条"], order
    assert peak == 1, f"并发跑了 {peak} 条（应当是 1）"


def test_queue_full_raises_queue_full_when_limit_reached(tmp_path: Path) -> None:
    """判据 2：**队列满 ⇒ 拒绝**（`JobQueueFull` ⇒ HTTP 429）。

    * 上限 `max_queue` 条（**含正在跑的那条**）；
    * 第 `max_queue + 1` 条被拒 ⇒ **前面的不丢**。
    """
    gate = threading.Event()

    def _worker(prompt: str) -> Any:
        gate.wait(3.0)
        return FakeWorkerResult(success=True)

    runner = make_runner(tmp_path, worker=_worker, max_queue=3)
    accepted = [runner.submit(f"第{n}条") for n in (1, 2, 3)]
    with pytest.raises(jobs_mod.JobQueueFull):
        runner.submit("第4条")
    # 前 3 条**一条都没丢**。
    assert len(runner.list(limit=10)) == 3, runner.list(limit=10)
    assert {job["job_id"] for job in accepted} == {
        item["job_id"] for item in runner.list(limit=10)
    }
    gate.set()


def test_runner_accepts_new_job_after_previous_finished(tmp_path: Path) -> None:
    """判据 2（补）：活跑完 ⇒ **队列腾出位置** ⇒ 又能提交。

    **反向验证**：出队没做的话，队列只进不出 ⇒ 迟早永远满。
    """
    runner = make_runner(tmp_path)
    first = runner.submit("第一条")
    wait_for_status(runner, first["job_id"], {jobs_mod.STATUS_OK})
    second = runner.submit("第二条")  # 不抛 ⇒ 队列腾干净了
    assert second["job_id"] != first["job_id"]


def test_finished_job_frees_a_queue_slot(tmp_path: Path) -> None:
    """判据 2（补，**这条才是「出队」的真守卫**）：**跑完一条 ⇒ 队列腾一个位置**。

    **为什么另起一条**：上一条只提交 2 条（上限 20）⇒ **队列根本没满**
    ⇒ 「出队没做」它也绿 ⇒ 守不住。

    **怎么写得确定**：
    * 每条 prompt **各自的闸**（第一条 / 第二条分别卡）⇒
      「队列是满的」这件事**不依赖时序**；
    * **出队用轮询判定** —— 因为终态是**先写流水、后出队**
      ⇒ 看到 `ok` 的那一刻位置**可能还没腾出来**（真竞态）。
    """
    gate_a = threading.Event()
    gate_b = threading.Event()

    def _worker(prompt: str) -> Any:
        if prompt == "第一条":
            gate_a.wait(5.0)
        else:
            gate_b.wait(5.0)
        return FakeWorkerResult(success=True)

    runner = make_runner(tmp_path, worker=_worker, max_queue=2)
    first = runner.submit("第一条")
    runner.submit("第二条")
    # **两条都在队列里**（含正在跑的那条）⇒ 满了。
    with pytest.raises(jobs_mod.JobQueueFull):
        runner.submit("塞不进来的第三条")

    # **放第一条跑完** ⇒ 它出队 ⇒ 位置腾出来。
    gate_a.set()
    wait_for_status(runner, first["job_id"], {jobs_mod.STATUS_OK})

    third = None
    deadline = time.monotonic() + 5.0
    while third is None and time.monotonic() < deadline:
        try:
            third = runner.submit("第三条")
        except jobs_mod.JobQueueFull:
            time.sleep(0.02)
    assert third is not None, "跑完一条之后队列位置没腾出来（出队没做？）"
    gate_b.set()


def test_queued_position_in_list_counts_only_waiting_jobs(tmp_path: Path) -> None:
    """判据 1（补）：**列表里**排队中的位次按「排队中这一组」从 1 数起。

    * **正在跑的那条不在排队序列里** ⇒ 它的 `position` 是 0；
    * 排在它后面的第一条 ⇒ 第 1 位。
    """
    gate = threading.Event()

    def _worker(prompt: str) -> Any:
        gate.wait(3.0)
        return FakeWorkerResult(success=True)

    runner = make_runner(tmp_path, worker=_worker)
    first = runner.submit("第一条")
    wait_for_status(runner, first["job_id"], {jobs_mod.STATUS_RUNNING})
    second = runner.submit("第二条")
    third = runner.submit("第三条")

    positions = {job["job_id"]: job["position"] for job in runner.list(limit=10)}
    assert positions[first["job_id"]] == 0, positions  # 正在跑的 ⇒ 不占位次
    assert positions[second["job_id"]] == 1, positions
    assert positions[third["job_id"]] == 2, positions
    gate.set()


def test_finished_job_has_zero_position(tmp_path: Path) -> None:
    """判据 1（补）：**已结束**的 job 位次是 0（不在排队序列里）。"""
    runner = make_runner(tmp_path)
    job = runner.submit("一条活")
    wait_for_status(runner, job["job_id"], {jobs_mod.STATUS_OK})
    assert runner.get(job["job_id"])["position"] == 0


# ══════════════════════════ 3b. 取消 ══════════════════════════


def test_cancel_queued_job_marks_it_failed_and_removes_from_queue(
    tmp_path: Path,
) -> None:
    """判据 §2（可选项，做了）：**取消排队中的活** ⇒ `failed` + 移出队列。

    * 后台线程**不会**再去跑它（worker 没被调过）；
    * 流水里有 `canceled_by_user`。
    """
    gate = threading.Event()
    calls: list[str] = []

    def _worker(prompt: str) -> Any:
        calls.append(prompt)
        gate.wait(3.0)
        return FakeWorkerResult(success=True)

    runner = make_runner(tmp_path, worker=_worker)
    runner.submit("第一条")
    wait_for_status(runner, runner.list(limit=1)[0]["job_id"], {jobs_mod.STATUS_RUNNING})
    second = runner.submit("第二条")

    canceled = runner.cancel(second["job_id"])
    assert canceled["status"] == jobs_mod.STATUS_FAILED
    assert canceled["error"] == jobs_mod.CANCEL_REASON
    assert "第二条" not in calls, "被取消的活还是跑了"
    gate.set()


def test_cancel_unknown_job_raises_not_found(tmp_path: Path) -> None:
    """判据 §2（可选项）：取消**压根没有**的 job ⇒ `JobNotFound`（⇒ 404）。"""
    runner = make_runner(tmp_path)
    with pytest.raises(jobs_mod.JobNotFound):
        runner.cancel("没有这个job")


def test_cancel_running_job_is_rejected(tmp_path: Path) -> None:
    """判据 §2（可选项）：**正在跑的取消不了** ⇒ `JobNotCancellable`（⇒ 409）。"""
    gate = threading.Event()

    def _worker(prompt: str) -> Any:
        gate.wait(3.0)
        return FakeWorkerResult(success=True)

    runner = make_runner(tmp_path, worker=_worker)
    job = runner.submit("正在跑")
    wait_for_status(runner, job["job_id"], {jobs_mod.STATUS_RUNNING})
    with pytest.raises(jobs_mod.JobNotCancellable):
        runner.cancel(job["job_id"])
    gate.set()


def test_cancel_finished_job_is_rejected(tmp_path: Path) -> None:
    """判据 §2（可选项）：**已结束的取消不了** ⇒ `JobNotCancellable`（⇒ 409）。"""
    runner = make_runner(tmp_path)
    job = runner.submit("跑完了")
    wait_for_status(runner, job["job_id"], {jobs_mod.STATUS_OK})
    with pytest.raises(jobs_mod.JobNotCancellable):
        runner.cancel(job["job_id"])


# ══════════════════════════ 3c. 重启恢复 ══════════════════════════


def test_recover_orphans_marks_queued_jobs_failed(tmp_path: Path) -> None:
    """判据 3：**服务重启** ⇒ 遗留的 `queued` 变 `failed(queue_lost_on_restart)`。

    * **不自动重跑**（避免重启风暴）—— 恢复后 worker **一次都没被调**；
    * **不静默丢** —— 流水里有终态行。
    """
    calls: list[str] = []

    def _worker(prompt: str) -> Any:
        calls.append(prompt)
        return FakeWorkerResult(success=True)

    runner = make_runner(tmp_path, worker=_worker)
    # 造一条**遗留的 queued**（直接往流水里写，模拟「上次进程留下的」）。
    store = jobs_mod.JobStore(tmp_path / "console" / "jobs.jsonl")
    store.append(
        {
            "job_id": "leftover01",
            "created_at": "2026-11-11T00:00:00+00:00",
            "status": jobs_mod.STATUS_QUEUED,
            "prompt_preview": "上次留下的活",
        }
    )

    fresh = make_runner(tmp_path, worker=_worker)
    recovered = fresh.recover_orphans()

    assert [job["job_id"] for job in recovered] == ["leftover01"], recovered
    assert recovered[0]["status"] == jobs_mod.STATUS_FAILED
    assert recovered[0]["error"] == jobs_mod.RESTART_LOST_REASON

    seen = fresh.get("leftover01")
    assert seen is not None
    assert seen["status"] == jobs_mod.STATUS_FAILED
    assert seen["error"] == jobs_mod.RESTART_LOST_REASON
    assert calls == [], "重启后不该自动重跑"


def test_recover_orphans_is_idempotent(tmp_path: Path) -> None:
    """判据 3（补）：**恢复跑两次** ⇒ 第二次没有遗留（幂等 ⇒ 不重复写终态）。"""
    store = jobs_mod.JobStore(tmp_path / "console" / "jobs.jsonl")
    store.append({"job_id": "leftover01", "status": jobs_mod.STATUS_QUEUED})

    runner = make_runner(tmp_path)
    assert len(runner.recover_orphans()) == 1
    assert runner.recover_orphans() == []


def test_recover_orphans_ignores_finished_jobs(tmp_path: Path) -> None:
    """判据 3（补）：**已结束的** job 不算遗留（别把它改成失败）。"""
    store = jobs_mod.JobStore(tmp_path / "console" / "jobs.jsonl")
    store.append({"job_id": "done000001", "status": jobs_mod.STATUS_OK})

    runner = make_runner(tmp_path)
    assert runner.recover_orphans() == []
    assert runner.get("done000001")["status"] == jobs_mod.STATUS_OK


# ══════════════════════════ 4. 流水不含完整 prompt ══════════════════


def test_jobs_jsonl_does_not_contain_full_prompt(tmp_path: Path) -> None:
    """判据 4：`jobs.jsonl` **不含完整 prompt**（只有 preview + sha256）。

    **用长 prompt 验**（>200 字）⇒ 预览被截断 ⇒ 全文**没有**进流水。
    （≤200 字的短 prompt，预览**就是**全文 —— 那是任务卡 §2 写明的口径：
    「避免把**长文**写进流水」。见下面那条短 prompt 的用例。）
    """
    runner = make_runner(tmp_path)
    secret_tail = "这一段绝不能进流水"
    prompt = ("前半段内容" * 60) + secret_tail
    assert len(prompt) > jobs_mod.PREVIEW_MAX_CHARS
    job = runner.submit(prompt)
    wait_for_status(runner, job["job_id"], {jobs_mod.STATUS_OK})

    path = tmp_path / "console" / "jobs.jsonl"
    raw = path.read_text(encoding="utf-8")
    assert secret_tail not in raw, "完整 prompt 进了流水"
    assert prompt not in raw, "完整 prompt 进了流水"

    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    assert rows, "流水是空的"
    for row in rows:
        assert row["prompt_preview"] == prompt[: jobs_mod.PREVIEW_MAX_CHARS]
        assert row["prompt_sha256"] == hashlib.sha256(
            prompt.encode("utf-8")
        ).hexdigest()


def test_short_prompt_preview_is_the_whole_text(tmp_path: Path) -> None:
    """口径补充（**明说，不藏**）：≤200 字的短 prompt，预览**就是**全文。

    **为什么这样不算破判据 4**：任务卡 §2 写的是「**避免把长文写进流水**」
    ⇒ 短 prompt 全文落盘是**规格内的**（本来就不长）；
    流水里**永远只有 `prompt_preview` + `prompt_sha256` 两个字段**，
    没有第三份正文。
    """
    runner = make_runner(tmp_path)
    prompt = "短短一句话"
    job = runner.submit(prompt)
    wait_for_status(runner, job["job_id"], {jobs_mod.STATUS_OK})
    rows = [
        json.loads(line)
        for line in (tmp_path / "console" / "jobs.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    assert rows
    for row in rows:
        assert row["prompt_preview"] == prompt
        assert "prompt" not in row or row.get("prompt") is None


def test_long_prompt_preview_is_truncated(tmp_path: Path) -> None:
    """判据 4（补）：长 prompt 的预览**只留前 200 字**。"""
    runner = make_runner(tmp_path)
    prompt = "字" * 500
    job = runner.submit(prompt)
    wait_for_status(runner, job["job_id"], {jobs_mod.STATUS_OK})
    rows = [
        json.loads(line)
        for line in (tmp_path / "console" / "jobs.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    assert all(len(row["prompt_preview"]) == jobs_mod.PREVIEW_MAX_CHARS for row in rows)


# ══════════════════════════ 5. 查询与超时 ══════════════════════════


def test_get_unknown_job_returns_none(tmp_path: Path) -> None:
    """判据 2（补）：查不��的 job ⇒ `None`（不编一个出来）。"""
    runner = make_runner(tmp_path)
    assert runner.get("没有这个job") is None


def test_running_job_beyond_watchdog_shows_timeout(tmp_path: Path) -> None:
    """判据 2（补）：**惰性超时判定** —— running 超时限 ⇒ 显示 `timeout`。

    * 用一个**极小**的看门狗时限（0.01 秒）⇒ 不用真等 360 秒；
    * 时间戳往回拨 ⇒ 立刻「超过时限」。
    """
    gate = threading.Event()

    def _worker(prompt: str) -> Any:
        gate.wait(3.0)
        return FakeWorkerResult(success=True)

    runner = make_runner(tmp_path, worker=_worker)
    job = runner.submit("会超时的活")
    wait_for_status(runner, job["job_id"], {jobs_mod.STATUS_RUNNING})

    # 把 `started_at` 往回拨（改成公元 2000 年）⇒ 一定超时限。
    path = tmp_path / "console" / "jobs.jsonl"
    rows = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    for row in rows:
        if row.get("status") == jobs_mod.STATUS_RUNNING:
            row["started_at"] = "2000-01-01T00:00:00+00:00"
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )

    # 用**小时限**的 runner 去查 ⇒ 惰性判定立刻判超时。
    watcher = make_runner(tmp_path, worker=_worker, timeout_s=0.01)
    seen = watcher.get(job["job_id"])
    assert seen is not None
    assert seen["status"] == jobs_mod.STATUS_TIMEOUT
    assert "超时" in str(seen["error"])
    assert seen.get("finished_at"), "超时终态必须落 finished_at"
    rows_after = [
        json.loads(line)
        for line in (tmp_path / "console" / "jobs.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(
        row.get("job_id") == job["job_id"] and row.get("status") == jobs_mod.STATUS_TIMEOUT
        and row.get("finished_at")
        for row in rows_after
    )
    gate.set()


def test_timeout_does_not_enqueue_fallback(tmp_path: Path) -> None:
    """超时不是可重试失败：只留 timeout job，不许把同一 prompt 排给下一执行器。"""

    def _worker(prompt: str) -> Any:
        time.sleep(0.15)
        return RouteFakeWorkerResult(success=False, reason_kind="timeout")

    runner = make_route_runner(tmp_path, worker=_worker, timeout_s=0.01)
    job = runner.submit("这条会超时", kind="code")
    seen = wait_for_route_status(
        runner, job["job_id"], {jobs_mod.STATUS_TIMEOUT}, timeout_s=5.0
    )
    time.sleep(0.2)
    assert seen["status"] == jobs_mod.STATUS_TIMEOUT
    rows = runner.list(limit=50)
    assert len(rows) == 1
    assert not any(row.get("fallback_of") for row in rows)


def test_summary_is_capped_at_200_chars(tmp_path: Path) -> None:
    """判据 2（补）：结果摘要**最多 200 字**（不把长文整段塞进流水）。"""

    def _worker(prompt: str) -> Any:
        return FakeWorkerResult(success=True, text="长" * 900)

    runner = make_runner(tmp_path, worker=_worker)
    job = runner.submit("长输出")
    done = wait_for_status(runner, job["job_id"], {jobs_mod.STATUS_OK})
    assert len(done["result_summary"]) == jobs_mod.SUMMARY_MAX_CHARS


def test_store_reads_back_rows(tmp_path: Path) -> None:
    """判据 2（补）：流水能读回来（**当前文件 + 轮转备份**）。"""
    store = jobs_mod.JobStore(tmp_path / "console" / "jobs.jsonl")
    store.append({"job_id": "abc", "status": "queued"})
    rows = store.read_rows()
    assert rows and rows[0]["job_id"] == "abc"
    assert store.read_latest()[0]["status"] == "queued"


def test_store_skips_broken_lines(tmp_path: Path) -> None:
    """判据 2（补）：坏行跳过（**一行脏数据不该让整份历史读不出来**）。"""
    path = tmp_path / "console" / "jobs.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"job_id": "abc", "status": "queued"})
        + "\n这行是坏 JSON\n"
        + json.dumps({"job_id": "def", "status": "ok"})
        + "\n",
        encoding="utf-8",
    )
    store = jobs_mod.JobStore(path)
    rows = store.read_rows()
    assert [row["job_id"] for row in rows] == ["abc", "def"]


def test_parse_executor_accepts_worker_profile() -> None:
    """口径补充：`worker:<profile>` 是**唯一支持的形状**。"""
    kind, profile = jobs_mod.parse_executor("worker:headless")
    assert kind == "worker"
    assert profile == "headless"


def test_parse_executor_rejects_hand() -> None:
    """口径补充：`hand:*` 一律拒（走脑侧 TASK 卡）。"""
    with pytest.raises(jobs_mod.JobInvalid):
        jobs_mod.parse_executor("hand:allow-14")


def test_on_finish_callback_receives_final_job(tmp_path: Path) -> None:
    """判据 2（补）：活跑完 ⇒ 回调拿到**终态**（server 靠它补流水终态）。"""
    seen: list[dict[str, Any]] = []
    runner = make_runner(
        tmp_path, on_finish=lambda job: seen.append(dict(job))
    )
    job = runner.submit("有回调的活")
    wait_for_status(runner, job["job_id"], {jobs_mod.STATUS_OK})
    deadline = time.monotonic() + 3.0
    while not seen and time.monotonic() < deadline:
        time.sleep(0.02)
    assert seen, "回调没被调"
    assert seen[0]["status"] == jobs_mod.STATUS_OK
    assert seen[0]["job_id"] == job["job_id"]


# ══════════════════════════ T20d：自动路由 + 失败回退链 ══════════════════════════
#
# ## 用例清单（TASK-060 / T20d 判据 §4.3 / §4.4）
# #
# | # | 用例 | 覆盖判据 |
# |---|------|---------|
# | 1 | 只给 `kind` ⇒ 用链路**第一项** | 判据 1 |
# | 2 | 只给 `kind` ⇒ job 记 `kind` / `route` / `attempt=1` | 判据 1 |
# | 3 | 第一项失败 ⇒ **自动出第二项** job（`fallback_of` 指父） | 判据 3 |
# | 4 | 回退 job 的 `attempt` = 2、`executor` = 链路第二项 | 判据 3 |
# | 5 | **最多回退 2 次**（第三次失败 ⇒ 不再回退） | 判据 3 |
# | 6 | 成功 ⇒ **不回退** | 判据 3 |
# | 7 | 显式 `executor` ⇒ **不回退** | 判据 4 |
# | 8 | 显式 `executor` + `kind` ⇒ 用显式的，**仍不回退** | 判据 4 |
# | 9 | `kind` 不认识 ⇒ **JobInvalid**（⇒ 400） | 判据 1 |
# | 10 | 回退 job 走**同一条 prompt**（sha256 对得上） | 判据 3 |
# | 11 | `on_fallback` 回调被调用（带父 job 与子 job） | 判据 3（审计） |
# | 12 | 什么都不给 ⇒ 仍是**默认 worker profile**（老口径不变） | 口径 |
# | 13 | 显式 `kind=default` ⇒ 走 `deepseek:deepseek-flash` | 判据 1 |
# | 14 | 回退 job **排到队尾**（FIFO 不变） | 队列语义 |
# | 15 | 队列上限（20）**照旧**管着回退 job | 队列语义 |
#
# ## 测试纪律
#
# * **不真跑 dsh / 任何 CLI** —— 全部用**假 worker**（`analytic_factory` 注入）。


class RouteFakeWorkerResult:
    """假 worker 结果（T20d 用；**形状与 `WorkerResult` 一致**）。"""

    def __init__(
        self,
        *,
        success: bool = True,
        reason_kind: str = "completed",
        text: str = "干完了。",
    ) -> None:
        self.success = success
        self.reason_kind = reason_kind
        self.text = text


def make_route_runner(
    tmp_path: Path,
    *,
    worker: Any = None,
    models: dict[str, list[str]] | None = None,
    on_fallback: Any = None,
    timeout_s: float = 360.0,
) -> jobs_mod.JobRunner:
    """造一个派活执行器（T20d 用；**假 worker** ⇒ 不真跑 dsh / 不真跑 CLI）。

    * `worker` —— 假 worker 函数（`prompt ⇒ 结果`）；
    * `models` —— 模型白名单（**缺省用精选 6 档** ⇒ 路由链能过闸）。
    """
    from v2.console import registry as registry_mod

    allowed = models if models is not None else registry_mod.list_available_models()

    def _default_worker(prompt: str) -> Any:
        return RouteFakeWorkerResult(success=True, text="干完了")

    def _factory(executor: str) -> Any:
        if worker is None:
            return _default_worker
        return worker

    return jobs_mod.JobRunner(
        store=jobs_mod.JobStore(tmp_path / "console" / "jobs.jsonl"),
        worker_factory=_factory,
        analytic_factory=_factory,
        models_fn=lambda: dict(allowed),
        profiles_fn=lambda: ["headless"],
        default_profile_fn=lambda: "headless",
        on_fallback=on_fallback,
        timeout_s=timeout_s,
    )


def wait_for_route_status(
    runner: jobs_mod.JobRunner,
    job_id: str,
    wanted: set[str],
    *,
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    """等一个 job 变成某个状态（T20d 用；**等不到就失败**）。"""
    deadline = time.monotonic() + timeout_s
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        job = runner.get(job_id)
        if job is not None:
            last = job
            if str(job.get("status")) in wanted:
                return job
        time.sleep(0.02)
    raise AssertionError(
        f"job {job_id} 在 {timeout_s} 秒内没进 {wanted}（最后状态：{last.get('status')!r}）"
    )


def wait_for_route_count(
    runner: jobs_mod.JobRunner,
    wanted: int,
    *,
    timeout_s: float = 5.0,
) -> list[dict[str, Any]]:
    """等流水里出现**至少 `wanted` 条** job（T20d 用；**等不到就失败**）。"""
    deadline = time.monotonic() + timeout_s
    items: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        items = runner.list(limit=50)
        if len(items) >= wanted:
            return items
        time.sleep(0.02)
    raise AssertionError(f"{timeout_s} 秒内只有 {len(items)} 条 job（期望 {wanted} 条）")


def test_kind_only_uses_first_step_of_the_chain(tmp_path: Path) -> None:
    """判据 1：只给 `kind=fast` ⇒ 用**链路第一项** `deepseek:deepseek-flash`。"""
    runner = make_route_runner(tmp_path)
    job = runner.submit("干点活", kind="fast")
    assert job["executor"] == "deepseek:deepseek-flash"
    assert job["model"] == "deepseek-flash"


def test_kind_only_records_kind_route_and_attempt(tmp_path: Path) -> None:
    """判据 1：job 记 `kind` / `route` / `attempt=1`（**老大看得见**）。"""
    runner = make_route_runner(tmp_path)
    job = runner.submit("干点活", kind="code")
    assert job[jobs_mod.FIELD_KIND] == "code"
    assert job[jobs_mod.FIELD_ROUTE] == list(router_mod.chain_of("code"))
    assert job[jobs_mod.FIELD_ATTEMPT] == 1
    assert job[jobs_mod.FIELD_FALLBACK_OF] == ""


def test_unknown_kind_is_rejected(tmp_path: Path) -> None:
    """判据 1：不认识的任务类型 ⇒ **JobInvalid**（⇒ 400）。"""
    runner = make_route_runner(tmp_path)
    with pytest.raises(jobs_mod.JobInvalid):
        runner.submit("干点活", kind="没有这个类型")


def test_explicit_default_kind_uses_deepseek(tmp_path: Path) -> None:
    """判据 1：**显式** `kind=default` ⇒ 走 `deepseek:deepseek-flash`。

    * 注意与「什么都不给」的区别（那是默认 worker profile —— 见下条）。
    """
    runner = make_route_runner(tmp_path)
    job = runner.submit("干点活", kind="default")
    assert job["executor"] == "deepseek:deepseek-flash"


def test_neither_executor_nor_kind_keeps_the_old_worker_default(tmp_path: Path) -> None:
    """**老口径不变**：什么都不给 ⇒ 注册表里的**默认 worker profile**。"""
    runner = make_route_runner(tmp_path)
    job = runner.submit("干点活")
    assert job["executor"] == "worker:headless"
    assert job[jobs_mod.FIELD_KIND] == ""


def test_failure_produces_a_second_job_pointing_at_the_parent(tmp_path: Path) -> None:
    """判据 3：第一项失败 ⇒ **自动出第二项** job（`fallback_of` 指父）。"""
    runner = make_route_runner(
        tmp_path,
        worker=lambda prompt: RouteFakeWorkerResult(success=False, reason_kind="boom"),
    )
    first = runner.submit("干点活", kind="code")
    wait_for_route_status(runner, first["job_id"], {jobs_mod.STATUS_FAILED})

    items = wait_for_route_count(runner, 2)
    # **按 `fallback_of` 找子 job**（列表是「新的在前」⇒ 第一个未必是它）。
    child = next(
        item
        for item in items
        if item.get(jobs_mod.FIELD_FALLBACK_OF) == first["job_id"]
    )
    assert child["job_id"] != first["job_id"]
    assert child[jobs_mod.FIELD_ATTEMPT] == 2
    assert child["executor"] == "claude:claude-fable-5-2"


def test_fallback_job_carries_the_same_prompt(tmp_path: Path) -> None:
    """判据 3：回退 job 走**同一条 prompt**（sha256 对得上）。"""
    runner = make_route_runner(
        tmp_path,
        worker=lambda prompt: RouteFakeWorkerResult(success=False, reason_kind="boom"),
    )
    first = runner.submit("干点活", kind="code")
    wait_for_route_status(runner, first["job_id"], {jobs_mod.STATUS_FAILED})
    items = wait_for_route_count(runner, 2)
    child = next(
        item
        for item in items
        if item.get(jobs_mod.FIELD_FALLBACK_OF) == first["job_id"]
    )
    assert child["prompt_sha256"] == first["prompt_sha256"]
    assert child["prompt_preview"] == first["prompt_preview"]


def test_fallback_stops_after_two_fallbacks(tmp_path: Path) -> None:
    """判据 3：**最多回退 2 次** ⇒ 总共 3 条 job（**不许无限重试**）。"""
    runner = make_route_runner(
        tmp_path,
        worker=lambda prompt: RouteFakeWorkerResult(success=False, reason_kind="boom"),
    )
    first = runner.submit("干点活", kind="code")
    wait_for_route_status(runner, first["job_id"], {jobs_mod.STATUS_FAILED})
    items = wait_for_route_count(runner, 3)
    # **等一会儿** ⇒ 确认**没有**第四条冒出来。
    time.sleep(0.3)
    assert len(runner.list(limit=50)) == 3, runner.list(limit=50)
    attempts = sorted(item[jobs_mod.FIELD_ATTEMPT] for item in items)
    assert attempts == [1, 2, 3], attempts


def test_success_does_not_fallback(tmp_path: Path) -> None:
    """判据 3：成功 ⇒ **不回退**（只有一条 job）。"""
    runner = make_route_runner(tmp_path)
    first = runner.submit("干点活", kind="code")
    wait_for_route_status(runner, first["job_id"], {jobs_mod.STATUS_OK})
    time.sleep(0.2)
    assert len(runner.list(limit=50)) == 1


def test_on_fallback_callback_receives_parent_and_child(tmp_path: Path) -> None:
    """判据 3（审计）：`on_fallback` 被调用（带父 job 与子 job）。"""
    seen: list[tuple[dict[str, Any], dict[str, Any]]] = []
    runner = make_route_runner(
        tmp_path,
        worker=lambda prompt: RouteFakeWorkerResult(success=False, reason_kind="boom"),
        on_fallback=lambda parent, child: seen.append((dict(parent), dict(child))),
    )
    first = runner.submit("干点活", kind="code")
    wait_for_route_status(runner, first["job_id"], {jobs_mod.STATUS_FAILED})
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and not seen:
        time.sleep(0.02)
    assert seen, "on_fallback 没被调用"
    parent, child = seen[0]
    assert parent["job_id"] == first["job_id"]
    assert child[jobs_mod.FIELD_FALLBACK_OF] == first["job_id"]
    assert child["executor"] == "claude:claude-fable-5-2"


def test_explicit_executor_does_not_fallback(tmp_path: Path) -> None:
    """判据 4：显式 `executor` ⇒ **不回退**（老大指定的不许被悄悄换掉）。"""
    runner = make_route_runner(
        tmp_path,
        worker=lambda prompt: RouteFakeWorkerResult(success=False, reason_kind="boom"),
    )
    job = runner.submit("干点活", "claude:claude-opus-5-5")
    wait_for_route_status(runner, job["job_id"], {jobs_mod.STATUS_FAILED})
    time.sleep(0.3)
    assert len(runner.list(limit=50)) == 1
    assert runner.list(limit=50)[0][jobs_mod.FIELD_ROUTE] == ["claude:claude-opus-5-5"]


def test_explicit_executor_with_kind_still_does_not_fallback(tmp_path: Path) -> None:
    """判据 4：**显式 `executor` + `kind`** ⇒ 用显式的，**仍不回退**。"""
    runner = make_route_runner(
        tmp_path,
        worker=lambda prompt: RouteFakeWorkerResult(success=False, reason_kind="boom"),
    )
    job = runner.submit("干点活", "claude:gpt-6-astra", kind="code")
    assert job["executor"] == "claude:gpt-6-astra"
    assert job[jobs_mod.FIELD_KIND] == "code"
    wait_for_route_status(runner, job["job_id"], {jobs_mod.STATUS_FAILED})
    time.sleep(0.3)
    assert len(runner.list(limit=50)) == 1


def test_explicit_executor_with_kind_records_the_kind(tmp_path: Path) -> None:
    """判据 4：`kind` 在显式执行时**只做记录**（不改执行器）。"""
    runner = make_route_runner(tmp_path)
    job = runner.submit("干点活", "deepseek:deepseek-flash", kind="fast")
    assert job["executor"] == "deepseek:deepseek-flash"
    assert job[jobs_mod.FIELD_KIND] == "fast"
    assert job[jobs_mod.FIELD_ROUTE] == ["deepseek:deepseek-flash"]


def test_fallback_job_is_queued_at_the_tail(tmp_path: Path) -> None:
    """**队列语义不变**（FIFO）：回退 job **排到队尾**（不是插队）。"""
    gate = threading.Event()
    calls: list[str] = []

    def _worker(prompt: str) -> Any:
        calls.append(prompt)
        if len(calls) == 1:
            # 第一条卡住 ⇒ 后面的排队
            gate.wait(2.0)
            return RouteFakeWorkerResult(success=False, reason_kind="boom")
        return RouteFakeWorkerResult(success=True, text="干完了")

    runner = make_route_runner(tmp_path, worker=_worker)
    first = runner.submit("第一条", kind="code")
    second = runner.submit("第二条", kind="code")
    wait_for_route_status(runner, first["job_id"], {jobs_mod.STATUS_FAILED})
    items = wait_for_route_count(runner, 3)
    fallback = next(item for item in items if item[jobs_mod.FIELD_FALLBACK_OF])
    # 回退 job 在**最后入队** ⇒ 流水里**晚于**第二条。
    order = [item["job_id"] for item in reversed(items)]
    assert order.index(fallback["job_id"]) > order.index(second["job_id"]), order
    gate.set()


def test_queue_limit_still_applies_to_fallback_jobs(tmp_path: Path) -> None:
    """**队列上限不变**（20 条）—— 回退 job 也占队列位置。

    * **卡住 worker**（`gate`）⇒ 队列真的堵住 ⇒ 第 21 条被拒
      （worker 秒跑完的话队列永远不满，测不到上限）。
    """
    gate = threading.Event()

    def _worker(prompt: str) -> Any:
        gate.wait(3.0)
        return RouteFakeWorkerResult(success=True)

    runner = make_route_runner(tmp_path, worker=_worker)
    for index in range(20):
        runner.submit(f"活 {index}", kind="fast")
    with pytest.raises(jobs_mod.JobQueueFull):
        runner.submit("再多一条", kind="fast")
    gate.set()

def test_parse_executor_accepts_agent() -> None:
    from v2.console import jobs as jobs_mod

    kind, agent_id = jobs_mod.parse_executor("agent:claude-code")
    assert kind == "agent" and agent_id == "claude-code"

def test_job_runner_can_dispatch_agent_executor(tmp_path: Path) -> None:
    from v2.console import jobs as jobs_mod
    from v2.console.executors_adapters import AdapterResult

    seen: list[tuple[str, str | None]] = []

    def factory(agent_id: str, workspace: str | None = None) -> Any:
        def worker(prompt: str) -> Any:
            seen.append((agent_id, workspace))
            return AdapterResult(ok=True, text="agent ok", artifacts=[{"path": "a.txt", "status": "M"}])
        return worker

    runner = jobs_mod.JobRunner(
        store=jobs_mod.JobStore(tmp_path / "console" / "jobs.jsonl"),
        agent_factory=factory,
        timeout_s=10.0,
    )
    job = runner.submit("跑一条", executor="agent:claude-code")
    deadline = time.monotonic() + 5.0
    latest = None
    while time.monotonic() < deadline:
        latest = runner.get(job["job_id"])
        if latest and latest.get("status") in jobs_mod.TERMINAL_STATUSES:
            break
        time.sleep(0.02)
    assert latest is not None and latest["status"] == "ok"
    assert seen and seen[0][0] == "claude-code"
    assert latest.get("artifacts") == [{"path": "a.txt", "status": "M"}]
