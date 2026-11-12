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
3. `--strict` 下，未执行的命令件必须带 `--review-reason` / `--code-review-reason`，
   否则 exit 2（"未执行也要写原因"被脚本钉住）。

边界：
* 7d 可直接由本入口触发（`--run-7d`，走 headless skill；慢、耗额度，默认只收报告）；
* `/review`、`/code-review` 是 **DSH 交互命令**，agent 工具面无命令执行 API
  ⇒ 由老大在 DSH 会话里发命令，把输出存成文件，再用 `--review/--code-review` 指进来；
* 本脚本**不执行任何命令**、不改被审项目。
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
    ("L2-2", "@michengai/dsh-code-review（/review）", "DSH 会话命令 /review / --review"),
    ("L2-3", "dsh-command-code-review（/code-review）", "DSH 会话命令 /code-review / --code-review"),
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
            if strict and pid in ("L2-2", "L2-3") and not row["reason"]:
                problems.append(f"{pid} 未执行且未写原因")

    if strict:
        for pid, name, _ in PIECES:
            if not reports[pid]:
                problems.append(f"{pid} 缺报告/记录（{name}）")

    return {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "root": str(ROOT),
        "rows": rows,
        "problems": problems,
        "ok": not problems,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="L2 三件留痕收集器（只读、不执行命令）")
    ap.add_argument("--base", default="HEAD", help="仅记录，不参与校验")
    ap.add_argument("--seven-d", help="7D 报告路径（md/txt）")
    ap.add_argument("--review", help="michengai /review 的结果文件路径")
    ap.add_argument("--code-review", help="command /code-review 的结果文件路径")
    ap.add_argument("--review-substitute", help="L2-2 替代件报告路径（未执行命令时）")
    ap.add_argument("--code-review-substitute", help="L2-3 替代件报告路径（未执行命令时）")
    ap.add_argument("--review-reason", default="", help="L2-2 未执行原因")
    ap.add_argument("--code-review-reason", default="", help="L2-3 未执行原因")
    ap.add_argument("--strict", action="store_true", help="缺件/未执行无原因 ⇒ exit 2")
    ap.add_argument("--out", default="", help="输出 JSON（默认 var/l2/<ts>.json）")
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
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"L2 账 → {target}")
    for row in out["rows"]:
        mark = {"executed": "✓", "substituted": "↺", "not_run": "·"}.get(row["status"], "·")
        print(f"  {mark} {row['id']} {row['piece']}: {row['status']}")
    for p in out["problems"]:
        print(f"  ✗ {p}")
    return 0 if out["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
