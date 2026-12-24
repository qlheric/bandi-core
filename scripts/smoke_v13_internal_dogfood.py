#!/usr/bin/env python
"""v1.3.0 零外部客户数据内部 Shadow Dogfooding 一键自举烟雾脚本。

默认在系统临时目录中隔离运行全部 15 步 FDE 交付闭环，退出自动清理，不污染仓库 `var/`；
如传入 `--sandbox <dir>` 则保留演练产物供离线检视。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile
from typing import Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import shadow_dogfood  # noqa: E402


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bandi FDE 零外部客户数据内部 Shadow Dogfooding 全链路自举演练")
    parser.add_argument("--sandbox", default="", help="可选：保留产物的空沙箱目录路径（缺省使用自动清理的临时目录）")
    args = parser.parse_args(argv)

    if args.sandbox:
        report = shadow_dogfood.run_internal_shadow_dogfood(REPO_ROOT, Path(args.sandbox))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["passed"] else 2

    with tempfile.TemporaryDirectory(prefix="bandi-fde-dogfood-") as td:
        report = shadow_dogfood.run_internal_shadow_dogfood(REPO_ROOT, Path(td) / "run")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
