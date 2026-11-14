"""Bandi 状态备份/恢复 CLI（首跑前）。

示例：
    python scripts/backup_state.py backup
    python scripts/backup_state.py verify --backup var/backups/bandi-...
    python scripts/backup_state.py restore --backup ... --yes
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import backup  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="backup-state")
    parser.add_argument("--data-dir", default=str(REPO_ROOT / "var"))
    sub = parser.add_subparsers(dest="command", required=True)
    p_backup = sub.add_parser("backup")
    p_backup.add_argument("--out", default="")
    p_backup.add_argument("--label", default="")
    p_verify = sub.add_parser("verify")
    p_verify.add_argument("--backup", required=True)
    p_restore = sub.add_parser("restore")
    p_restore.add_argument("--backup", required=True)
    p_restore.add_argument("--yes", action="store_true")
    sub.add_parser("list")
    args = parser.parse_args(argv)
    data = Path(args.data_dir)
    try:
        if args.command == "backup":
            result = backup.backup_state(data, out_dir=Path(args.out) if args.out else None, label=args.label)
        elif args.command == "verify":
            result = backup.verify_backup(Path(args.backup))
        elif args.command == "restore":
            result = backup.restore_state(Path(args.backup), data, confirm=args.yes)
        else:
            result = {"items": backup.list_backups(data)}
    except (backup.BackupError, OSError) as exc:
        print(f"backup error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
