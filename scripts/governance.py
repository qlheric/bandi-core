#!/usr/bin/env python
"""治理 CLI（薄壳）：总开关 / 墙钟 / 死人开关 / 用量与打回率。

## 用法

```bash
python scripts/governance.py status                        # 一行 JSON（stdout）
python scripts/governance.py switch on --reason "人工放行"
python scripts/governance.py switch off --reason "事故停手"
python scripts/governance.py switch read_only --reason "只查不改"
python scripts/governance.py heartbeat                     # 记一次心跳（活人信号）
python scripts/governance.py tick --run run-a --seconds 12  # 记一次墙钟
python scripts/governance.py metrics                       # 用量 + 打回率（一行 JSON）
python scripts/governance.py metrics --context-file ctx.jsonl   # 带审批双库算打回率
```

`--dir`（状态目录）在**顶层**和**每个子命令**后面都能写，两种位置都好用：

```bash
python scripts/governance.py --dir /tmp/gov status
python scripts/governance.py status --dir /tmp/gov
```

## 退出码

| 码 | 含义 |
|---|---|
| 0 | 成功 |
| 1 | 参数错 / 用法错（非法子命令、非法开关值、非法秒数、上下文文件路径不对） |
| 2 | 数据坏 / 闸门拦住（墙钟超限；**上下文 JSONL 有坏行**） |

> argparse 默认对用法错返回 **2**，与「墙钟超限」的 2 撞了 ⇒ 这里覆写 `error()`
> 把所有用法错统一成 **1**，好让调用方能一眼分出「参数写错了」和「闸门拦住了」。
>
> `metrics` 的「数据坏」也走 **2**：坏行**不许静默跳过**（账目对不上时没人知道哪条丢了）。

## 数据目录

默认 `var/governance`（相对仓根），可用 `--dir` 覆盖（测试用临时目录）。
用量账记在同一目录下的 `usage.jsonl`（append-only）。

**只用标准库**。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# 仓根 = 本文件上一级 ⇒ 允许 `python scripts/governance.py` 直接跑（无需安装）。
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.governance.metrics import (  # noqa: E402  （必须在 sys.path 调整之后 import）
    metrics_snapshot,
    read_jsonl_rows,
)
from v2.governance.state import (  # noqa: E402
    Governor,
    Switch,
    WallclockExceeded,
)

#: 默认数据目录（相对仓根）。`var/` 在 .gitignore 里 ⇒ 运行产物不入库。
DEFAULT_DIR = REPO_ROOT / "var" / "governance"

#: 用法错的退出码。
EXIT_USAGE = 1

#: 数据坏 / 闸门拦住的退出码。
EXIT_BLOCKED = 2


class _Parser(argparse.ArgumentParser):
    """把所有 argparse 用法错（非法 choice / 缺参数 / 未知子命令）统一成退出码 1。"""

    def error(self, message: str) -> None:  # type: ignore[override]
        self.print_usage(sys.stderr)
        print(f"ERROR: {message}", file=sys.stderr)
        raise SystemExit(EXIT_USAGE)


def build_parser() -> argparse.ArgumentParser:
    """命令行解析器。

    `--dir` 在顶层和每个子命令上都声明：子命令那份用 `default=SUPPRESS` ⇒
    没写子命令级 `--dir` 时**不覆盖**顶层已解析出来的值。
    """
    parser = _Parser(
        prog="governance.py",
        description="治理 CLI：总开关 / 墙钟 / 死人开关 / 用量与打回率",
    )
    parser.add_argument(
        "--dir",
        default=str(DEFAULT_DIR),
        help=f"状态目录（默认 {DEFAULT_DIR}）",
    )
    dir_help = "状态目录（同顶层 --dir）"

    sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)

    status_parser = sub.add_parser("status", help="打印一行 JSON 快照")
    status_parser.add_argument("--dir", default=argparse.SUPPRESS, help=dir_help)

    switch_parser = sub.add_parser("switch", help="设置总开关")
    switch_parser.add_argument(
        "value",
        choices=[s.value for s in Switch],
        help="开关值：on / read_only / off",
    )
    switch_parser.add_argument("--reason", default="", help="变更原因（记进事件日志）")
    switch_parser.add_argument("--dir", default=argparse.SUPPRESS, help=dir_help)

    heartbeat_parser = sub.add_parser("heartbeat", help="记一次心跳")
    heartbeat_parser.add_argument("--dir", default=argparse.SUPPRESS, help=dir_help)

    tick_parser = sub.add_parser("tick", help="给某个 run 累计墙钟")
    tick_parser.add_argument("--run", required=True, help="run id")
    tick_parser.add_argument("--seconds", required=True, type=float, help="本次用掉的秒数")
    tick_parser.add_argument("--dir", default=argparse.SUPPRESS, help=dir_help)

    metrics_parser = sub.add_parser("metrics", help="打印用量与打回率（一行 JSON）")
    metrics_parser.add_argument(
        "--context-file",
        default=None,
        help="审批双库 JSONL（每行一条记录）；给了才算打回率",
    )
    metrics_parser.add_argument("--dir", default=argparse.SUPPRESS, help=dir_help)

    return parser


def _run_metrics(args: argparse.Namespace) -> int:
    """跑 `metrics` 子命令。

    * `--context-file` 给了就把它读成 rows 传给 `rejection_rate`；
      **文件不存在 ⇒ 退出码 1**（路径写错了 = 参数错），
      **文件里有坏行 ⇒ 退出码 2**（数据坏，不许静默跳过）。
    """
    rows: list[dict] = []
    if args.context_file:
        context_path = Path(args.context_file)
        if not context_path.is_file():
            print(
                f"ERROR: 上下文文件不存在：{context_path}",
                file=sys.stderr,
            )
            return EXIT_USAGE
        try:
            rows = read_jsonl_rows(context_path)
        except ValueError as exc:
            print(f"ERROR: 上下文文件坏了：{exc}", file=sys.stderr)
            return EXIT_BLOCKED

    try:
        snapshot = metrics_snapshot(Path(args.dir), rows=rows)
    except ValueError as exc:
        # 用量账里有坏行 —— 数据坏 ⇒ 退出码 2。
        print(f"ERROR: 用量账坏了：{exc}", file=sys.stderr)
        return EXIT_BLOCKED
    except OSError as exc:
        print(f"ERROR: 读不了用量账：{exc}", file=sys.stderr)
        return EXIT_USAGE

    print(json.dumps(snapshot, ensure_ascii=False, sort_keys=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    """入口。返回退出码。"""
    parser = build_parser()
    args = parser.parse_args(argv)

    # `metrics` 只读，不需要状态机 ⇒ 单独走一条路（不建 Governor、不建目录）。
    if args.command == "metrics":
        return _run_metrics(args)

    try:
        gov = Governor(Path(args.dir))
    except OSError as exc:
        print(f"ERROR: 打不开状态目录：{exc}", file=sys.stderr)
        return EXIT_USAGE

    try:
        if args.command == "status":
            print(json.dumps(gov.status(), ensure_ascii=False, sort_keys=True))
        elif args.command == "switch":
            gov.set_switch(Switch(args.value), reason=args.reason)
            print(json.dumps(gov.status(), ensure_ascii=False, sort_keys=True))
        elif args.command == "heartbeat":
            gov.heartbeat()
            print(json.dumps(gov.status(), ensure_ascii=False, sort_keys=True))
        elif args.command == "tick":
            gov.tick_run(args.run, args.seconds)
            print(json.dumps(gov.status(), ensure_ascii=False, sort_keys=True))
        else:  # pragma: no cover —— argparse 的 required=True 已经挡住了
            parser.print_usage(file=sys.stderr)
            return EXIT_USAGE
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except WallclockExceeded as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_BLOCKED
    except OSError as exc:
        print(f"ERROR: 落盘失败：{exc}", file=sys.stderr)
        return EXIT_USAGE
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):  # pragma: no cover - 非 tty 时可能不支持
                pass
    raise SystemExit(main())
