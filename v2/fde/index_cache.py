"""D-031 可丢弃 SQLite 只读索引投影缓存（v1.2.0 · file-first）。

设计原则（严格遵守 D-031）：
1. **文件永远是唯一真相源**：`<data_dir>/fde/` 下的 JSON/JSONL 文件决定全部业务真相；
   本模块维护的 `<data_dir>/fde/.index/fde_index.sqlite3` 纯属派生只读索引，随时可删可重建。
2. **只读查询零副作用**：`query_engagements_index` 严格以 SQLite 只读 URI（`mode=ro`）打开，
   索引缺失、版本不符、指纹漂移或文件损坏时无副作用返回 `None`，由调用方透明回退文件直读，
   绝不在 GET 路径向磁盘写文件。
3. **零陈旧读（Deterministic Fingerprint）**：每次读索引前实时校验 `source_fingerprint`；
   <=32KB 的核心 JSON/JSONL 文件直接参与 SHA-256 摘要，保证即便同毫秒内等长改写也能 100% 感知漂移。
4. **原子重建 & Windows 安全**：重建时在 `process_file_lock` 下写入唯一临时 SQLite 文件
   （`journal_mode=DELETE` 无 WAL/SHM 句柄残留），关闭连接后 `os.replace` 原子切换。
5. **SQL 安全**：全量使用参数化占位符与显式列投影，绝不拼接 SQL 字符串、绝不使用 `SELECT *`。
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from typing import Any
import uuid

from .fs_lock import process_file_lock

INDEX_DIR_NAME = ".index"
INDEX_FILENAME = "fde_index.sqlite3"
SCHEMA_VERSION = 1
AUTO_REFRESH_ENV = "BANDI_FDE_INDEX_AUTO_REFRESH"
_TRUTHY_FLAGS = frozenset({"1", "true", "yes", "on"})
_CONTENT_HASH_MAX_BYTES = 32 * 1024
_SKIP_SUFFIXES = (".lock", ".tmp")
# 高频变动但不影响 list_engagements 列表投影的子目录（v2.4.0 精确收窄指纹范围，避免 AC 作业/台账写入导致缓存失效）
_FINGERPRINT_SKIP_FIRST_SUBDIRS: frozenset[str] = frozenset(
    {"ac-runs", "context-ledger", "eval-runs", "worker-jobs"}
)
_FINGERPRINT_SKIP_NESTED_PREFIXES: tuple[str, ...] = (
    "external-receipts/raw/",
    "plugins/snapshots/",
)


def _is_list_projection_rel(rel_posix: str) -> bool:
    """判断 `<eid>/<subpath>` 是否会影响 `list_engagements` 列表投影。"""
    parts = rel_posix.split("/")
    if len(parts) < 2:
        return True
    sub_parts = parts[1:]
    if sub_parts[0] in _FINGERPRINT_SKIP_FIRST_SUBDIRS:
        return False
    sub_rel = "/".join(sub_parts)
    for prefix in _FINGERPRINT_SKIP_NESTED_PREFIXES:
        if sub_rel.startswith(prefix):
            return False
    return True


class IndexCacheError(ValueError):
    """D-031 索引投影操作错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def index_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "fde" / INDEX_DIR_NAME


def index_path(data_dir: Path) -> Path:
    return index_dir(data_dir) / INDEX_FILENAME


def _lock_path(data_dir: Path) -> Path:
    return Path(data_dir) / "fde" / ".fde.lock"


def is_auto_refresh_enabled() -> bool:
    return str(os.environ.get(AUTO_REFRESH_ENV, "")).strip().lower() in _TRUTHY_FLAGS


def _is_list_projection_dir(rel_posix: str) -> bool:
    """剪枝判断目录是否需要深入遍历（跳过高频不影响列表投影的子树，避免无谓 syscall）。"""
    parts = rel_posix.split("/")
    if len(parts) < 2:
        return True
    sub_parts = parts[1:]
    if sub_parts[0] in _FINGERPRINT_SKIP_FIRST_SUBDIRS:
        return False
    sub_dir = "/".join(sub_parts) + "/"
    for prefix in _FINGERPRINT_SKIP_NESTED_PREFIXES:
        if sub_dir.startswith(prefix):
            return False
    return True


def _collect_fingerprint_files_scandir(eng_root: Path) -> list[tuple[str, str]]:
    """剪枝版 `os.scandir` 目录遍历（绝不进入 ac-runs/context-ledger 等跳过子树，与 Rust 100% 同构）。"""
    out: list[tuple[str, str]] = []
    stack: list[tuple[str, str]] = [("", str(eng_root))]
    while stack:
        rel_prefix, cur_dir = stack.pop()
        try:
            with os.scandir(cur_dir) as it:
                for entry in it:
                    name = entry.name
                    rel = f"{rel_prefix}/{name}" if rel_prefix else name
                    try:
                        if entry.is_dir(follow_symlinks=True):
                            if _is_list_projection_dir(rel):
                                stack.append((rel, entry.path))
                        elif entry.is_file(follow_symlinks=True):
                            name_low = name.lower()
                            if any(name_low.endswith(suf) for suf in _SKIP_SUFFIXES):
                                continue
                            if not _is_list_projection_rel(rel):
                                continue
                            out.append((rel, entry.path))
                    except OSError as exc:
                        _ = exc
        except OSError as exc:
            _ = exc
    out.sort(key=lambda item: item[0])
    return out


def compute_source_fingerprint(data_dir: Path, *, prefer_rust: bool = True) -> str:
    """计算 `<data_dir>/fde/engagements/` 文件真源的确定性 SHA-256 指纹（只读；优先 Rust 多核，剪枝 scandir 回退）。"""
    eng_root = Path(data_dir) / "fde" / "engagements"
    if not eng_root.is_dir():
        return hashlib.sha256(b"empty-engagements-v1").hexdigest()

    if prefer_rust:
        from . import edge_bridge as fde_edge

        ru_fp = fde_edge.hash_fingerprint_fast(
            eng_root,
            max_content_bytes=_CONTENT_HASH_MAX_BYTES,
            prefer_rust=True,
        )
        if ru_fp:
            return ru_fp

    hasher = hashlib.sha256()
    hasher.update(b"bandi-fde-engagements-fp-v1\n")
    files = _collect_fingerprint_files_scandir(eng_root)

    for rel, full_path in files:
        try:
            st = os.stat(full_path)
        except OSError:
            continue
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(f"{st.st_size}:".encode("ascii"))
        if st.st_size <= _CONTENT_HASH_MAX_BYTES:
            try:
                with open(full_path, "rb") as fh:
                    content_sha = hashlib.sha256(fh.read()).hexdigest()
                hasher.update(content_sha.encode("ascii"))
            except OSError:
                hasher.update(f"mtime:{st.st_mtime_ns}".encode("ascii"))
        else:
            hasher.update(f"mtime:{st.st_mtime_ns}".encode("ascii"))
        hasher.update(b"\n")
    return hasher.hexdigest()


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    resolved = Path(db_path).resolve()
    uri = f"file:{resolved.as_posix()}?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=2.0)


def _read_meta(conn: sqlite3.Connection) -> dict[str, str]:
    cur = conn.execute(
        "SELECT key, value FROM index_meta WHERE key IN (?, ?, ?, ?)",
        ("schema_version", "source_fingerprint", "rebuilt_at", "engagement_count"),
    )
    return {str(k): str(v) for k, v in cur.fetchall()}


def rebuild_index(data_dir: Path) -> dict[str, Any]:
    """从文件系统真源原子全量重建可丢弃 SQLite 只读索引投影。"""
    from . import api as fde_api

    root = Path(data_dir)
    target = index_path(root)
    with process_file_lock(_lock_path(root)):
        fp = compute_source_fingerprint(root)
        items = fde_api._list_engagements_from_files(root)
        rebuilt_at = _now_iso()
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_name(f"{INDEX_FILENAME}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(str(tmp_path), timeout=5.0)
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute(
                """
                CREATE TABLE index_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE engagements_index (
                    engagement_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    customer TEXT NOT NULL,
                    title TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    data_level TEXT NOT NULL,
                    packet_status TEXT NOT NULL,
                    next_action TEXT NOT NULL,
                    ac_total INTEGER NOT NULL,
                    ac_covered INTEGER NOT NULL,
                    release_ready INTEGER NOT NULL,
                    operate_ready INTEGER NOT NULL,
                    client_approved INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX idx_eng_tenant ON engagements_index(tenant_id)")
            conn.execute("CREATE INDEX idx_eng_stage ON engagements_index(stage)")
            conn.execute("CREATE INDEX idx_eng_level ON engagements_index(data_level)")
            conn.execute("CREATE INDEX idx_eng_customer ON engagements_index(customer)")

            rows: list[tuple[Any, ...]] = []
            for item in items:
                dg = item.get("delivery_gates") if isinstance(item.get("delivery_gates"), dict) else {}
                rows.append(
                    (
                        str(item.get("engagement_id") or ""),
                        str(item.get("tenant_id") or ""),
                        str(item.get("customer") or ""),
                        str(item.get("title") or ""),
                        str(item.get("stage") or ""),
                        str(item.get("data_level") or "L3"),
                        str(item.get("packet_status") or "missing"),
                        str(item.get("next_action") or ""),
                        int(item.get("ac_total") or 0),
                        int(item.get("ac_covered") or 0),
                        1 if dg.get("release_ready") else 0,
                        1 if dg.get("operate_ready") else 0,
                        1 if dg.get("client_approved") else 0,
                        json.dumps(item, ensure_ascii=False, sort_keys=True),
                    )
                )

            conn.executemany(
                """
                INSERT INTO engagements_index (
                    engagement_id, tenant_id, customer, title, stage, data_level,
                    packet_status, next_action, ac_total, ac_covered,
                    release_ready, operate_ready, client_approved, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            conn.executemany(
                "INSERT INTO index_meta (key, value) VALUES (?, ?)",
                [
                    ("schema_version", str(SCHEMA_VERSION)),
                    ("source_fingerprint", fp),
                    ("rebuilt_at", rebuilt_at),
                    ("engagement_count", str(len(rows))),
                ],
            )
            conn.commit()
            conn.close()
            conn = None
            os.replace(tmp_path, target)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    return {
        "index_file": str(target),
        "schema_version": SCHEMA_VERSION,
        "source_fingerprint": fp,
        "engagement_count": len(items),
        "rebuilt_at": rebuilt_at,
        "disposable": True,
    }


def query_engagements_index(
    data_dir: Path,
    *,
    tenant_id: str = "",
    stage: str = "",
    data_level: str = "",
    customer: str = "",
    q: str = "",
    limit: int | None = None,
    offset: int = 0,
) -> list[dict[str, Any]] | None:
    """只读查询可丢弃 SQLite 索引；缺失/过期/损坏时无副作用返回 None。"""
    root = Path(data_dir)
    db_path = index_path(root)
    if not db_path.is_file():
        return None

    live_fp = compute_source_fingerprint(root)
    conn: sqlite3.Connection | None = None
    try:
        conn = _open_readonly(db_path)
        meta = _read_meta(conn)
        if meta.get("schema_version") != str(SCHEMA_VERSION):
            return None
        if meta.get("source_fingerprint") != live_fp:
            return None

        clauses: list[str] = []
        params: list[Any] = []
        if tenant_id.strip():
            clauses.append("tenant_id = ?")
            params.append(tenant_id.strip())
        if stage.strip():
            clauses.append("stage = ?")
            params.append(stage.strip())
        if data_level.strip():
            clauses.append("data_level = ?")
            params.append(data_level.strip().upper())
        if customer.strip():
            clauses.append("customer = ?")
            params.append(customer.strip())
        if q.strip():
            needle = f"%{q.strip()}%"
            clauses.append("(engagement_id LIKE ? OR customer LIKE ? OR title LIKE ? OR tenant_id LIKE ?)")
            params.extend([needle, needle, needle, needle])

        sql = "SELECT payload_json FROM engagements_index"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY engagement_id ASC"
        if limit is not None:
            safe_limit = max(0, int(limit))
            safe_offset = max(0, int(offset))
            sql += " LIMIT ? OFFSET ?"
            params.extend([safe_limit, safe_offset])

        cur = conn.execute(sql, params)
        out: list[dict[str, Any]] = []
        for (raw_json,) in cur.fetchall():
            parsed = json.loads(raw_json)
            if not isinstance(parsed, dict):
                return None
            out.append(parsed)
        return out
    except (sqlite3.Error, OSError, ValueError):
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass


def index_status(data_dir: Path) -> dict[str, Any]:
    """只读返回可丢弃 SQLite 索引的当前健康与新鲜度状态（零写盘）。"""
    root = Path(data_dir)
    db_path = index_path(root)
    live_fp = compute_source_fingerprint(root)
    if not db_path.is_file():
        return {
            "exists": False,
            "fresh": False,
            "corrupt": False,
            "disposable": True,
            "schema_version": SCHEMA_VERSION,
            "stored_schema_version": None,
            "source_fingerprint": live_fp,
            "stored_fingerprint": "",
            "engagement_count": 0,
            "rebuilt_at": "",
            "size_bytes": 0,
            "auto_refresh": is_auto_refresh_enabled(),
        }

    size_bytes = 0
    try:
        size_bytes = int(db_path.stat().st_size)
    except OSError:
        size_bytes = 0

    conn: sqlite3.Connection | None = None
    try:
        conn = _open_readonly(db_path)
        meta = _read_meta(conn)
        stored_ver = meta.get("schema_version", "")
        stored_fp = meta.get("source_fingerprint", "")
        rebuilt_at = meta.get("rebuilt_at", "")
        try:
            cnt = int(meta.get("engagement_count") or 0)
        except ValueError:
            cnt = 0
        fresh = stored_ver == str(SCHEMA_VERSION) and stored_fp == live_fp
        return {
            "exists": True,
            "fresh": fresh,
            "corrupt": False,
            "disposable": True,
            "schema_version": SCHEMA_VERSION,
            "stored_schema_version": stored_ver,
            "source_fingerprint": live_fp,
            "stored_fingerprint": stored_fp,
            "engagement_count": cnt,
            "rebuilt_at": rebuilt_at,
            "size_bytes": size_bytes,
            "auto_refresh": is_auto_refresh_enabled(),
        }
    except (sqlite3.Error, OSError, ValueError):
        return {
            "exists": True,
            "fresh": False,
            "corrupt": True,
            "disposable": True,
            "schema_version": SCHEMA_VERSION,
            "stored_schema_version": None,
            "source_fingerprint": live_fp,
            "stored_fingerprint": "",
            "engagement_count": 0,
            "rebuilt_at": "",
            "size_bytes": size_bytes,
            "auto_refresh": is_auto_refresh_enabled(),
        }
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass


def drop_index(data_dir: Path) -> dict[str, Any]:
    """丢弃可重建 SQLite 索引文件（不影响任何文件真源）。"""
    root = Path(data_dir)
    db_path = index_path(root)
    with process_file_lock(_lock_path(root)):
        existed = db_path.is_file()
        dropped = False
        if existed:
            db_path.unlink()
            dropped = True
    return {"existed": existed, "dropped": dropped, "disposable": True}


def verify_index_parity(data_dir: Path) -> dict[str, Any]:
    """逐字段核对 SQLite 索引投影与文件真源直读结果的一致性（只读）。"""
    from . import api as fde_api

    root = Path(data_dir)
    file_rows = fde_api._list_engagements_from_files(root)
    idx_rows = query_engagements_index(root)
    status = index_status(root)
    if idx_rows is None:
        return {
            "parity_ok": False,
            "index_hit": False,
            "fresh": bool(status["fresh"]),
            "corrupt": bool(status["corrupt"]),
            "file_count": len(file_rows),
            "index_count": 0,
            "diff_ids": [str(r.get("engagement_id") or "") for r in file_rows],
            "source_fingerprint": status["source_fingerprint"],
        }

    file_map = {str(r.get("engagement_id") or ""): r for r in file_rows}
    idx_map = {str(r.get("engagement_id") or ""): r for r in idx_rows}
    diff_ids: list[str] = []
    for eid in sorted(set(file_map.keys()) | set(idx_map.keys())):
        if file_map.get(eid) != idx_map.get(eid):
            diff_ids.append(eid)

    return {
        "parity_ok": len(diff_ids) == 0,
        "index_hit": True,
        "fresh": bool(status["fresh"]),
        "corrupt": False,
        "file_count": len(file_rows),
        "index_count": len(idx_rows),
        "diff_ids": diff_ids,
        "source_fingerprint": status["source_fingerprint"],
    }


def _item_to_row(item: dict[str, Any]) -> tuple[Any, ...]:
    dg = item.get("delivery_gates") if isinstance(item.get("delivery_gates"), dict) else {}
    return (
        str(item.get("engagement_id") or ""),
        str(item.get("tenant_id") or ""),
        str(item.get("customer") or ""),
        str(item.get("title") or ""),
        str(item.get("stage") or ""),
        str(item.get("data_level") or "L3"),
        str(item.get("packet_status") or "missing"),
        str(item.get("next_action") or ""),
        int(item.get("ac_total") or 0),
        int(item.get("ac_covered") or 0),
        1 if dg.get("release_ready") else 0,
        1 if dg.get("operate_ready") else 0,
        1 if dg.get("client_approved") else 0,
        json.dumps(item, ensure_ascii=False, sort_keys=True),
    )


def upsert_engagement_index(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """O(1) 单项目增量刷新可丢弃 SQLite 索引（若索引不存在或损坏则自动回退全量 rebuild_index）。"""
    from . import api as fde_api
    from . import store as fde_store

    root = Path(data_dir)
    target = index_path(root)
    if not target.is_file():
        return rebuild_index(root)

    with process_file_lock(_lock_path(root)):
        if not target.is_file():
            return rebuild_index(root)
        eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
        folder = fde_store.engagement_dir(root, eid)
        item = fde_api._build_engagement_list_item(root, folder) if folder.is_dir() else None
        fp = compute_source_fingerprint(root)
        rebuilt_at = _now_iso()
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(str(target), timeout=5.0)
            meta = _read_meta(conn)
            if meta.get("schema_version") != str(SCHEMA_VERSION):
                conn.close()
                conn = None
                return rebuild_index(root)
            if item is None:
                conn.execute("DELETE FROM engagements_index WHERE engagement_id = ?", (eid,))
            else:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO engagements_index (
                        engagement_id, tenant_id, customer, title, stage, data_level,
                        packet_status, next_action, ac_total, ac_covered,
                        release_ready, operate_ready, client_approved, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    _item_to_row(item),
                )
            cnt_row = conn.execute("SELECT COUNT(1) FROM engagements_index").fetchone()
            cnt = int(cnt_row[0]) if cnt_row and cnt_row[0] is not None else 0
            conn.executemany(
                "INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)",
                [
                    ("schema_version", str(SCHEMA_VERSION)),
                    ("source_fingerprint", fp),
                    ("rebuilt_at", rebuilt_at),
                    ("engagement_count", str(cnt)),
                ],
            )
            conn.commit()
            return {
                "index_file": str(target),
                "schema_version": SCHEMA_VERSION,
                "source_fingerprint": fp,
                "engagement_count": cnt,
                "rebuilt_at": rebuilt_at,
                "incremental": True,
                "engagement_id": eid,
                "disposable": True,
            }
        except (sqlite3.Error, OSError, ValueError):
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
                conn = None
            return rebuild_index(root)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass


def maybe_refresh_index_after_write(data_dir: Path, *, engagement_id: str = "") -> None:
    """写路径可选钩子：启用 BANDI_FDE_INDEX_AUTO_REFRESH=1 时优先 O(1) 增量更新单行，失败不阻断真源写入。"""
    if not is_auto_refresh_enabled():
        return
    try:
        if engagement_id and index_path(Path(data_dir)).is_file():
            upsert_engagement_index(Path(data_dir), engagement_id)
        else:
            rebuild_index(Path(data_dir))
    except Exception:  # noqa: BLE001 - 派生索引刷新失败绝不掩盖已落盘的文件真源
        pass


__all__ = [
    "AUTO_REFRESH_ENV",
    "INDEX_DIR_NAME",
    "INDEX_FILENAME",
    "IndexCacheError",
    "SCHEMA_VERSION",
    "compute_source_fingerprint",
    "drop_index",
    "index_dir",
    "index_path",
    "index_status",
    "is_auto_refresh_enabled",
    "maybe_refresh_index_after_write",
    "query_engagements_index",
    "rebuild_index",
    "upsert_engagement_index",
    "verify_index_parity",
]
