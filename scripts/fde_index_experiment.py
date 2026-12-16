#!/usr/bin/env python
"""FDE 索引顾问合成实验 CLI（开发阶段，只读、确定性、不连 DB、不执行 SQL/DDL）。

用法：
    python scripts/fde_index_experiment.py run --cases <cases.jsonl> [--json] [--strict-negative-controls]
    python scripts/fde_index_experiment.py analyze --case <single_case.json> [--json]

说明：
- 只读 cases 文件，不写任何文件，不联网，不调用外部命令；
- 错误统一输出到 stderr 并以非 0 退出，不打印 traceback；
- 输出始终标注 l3_acceptance=false，合成结果不代表 L3 验收或真实 DBA 结论。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde.index_advisor import (  # noqa: E402
    IndexExperimentError,
    analyze_case,
    evaluate_jsonl,
)


def _ensure_utf8_console() -> None:
    """Windows 控制台默认编码下中文易乱码：可用时把 stdout/stderr 切到 UTF-8。

    pytest 的 redirect_stdout 会换成 StringIO（无 reconfigure），此时静默跳过。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8")
            except Exception:  # noqa: BLE001 — 仅影响显示，失败不中断
                pass


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))


def _fmt_ratio(value: Any) -> str:
    return "n/a" if value is None else f"{value:.4f}"


def _summary_lines(result: dict[str, Any]) -> list[str]:
    """人类可读摘要；明确标注仅合成基准。"""
    metrics = result["metrics"]
    neg = result["negative_controls"]
    lines = [
        "FDE 索引顾问实验（仅合成基准；l3_acceptance=false；非真实 DBA 结论）",
        f"evidence_level: {result['evidence_level']}",
        f"l3_acceptance: {str(result['l3_acceptance']).lower()}",
        f"dba_reviewed: {str(result['dba_reviewed']).lower()}",
        "non_claims: " + "; ".join(result["non_claims"]),
        (
            "metrics: total_cases={total_cases} tp={tp} fp={fp} fn={fn} "
            "precision={p} recall={r} f1={f} accuracy={a}"
        ).format(
            total_cases=metrics["total_cases"],
            tp=metrics["tp"],
            fp=metrics["fp"],
            fn=metrics["fn"],
            p=_fmt_ratio(metrics["precision"]),
            r=_fmt_ratio(metrics["recall"]),
            f=_fmt_ratio(metrics["f1"]),
            a=_fmt_ratio(metrics["accuracy"]),
        ),
        (
            f"negative_controls: total={neg['total']} passed={neg['passed']} "
            f"all_passed={str(neg['all_passed']).lower()}"
        ),
    ]
    if neg["failed_case_ids"]:
        lines.append(
            "negative_controls.failed_case_ids: " + ", ".join(neg["failed_case_ids"])
        )
    for item in result["cases"]:
        lines.append(
            "  - {cid}: verdict={verdict} expected={expected} tp={tp} fp={fp} fn={fn}".format(
                cid=item["case_id"],
                verdict=item["verdict"],
                expected=item["expected_action"],
                tp=item["tp"],
                fp=item["fp"],
                fn=item["fn"],
            )
        )
    return lines


def _cmd_run(args: argparse.Namespace) -> int:
    result = evaluate_jsonl(args.cases)
    if args.json:
        _print_json(result)
    else:
        for line in _summary_lines(result):
            print(line)
    if args.strict_negative_controls and not result["negative_controls"]["all_passed"]:
        print("错误：负例控制未全部通过（--strict-negative-controls）", file=sys.stderr)
        return 1
    return 0


def _cmd_analyze(args: argparse.Namespace) -> int:
    path = Path(args.case)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise IndexExperimentError(f"无法读取单 case 文件 {path}: {exc}") from exc
    try:
        case = json.loads(text)
    except json.JSONDecodeError as exc:
        raise IndexExperimentError(f"{path} 非法 JSON: {exc.msg}") from exc
    result = analyze_case(case)
    if args.json:
        _print_json(result)
    else:
        print(f"case_id: {result['case_id']}")
        print(f"verdict: {result['verdict']}")
        print(f"recommendations: {json.dumps(result['recommendations'], ensure_ascii=False)}")
        print(f"skips: {json.dumps(result['skips'], ensure_ascii=False)}")
        print("remark: 仅规则输出，非真实 DBA 结论；l3_acceptance=false")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fde_index_experiment.py",
        description=(
            "FDE 索引顾问自包含合成实验（只读、确定性；不连 DB、不执行 SQL/DDL；"
            "结果仅为合成基准，非 L3 验收）"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="加载 JSONL cases 并评估，输出摘要或 JSON")
    p_run.add_argument("--cases", required=True, help="cases JSONL 文件路径")
    p_run.add_argument(
        "--json",
        action="store_true",
        help="输出机器可解析 JSON（含 metrics/negative_controls/cases）",
    )
    p_run.add_argument(
        "--strict-negative-controls",
        action="store_true",
        help="负例控制未全部通过时以 exit 1 退出",
    )
    p_run.set_defaults(func=_cmd_run)

    p_analyze = sub.add_parser("analyze", help="分析单个 JSON case 文件")
    p_analyze.add_argument("--case", required=True, help="单个 case JSON 文件路径")
    p_analyze.add_argument("--json", action="store_true", help="输出 JSON")
    p_analyze.set_defaults(func=_cmd_analyze)

    return parser


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_console()
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        # argparse --help 正常退出 0；参数错误直接沿用其退出码
        return int(exc.code or 0)
    try:
        return int(args.func(args))
    except IndexExperimentError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 — CLI 统一兜底，不打印 traceback
        print(f"错误：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
