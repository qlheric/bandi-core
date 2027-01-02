"""FDE Portal 管理 CLI 源码仓兼容入口壳（核心实现已收口至 `v2.portal.admin_cli`）。"""

from __future__ import annotations

from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.portal import admin  # noqa: E402,F401 - 保留历史脚本级符号兼容
from v2.portal.admin_cli import (  # noqa: E402,F401
    DEFAULT_PORTAL_BASE_URL,
    EXIT_ERROR,
    EXIT_OK,
    _build_invite_url,
    build_parser,
    main,
)


if __name__ == "__main__":
    raise SystemExit(main())
