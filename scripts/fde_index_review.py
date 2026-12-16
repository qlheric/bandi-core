#!/usr/bin/env python
"""FDE 索引顾问最小闭环 CLI（只读、合成/本地文件、不连 DB、不执行 SQL/DDL）。

用法：
    python scripts/fde_index_review.py review --input <input.json|dir> [--json]
    python scripts/fde_index_review.py review --input <input.json|dir> \
        --data-dir <dir> --engagement <eid> [--ac <AC-1> ...] [--json]

输入支持两种形态（TASK-096）：
- 单 JSON bundle 文件；
- 目录包：固定读取目录下 ``meta.json`` + ``tables.json`` + ``queries.jsonl``。

说明：
- 无 ``--data-dir`` 时只读取输入并输出建议报告，**不写任何文件**；
- 给了 ``--data-dir`` 必须同时给 ``--engagement``，才会把报告写入
  ``<data-dir>/fde/engagements/<eid>/index-reviews/<review_id>.json``；
- ``--ac`` 可重复；仅当给出至少一个 ``--ac`` 时额外创建一条 ``visibility=internal``
  的内部 Evidence（kind=index_review），不自动发布、不对客户可见、不改 ARD/packet；
- 不联网、不连接数据库、不执行输入中的任何 SQL/DDL、不输出可执行 DDL 语句；
- 错误统一输出到 stderr 并以非 0 退出，不打印 traceback。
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

from v2.fde.index_review import (  # noqa: E402
    IndexReviewError,
    build_review,
    load_review_input,
    save_review,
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


def _summary_lines(report: dict[str, Any], save_result: dict[str, Any] | None) -> list[str]:
    """人类可读简短中文摘要；不打印 SQL 等敏感内容，明确标注非 L3/不执行 DDL。"""
    lines = [
        "FDE 索引顾问审查报告（只读/本地文件；l3_acceptance=false；非真实 DBA 结论；不执行 DDL）",
        f"review_id: {report['review_id']}",
        f"source: {report['source']}",
        f"evidence_level: {report['evidence_level']}",
        f"l3_acceptance: {str(report['l3_acceptance']).lower()}",
        f"dba_reviewed: {str(report['dba_reviewed']).lower()}",
        f"ddl_executed: {str(report['ddl_executed']).lower()}",
        f"sql_executed: {str(report['sql_executed']).lower()}",
        f"database_connections: {report['database_connections']}",
        f"query_count: {report['query_count']}",
        f"recommendation_count: {report['recommendation_count']}",
        f"skip_count: {len(report['skips'])}",
        f"rejected_readonly_count: {len(report['rejected_readonly'])}",
    ]
    if save_result is not None:
        lines.append(f"saved: {str(save_result['saved']).lower()}")
        lines.append(f"report_path: {save_result['report_path']}")
        lines.append(f"evidence_id: {save_result['evidence_id'] or '(未存证)'}")
    else:
        lines.append("saved: false（未指定 --data-dir，未落盘）")
    return lines


def _cmd_review(args: argparse.Namespace) -> int:
    data_dir = args.data_dir
    engagement = args.engagement
    ac_ids = list(args.ac or [])

    # 参数配套校验：用法错误 → 不输出 traceback，exit 2
    if data_dir and not engagement:
        raise IndexReviewError("usage_error", "给了 --data-dir 必须同时给 --engagement")
    if engagement and not data_dir:
        raise IndexReviewError("usage_error", "给了 --engagement 必须同时给 --data-dir")
    if ac_ids and not data_dir:
        raise IndexReviewError("usage_error", "给了 --ac 必须同时给 --data-dir 和 --engagement")

    data = load_review_input(args.input)
    report = build_review(data)

    save_result: dict[str, Any] | None = None
    if data_dir:
        save_result = save_review(
            data_dir, engagement, report, ac_ids=tuple(ac_ids)
        )

    if args.json:
        if save_result is not None:
            _print_json({"save": save_result, "report": report})
        else:
            _print_json(report)
    else:
        for line in _summary_lines(report, save_result):
            print(line)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fde_index_review.py",
        description=(
            "FDE 索引顾问最小只读闭环：导入本地合成/审查 JSON 或目录包 → 聚合建议报告 → "
            "可选内部 AC Evidence 存证。只读、不连数据库、不执行 SQL/DDL、"
            "不输出可执行 DDL；结果为合成/本地证据，非 L3 验收、非 DBA 结论。"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_review = sub.add_parser(
        "review",
        help="读取审查输入并输出聚合建议报告（可选落盘与内部 Evidence 存证；不执行 DDL）",
        description=(
            "只读加载审查输入（单 JSON bundle 或目录包 meta.json+tables.json+queries.jsonl），"
            "复用确定性规则给出建议报告。不指定 --data-dir 时不写任何文件；"
            "指定 --data-dir 时须同时给 --engagement。"
            "不连数据库、不执行 SQL/DDL，结果非 L3、非 DBA 结论。"
        ),
    )
    p_review.add_argument(
        "--input",
        required=True,
        help="审查输入路径：单 JSON bundle 文件，或目录包（meta.json+tables.json+queries.jsonl）",
    )
    p_review.add_argument(
        "--data-dir",
        default="",
        help="FDE 数据目录；给出时才把报告写入 <data-dir>/fde/engagements/<eid>/index-reviews/",
    )
    p_review.add_argument(
        "--engagement",
        default="",
        help="目标 engagement_id（必须与 --data-dir 同时给出，且必须已存在）",
    )
    p_review.add_argument(
        "--ac",
        action="append",
        default=None,
        help="可选：关联的 AC id，可重复；给出时额外创建 internal 的 index_review Evidence",
    )
    p_review.add_argument(
        "--json",
        action="store_true",
        help="输出机器可解析 JSON（报告；带保存时含 save 结果）",
    )
    p_review.set_defaults(func=_cmd_review)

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
    except IndexReviewError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 — CLI 统一兜底，不打印 traceback
        print(f"错误：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
