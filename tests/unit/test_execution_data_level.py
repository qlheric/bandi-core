"""TASK-079 [高]：执行时 / 回退前按 Engagement 权威密级复核（fail-closed）。

覆盖：
* `ConsoleApp._execution_data_level_blocker` 每次调用都**重新读取** Engagement 等级：
  L1 放行 → 入队后改 L3 同一 job 立即阻断；仅带 task_id 也能解析；Engagement 不存在 ⇒ 阻断；
  无 engagement_id 的旧 job ⇒ 空串（兼容技术债保留）；
* 真 `JobRunner` + 假 worker：闸阻断时 worker / 工作区 0 次调用、job=failed(policy_blocked)、无回退子 job；
  闸放行时 worker 正常被调；闸抛异常不默认放行；回退子 job 重新入队后同样被复核；
* 真 `ConsoleApp` 闸 + 真数据：前一条在跑时把 Engagement 升到 L3，排队中的下一条执行前被拒；
* `get_job_runner()` 把闸接进 JobRunner。

修复前会红：`ConsoleApp` 无 `_execution_data_level_blocker`、`JobRunner` 不接受 `execution_gate`
（TypeError），`_run_one` 不复核 ⇒ 入队后升级的 L3 job 仍会调 worker。
不真跑任何模型（假 worker 只记调用）。

运行：
    .venv/Scripts/python.exe -m pytest tests/unit/test_execution_data_level.py -q
"""
from __future__ import annotations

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
from v2.console import server as console  # noqa: E402
from v2.console import tasks as tasks_mod  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.fde.models import Engagement  # noqa: E402


# ══════════════════════════ 夹具 / 工具 ══════════════════════════


class _Result:
    """假 worker 结果（形状与 WorkerResult 一致）。"""

    def __init__(self, success: bool = True, reason_kind: str = "completed") -> None:
        self.success = success
        self.reason_kind = reason_kind
        self.text = "done"


def _seed(data_dir: Path, eid: str, level: str) -> None:
    fde_store.save_engagement(
        data_dir,
        Engagement(tenant_id="t1", engagement_id=eid, customer="客户甲", title=f"项目 {eid}", data_level=level),
    )


def _app(tmp_path: Path, data_dir: Path, **extra: Any) -> console.ConsoleApp:
    return console.ConsoleApp(
        client=object(), chain_log=tmp_path / "no-chain.jsonl", repo_root=tmp_path,
        data_dir=data_dir, token_path=tmp_path / "console" / "token", **extra,
    )


@pytest.fixture()
def data_dir(tmp_path: Path) -> Path:
    root = tmp_path / "var"
    root.mkdir()
    return root


def _runner(tmp_path: Path, *, worker: Any, gate: Any, workspace_calls: list | None = None,
            route_models: bool = False) -> jobs_mod.JobRunner:
    """真 JobRunner：假 worker 工厂（记录调用）+ 执行前闸 + 记录调用的 workspace_fn。"""
    calls = workspace_calls if workspace_calls is not None else []
    kwargs: dict[str, Any] = {}
    if route_models:
        from v2.console import registry as registry_mod
        allowed = registry_mod.list_available_models()
        kwargs["models_fn"] = lambda: dict(allowed)
        kwargs["analytic_factory"] = lambda _executor: worker
    return jobs_mod.JobRunner(
        store=jobs_mod.JobStore(tmp_path / "console" / "jobs.jsonl"),
        worker_factory=lambda _executor: worker,
        profiles_fn=lambda: ["headless"],
        default_profile_fn=lambda: "headless",
        workspace_fn=lambda job: calls.append(job.get("job_id")) or None,
        execution_gate=gate,
        **kwargs,
    )


def _wait(runner: jobs_mod.JobRunner, job_id: str, wanted: set[str], timeout_s: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout_s
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        job = runner.get(job_id)
        if job is not None:
            last = job
            if str(job.get("status")) in wanted:
                return job
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} 没进 {wanted}（最后状态：{last.get('status')!r}）")


def _wait_idle(runner: jobs_mod.JobRunner, timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        thread = runner._thread
        if thread is None or not thread.is_alive():
            return
        time.sleep(0.02)
    raise AssertionError("JobRunner 线程没有结束")


# ══════════════════════════ 1. ConsoleApp 闸：每次重新读取权威等级 ══════════════════════════


def test_blocker_rereads_engagement_level_each_call(tmp_path: Path, data_dir: Path) -> None:
    app = _app(tmp_path, data_dir)
    _seed(data_dir, "e1", "L1")
    job = {"job_id": "j1", "engagement_id": "e1"}
    assert app._execution_data_level_blocker(job) == ""
    _seed(data_dir, "e1", "L3")               # 入队后升级
    assert "L3" in app._execution_data_level_blocker(job)
    _seed(data_dir, "e1", "L2")
    assert "L2" in app._execution_data_level_blocker(job)


def test_blocker_resolves_engagement_from_task_id(tmp_path: Path, data_dir: Path) -> None:
    app = _app(tmp_path, data_dir)
    _seed(data_dir, "e1", "L1")
    task_id = tasks_mod.create_task(data_dir, title="FDE 任务", engagement_id="e1", data_level="L1")["task"]["id"]
    job = {"job_id": "j2", "task_id": task_id}            # job 自身没带 eid（旧 job）
    assert app._execution_data_level_blocker(job) == ""
    _seed(data_dir, "e1", "L3")
    assert app._execution_data_level_blocker(job) != ""


def test_blocker_task_level_only_tightens(tmp_path: Path, data_dir: Path) -> None:
    app = _app(tmp_path, data_dir)
    _seed(data_dir, "e1", "L1")
    task_id = tasks_mod.create_task(data_dir, title="更严任务", engagement_id="e1", data_level="L2")["task"]["id"]
    assert app._execution_data_level_blocker({"engagement_id": "e1", "task_id": task_id}) != ""
    assert app._execution_data_level_blocker({"engagement_id": "e1", "data_level": "L3"}) != ""
    assert app._execution_data_level_blocker({"engagement_id": "e1", "data_level": "weird"}) != ""


@pytest.mark.parametrize("eid", ["ghost", "../e1", "a/b"])
def test_blocker_missing_engagement_fails_closed(tmp_path: Path, data_dir: Path, eid: str) -> None:
    app = _app(tmp_path, data_dir)
    _seed(data_dir, "e1", "L1")
    assert app._execution_data_level_blocker({"engagement_id": eid}) != ""


def test_blocker_job_task_engagement_mismatch_fails_closed(tmp_path: Path, data_dir: Path) -> None:
    app = _app(tmp_path, data_dir)
    _seed(data_dir, "e1", "L3")
    _seed(data_dir, "e2", "L1")
    task_id = tasks_mod.create_task(data_dir, title="t", engagement_id="e1")["task"]["id"]
    assert app._execution_data_level_blocker({"engagement_id": "e2", "task_id": task_id}) != ""


def test_blocker_legacy_job_without_engagement_is_compatible(tmp_path: Path, data_dir: Path) -> None:
    app = _app(tmp_path, data_dir)
    assert app._execution_data_level_blocker({"job_id": "old"}) == ""
    legacy = tasks_mod.create_task(data_dir, title="旧内部任务")["task"]["id"]
    assert app._execution_data_level_blocker({"task_id": legacy}) == ""
    assert app._execution_data_level_blocker({"task_id": "no-such-task"}) == ""


def test_get_job_runner_wires_execution_gate(tmp_path: Path, data_dir: Path) -> None:
    app = _app(tmp_path, data_dir, job_worker_factory=lambda _e: (lambda _p: _Result()))
    runner = app.get_job_runner()
    assert runner._execution_gate == app._execution_data_level_blocker


# ══════════════════════════ 2. 真 JobRunner：闸阻断 ⇒ worker 0 次 ══════════════════════════


def test_runner_gate_blocks_before_workspace_and_worker(tmp_path: Path) -> None:
    state = {"blocker": "data_level=L3 禁止派云模型（只允许 L1）"}
    worker_calls: list[str] = []
    workspace_calls: list[str] = []
    finished: list[dict] = []

    def worker(prompt: str) -> _Result:
        worker_calls.append(prompt)
        return _Result()

    runner = _runner(tmp_path, worker=worker, gate=lambda job: state["blocker"],
                     workspace_calls=workspace_calls)
    runner._on_finish = finished.append
    job = runner.submit("处理客户数据", fields={"engagement_id": "e1"})
    done = _wait(runner, job["job_id"], {jobs_mod.STATUS_FAILED, jobs_mod.STATUS_OK})
    _wait_idle(runner)
    assert done["status"] == jobs_mod.STATUS_FAILED
    assert done["exit"] == jobs_mod.POLICY_BLOCKED_EXIT
    assert "L3" in str(done["error"])
    assert worker_calls == [] and workspace_calls == []
    assert len(runner.list(limit=50)) == 1                      # 无回退子 job
    assert [f["job_id"] for f in finished] == [job["job_id"]]   # 审计闭环（终态回调）仍触发

    # 闸放行后 worker 被调
    state["blocker"] = ""
    ok = runner.submit("处理客户数据", fields={"engagement_id": "e1"})
    assert _wait(runner, ok["job_id"], {jobs_mod.STATUS_OK, jobs_mod.STATUS_FAILED})["status"] == jobs_mod.STATUS_OK
    assert len(worker_calls) == 1 and workspace_calls == [ok["job_id"]]


def test_runner_gate_exception_fails_closed(tmp_path: Path) -> None:
    worker_calls: list[str] = []

    def gate(_job: Any) -> str:
        raise RuntimeError("store 炸了")

    runner = _runner(tmp_path, worker=lambda p: worker_calls.append(p) or _Result(), gate=gate)
    job = runner.submit("x", fields={"engagement_id": "e1"})
    done = _wait(runner, job["job_id"], {jobs_mod.STATUS_FAILED, jobs_mod.STATUS_OK})
    assert done["status"] == jobs_mod.STATUS_FAILED and done["exit"] == jobs_mod.POLICY_BLOCKED_EXIT
    assert worker_calls == []


def test_runner_blocked_route_job_does_not_fallback(tmp_path: Path) -> None:
    """kind 路由（失败本会回退）的 job 被闸拒 ⇒ 不创建回退子 job。"""
    worker_calls: list[str] = []
    runner = _runner(tmp_path, worker=lambda p: worker_calls.append(p) or _Result(success=False),
                     gate=lambda job: "L3 禁止", route_models=True)
    job = runner.submit("x", kind="code", fields={"engagement_id": "e1"})
    _wait(runner, job["job_id"], {jobs_mod.STATUS_FAILED})
    _wait_idle(runner)
    time.sleep(0.2)
    assert worker_calls == []
    assert len(runner.list(limit=50)) == 1


def test_runner_fallback_child_is_regated(tmp_path: Path) -> None:
    """父 job 放行并失败 ⇒ 回退子 job 入队；期间升级 ⇒ 子 job 执行前被拒，worker 只被调 1 次。"""
    state = {"blocker": ""}
    gated: list[str] = []
    worker_calls: list[str] = []

    def gate(job: Any) -> str:
        gated.append(str(job.get("job_id")))
        return state["blocker"]

    def worker(prompt: str) -> _Result:
        worker_calls.append(prompt)
        state["blocker"] = "执行前复核：data_level=L3 禁止派云模型（只允许 L1）"   # 跑的过程中被升级
        return _Result(success=False, reason_kind="boom")

    runner = _runner(tmp_path, worker=worker, gate=gate, route_models=True)
    first = runner.submit("x", kind="code", fields={"engagement_id": "e1"})
    _wait(runner, first["job_id"], {jobs_mod.STATUS_FAILED})
    deadline = time.monotonic() + 5.0
    child: dict[str, Any] = {}
    while time.monotonic() < deadline:
        kids = [j for j in runner.list(limit=50) if j.get(jobs_mod.FIELD_FALLBACK_OF) == first["job_id"]]
        if kids and kids[0]["status"] == jobs_mod.STATUS_FAILED:
            child = kids[0]
            break
        time.sleep(0.02)
    _wait_idle(runner)
    assert child, "回退子 job 没出现或没结束"
    assert child["engagement_id"] == "e1"                    # 子 job 继承绑定
    assert child["exit"] == jobs_mod.POLICY_BLOCKED_EXIT
    assert len(worker_calls) == 1                            # 子 job 没调 worker
    assert gated == [first["job_id"], child["job_id"]]       # 子 job 也走了闸
    assert len(runner.list(limit=50)) == 2                   # 被拒的子 job 不再继续回退


# ══════════════════════════ 3. 真 ConsoleApp 闸 + 真数据：排队期间升级 ══════════════════════════


def test_real_app_gate_blocks_job_upgraded_while_queued(tmp_path: Path, data_dir: Path) -> None:
    app = _app(tmp_path, data_dir)
    _seed(data_dir, "e1", "L1")
    release = threading.Event()
    started = threading.Event()
    worker_calls: list[str] = []

    def worker(prompt: str) -> _Result:
        worker_calls.append(prompt)
        if prompt.startswith("first"):
            started.set()
            assert release.wait(5)
        return _Result()

    runner = _runner(tmp_path, worker=worker, gate=app._execution_data_level_blocker)
    first = runner.submit("first job", fields={"engagement_id": "e1"})
    assert started.wait(5)
    second = runner.submit("second job", fields={"engagement_id": "e1"})   # L1 时入队
    _seed(data_dir, "e1", "L3")                                              # 排队期间升级
    release.set()
    assert _wait(runner, first["job_id"], {jobs_mod.STATUS_OK})["status"] == jobs_mod.STATUS_OK
    done = _wait(runner, second["job_id"], {jobs_mod.STATUS_FAILED, jobs_mod.STATUS_OK})
    _wait_idle(runner)
    assert done["status"] == jobs_mod.STATUS_FAILED and done["exit"] == jobs_mod.POLICY_BLOCKED_EXIT
    assert "L3" in str(done["error"])
    assert [c.split()[0] for c in worker_calls] == ["first"]                 # 第二条 worker 0 次

    # 改回 L1 ⇒ 新提交放行
    _seed(data_dir, "e1", "L1")
    third = runner.submit("third job", fields={"engagement_id": "e1"})
    assert _wait(runner, third["job_id"], {jobs_mod.STATUS_OK, jobs_mod.STATUS_FAILED})["status"] == jobs_mod.STATUS_OK


def test_runner_without_gate_keeps_old_behaviour(tmp_path: Path) -> None:
    """execution_gate 缺省 None ⇒ 旧调用不受影响。"""
    calls: list[str] = []
    runner = jobs_mod.JobRunner(
        store=jobs_mod.JobStore(tmp_path / "console" / "jobs.jsonl"),
        worker_factory=lambda _e: (lambda p: calls.append(p) or _Result()),
        profiles_fn=lambda: ["headless"],
        default_profile_fn=lambda: "headless",
    )
    job = runner.submit("legacy", fields={"engagement_id": "e1"})
    assert _wait(runner, job["job_id"], {jobs_mod.STATUS_OK, jobs_mod.STATUS_FAILED})["status"] == jobs_mod.STATUS_OK
    assert calls == ["legacy"]
