#!/usr/bin/env python
"""Template Catalog 最小 CLI（TASK-116）：check / save / list / show。

用法（全局选项 ``--data-dir`` / ``--json`` 可写在子命令前或后）：
    python scripts/fde_templates.py check <file> [--require-eligible] [--json]
    python scripts/fde_templates.py save <file> [--json]
    python scripts/fde_templates.py list [--level L] [--owner O] [--customer C]
        [--eligible-only] [--json]
    python scripts/fde_templates.py show <template_id> <version> [--json]

退出码：0 = 成功；2 = 输入非法 / 不存在 / 版本冲突 / 损坏 / IO 错误（错误写 stderr，简短中文，
不打印 traceback，不回显模板正文）。

说明：
- 默认 data-dir = ``<仓根>/var``（与 Console 一致）；存储根 ``<data-dir>/fde/template-catalog/``；
- ``check``：只读不写盘；schema 合法（即使 eligible=false）exit 0；坏 JSON/schema 非法 exit 2；
  加 ``--require-eligible`` 时 eligible=false → exit 2；
- ``save``：版本不可变；同版本同内容幂等（不重写）；同版本不同内容 version_conflict exit 2；
  保存前不自动改 level，不自动认证；
- ``list``：存储根不存在 → 空列表 exit 0；损坏文件 → exit 2；
- ``show``：输出模板摘要 + 完整模板 JSON（模板是内部可配置数据，不含真实客户数据）；
- 不联网、不读 review-receipts / secrets、不写 data-dir 以外路径。
"""

from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import template_store as store  # noqa: E402
from v2.fde.template_store import TemplateStoreError  # noqa: E402

EXIT_OK = 0
EXIT_ERROR = 2


# ---------------------------------------------------------------- 输出工具

def _force_utf8_streams() -> None:
    """Windows 终端默认 GBK ⇒ 汉字可能崩；仅在流不是 UTF-8 时包一层 UTF-8。"""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is None:
            continue
        encoding = (getattr(stream, "encoding", "") or "").lower().replace("-", "")
        if encoding in ("utf8", "utf_8"):
            continue
        buffer = getattr(stream, "buffer", None)
        if buffer is None:
            continue
        try:
            setattr(sys, name, io.TextIOWrapper(buffer, encoding="utf-8", errors="replace",
                                                line_buffering=True))
        except (ValueError, OSError):  # pragma: no cover - 极端环境兜底
            continue


def _emit_json(payload: object) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _err(message: str) -> None:
    print(f"错误：{message}", file=sys.stderr)


class _CliError(Exception):
    """CLI 用法/输入错误（exit 2，消息不含正文）。"""


def _load_json_file(path_text: str) -> Any:
    """读取本地 JSON 文件；缺失/非文件/不可读/坏 JSON → _CliError（不回显正文）。"""
    path = Path(path_text)
    if not path.is_file():
        raise _CliError("输入文件不存在或不是文件")
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise _CliError(f"输入文件不可读（{type(exc).__name__}）") from exc
    try:
        return json.loads(raw, parse_constant=lambda name: (_ for _ in ()).throw(
            ValueError(f"不支持的 JSON 常量：{name}")))
    except ValueError as exc:
        # 只给行号，不回显文件正文
        raise _CliError(f"输入不是合法 JSON（第 {getattr(exc, 'lineno', '?')} 行）") from exc


# ---------------------------------------------------------------- 子命令

def _cmd_check(args: argparse.Namespace) -> int:
    data = _load_json_file(args.file)
    report = store.check_template(data)  # 非法 → TemplateStoreError(invalid)
    valid = True
    if args.json:
        _emit_json({"valid": True, **report})
    else:
        print("模板校验（只读，不写盘）")
        print(f"valid: true")
        print(f"level: {report['level']}")
        print(f"eligible: {str(report['eligible']).lower()}")
        print("blocked_reasons: "
              + json.dumps(report["blocked_reasons"], ensure_ascii=False))
    if args.require_eligible and not report["eligible"]:
        _err("模板校验通过但未通过门禁（eligible=false, --require-eligible）")
        return EXIT_ERROR
    return EXIT_OK


def _cmd_save(args: argparse.Namespace) -> int:
    data = _load_json_file(args.file)
    if not isinstance(data, dict):
        raise _CliError("输入顶层必须是 JSON 对象")
    result = store.save_template(Path(args.data_dir), data)
    if args.json:
        _emit_json(result)
        return EXIT_OK
    action = "幂等命中（未重写）" if result["idempotent"] else "已保存（版本不可变）"
    print(f"模板已保存：{action}")
    print(f"template_id: {result['template_id']}")
    print(f"version: {result['version']}")
    print(f"level: {result['level']}")
    print(f"eligible: {str(result['eligible']).lower()}")
    print("blocked_reasons: "
          + json.dumps(result["blocked_reasons"], ensure_ascii=False))
    print(f"path: {result['path']}")
    return EXIT_OK


def _cmd_list(args: argparse.Namespace) -> int:
    rows = store.list_templates(
        Path(args.data_dir),
        level=args.level or "",
        owner=args.owner or "",
        customer=args.customer or "",
        eligible_only=bool(args.eligible_only),
    )
    if args.json:
        _emit_json({"templates": rows, "count": len(rows)})
        return EXIT_OK
    print(f"模板版本数: {len(rows)}")
    for row in rows:
        print(f"  {row['template_id']}@{row['version']}  level={row['level']}"
              f"  owner={row['owner']}  eligible={str(row['eligible']).lower()}"
              f"  blocked={json.dumps(row['blocked_reasons'], ensure_ascii=False)}")
    return EXIT_OK


def _cmd_show(args: argparse.Namespace) -> int:
    data = store.get_template(Path(args.data_dir), args.template_id, args.version)
    report = store.check_template(data)
    if args.json:
        _emit_json({"template": data, "report": report})
        return EXIT_OK
    print("模板（只读）")
    print(f"template_id: {data['template_id']}")
    print(f"version: {data['version']}")
    print(f"name: {data['name']}")
    print(f"level: {data['level']}")
    print(f"owner: {data['owner']}")
    print(f"measured_at: {data['measured_at']}")
    print(f"eligible: {str(report['eligible']).lower()}")
    print("blocked_reasons: "
          + json.dumps(report["blocked_reasons"], ensure_ascii=False))
    print("template:")
    print(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))
    return EXIT_OK


# ---------------------------------------------------------------- 参数解析

def _add_global_options(parser: argparse.ArgumentParser, *, suppress_defaults: bool) -> None:
    """给子命令也挂上全局选项（default=SUPPRESS，避免覆盖写在子命令之前的全局值）。"""
    kw = {"default": argparse.SUPPRESS} if suppress_defaults else {}
    parser.add_argument("--data-dir", help="数据目录（缺省 <仓根>/var，与 Console 一致）", **kw)
    parser.add_argument("--json", action="store_true", help="机器可读 JSON 输出", **kw)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fde_templates",
        description=(
            "Template Catalog 最小 CLI：check（只读校验/门禁）/ save（版本化保存，不可变）/"
            " list（枚举/过滤）/ show（读取指定版本）。本地文件、不联网、不自动认证。"
        ),
    )
    _add_global_options(parser, suppress_defaults=False)
    sub = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    p = sub.add_parser("check", help="只读校验模板 JSON 并输出 eligible / blocked_reasons")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("file", help="模板 JSON 文件路径")
    p.add_argument("--require-eligible", action="store_true",
                   help="eligible=false 时也以 exit 2 退出")
    p.set_defaults(func=_cmd_check)

    p = sub.add_parser("save", help="把模板 JSON 版本化保存到模板目录（同版本同内容幂等）")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("file", help="模板 JSON 文件路径")
    p.set_defaults(func=_cmd_save)

    p = sub.add_parser("list", help="列出模板版本（可按 level/owner/customer/eligible 过滤）")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("--level", default="", help="精确匹配 level")
    p.add_argument("--owner", default="", help="精确匹配 owner")
    p.add_argument("--customer", default="", help="匹配成功复用证据中的 customer_ref")
    p.add_argument("--eligible-only", action="store_true", help="只列出 eligible=true 的版本")
    p.set_defaults(func=_cmd_list)

    p = sub.add_parser("show", help="显示指定 template_id / version 的摘要与完整模板 JSON")
    _add_global_options(p, suppress_defaults=True)
    p.add_argument("template_id")
    p.add_argument("version")
    p.set_defaults(func=_cmd_show)

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI 入口：成功 exit 0；输入/存储错误 → stderr 简短错误 + exit 2（不泄露 traceback）。"""
    _force_utf8_streams()
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse 的 --help / 参数错误
        return int(exc.code) if isinstance(exc.code, int) else EXIT_ERROR

    if not hasattr(args, "data_dir") or args.data_dir is None:
        args.data_dir = str(REPO_ROOT / "var")
    if not hasattr(args, "json"):
        args.json = False

    try:
        return int(args.func(args))
    except TemplateStoreError as exc:
        _err(f"{exc.code}: {exc}")
        return EXIT_ERROR
    except _CliError as exc:
        _err(str(exc))
        return EXIT_ERROR
    except (ValueError, KeyError, TypeError, OSError) as exc:
        _err(type(exc).__name__)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
