"""统一惰性 `bandi` 控制台脚本入口（v4.3.0 · 支持非可编辑 wheel/uv tool 安装脱离 scripts/ 独立运行）。"""

from __future__ import annotations

from typing import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    from v2 import bandi_cli

    return int(bandi_cli.main(argv))


if __name__ == "__main__":
    raise SystemExit(main())
