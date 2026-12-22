"""v0.1.1：跨进程文件锁、原子写与 verify.py 制度门禁回归测试（含阴性对照）。"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import fs_lock  # noqa: E402
from v2.fde import models as fde_models  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.portal import auth as portal_auth  # noqa: E402
from v2.portal import store as portal_store  # noqa: E402


def test_process_file_lock_is_reentrant_same_thread(tmp_path: Path) -> None:
    lock_file = tmp_path / "reentrant.lock"
    entered = []
    with fs_lock.process_file_lock(lock_file):
        entered.append(1)
        with fs_lock.process_file_lock(lock_file):
            entered.append(2)
    assert entered == [1, 2]
    assert lock_file.is_file()


def test_process_file_lock_serializes_multiple_processes(tmp_path: Path) -> None:
    """两个真实子进程并发读-改-写同一计数文件，跨进程锁下零丢更新。"""
    lock_file = tmp_path / "mp.lock"
    counter_file = tmp_path / "counter.json"
    counter_file.write_text(json.dumps({"n": 0}), encoding="utf-8")

    worker_code = (
        "import json, sys\nfrom pathlib import Path\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        "from v2.fde.fs_lock import process_file_lock, atomic_write_json\n"
        "lock = Path(sys.argv[1]); target = Path(sys.argv[2])\n"
        "for _ in range(25):\n"
        "    with process_file_lock(lock):\n"
        "        cur = json.loads(target.read_text(encoding='utf-8'))['n']\n"
        "        atomic_write_json(target, {'n': cur + 1})\n"
    )
    p1 = subprocess.Popen([sys.executable, "-c", worker_code, str(lock_file), str(counter_file)])
    p2 = subprocess.Popen([sys.executable, "-c", worker_code, str(lock_file), str(counter_file)])
    assert p1.wait(timeout=30) == 0
    assert p2.wait(timeout=30) == 0
    assert json.loads(counter_file.read_text(encoding="utf-8"))["n"] == 50


def test_fde_store_concurrent_writes_leave_no_tmp_and_valid_json(tmp_path: Path) -> None:
    eng = fde_models.Engagement(
        tenant_id="t1", engagement_id="e1", customer="ACME", title="Demo",
    )
    fde_store.save_engagement(tmp_path, eng)

    errors: list[Exception] = []

    def _worker(idx: int) -> None:
        try:
            ev = fde_models.Evidence(
                evidence_id=f"ev-{idx % 4}",
                engagement_id="e1",
                ac_ids=("AC-1",),
                kind="report",
                ref=f"reports/{idx}.md",
            )
            fde_store.save_evidence(tmp_path, ev)
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(24)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    ev_dir = tmp_path / "fde" / "engagements" / "e1" / "evidence"
    assert list(ev_dir.glob("*.tmp")) == []
    for i in range(4):
        loaded = fde_store.load_evidence(tmp_path, "e1", f"ev-{i}")
        assert loaded.evidence_id == f"ev-{i}"
    # 锁文件位于 fde/ 根下，不污染 engagement 子目录
    assert (tmp_path / "fde" / ".fde.lock").is_file()
    assert not (ev_dir / ".fde.lock").exists()


def test_portal_process_lock_nests_with_audit_lock_without_deadlock(tmp_path: Path) -> None:
    """LOCK -> portal.lock -> audit.lock 严格锁序，嵌套不死锁。"""
    with portal_store.portal_process_lock(tmp_path):
        portal_auth.append_audit(
            tmp_path,
            action="test_nested",
            engagement_id="e1",
            actor_email="fde@local",
            actor_role="fde",
            object_type="test",
            object_id="1",
            result="ok",
        )
    assert (tmp_path / "fde" / "portal" / "portal.lock").is_file()
    assert (tmp_path / "fde" / "portal" / "audit.lock").is_file()
    assert len(portal_auth.read_audit(tmp_path)) == 1


def test_authenticate_session_missing_portal_dir_does_not_create_lock(tmp_path: Path) -> None:
    with pytest.raises(portal_auth.SessionError):
        portal_auth.authenticate_session(tmp_path, "nonexistent-token")
    assert not (tmp_path / "fde" / "portal").exists()


def test_verify_policy_green_and_negative_control_can_red(tmp_path: Path) -> None:
    """当前仓 verify.py --level policy 全绿，且真实 R2 违规仍能判红。"""
    import scripts.verify as verify_mod

    ok_res = verify_mod.check_r2(REPO_ROOT)
    assert ok_res.ok, ok_res.detail
    r6_res = verify_mod.check_r6(REPO_ROOT)
    assert r6_res.ok, r6_res.detail

    # 阴性对照：未经白名单的 run_idempotency 必须判红
    bad_v2 = tmp_path / "v2"
    bad_v2.mkdir(parents=True)
    (bad_v2 / "bad_mod.py").write_text("run_idempotency_key = 'abc'\n", encoding="utf-8")
    bad_res = verify_mod.check_r2(tmp_path)
    assert not bad_res.ok
    assert "bad_mod.py" in bad_res.detail
