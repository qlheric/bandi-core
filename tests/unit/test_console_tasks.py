"""统一任务账（Task/Event）测试。"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import pytest  # noqa: E402

from v2.console import tasks  # noqa: E402


def test_create_persists_fde_engagement_and_data_level(tmp_path: Path) -> None:
    made = tasks.create_task(
        tmp_path, title="FDE 任务", engagement_id="e1", data_level="l2",
    )
    task = made["task"]
    assert task["engagement_id"] == "e1"
    assert task["data_level"] == "L2"


def test_create_and_fold_status(tmp_path: Path) -> None:
    made = tasks.create_task(
        tmp_path,
        title="给飞书做一张周报",
        source="feishu",
        prompt_preview="把本周数据做成周报",
        required_capabilities=["code.edit"],
        now="2026-11-14T01:00:00+0800",
    )
    task_id = made["task"]["id"]
    assert made["created"] is True
    assert made["task"]["status"] == "todo"

    started = tasks.append_event(tmp_path, task_id, "started", agent="claude-code", now="2026-11-14T01:01:00+0800")
    assert started["status"] == "doing"
    human = tasks.append_event(tmp_path, task_id, "needs_human", note="要确认口径")
    assert human["status"] == "human"
    done = tasks.append_event(tmp_path, task_id, "completed")
    assert done["status"] == "done"
    assert len(done["events"]) == 4


def test_idempotency_and_unknown(tmp_path: Path) -> None:
    first = tasks.create_task(tmp_path, title="幂等任务", idempotency_key="k1")
    second = tasks.create_task(tmp_path, title="另一标题", idempotency_key="k1")
    assert second["created"] is False
    assert second["task"]["id"] == first["task"]["id"]

    with pytest.raises(tasks.TaskNotFound):
        tasks.append_event(tmp_path, "nope", "started")
    with pytest.raises(tasks.TaskError):
        tasks.create_task(tmp_path, title="  ")
    with pytest.raises(tasks.TaskError):
        tasks.append_event(tmp_path, first["task"]["id"], "created")

def test_four_way_separation_and_ack_evidence(tmp_path: Path) -> None:
    made = tasks.create_task(
        tmp_path, title="四权任务", agent="claude-code",
        requested_by="product", risk="high",
    )
    tid = made["task"]["id"]

    with pytest.raises(tasks.TaskError):
        tasks.append_event(tmp_path, tid, "acknowledged", actor="claude-code")
    ack = tasks.append_event(
        tmp_path, tid, "acknowledged", actor="claude-code", evidence="已建分支，首轮产物在 Drafts"
    )
    assert ack["status"] == "doing"
    assert ack["ack_evidence"].startswith("已建分支")

    tasks.append_event(tmp_path, tid, "submitted", actor="claude-code")
    with pytest.raises(tasks.TaskError):
        tasks.append_event(tmp_path, tid, "verified", actor="claude-code")
    verified = tasks.append_event(tmp_path, tid, "verified", actor="kimi-code", artifact_hash="sha256:abc")
    assert verified["status"] == "verified"
    assert verified["verified_by"] == "kimi-code"

    with pytest.raises(tasks.TaskError):
        tasks.append_event(tmp_path, tid, "signed", actor="kimi-code")
    signed = tasks.append_event(tmp_path, tid, "signed", actor="lead")
    assert signed["status"] == "done"
    assert signed["signed_by"] == "lead"

    with pytest.raises(tasks.TaskError):
        tasks.append_event(tmp_path, tid, "dead_letter")
    dead = tasks.append_event(tmp_path, tid, "dead_letter", actor="lead", note="重试耗尽")
    assert dead["status"] == "dead_letter"

def test_late_completed_does_not_bypass_signoff(tmp_path: Path) -> None:
    made = tasks.create_task(tmp_path, title="验收后迟到完成", task_type="test")
    tid = made["task"]["id"]
    passed = tasks.record_result(
        tmp_path, tid, {"summary": "通过", "verdict": "PASS"}
    )
    assert passed["status"] == "review"
    tasks.append_event(tmp_path, tid, "verified", actor="reviewer")
    late = tasks.append_event(tmp_path, tid, "completed", actor="m1-late")
    assert late["status"] == "verified"
    assert late["signed_by"] == ""
    assert late["result"]["verdict"] == "PASS"
    assert late["events"][-1]["ignored"] == "late_after_verified_or_done"


def test_list_tasks_can_filter_status(tmp_path: Path) -> None:
    done = tasks.create_task(tmp_path, title="完成")["task"]["id"]
    tasks.append_event(tmp_path, done, "completed")
    blocked = tasks.create_task(tmp_path, title="受阻")["task"]["id"]
    tasks.append_event(tmp_path, blocked, "failed", note="boom")
    only_done, errors = tasks.list_tasks(tmp_path, status="done")
    assert errors == []
    assert [item["id"] for item in only_done] == [done]
    with pytest.raises(tasks.TaskError):
        tasks.list_tasks(tmp_path, status="not-a-status")


def test_terminal_task_cannot_be_reopened(tmp_path: Path) -> None:
    """终态之后任何“继续做”的事件只能留痕，不能把状态拉回去。"""
    made = tasks.create_task(tmp_path, title="终态保护")
    tid = made["task"]["id"]
    done = tasks.append_event(tmp_path, tid, "completed")
    assert done["status"] == "done"

    late = tasks.append_event(tmp_path, tid, "started", actor="worker")
    assert late["status"] == "done"
    assert late["events"][-1]["ignored"] == "late_after_terminal"

    rejected = tasks.create_task(tmp_path, title="终态保护 2")["task"]["id"]
    tasks.append_event(tmp_path, rejected, "rejected", actor="lead", note="打回")
    late2 = tasks.append_event(tmp_path, rejected, "needs_human")
    assert late2["status"] == "rejected"
    assert late2["events"][-1]["ignored"] == "late_after_terminal"


def test_done_does_not_accept_late_artifact(tmp_path: Path) -> None:
    made = tasks.create_task(tmp_path, title="完成后迟到产物")
    tid = made["task"]["id"]
    tasks.append_event(tmp_path, tid, "completed", actor="lead")
    before = list(tasks.get_task(tmp_path, tid)["artifacts"])
    tasks.append_event(
        tmp_path, tid, "artifact",
        artifact={"name": "late", "hash": "sha256:late"},
    )
    after = tasks.get_task(tmp_path, tid)
    assert after["status"] == "done"
    assert after["artifacts"] == before


def test_a2a_export_and_artifact(tmp_path: Path) -> None:
    made = tasks.create_task(
        tmp_path, title="A2A 任务", context_id="ctx-1",
        artifacts=[{"name": "spec", "mime": "text/markdown", "hash": "sha256:1"}],
    )
    tid = made["task"]["id"]
    out = tasks.to_a2a(made["task"])
    assert out["contextId"] == "ctx-1"
    assert out["status"]["state"] == "SUBMITTED"
    assert out["artifacts"][0]["name"] == "spec"

    tasks.append_event(tmp_path, tid, "started")
    task = tasks.get_task(tmp_path, tid)
    assert tasks.to_a2a(task)["status"]["state"] == "WORKING"
    tasks.append_event(tmp_path, tid, "needs_human")
    task = tasks.get_task(tmp_path, tid)
    assert tasks.to_a2a(task)["status"]["state"] == "INPUT_REQUIRED"

    tasks.append_event(
        tmp_path, tid, "artifact",
        artifact={"name": "report", "mime": "text/html", "hash": "sha256:2"},
    )
    task = tasks.get_task(tmp_path, tid)
    assert [a["name"] for a in task["artifacts"]] == ["spec", "report"]

    rejected = tasks.append_event(tmp_path, tid, "rejected", actor="worker")
    assert rejected["status"] == "rejected"
    assert tasks.to_a2a(rejected)["status"]["state"] == "REJECTED"

def test_concurrent_appends_keep_lines_valid(tmp_path: Path) -> None:
    import threading

    made = tasks.create_task(tmp_path, title="并发写账")
    tid = made["task"]["id"]
    errors: list[BaseException] = []

    def worker(index: int) -> None:
        try:
            tasks.append_event(tmp_path, tid, "note", note=f"n{index}")
        except BaseException as exc:  # noqa: BLE001 - 测试收集异常
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    task = tasks.get_task(tmp_path, tid)
    assert task is not None and len(task["events"]) == 21

def test_parent_waits_for_all_children(tmp_path: Path) -> None:
    parent = tasks.create_task(tmp_path, title="父任务", agent="lead")
    pid = parent["task"]["id"]
    c1 = tasks.create_task(tmp_path, title="测试 1", parent_id=pid, task_type="test", agent="qa")
    c2 = tasks.create_task(tmp_path, title="测试 2", parent_id=pid, task_type="test", agent="qa")
    tasks.append_event(tmp_path, pid, "dependency_wait", status="waiting_dependency")
    assert tasks.get_task(tmp_path, pid)["status"] == "waiting_dependency"
    assert len(tasks.list_children(tmp_path, pid)) == 2

    tasks.append_event(tmp_path, c1["task"]["id"], "completed")
    assert tasks.sync_parent_dependency(tmp_path, c1["task"]["id"]) is None
    assert tasks.get_task(tmp_path, pid)["status"] == "waiting_dependency"

    tasks.append_event(tmp_path, c2["task"]["id"], "completed")
    ready = tasks.sync_parent_dependency(tmp_path, c2["task"]["id"])
    assert ready is not None and ready["status"] == "doing"
    assert tasks.get_task(tmp_path, pid)["status"] == "doing"

def test_result_envelope_validation_and_status(tmp_path: Path) -> None:
    test_task = tasks.create_task(tmp_path, title="测试任务", task_type="test", agent="qa")
    tid = test_task["task"]["id"]
    with pytest.raises(tasks.TaskError):
        tasks.record_result(tmp_path, tid, {"summary": "缺 verdict"})
    with pytest.raises(tasks.TaskError):
        tasks.record_result(tmp_path, tid, {"verdict": "PASS"})
    passed = tasks.record_result(
        tmp_path, tid, {"summary": "通过", "verdict": "PASS", "commands": [{"cmd": "pytest", "exit": 0}]},
        actor="qa",
    )
    assert passed["status"] == "review"
    assert passed["result"]["verdict"] == "PASS"

    test2 = tasks.create_task(tmp_path, title="失败测试", task_type="test", agent="qa")
    failed = tasks.record_result(tmp_path, test2["task"]["id"], {"summary": "失败", "verdict": "FAIL"})
    assert failed["status"] == "blocked"

def test_create_task_validates_depends_on(tmp_path: Path) -> None:
    first = tasks.create_task(tmp_path, title="第一步", agent="a")
    first_id = first["task"]["id"]
    second = tasks.create_task(tmp_path, title="第二步", depends_on=[first_id], agent="b")
    assert second["task"]["depends_on"] == [first_id]
    with pytest.raises(tasks.TaskNotFound):
        tasks.create_task(tmp_path, title="坏依赖", depends_on=["task_missing"])

def test_set_dependencies_and_cycle(tmp_path: Path) -> None:
    first = tasks.create_task(tmp_path, title="第一步")
    second = tasks.create_task(tmp_path, title="第二步")
    updated = tasks.set_dependencies(tmp_path, second["task"]["id"], [first["task"]["id"]], actor="lead")
    assert updated["depends_on"] == [first["task"]["id"]]
    with pytest.raises(tasks.TaskError):
        tasks.set_dependencies(tmp_path, first["task"]["id"], [second["task"]["id"]])
    with pytest.raises(tasks.TaskNotFound):
        tasks.set_dependencies(tmp_path, first["task"]["id"], ["task_missing"])
    cleared = tasks.set_dependencies(tmp_path, second["task"]["id"], [], actor="lead")
    assert cleared["depends_on"] == []

def test_context_delta_validation(tmp_path: Path) -> None:
    task = tasks.create_task(tmp_path, title="带 delta 的任务")
    result = tasks.record_result(tmp_path, task["task"]["id"], {
        "summary": "完成", "verdict": "PASS",
        "context_delta": {
            "decisions": [{"title": "缓存先不做", "body": "数据量不足以支撑缓存"}],
            "facts": ["任务端口是 18086"],
            "open_questions": ["是否要灰度？"],
            "files": ["v2/console/server.py"],
        },
    })
    delta = result["result"]["context_delta"]
    assert delta["decisions"][0]["title"] == "缓存先不做"
    assert delta["facts"][0]["title"] == "任务端口是 18086"
    with pytest.raises(tasks.TaskError):
        tasks.record_result(tmp_path, task["task"]["id"], {
            "summary": "坏", "context_delta": {"decisions": "not-a-list"},
        })


def test_business_task_types(tmp_path: Path) -> None:
    for task_type in ("report", "summary", "analysis", "research"):
        made = tasks.create_task(tmp_path, title="业务：" + task_type, task_type=task_type)
        assert made["task"]["task_type"] == task_type
    result = tasks.record_result(tmp_path, made["task"]["id"], {"summary": "调研结论", "verdict": "PASS"})
    assert result["result"]["summary"] == "调研结论"
