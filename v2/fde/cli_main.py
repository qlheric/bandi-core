"""可安装版 FDE 交付主干 CLI 入口（v4.5.1 · 供纯 wheel 安装环境执行 `bandi fde ...`）。"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Any, Sequence

from v2.fde.cli_cmds import common as cli_common
from v2.fde.cli_cmds import core_cmds
from v2.fde.cli_cmds import delivery_cmds
from v2.fde.cli_cmds import family_router
from v2.fde.cli_cmds import ops_cmds
from v2.fde.cli_cmds import v20_cmds


def _is_domain_cli_error(exc: BaseException) -> bool:
    if isinstance(exc, (KeyError, OSError, ValueError)):
        return True
    if isinstance(exc, RuntimeError) and hasattr(exc, "code"):
        return True
    mod = str(getattr(type(exc), "__module__", "") or "")
    return mod.startswith("v2.") and hasattr(exc, "code")


def _build_parser() -> argparse.ArgumentParser:
    root_common = argparse.ArgumentParser(add_help=False)
    root_common.add_argument("--data-dir", default=str(cli_common.default_data_dir()), help="数据目录")
    root_common.add_argument("--json", action="store_true", default=False, help="输出机器可读 JSON")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data-dir", default=argparse.SUPPRESS, help="数据目录")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="输出机器可读 JSON")

    parser = argparse.ArgumentParser(
        prog="bandi fde",
        description="班底 FDE 统一交付主干 CLI（file-first，不自动对外发布）",
        parents=[root_common],
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    core_cmds.register_parsers(sub, common)
    delivery_cmds.register_parsers(sub, common)
    ops_cmds.register_parsers(sub, common)
    v20_cmds.register_parsers(sub, common)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    normalized, help_or_err, early_rc = family_router.resolve_family_argv(raw_argv, prog="bandi fde")
    if normalized is None:
        if help_or_err:
            stream = sys.stderr if early_rc != 0 else sys.stdout
            print(help_or_err, file=stream)
        return early_rc
    parser = _build_parser()
    args = parser.parse_args(normalized)
    data_dir = Path(args.data_dir)
    as_json = bool(args.json)
    try:
        for module in (core_cmds, delivery_cmds, ops_cmds, v20_cmds):
            rc = module.dispatch(args, data_dir, as_json)
            if rc is not None:
                return rc
    except Exception as exc:  # noqa: BLE001
        if _is_domain_cli_error(exc):
            code = getattr(exc, "code", "error")
            print(f"错误：{code}: {exc}", file=sys.stderr)
            return 2
        raise
    return 0
