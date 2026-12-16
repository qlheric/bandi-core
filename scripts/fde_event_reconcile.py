#!/usr/bin/env python
"""FDE 事件账只读对账 / 迁移预检 CLI（TASK-095）。

用法：
    .venv/Scripts/python.exe scripts/fde_event_reconcile.py \
        --data-dir <dir> --engagement <eid> [--json] [--strict]

说明：
- 只调用 ``v2.fde.event_reconcile.reconcile_engagement``，**不写任何文件**（报告只打印到 stdout）；
- 不联网、不连数据库、不读写任何其它文件；
- ``--json``：输出报告 JSON；否则输出中文短摘要（只含状态/阶段/计数，不打印敏感正文）；
- 正常调用 exit 0；``--strict`` 且报告 ``clean=False`` → exit 1；
  输入非法 / Engagement 不存在 / 事件账损坏 → stderr 简短、exit 2、不打印 traceback；
- ``--data-dir`` 默认 ``<repo>/var``；``--engagement`` 必填。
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

from v2.fde.event_reconcile import (  # noqa: E402
    EventReconcileError,
    reconcile_engagement,
)
from v2.fde.events import EventLogError  # noqa: E402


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


def _summary_lines(report: dict[str, Any]) -> list[str]:
    """中文短摘要：状态/阶段/计数，不打印证据正文或敏感内容。"""
    summary = report["summary"]
    return [
        f"事件账对账（只读）engagement: {report['engagement_id']}",
        f"状态: {report['status']}",
        f"事件账存在: {str(report['event_log_present']).lower()}，事件数: {report['event_count']}",
        f"旧阶段: {report['legacy_stage']} → {report['legacy_phase'] or '未知'}；"
        f"事件阶段: {report['event_phase'] or '（无事件账）'}；"
        f"阶段可比较: {str(report['phase_comparable']).lower()}；"
        f"阶段不一致: {report['phase_mismatch'] is True}",
        f"旧证据数: {report['legacy_evidence_count']}，事件证据数: {report['event_evidence_count']}",
        f"only_in_legacy: {summary['only_in_legacy']}",
        f"only_in_events: {summary['only_in_events']}",
        f"field_mismatches: {summary['field_mismatches']}",
        f"legacy_errors: {summary['legacy_errors']}",
        f"clean: {str(report['clean']).lower()}；migration_required: {str(report['migration_required']).lower()}",
    ]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fde_event_reconcile.py",
        description=(
            "FDE 事件账只读对账 / 迁移预检：比较旧 Engagement.stage / evidence 文件与事件账投影，"
            "输出稳定 JSON 报告或中文摘要。只读、不写任何文件、不联网、不连数据库。"
        ),
    )
    parser.add_argument(
        "--data-dir",
        default=str(REPO_ROOT / "var"),
        help="FDE 数据目录（默认 <repo>/var）",
    )
    parser.add_argument(
        "--engagement",
        required=True,
        help="目标 engagement_id（必填）",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="输出机器可解析的报告 JSON",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="报告 clean=False（no_event_log 或 mismatch）时退出码 1",
    )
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
        report = reconcile_engagement(Path(args.data_dir), args.engagement)
    except EventReconcileError as exc:
        print(f"错误：{exc.code}: {exc}", file=sys.stderr)
        return 2
    except EventLogError as exc:
        print(f"错误：事件账不可用 {exc.code}: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 — CLI 统一兜底，不打印 traceback
        print(f"错误：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    if args.json:
        _print_json(report)
    else:
        for line in _summary_lines(report):
            print(line)
    if args.strict and not report["clean"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
