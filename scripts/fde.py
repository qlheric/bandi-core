#!/usr/bin/env python
"""FDE 统一交付主干 CLI 薄入口（v4.0 Wave 3 惰性加载：< 60ms 启动，保持 100% 命令与参数兼容）。

用法示例：
    python scripts/fde.py create --tenant t1 --engagement e1 --customer ACME --title 索引顾问 --data-level L2
    python scripts/fde.py activate e1 --nda NDA-1 --sow SOW-1 --dri zhang@acme --compliance 脱敏离线
    python scripts/fde.py index-rebuild --json
    python scripts/fde.py preflight --strict-privatization --json
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = Path(__file__).resolve().parent
for _p in (str(REPO_ROOT), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from fde_cli import common as cli_common  # noqa: E402
from fde_cli import core_cmds  # noqa: E402
from fde_cli import delivery_cmds  # noqa: E402
from fde_cli import family_router  # noqa: E402
from fde_cli import ops_cmds  # noqa: E402
from fde_cli import v20_cmds  # noqa: E402


def _default_data_dir() -> Path:
    return cli_common.default_data_dir()


def _emit(payload: dict[str, Any], as_json: bool, summary: str) -> None:
    cli_common.emit(payload, as_json, summary)


def _is_domain_cli_error(exc: BaseException) -> bool:
    if isinstance(exc, (KeyError, OSError, ValueError)):
        return True
    if isinstance(exc, RuntimeError) and hasattr(exc, "code"):
        return True
    mod = str(getattr(type(exc), "__module__", "") or "")
    return mod.startswith("v2.") and hasattr(exc, "code")


def _build_parser() -> argparse.ArgumentParser:
    root_common = argparse.ArgumentParser(add_help=False)
    root_common.add_argument("--data-dir", default=str(_default_data_dir()), help="数据目录（默认 <仓根>/var）")
    root_common.add_argument("--json", action="store_true", default=False, help="输出机器可读 JSON")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data-dir", default=argparse.SUPPRESS, help="数据目录（默认 <仓根>/var）")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="输出机器可读 JSON")

    parser = argparse.ArgumentParser(
        prog="fde.py",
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


if __name__ == "__main__":
    raise SystemExit(main())
