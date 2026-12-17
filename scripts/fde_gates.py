#!/usr/bin/env python
"""FDE 岗位能力矩阵 / 交接演练 门禁只读校验 + 版本化保存 + 读取 CLI（TASK-101）。

用法：
    python scripts/fde_gates.py capability check --input <matrix.json> [--json]
    python scripts/fde_gates.py capability save --data-dir <dir> --engagement <eid>
        --input <matrix.json> [--json]
    python scripts/fde_gates.py capability show --data-dir <dir> --engagement <eid>
        [--version <int>] [--json]
    python scripts/fde_gates.py handover check --input <drill.json> [--json]
    python scripts/fde_gates.py handover save --data-dir <dir> --engagement <eid>
        --input <drill.json> [--json]
    python scripts/fde_gates.py handover show --data-dir <dir> --engagement <eid>
        [--version <int>] [--json]

说明：
- 纯标准库、本地文件、无 DB、无网络、不执行备份/恢复；``check`` / ``show`` 只读不写盘；
- ``save`` 写入
  ``<data-dir>/fde/engagements/<eid>/capability/matrix-<version>.json`` 或
  ``<data-dir>/fde/engagements/<eid>/handover/drill-<version>.json``，
  版本文件不可变（同版本同内容幂等；不同内容 ``version_conflict`` 不覆盖）；
- **save 只做 validate、不做 gate**：未通过门禁的矩阵/演练草稿也允许保存以保留阻塞状态；
  门禁结果由本 CLI 派生并在输出里给出；
- 输出 shape（固定）：
  * ``check --json`` → ``{"gate": <gate 结构>}``；
  * ``save --json``  → ``{"path","engagement_id","version","gate"}``；
  * ``show --json``  → ``{"engagement_id","version","matrix"|"drill","gate"}``；
  * 非 JSON 摘要只打印门禁布尔、blocker 列表、路径与版本，**不回显整段输入正文**；
- 退出码口径：
  * ``check``：0 = 门禁通过；1 = 校验通过但门禁未通过；2 = 文件/JSON/参数/结构非法；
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

from v2.fde.capability_matrix import (  # noqa: E402
    CapabilityError,
    evaluate_matrix,
    latest_capability_matrix,
    load_capability_matrix,
    save_capability_matrix,
    validate_matrix,
)
from v2.fde.handover_drill import (  # noqa: E402
    HandoverError,
    evaluate_handover_drill,
    latest_handover_drill,
    load_handover_drill,
    save_handover_drill,
    validate_handover_drill,
)


#: 退出码常量（口径见模块 docstring）
EXIT_OK = 0
EXIT_GATE_BLOCKED = 1
EXIT_BAD_INPUT = 2

#: 两类目标（capability / handover）的差异全部收敛到这张表，避免复制两份流程
_KINDS: dict[str, dict[str, Any]] = {
    "capability": {
        "label": "岗位能力矩阵",
        "input_label": "matrix",
        "dirname": "capability",
        "file_prefix": "matrix",
        "ready_key": "ready",
        "body_key": "matrix",
        "error": CapabilityError,
        "validate": validate_matrix,
        "evaluate": evaluate_matrix,
        "save": save_capability_matrix,
        "load": load_capability_matrix,
        "latest": latest_capability_matrix,
    },
    "handover": {
        "label": "交接演练记录",
        "input_label": "drill",
        "dirname": "handover",
        "file_prefix": "drill",
        "ready_key": "ready_for_handover",
        "body_key": "drill",
        "error": HandoverError,
        "validate": validate_handover_drill,
        "evaluate": evaluate_handover_drill,
        "save": save_handover_drill,
        "load": load_handover_drill,
        "latest": latest_handover_drill,
    },
}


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
        raise _CliError(
            f"错误：{label} 不是合法 JSON（第 {getattr(exc, 'lineno', '?')} 行）"
        ) from exc


def _gate_summary_lines(gate: dict[str, Any], ready_key: str) -> list[str]:
    """门禁简短中文摘要（只含布尔与 blocker 列表，不回显输入正文）。"""
    return [
        f"{ready_key}: {str(bool(gate.get(ready_key))).lower()}",
        f"blocked_reasons: {json.dumps(gate.get('blocked_reasons', []), ensure_ascii=False)}",
    ]


# ---------------------------------------------------------------------------
# check
# ---------------------------------------------------------------------------


def _cmd_check(args: argparse.Namespace) -> int:
    kind = _KINDS[args.kind]
    body = _load_json_file(args.input, kind["input_label"])
    try:
        kind["validate"](body)
        gate = kind["evaluate"](body)
    except kind["error"] as exc:
        raise _CliError(f"错误：{kind['input_label']} 非法（{exc.code}）：{exc}") from exc

    if args.json:
        _print_json({"gate": gate})
    else:
        print(f"FDE {kind['label']}校验（只读，不写盘）")
        for line in _gate_summary_lines(gate, kind["ready_key"]):
            print(line)

    return EXIT_OK if bool(gate.get(kind["ready_key"])) else EXIT_GATE_BLOCKED


# ---------------------------------------------------------------------------
# save
# ---------------------------------------------------------------------------


def _cmd_save(args: argparse.Namespace) -> int:
    kind = _KINDS[args.kind]
    body = _load_json_file(args.input, kind["input_label"])
    if not isinstance(body, dict):
        raise _CliError(f"错误：{kind['input_label']} 顶层必须是 JSON 对象")
    if body.get("engagement_id") != args.engagement:
        raise _CliError("错误：--engagement 与 engagement_id 不一致（未写入）")
    try:
        kind["validate"](body)
        gate = kind["evaluate"](body)
    except kind["error"] as exc:
        raise _CliError(f"错误：{kind['input_label']} 非法（{exc.code}）：{exc}") from exc

    try:
        path = kind["save"](args.data_dir, body)
    except kind["error"] as exc:
        if exc.code in ("version_conflict", "corrupt", "io_error"):
            raise _CliError(
                f"错误：存储冲突/失败（{exc.code}）：{exc}", EXIT_GATE_BLOCKED
            ) from exc
        # not_found / invalid → 输入或目标非法
        raise _CliError(f"错误：无法保存（{exc.code}）：{exc}") from exc

    version = body["version"]
    engagement_id = body["engagement_id"]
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
        print(f"FDE {kind['label']}已保存（版本不可变）")
        print(f"path: {path}")
        print(f"engagement_id: {engagement_id}")
        print(f"version: {version}")
        for line in _gate_summary_lines(gate, kind["ready_key"]):
            print(line)
    return EXIT_OK


# ---------------------------------------------------------------------------
# show
# ---------------------------------------------------------------------------


def _cmd_show(args: argparse.Namespace) -> int:
    kind = _KINDS[args.kind]
    data_dir = args.data_dir
    engagement_id = args.engagement
    if args.version is not None:
        try:
            body = kind["load"](data_dir, engagement_id, args.version)
        except kind["error"] as exc:
            raise _CliError(
                f"错误：读取{kind['label']}失败（{exc.code}）：{exc}"
            ) from exc
        version = args.version
    else:
        try:
            latest = kind["latest"](data_dir, engagement_id)
        except kind["error"] as exc:
            raise _CliError(
                f"错误：读取{kind['label']}失败（{exc.code}）：{exc}"
            ) from exc
        if latest is None:
            raise _CliError(
                f"错误：engagement {engagement_id} 尚未保存任何{kind['label']}版本",
                EXIT_GATE_BLOCKED,
            )
        version, body = latest

    try:
        gate = kind["evaluate"](body)
    except kind["error"] as exc:
        raise _CliError(f"错误：{kind['input_label']} 非法（{exc.code}）：{exc}") from exc

    if args.json:
        _print_json(
            {
                "engagement_id": engagement_id,
                "version": version,
                kind["body_key"]: body,
                "gate": gate,
            }
        )
    else:
        print(f"FDE {kind['label']}（只读）")
        print(f"engagement_id: {engagement_id}")
        print(f"version: {version}")
        for line in _gate_summary_lines(gate, kind["ready_key"]):
            print(line)
    return EXIT_OK


# ---------------------------------------------------------------------------
# argparse
# ---------------------------------------------------------------------------


def _build_kind_parser(sub: argparse._SubParsersAction, kind: str) -> None:
    """为 capability / handover 各建一套同构的 check/save/show 子命令。"""
    cfg = _KINDS[kind]
    label = cfg["label"]
    input_label = cfg["input_label"]
    ready_key = cfg["ready_key"]
    file_name = f"{cfg['file_prefix']}-<version>.json"

    p_kind = sub.add_parser(
        kind,
        help=f"{label}：check（只读校验）/ save（版本化保存）/ show（读取）",
        description=f"FDE {label}门禁与版本化文件存储。纯本地文件、无 DB、不联网。",
    )
    kind_sub = p_kind.add_subparsers(dest="action", required=True)

    p_check = kind_sub.add_parser(
        "check",
        help=f"只读校验 {input_label} 并输出门禁报告；不写任何文件",
        description=(
            f"读取本地 {input_label} JSON，执行 validate + evaluate；不写任何文件。"
            f"exit 0=门禁通过（{ready_key} true）/ 1=门禁未通过 / 2=输入非法。"
        ),
    )
    p_check.add_argument("--input", required=True, help=f"{input_label} JSON 文件路径")
    p_check.add_argument("--json", action="store_true", help="输出机器可解析 JSON")
    p_check.set_defaults(func=_cmd_check)

    p_save = kind_sub.add_parser(
        "save",
        help=f"把 {input_label} 版本化保存到 Engagement 目录（不覆盖旧版本）",
        description=(
            f"保存到 <data-dir>/fde/engagements/<eid>/{cfg['dirname']}/{file_name}。"
            "--engagement 必须与 engagement_id 一致；同版本同内容幂等，不同内容 "
            "version_conflict。save 只做 validate、不做 gate（未通过门禁的草稿也允许保存）。"
            "exit 0=成功 / 1=业务冲突 / 2=输入非法或未知 engagement。"
        ),
    )
    p_save.add_argument("--data-dir", required=True, help="FDE 数据目录")
    p_save.add_argument(
        "--engagement", required=True, help="engagement_id（须与输入一致且已存在）"
    )
    p_save.add_argument("--input", required=True, help=f"{input_label} JSON 文件路径")
    p_save.add_argument("--json", action="store_true", help="输出机器可解析 JSON")
    p_save.set_defaults(func=_cmd_save)

    p_show = kind_sub.add_parser(
        "show",
        help=f"读取指定或最新 {input_label} 版本并输出门禁摘要（只读）",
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fde_gates.py",
        description=(
            "FDE 岗位能力矩阵 / 交接演练 门禁与版本化文件存储 CLI：check（只读校验）/ "
            "save（版本化保存，不可覆盖旧版本）/ show（读取最新或指定版本）。"
            "纯本地文件、无 DB、不联网、不执行真实备份恢复、不写事件账。"
        ),
    )
    sub = parser.add_subparsers(dest="kind", required=True)
    for kind in ("capability", "handover"):
        _build_kind_parser(sub, kind)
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
    except (CapabilityError, HandoverError) as exc:
        print(f"错误（{exc.code}）：{exc}", file=sys.stderr)
        return EXIT_BAD_INPUT
    except Exception as exc:  # noqa: BLE001 — CLI 统一兜底，不打印 traceback
        print(f"错误：{type(exc).__name__}", file=sys.stderr)
        return EXIT_BAD_INPUT


if __name__ == "__main__":
    sys.exit(main())
