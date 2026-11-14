"""首跑前备份/恢复与记忆敏感信息测试。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import backup  # noqa: E402
from v2.memory import store as memory  # noqa: E402


def test_backup_verify_restore(tmp_path: Path) -> None:
    data = tmp_path / "var"
    (data / "console").mkdir(parents=True)
    (data / "memory").mkdir(parents=True)
    (data / "console" / "tasks.jsonl").write_text('{"task_id":"t1"}\n', encoding="utf-8")
    (data / "console" / "jobs.jsonl").write_text('{"job_id":"j1"}\n', encoding="utf-8")
    (data / "memory" / "memory.db").write_bytes(b"db")
    out = backup.backup_state(data)
    assert out["count"] >= 2
    assert backup.verify_backup(Path(out["path"]))["ok"] is True
    (data / "console" / "tasks.jsonl").write_text("corrupted\n", encoding="utf-8")
    restored = backup.restore_state(Path(out["path"]), data, confirm=True)
    assert "console/tasks.jsonl" in restored["restored"]
    assert (data / "console" / "tasks.jsonl").read_text(encoding="utf-8") == '{"task_id":"t1"}\n'
    assert Path(restored["pre_restore"]).is_dir()
    with pytest.raises(backup.BackupError):
        backup.restore_state(Path(out["path"]), data)


def test_memory_rejects_secrets(tmp_path: Path) -> None:
    db = memory.MemoryStore(tmp_path / "memory.db")
    try:
        db.remember(title="密钥", body="sk-" + "a" * 32, kind="fact", repo_id="r",
                    space_id=memory.repo_space("r"))
    except memory.MemoryError as exc:
        assert "密钥" in str(exc)
    else:
        raise AssertionError("密钥必须被拒")
    entry = db.remember(title="正常", body="不含密钥", kind="fact", repo_id="r",
                        space_id=memory.repo_space("r"))
    assert entry["created"] is True
