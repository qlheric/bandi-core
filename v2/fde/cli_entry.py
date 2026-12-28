"""统一惰性 `bandi` 控制台脚本入口（v4.0 Wave 3 · 零重模块预加载，< 60ms 启动）。"""

from __future__ import annotations

from pathlib import Path
import sys
from typing import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    repo_root = Path(__file__).resolve().parents[2]
    scripts_dir = str(repo_root / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import bandi as bandi_cli

    return int(bandi_cli.main(argv))


if __name__ == "__main__":
    raise SystemExit(main())
