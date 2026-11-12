"""L2 三件留痕收集器（唯一入口）。

用法（脑在验收前跑）：

    python scripts/l2_review.py --base HEAD \
        --seven-d docs/reviews/2026-11-13-l2-7d.md \
        --review docs/reviews/2026-11-13-l2-kimi.md \
        --code-review docs/reviews/2026-11-13-l2-independent.md \
        --out var/l2/2026-11-13.json

它做三件事：
1. 校验三件报告/记录**存在且非空**（缺件 ⇒ exit 2，不许"忘了"）；
2. 产出机器可读 `var/l2/<ts>.json`（三行 + 独立性声明 + 生成时间），供 RESULT/审计引用；
3. 默认口径：没报告但有替代件 ⇒ `substituted`（算在账）；两者都没有但写了原因 ⇒ `not_run`；
   两者都没有且没写原因 ⇒ exit 2。`--strict` 再加一条：必须每件都有报告或替代件，
   只写原因不够（exit 2）。

边界：
* 本脚本**不执行任何命令、不跑 7d、不改被审项目**；
* 7d 报告由脑用 `7d-code-reviewer` skill 产出；`/review`、`/code-review` 由
  `run_review_command`（DSH 插件命令入口）执行，把输出落盘后用 `--review/--code-review` 指进来；
* 命令入口不可用时，可用替代件并通过 `--review-substitute/--code-review-substitute` 留痕。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PIECES: tuple[tuple[str, str, str], ...] = (
    ("L2-1", "7d-code-reviewer", "skill 7d-code-reviewer / --seven-d"),
    ("L2-2", "@michengai/dsh-code-review（/review）", "run_review_command(name=review) / --review"),
    ("L2-3", "dsh-command-code-review（/code-review）", "run_review_command(name=code-review) / --code-review"),
)


def _read_report(path: str | None) -> str:
    if not path:
        return ""
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    if not p.is_file():
        return ""
    return p.read_text(encoding="utf-8", errors="replace").strip()


def collect(
    *,
    seven_d: str | None = None,
    review: str | None = None,
    code_review: str | None = None,
    review_substitute: str | None = None,
    code_review_substitute: str | None = None,
    review_reason: str = "",
    code_review_reason: str = "",
    strict: bool = False,
) -> dict:
    """把三件报告收成结构化 L2 账（不执行命令）。"""
    rows: list[dict] = []
    problems: list[str] = []

    reports = {"L2-1": _read_report(seven_d), "L2-2": _read_report(review), "L2-3": _read_report(code_review)}
    substitutes = {"L2-2": _read_report(review_substitute), "L2-3": _read_report(code_review_substitute)}
    reasons = {"L2-2": review_reason, "L2-3": code_review_reason}
    for pid, name, how in PIECES:
        body = reports[pid]
        if body:
            rows.append({"id": pid, "piece": name, "how": how, "status": "executed", "report": body.splitlines()[0][:160], "chars": len(body)})
        elif substitutes.get(pid):
            rows.append({"id": pid, "piece": name, "how": how, "status": "substituted",
                         "substitute": substitutes[pid].splitlines()[0][:160], "chars": len(substitutes[pid]),
                         "reason": reasons.get(pid, "")})
        else:
            row = {"id": pid, "piece": name, "how": how, "status": "not_run", "reason": reasons.get(pid, "")}
            rows.append(row)
            if not row["reason"]:
                problems.append(f"{pid} 未执行且未写原因")
            if strict:
                problems.append(f"{pid} 缺报告/替代件（{name}）")

    return {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "root": str(ROOT),
        "rows": rows,
        "problems": problems,
        "ok": not problems,
    }


def main(argv: list[str] | None = None) -> int:
    # 默认控制台可能是 GBK（Windows）：摘要里只放 ASCII 标记，且把编码错误降级为替换，
    # 保证“JSON 已写盘 + 摘要崩溃 + exit 1”这种自相矛盾状态不再出现。
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:  # noqa: BLE001 - 老 Python / 非 TextIOWrapper 时忽略
        pass

    ap = argparse.ArgumentParser(description="L2 三件留痕收集器（只读、不执行命令）")
    ap.add_argument("--base", default="HEAD", help="仅记录，不参与校验")
    ap.add_argument("--seven-d", help="7D 报告路径（md/txt）")
    ap.add_argument("--review", help="michengai /review 的结果文件路径")
    ap.add_argument("--code-review", help="command /code-review 的结果文件路径")
    ap.add_argument("--review-substitute", help="L2-2 替代件报告路径（未执行命令时）")
    ap.add_argument("--code-review-substitute", help="L2-3 替代件报告路径（未执行命令时）")
    ap.add_argument("--review-reason", default="", help="L2-2 未执行原因")
    ap.add_argument("--code-review-reason", default="", help="L2-3 未执行原因")
    ap.add_argument("--strict", action="store_true", help="每件都须有报告或替代件（只写原因不够）⇒ 缺件 exit 2")
    ap.add_argument("--out", default="", help="输出 JSON（默认 var/l2/<ts>.json；不得等于任一输入报告）")
    args = ap.parse_args(argv)

    out = collect(
        seven_d=args.seven_d,
        review=args.review,
        code_review=args.code_review,
        review_substitute=args.review_substitute,
        code_review_substitute=args.code_review_substitute,
        review_reason=args.review_reason,
        code_review_reason=args.code_review_reason,
        strict=args.strict,
    )
    out["base"] = args.base
    if args.out:
        target = Path(args.out)
        if not target.is_absolute():
            target = ROOT / target
    else:
        target = ROOT / "var" / "l2" / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"

    # P3：--out 是唯一写开口；不许覆盖任一输入报告（否则会把刚读进来的 L2 证据写没）。
    def _abs(path: str) -> Path:
        p = Path(path)
        return (p if p.is_absolute() else ROOT / p).resolve()

    inputs = [args.seven_d, args.review, args.code_review, args.review_substitute, args.code_review_substitute]
    target_resolved = target.resolve()
    for item in inputs:
        if item and target_resolved == _abs(item):
            print(f"refuse: --out 不得等于输入报告：{target}", file=sys.stderr)
            return 2

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"L2 ledger -> {target}")
    for row in out["rows"]:
        mark = {"executed": "[ok]", "substituted": "[sub]", "not_run": "[ ]"}.get(row["status"], "[ ]")
        print(f"  {mark} {row['id']} {row['piece']}: {row['status']}")
    for p in out["problems"]:
        print(f"  [x] {p}")
    return 0 if out["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
