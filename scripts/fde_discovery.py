#!/usr/bin/env python
"""FDE Discovery Brief 只读校验 / 版本化保存 / 读取 CLI（TASK-098）。

用法：
    python scripts/fde_discovery.py check --input <brief.json> [--claims <claims.json>]
        [--target poc|mvd|shadow|production] [--json]
    python scripts/fde_discovery.py save --data-dir <dir> --engagement <eid>
        --input <brief.json> [--json]
    python scripts/fde_discovery.py show --data-dir <dir> --engagement <eid>
        [--version <int>] [--json]

说明：
- 纯标准库、本地文件、无 DB、无网络、不执行 SQL；``check`` / ``show`` 只读不写盘；
- ``save`` 写入 ``<data-dir>/fde/engagements/<eid>/discovery/brief-<version>.json``，
  版本文件不可变（同版本同内容幂等；不同内容 ``version_conflict`` 不覆盖）；
- ``check`` 的 JSON 输出固定含 ``gate`` 与 ``evidence_gate``（未给 --claims 时为 ``null``）；
  非 JSON 摘要只打印门禁布尔与 blocker 列表，不回显整段 Brief 正文；
- 退出码口径：
  * ``check``：0 = 门禁通过（ready_for_ard 且证据门通过或未要求）；
    1 = 校验通过但门禁未通过；2 = 文件/JSON/参数/结构非法；
  * ``save``：0 = 保存成功；1 = 业务冲突（version_conflict/corrupt/io_error）；
    2 = 坏输入 / engagement 不一致 / 未知 engagement / engagement_id 非法；
  * ``show``：0 = 成功；1 = 尚未保存任何版本；2 = 参数非法 / 不存在 / 损坏 / 非法。
- 错误统一输出 stderr 简短中文，不打印 traceback。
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

from v2.fde.discovery import (  # noqa: E402
    DiscoveryError,
    evaluate_brief_gate,
    evaluate_evidence_gate,
    latest_brief,
    load_brief,
    save_brief,
    validate_brief,
)


#: 退出码常量（口径见模块 docstring）
EXIT_OK = 0
EXIT_GATE_BLOCKED = 1
EXIT_BAD_INPUT = 2


class _CliError(Exception):
    """CLI 用法/输入错误（携带退出码，便于统一映射）。"""

    def __init__(self, message: str, code: int = EXIT_BAD_INPUT) -> None:
        super().__init__(message)
        self.code = code


def _ensure_utf8_console() -> None:
    """Windows 控制台默认编码下中文易乱码：可用时把 stdout/stderr 切到 UTF-8。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8")
            except Exception:  # noqa: BLE001 — 仅影响显示，失败不中断
                pass


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))


def _load_json_file(path_text: str, label: str) -> Any:
    """读取本地 JSON 文件；缺失/非文件/坏 JSON 统一转 _CliError(exit 2)，不回显正文。"""
    path = Path(path_text)
    if not path.is_file():
        raise _CliError(f"错误：{label} 文件不存在或不是文件：{path_text}")
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise _CliError(f"错误：{label} 文件不可读（{type(exc).__name__}）") from exc
    try:
        return json.loads(raw)
    except ValueError as exc:
        # 只给错误位置，不回显文件正文
        raise _CliError(f"错误：{label} 不是合法 JSON（第 {getattr(exc, 'lineno', '?')} 行）") from exc


def _gate_summary_lines(gate: dict[str, Any]) -> list[str]:
    """门禁简短中文摘要（只含布尔与 blocker 列表，不回显 Brief 正文）。"""
    lines = [
        f"ready_for_ard: {str(bool(gate.get('ready_for_ard'))).lower()}",
        f"blocked_reasons: {json.dumps(gate.get('blocked_reasons', []), ensure_ascii=False)}",
    ]
    return lines


def _evidence_summary_lines(ev: dict[str, Any]) -> list[str]:
    lines = [
        f"evidence_gate.target: {ev.get('target')}",
        f"evidence_gate.gate_satisfied: {str(bool(ev.get('gate_satisfied'))).lower()}",
        f"evidence_gate.missing: {json.dumps(ev.get('missing', []), ensure_ascii=False)}",
    ]
    return lines


# ---------------------------------------------------------------------------
# check
# ---------------------------------------------------------------------------


def _cmd_check(args: argparse.Namespace) -> int:
    claims_path = args.claims or ""
    target = args.target or ""
    # 配对校验：--claims 与 --target 必须同时给出
    if bool(claims_path) != bool(target):
        raise _CliError("错误：--claims 与 --target 必须同时给出（或都不给）")

    brief = _load_json_file(args.input, "brief")
    try:
        validate_brief(brief)
        gate = evaluate_brief_gate(brief)
    except DiscoveryError as exc:
        raise _CliError(f"错误：brief 非法（{exc.code}）：{exc}") from exc

    evidence_gate: dict[str, Any] | None = None
    if claims_path:
        claims = _load_json_file(claims_path, "claims")
        try:
            evidence_gate = evaluate_evidence_gate(claims, target)
        except DiscoveryError as exc:
            raise _CliError(f"错误：claims/target 非法（{exc.code}）：{exc}") from exc

    if args.json:
        _print_json({"gate": gate, "evidence_gate": evidence_gate})
    else:
        print("FDE Discovery Brief 校验（只读，不写盘）")
        for line in _gate_summary_lines(gate):
            print(line)
        if evidence_gate is not None:
            for line in _evidence_summary_lines(evidence_gate):
                print(line)
        else:
            print("evidence_gate: null（未给 --claims/--target）")

    ready = bool(gate.get("ready_for_ard"))
    ev_ok = evidence_gate is None or bool(evidence_gate.get("gate_satisfied"))
    return EXIT_OK if (ready and ev_ok) else EXIT_GATE_BLOCKED


# ---------------------------------------------------------------------------
# save
# ---------------------------------------------------------------------------


def _cmd_save(args: argparse.Namespace) -> int:
    brief = _load_json_file(args.input, "brief")
    if not isinstance(brief, dict):
        raise _CliError("错误：brief 顶层必须是 JSON 对象")
    if brief.get("engagement_id") != args.engagement:
        raise _CliError("错误：--engagement 与 brief.engagement_id 不一致（未写入）")
    try:
        validate_brief(brief)
        gate = evaluate_brief_gate(brief)
    except DiscoveryError as exc:
        raise _CliError(f"错误：brief 非法（{exc.code}）：{exc}") from exc

    try:
        path = save_brief(args.data_dir, brief)
    except DiscoveryError as exc:
        if exc.code == "version_conflict":
            raise _CliError(f"错误：版本冲突（{exc.code}）：{exc}", EXIT_GATE_BLOCKED) from exc
        if exc.code in ("corrupt", "io_error"):
            raise _CliError(f"错误：存储冲突/失败（{exc.code}）：{exc}", EXIT_GATE_BLOCKED) from exc
        # not_found / invalid → 输入或目标非法
        raise _CliError(f"错误：无法保存（{exc.code}）：{exc}") from exc

    version = brief["version"]
    engagement_id = brief["engagement_id"]
    if args.json:
        _print_json(
            {
                "path": str(path),
                "engagement_id": engagement_id,
                "version": version,
                "gate": gate,
            }
        )
    else:
        print("FDE Discovery Brief 已保存（版本不可变）")
        print(f"path: {path}")
        print(f"engagement_id: {engagement_id}")
        print(f"version: {version}")
        for line in _gate_summary_lines(gate):
            print(line)
    return EXIT_OK


# ---------------------------------------------------------------------------
# show
# ---------------------------------------------------------------------------


def _cmd_show(args: argparse.Namespace) -> int:
    data_dir = args.data_dir
    engagement_id = args.engagement
    if args.version is not None:
        try:
            brief = load_brief(data_dir, engagement_id, args.version)
        except DiscoveryError as exc:
            raise _CliError(f"错误：读取 Brief 失败（{exc.code}）：{exc}") from exc
        version = args.version
    else:
        try:
            latest = latest_brief(data_dir, engagement_id)
        except DiscoveryError as exc:
            raise _CliError(f"错误：读取 Brief 失败（{exc.code}）：{exc}") from exc
        if latest is None:
            raise _CliError(
                f"错误：engagement {engagement_id} 尚未保存任何 Discovery Brief 版本",
                EXIT_GATE_BLOCKED,
            )
        version, brief = latest

    try:
        gate = evaluate_brief_gate(brief)
    except DiscoveryError as exc:
        raise _CliError(f"错误：brief 非法（{exc.code}）：{exc}") from exc

    if args.json:
        _print_json(
            {
                "engagement_id": engagement_id,
                "version": version,
                "brief": brief,
                "gate": gate,
            }
        )
    else:
        print("FDE Discovery Brief（只读）")
        print(f"engagement_id: {engagement_id}")
        print(f"version: {version}")
        for line in _gate_summary_lines(gate):
            print(line)
    return EXIT_OK


# ---------------------------------------------------------------------------
# argparse
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fde_discovery.py",
        description=(
            "FDE Discovery Brief 版本化文件存储与门禁 CLI：check（只读校验）/ "
            "save（版本化保存，不可覆盖旧版本）/ show（读取最新或指定版本）。"
            "纯本地文件、无 DB、不联网、不写事件账。"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser(
        "check",
        help="只读校验 Brief 并输出门禁报告（可选证据分层门）；不写任何文件",
        description=(
            "读取本地 Brief JSON，执行 validate_brief + evaluate_brief_gate；"
            "给出 --claims 时必须同时给出 --target 并执行 evaluate_evidence_gate。"
            "不写任何文件。exit 0=门禁通过 / 1=门禁未通过 / 2=输入非法。"
        ),
    )
    p_check.add_argument("--input", required=True, help="Brief JSON 文件路径")
    p_check.add_argument("--claims", default="", help="可选：证据声明 JSON 数组文件路径")
    p_check.add_argument(
        "--target",
        default="",
        help="可选：证据门目标层级 poc|mvd|shadow|production（必须与 --claims 同时给出）",
    )
    p_check.add_argument("--json", action="store_true", help="输出机器可解析 JSON")
    p_check.set_defaults(func=_cmd_check)

    p_save = sub.add_parser(
        "save",
        help="把 Brief 版本化保存到 Engagement 的 discovery/ 目录（不覆盖旧版本）",
        description=(
            "保存到 <data-dir>/fde/engagements/<eid>/discovery/brief-<version>.json。"
            "--engagement 必须与 brief.engagement_id 一致；同版本同内容幂等，"
            "不同内容 version_conflict。exit 0=成功 / 1=业务冲突 / 2=输入非法或未知 engagement。"
        ),
    )
    p_save.add_argument("--data-dir", required=True, help="FDE 数据目录")
    p_save.add_argument("--engagement", required=True, help="engagement_id（须与 brief 一致且已存在）")
    p_save.add_argument("--input", required=True, help="Brief JSON 文件路径")
    p_save.add_argument("--json", action="store_true", help="输出机器可解析 JSON")
    p_save.set_defaults(func=_cmd_save)

    p_show = sub.add_parser(
        "show",
        help="读取指定或最新 Brief 版本并输出门禁摘要（只读）",
        description=(
            "不指定 --version 时读取最大可加载版本。exit 0=成功 / 1=尚无任何版本 / "
            "2=参数非法、不存在或损坏。只读不写盘。"
        ),
    )
    p_show.add_argument("--data-dir", required=True, help="FDE 数据目录")
    p_show.add_argument("--engagement", required=True, help="engagement_id")
    p_show.add_argument("--version", type=int, default=None, help="可选：版本号（正整数）")
    p_show.add_argument("--json", action="store_true", help="输出机器可解析 JSON")
    p_show.set_defaults(func=_cmd_show)

    return parser


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_console()
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        # argparse --help 正常退出 0；参数错误沿用其退出码（2）
        return int(exc.code or 0)
    try:
        return int(args.func(args))
    except _CliError as exc:
        print(f"{exc}", file=sys.stderr)
        return int(exc.code)
    except DiscoveryError as exc:
        print(f"错误（{exc.code}）：{exc}", file=sys.stderr)
        return EXIT_BAD_INPUT
    except Exception as exc:  # noqa: BLE001 — CLI 统一兜底，不打印 traceback
        print(f"错误：{type(exc).__name__}", file=sys.stderr)
        return EXIT_BAD_INPUT


if __name__ == "__main__":
    sys.exit(main())
