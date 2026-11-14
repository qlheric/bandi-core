"""共享记忆 M0 测试：作用域/检索/晋升/Brief/项目整理。"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.memory import store as memory  # noqa: E402


def test_repo_scope_search_and_brief(tmp_path: Path) -> None:
    db = memory.MemoryStore(tmp_path / "memory.db")
    repo = memory.repo_space("repo-a")
    e1 = db.remember(
        title="发布前必须跑八步门", body="提交前必须跑 dev_gate.py，失败不合并。",
        kind="decision", space_id=repo, repo_id="repo-a", project_id="p1",
        source="owner", status="active",
    )
    db.remember(
        title="全局工作流：先验证再合并", body="所有仓库先验证再合并。",
        kind="playbook", space_id=memory.SPACE_GLOBAL, source="owner", status="active",
    )
    found = db.search("八步门", repo_id="repo-a")
    assert [item["id"] for item in found] == [e1["id"]]
    assert db.search("八步门", repo_id="other") == []
    other = db.search("验证", repo_id="repo-a")
    assert any(item["kind"] == "playbook" for item in other)
    brief = db.brief(repo_id="repo-a", task={"id": "t1", "title": "发版", "task_type": "implement", "status": "doing"})
    assert "发布前必须跑八步门" in brief["markdown"]
    assert brief["token_estimate"] > 0


def test_candidate_promotion_and_consolidation(tmp_path: Path) -> None:
    db = memory.MemoryStore(tmp_path / "memory.db")
    repo = memory.repo_space("repo-b")
    candidate = db.remember(
        title="项目经验：先做上下文包", body="每个任务开工前先编译 Brief。",
        kind="playbook", space_id=repo, repo_id="repo-b", project_id="p2",
    )
    assert candidate["status"] == "candidate"
    promoted = db.promote(candidate["id"], target_space=memory.SPACE_GLOBAL, actor="lead")
    assert promoted["status"] == "active"
    assert promoted["space_id"] == "global"
    assert promoted["provenance"]["promoted_from"] == candidate["id"]

    active = db.remember(
        title="项目事实：端口 18086", body="控制台默认端口 18086。",
        kind="fact", space_id=repo, repo_id="repo-b", project_id="p2",
        status="active", source="verified",
    )
    result = db.consolidate_project("repo-b", "p2", actor="lead")
    assert result["count"] >= 1
    assert any(item["id"] == active["id"] or item.get("created") for item in result["created"])


def test_brief_written_to_context_pack(tmp_path: Path) -> None:
    db = memory.MemoryStore(tmp_path / "memory.db")
    db.remember(title="约束", body="不许改主仓", kind="fact", repo_id="r",
                space_id=memory.repo_space("r"), status="active", source="owner")
    brief = db.brief(repo_id="r")
    out = memory.write_context_pack(tmp_path / "worktree", brief)
    assert Path(out["path"]).is_file()
    assert "不许改主仓" in Path(out["path"]).read_text(encoding="utf-8")

def test_consolidation_generates_playbook_candidate(tmp_path: Path) -> None:
    db = memory.MemoryStore(tmp_path / "memory.db")
    repo = memory.repo_space("repo-p")
    db.remember(title="项目事实", body="有 2 个完成任务", kind="fact",
                space_id=repo, repo_id="repo-p", project_id="p3", status="active", source="verified")
    tasks = [
        {"id": "t1", "title": "拆需求", "status": "done", "agent": "pm", "result": {"summary": "需求拆完"}},
        {"id": "t2", "title": "实现", "status": "done", "agent": "dev", "result": {"summary": "代码完成"}},
    ]
    result = db.consolidate_project("repo-p", "p3", actor="lead", tasks=tasks)
    assert result["playbook_id"]
    playbook = db.get(result["playbook_id"])
    assert playbook["kind"] == "playbook"
    assert "t1" in playbook["body"] and "t2" in playbook["body"]
    assert result["archive_id"]

def test_audit_and_project_close(tmp_path: Path) -> None:
    db = memory.MemoryStore(tmp_path / "memory.db")
    repo = memory.repo_space("repo-audit")
    entry = db.remember(title="审计候选", body="要签核", kind="decision",
                        space_id=repo, repo_id="repo-audit", project_id="p-audit")
    db.activate(entry["id"], actor="lead")
    db.promote(entry["id"], target_space=memory.SPACE_GLOBAL, actor="lead")
    result = db.close_project("repo-audit", "p-audit", actor="lead")
    assert result["project_status"] == "closed"
    actions = {item["action"] for item in db.list_audit(limit=50)}
    assert {"remember", "activate", "promote", "project.close"} <= actions
    projects = db.list_projects("repo-audit")
    assert projects and projects[0]["id"] == "p-audit"
    assert projects[0]["status"] == "closed"
