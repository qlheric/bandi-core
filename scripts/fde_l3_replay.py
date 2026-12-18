#!/usr/bin/env python
"""FDE L3/DBA 回放入场包校验 CLI（本地只读、纯文件、不连 DB、不执行 SQL/DDL）。

用法：
    python scripts/fde_l3_replay.py validate --package <dir> [--json]
    python scripts/fde_l3_replay.py evaluate --package <dir> [--json]

说明：
- 本 CLI 只做入场包完整性/声明校验与确定性规则评估（复用 index_advisor.evaluate_cases）；
- validated / dba_reviewed 仅表示 manifest 声明通过 schema 校验；``l3_acceptance`` 恒为 false，
  不代表 L3 通过，仍需独立 DBA/人复核评估报告；
- 不写盘、不联网、不连接数据库、不执行 SQL/DDL、不打印包正文；
- 坏包/缺文件/结构/哈希/ground truth 问题 → stderr 简短错误、exit 2、无 traceback。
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

from v2.fde.l3_replay import (  # noqa: E402
    ReplayPackageError,
    evaluate_replay_package,
    validate_replay_package,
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


def _short(text: Any, limit: int = 200) -> str:
    """单行限长，避免意外错误消息过长或带换行。"""
    value = " ".join(str(text).split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _fmt_ratio(value: Any) -> str:
    return "n/a" if value is None else f"{value:.4f}"


def _validate_summary_lines(result: dict[str, Any]) -> list[str]:
    """安全短摘要：只输出计数/package_id/声明标志，不打印 manifest 或包正文。"""
    return [
        "FDE L3 回放入场校验（仅入场完整性与声明校验；l3_acceptance=false；"
        "不代表 L3 通过；不连 DB/不执行 SQL）",
        f"package_id: {result['package_id']}",
        f"validated: {str(result['validated']).lower()}",
        f"dba_reviewed: {str(result['dba_reviewed']).lower()}（仅 manifest 声明）",
        f"contains_raw_customer_data: {str(result['contains_raw_customer_data']).lower()}",
        f"file_count: {result['file_count']}",
        f"query_count: {result['query_count']}",
        f"ground_truth_count: {result['ground_truth_count']}",
        f"errors: {len(result['errors'])}",
    ]


def _evaluate_summary_lines(result: dict[str, Any]) -> list[str]:
    """安全短摘要：metrics/negative_controls 计数与声明状态，不打印 SQL/ground truth 正文。"""
    metrics = result["metrics"]
    neg = result["negative_controls"]
    dba = result["dba_review"]
    lines = [
        "FDE L3 回放入场评估（仅入场包校验+确定性规则评估；l3_acceptance=false；"
        "仍需独立 DBA/人复核；不执行 SQL/DDL）",
        f"package_id: {result['package_id']}",
        f"validated: {str(result['validated']).lower()}",
        f"source: {result['source']}",
        f"dba_reviewed: {str(result['dba_reviewed']).lower()}"
        f"（仅 manifest 声明：decision={dba['decision']}）",
        f"contains_raw_customer_data: {str(result['contains_raw_customer_data']).lower()}",
        f"l3_acceptance: {str(result['l3_acceptance']).lower()}",
        f"l3_acceptance_note: {result['l3_acceptance_note']}",
        f"case_count: {result['case_count']}",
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
        f"manifest_sha256: {result['manifest_sha256']}",
    ]
    if neg["failed_case_ids"]:
        lines.append(f"negative_controls_failed_count: {len(neg['failed_case_ids'])}")
    return lines


def _cmd_validate(args: argparse.Namespace) -> int:
    result = validate_replay_package(args.package)
    if args.json:
        _print_json(result)
    else:
        for line in _validate_summary_lines(result):
            print(line)
    return 0


def _cmd_evaluate(args: argparse.Namespace) -> int:
    result = evaluate_replay_package(args.package)
    if args.json:
        _print_json(result)
    else:
        for line in _evaluate_summary_lines(result):
            print(line)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fde_l3_replay.py",
        description=(
            "FDE L3/DBA 回放入场包校验与导入（本地只读、不连 DB、不执行 SQL/DDL）。"
            "本工具只做入场包完整性与声明校验及确定性规则评估；l3_acceptance 恒为 false，"
            "不代表 L3 通过，仍需独立 DBA/人复核评估报告。"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_validate = sub.add_parser(
        "validate",
        help="校验回放包入场完整性/声明（不代表 L3 通过）",
        description=(
            "只读校验回放包目录（manifest.json + meta.json + tables.json + "
            "queries.jsonl + ground_truth.jsonl）：文件存在且非 symlink、哈希/字节数匹配、"
            "manifest 声明齐全、ground truth 覆盖每个 query。成功 exit 0；坏包 exit 2。"
            "本命令只做入场校验，不代表 L3 通过（l3_acceptance=false）。"
        ),
    )
    p_validate.add_argument(
        "--package",
        required=True,
        help="回放包目录（含 manifest.json 与四个固定数据文件）",
    )
    p_validate.add_argument(
        "--json",
        action="store_true",
        help="输出机器可解析 JSON 校验摘要",
    )
    p_validate.set_defaults(func=_cmd_validate)

    p_evaluate = sub.add_parser(
        "evaluate",
        help="校验回放包并输出规则评估 metrics/negative_controls（不代表 L3 通过）",
        description=(
            "只读校验回放包后，复用 index_advisor.evaluate_cases 计算 metrics 与 "
            "negative_controls，并输出复核声明状态。本命令只做入场校验与规则评估，"
            "不代表 L3 通过（l3_acceptance 恒为 false），仍需独立 DBA/人复核评估报告；"
            "不写盘、不连 DB、不执行 SQL/DDL。"
        ),
    )
    p_evaluate.add_argument(
        "--package",
        required=True,
        help="回放包目录（含 manifest.json 与四个固定数据文件）",
    )
    p_evaluate.add_argument(
        "--json",
        action="store_true",
        help="输出机器可解析 JSON 评估结果",
    )
    p_evaluate.set_defaults(func=_cmd_evaluate)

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
    except ReplayPackageError as exc:
        print(f"错误：{_short(exc)}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 — CLI 统一兜底，不打印 traceback
        print(f"错误：{type(exc).__name__}: {_short(exc)}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
