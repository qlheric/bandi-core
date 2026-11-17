"""兼容入口：Orca watcher 已下沉到 :mod:`v2.console.orca_watch`。"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console.orca_watch import *  # noqa: F401,F403,E402
