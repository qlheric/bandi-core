"""兼容入口：Orca 桥已下沉到 :mod:`v2.console.orca`。

保留此脚本，现有命令 ``python scripts/orca_bridge.py ...`` 不变。
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console.orca import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
