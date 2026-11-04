"""SQLite 连接骨架（WAL）。

纪律：

* **T1 起用 append-only 事实日志 + 投影**（autoloop `fact` 模型）；业务表只是投影，不是真源。
* **R2**：幂等 / 预算扣减 / 审计链仍然归 M1，本仓不实现、不落账。
* `isolation_level=None` = 显式事务：autoloop 的「一轮一事务」要由调用方精确划界，
  不能被 sqlite3 的隐式事务搞成半提交。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = REPO_ROOT / "var" / "v2.sqlite3"


def connect(db_path: str | Path | None = None, *, timeout_s: float = 5.0) -> sqlite3.Connection:
    """连库并设 WAL（崩了能续的前提之一：读者不挡写者）。"""
    path = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=timeout_s, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def initialize(conn: sqlite3.Connection) -> None:
    """建最小元数据表（T1 换成真实投影 schema）。

    现在只建 `schema_version`：让「库能不能打开/写」**可验**，
    而不是留一个空函数假装初始化过。
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_version ("
        " version INTEGER PRIMARY KEY,"
        " applied_at TEXT NOT NULL"
        ")"
    )
    conn.execute(
        "INSERT OR IGNORE INTO schema_version (version, applied_at) VALUES (0, datetime('now'))"
    )
