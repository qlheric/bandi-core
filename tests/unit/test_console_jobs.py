"""控制台**派活**（TASK-056 / T19c · Phase 2D）的测试。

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
| 11 | 忙时再提交 ⇒ 409 busy | 3 |
| 12 | 活跑完后可以再提交（忙标志会清） | 3 |
| 13 | `jobs.jsonl` **不含完整 prompt**（只有预览 + sha256） | 4 |
| 14 | 流水不落完整 prompt 的 sha256 也对得上 | 4 |
| 15 | 任务列表按 job_id 归并（一个 job 只有一条最新状态） | 2 |
| 16 | 惰性超时判定（running 超过看门狗 ⇒ 显示 timeout） | 2 |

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


# ══════════════════════════ 3. 并发（忙）══════════════════════════


def test_second_submit_while_busy_raises_job_busy(tmp_path: Path) -> None:
    """判据 3：**忙时第二个 ⇒ 409**（同一个时刻只允许 1 个 job）。"""
    gate = threading.Event()

    def _worker(prompt: str) -> Any:
        gate.wait(3.0)
        return FakeWorkerResult(success=True)

    runner = make_runner(tmp_path, worker=_worker)
    runner.submit("第一条")
    wait_for_status(runner, runner.list(limit=1)[0]["job_id"], {jobs_mod.STATUS_RUNNING})
    with pytest.raises(jobs_mod.JobBusy):
        runner.submit("第二条")
    gate.set()


def test_runner_accepts_new_job_after_previous_finished(tmp_path: Path) -> None:
    """判据 3（补）：活跑完 ⇒ **可以再提交**（「忙」标志会清）。

    **反向验证**：标志没清的话，控制台从此「永远忙」⇒ 派活彻底瘫掉。
    """
    runner = make_runner(tmp_path)
    first = runner.submit("第一条")
    wait_for_status(runner, first["job_id"], {jobs_mod.STATUS_OK})
    second = runner.submit("第二条")  # 不抛 ⇒ 标志清干净了
    assert second["job_id"] != first["job_id"]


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
    gate.set()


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
