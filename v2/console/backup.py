"""状态备份/恢复（首跑前）——tasks/jobs/audit/memory，带 SHA256 清单。

只做文件级备份；SQLite 的 `-wal/-shm` 一并复制。`restore` 必须显式 confirm，
并先把当前状态再备份一次到 `pre-restore-*`，避免恢复动作本身不可回滚。
"""

from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

FILES = (
    "console/tasks.jsonl",
    "console/jobs.jsonl",
    "console/audit.jsonl",
    "memory/memory.db",
    "memory/memory.db-wal",
    "memory/memory.db-shm",
)


class BackupError(RuntimeError):
    """备份/恢复失败。"""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def backup_state(data_dir: Path, *, out_dir: Path | None = None, label: str = "") -> dict[str, Any]:
    data = Path(data_dir).resolve()
    target = (Path(out_dir) if out_dir else data / "backups") / (
        "bandi-" + (_stamp() + ("-" + label if label else ""))
    )
    if target.exists():
        raise BackupError(f"备份目录已存在：{target}")
    target.mkdir(parents=True, exist_ok=False)
    files: list[dict[str, Any]] = []
    for relative in FILES:
        source = data / relative
        if not source.is_file():
            continue
        dest = target / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest)
        files.append({"path": relative, "bytes": dest.stat().st_size, "sha256": _sha256(dest)})
    manifest = {"created_at": datetime.now(timezone.utc).isoformat(), "data_dir": str(data), "files": files}
    (target / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"path": str(target), "files": files, "count": len(files)}


def verify_backup(backup_dir: Path) -> dict[str, Any]:
    root = Path(backup_dir).resolve()
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise BackupError(f"备份清单不存在：{manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    errors: list[str] = []
    for item in manifest.get("files") or []:
        path = root / str(item.get("path") or "")
        if not path.is_file():
            errors.append(f"缺文件：{item.get('path')}")
            continue
        if _sha256(path) != item.get("sha256"):
            errors.append(f"hash 不符：{item.get('path')}")
    return {"ok": not errors, "errors": errors, "count": len(manifest.get("files") or [])}


def restore_state(backup_dir: Path, data_dir: Path, *, confirm: bool = False) -> dict[str, Any]:
    """恢复前先给当前状态做 pre-restore 备份；confirm=False 直接拒绝。"""
    if not confirm:
        raise BackupError("restore 需要 confirm=True（并建议先看 verify 结果）")
    check = verify_backup(backup_dir)
    if not check["ok"]:
        raise BackupError("备份校验失败：" + "; ".join(check["errors"]))
    root = Path(backup_dir).resolve()
    data = Path(data_dir).resolve()
    pre = backup_state(data, out_dir=data / "backups", label="pre-restore")
    copied: list[str] = []
    for relative in FILES:
        source = root / relative
        if not source.is_file():
            continue
        dest = data / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest)
        copied.append(relative)
    return {"restored": copied, "pre_restore": pre["path"], "count": len(copied)}


def list_backups(data_dir: Path) -> list[dict[str, Any]]:
    root = Path(data_dir) / "backups"
    if not root.is_dir():
        return []
    result = []
    for item in sorted(root.iterdir(), reverse=True):
        if item.is_dir() and (item / "manifest.json").is_file():
            result.append({"name": item.name, "path": str(item)})
    return result


__all__ = ["BackupError", "backup_state", "list_backups", "restore_state", "verify_backup"]
