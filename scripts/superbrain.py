"""Super Brain 只读 CLI。

    python scripts/superbrain.py list
    python scripts/superbrain.py search "测试体系"
    python scripts/superbrain.py read eng.testing-system
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.knowledge import superbrain  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="superbrain")
    parser.add_argument("--root", default="")
    sub = parser.add_subparsers(dest="command", required=True)
    p_list = sub.add_parser("list")
    p_list.add_argument("--include-stale", action="store_true")
    p_list.add_argument("--include-non-live", action="store_true")
    p_search = sub.add_parser("search")
    p_search.add_argument("query")
    p_search.add_argument("--include-stale", action="store_true")
    p_search.add_argument("--limit", type=int, default=20)
    p_read = sub.add_parser("read")
    p_read.add_argument("entry_id")
    p_read.add_argument("--max-chars", type=int, default=12000)
    args = parser.parse_args(argv)
    root = Path(args.root) if args.root else None
    try:
        if args.command == "list":
            result = {"items": superbrain.catalog(root, include_non_live=args.include_non_live,
                                                  include_stale=args.include_stale)}
        elif args.command == "search":
            result = {"items": superbrain.search(args.query, root, limit=args.limit,
                                                 include_stale=args.include_stale)}
        else:
            result = superbrain.read(args.entry_id, root, max_chars=args.max_chars)
    except superbrain.SuperBrainError as exc:
        print(f"superbrain error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
