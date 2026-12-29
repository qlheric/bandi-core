#!/usr/bin/env python
r"""班底 FDE + Client Portal 独立运行入口（v4.3.0 · 薄包装，统一委托 `v2.fde.server_entry`）。

支持 `--portal-only`、`--legacy-http`、`--allow-multi-replica`（PG/SQLite HA 与门户模式自动放行多副本）。

```bash
python scripts\fde_server.py                                 # 启动内部 FDE 工作台（127.0.0.1:18086/fde/）
python scripts\fde_server.py --no-open                       # 后台/容器启动，不弹浏览器
python scripts\fde_server.py --portal-only --port 18087      # 客户门户专用监听（物理双监听隔离）
```
"""

from __future__ import annotations

import atexit
from pathlib import Path
import sys
import webbrowser

REPO_ROOT = Path(__file__).resolve().parents[1]


def _ensure_repo_on_path() -> None:
    root = str(REPO_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)


_ensure_repo_on_path()

from v2.fde import server_entry as _server_entry  # noqa: E402

DATA_DIR_ENV = _server_entry.DATA_DIR_ENV
ALLOW_CONTAINER_BIND_ENV = _server_entry.ALLOW_CONTAINER_BIND_ENV
CONSOLE_LOCK_NAME = _server_entry.CONSOLE_LOCK_NAME
PORTAL_LOCK_NAME = _server_entry.PORTAL_LOCK_NAME


def build_parser():  # type: ignore[no-untyped-def]
    return _server_entry.build_parser(prog="fde_server.py")


def main(argv: list[str] | None = None) -> int:
    _ensure_repo_on_path()
    return _server_entry.main(
        argv,
        prog="fde_server.py",
        default_repo_root=REPO_ROOT,
        webbrowser_mod=webbrowser,
        atexit_mod=atexit,
    )


if __name__ == "__main__":
    raise SystemExit(main())
