"""独立 eval CLI。

    python scripts/eval_runner.py run --case case.json --workspace .
    python scripts/eval_runner.py freeze --case-id c1 --task-id t1 --files a.txt
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.eval import runner  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="eval-runner")
    sub = parser.add_subparsers(dest="command", required=True)
    p_run = sub.add_parser("run")
    p_run.add_argument("--case", required=True)
    p_run.add_argument("--workspace", default=".")
    p_run.add_argument("--ledger", default="")
    p_freeze = sub.add_parser("freeze")
    p_freeze.add_argument("--case-id", required=True)
    p_freeze.add_argument("--task-id", required=True)
    p_freeze.add_argument("--workspace", default=".")
    p_freeze.add_argument("--files", nargs="+", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            data = json.loads(Path(args.case).read_text(encoding="utf-8"))
            case = runner.EvalCase.from_dict(data)
            result = runner.run_case(case, Path(args.workspace))
            if args.ledger:
                runner.append_result(Path(args.ledger), result)
            print(json.dumps(result.as_dict(), ensure_ascii=False, indent=2))
            return 0 if result.verdict == "PASS" else 1
        case = runner.freeze_case(args.case_id, args.task_id, Path(args.workspace), args.files)
        print(json.dumps({"case_id": case.case_id, "task_id": case.task_id,
                          "assertions": [item.as_dict() for item in case.assertions],
                          "artifacts": dict(case.artifacts), "seed": case.seed},
                         ensure_ascii=False, indent=2))
        return 0
    except (runner.EvalError, OSError, json.JSONDecodeError) as exc:
        print(f"eval error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
