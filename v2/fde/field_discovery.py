"""Day-1 多源混合现场摸底 Autopilot（v4.1.0 Wave 3 · 代码+SOP冲突+脏数据+只读SQLite+防投毒）。

安全与人机红线（严格 fail-closed，绝不违反 R3）：
1. **绝对只读目标工作区**：永不写入、修改或删除客户目录任何文件；SQLite 强制 `mode=ro` 只读 URI +
   `PRAGMA query_only = ON`，仅提取表结构与行数统计，绝不读取或回显明细行数据；
2. **统一敏感黑名单 + 软链/Junction 逃逸阻断**：复用 `repo_intake` / `local_readonly_tools` 屏蔽目录
   与密钥文件规则（`.git`/`.env*`/`*.key`/`*.pem`/`.docker`/`*.tfvars` 等），逐级拒绝 POSIX 软链与
   Windows NTFS Junction，且逐文件验证 `resolve().is_relative_to(root)`；
3. **零明文 PII / 密钥泄露**：CSV / JSONL / SQLite 摸底仅输出脱敏统计计数与敏感类别名，绝不回显原始值；
4. **Human-in-the-Loop**：`apply=False` 纯预览零落盘；`apply=True` 仅增量写入 `context-ledger.json`
   与 `data-opportunity-map.json`，**绝不自动创建或锁定 ARD，绝不自动晋升 Evidence**。
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, Mapping
import urllib.parse

from . import (
    context_ledger,
    data_opportunity,
    edge_bridge,
    local_readonly_tools,
    repo_intake,
    security_primitives,
    store,
)
from .fs_lock import process_file_lock

MAX_DISCOVERY_FILES = 5000
MAX_CSV_FILES = 12
MAX_JSONL_FILES = 12
MAX_SQLITE_FILES = 6
MAX_CODE_INJ_FILES = 40
MAX_DATA_FILE_BYTES = 32 * 1024 * 1024
MAX_SQLITE_FILE_BYTES = 64 * 1024 * 1024
MAX_JSONL_LINES = 5000
MAX_JSONL_LINE_CHARS = 256 * 1024
MAX_CODE_FILE_BYTES = 512 * 1024

_CODE_INJ_EXTS: frozenset[str] = frozenset({".py", ".ts", ".tsx", ".js", ".jsx", ".rs", ".go"})
_SQLITE_EXTS: frozenset[str] = frozenset({".sqlite", ".sqlite3", ".db"})
_SAFE_SQL_IDENT_RE = re.compile(r"^[A-Za-z0-9_\u4e00-\u9fff.\- ]{1,128}$")
_SAFE_COL_HEADER_RE = re.compile(r"^[A-Za-z_\u4e00-\u9fff][A-Za-z0-9_.\-\u4e00-\u9fff]{0,47}$")
_SECRET_DB_EXTRA_RE = re.compile(r"(?:token|session|auth|oauth|jwt|cred|secret|passwd|password|private|key)", re.IGNORECASE)
_PII_COL_HINT_RE = re.compile(
    r"(?:phone|mobile|tel|email|mail|id_card|idcard|ssn|passport|password|passwd|secret|token|salary|patient|address|bank|card_no|身份证|手机|电话|邮箱|姓名|密码)",
    re.IGNORECASE,
)


class FieldDiscoveryError(ValueError):
    """Day-1 多源混合现场摸底校验或安全边界错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    is_junc = getattr(os.path, "isjunction", None)
    if callable(is_junc):
        try:
            if is_junc(path):
                return True
        except OSError:
            return True
    return False


def _is_secret_named_db(path: Path, rel_posix: str = "") -> bool:
    """即使允许扫描 SQLite 表结构，仍拦截敏感目录或名字含 secret/password/credential/token/.env 的敏感库文件。"""
    low = path.name.lower()
    if low == ".env" or low.startswith(".env."):
        return True
    if low in local_readonly_tools._SENSITIVE_EXACT_NAMES:
        return True
    if local_readonly_tools._SENSITIVE_NAME_RE.search(path.name) or _SECRET_DB_EXTRA_RE.search(path.name):
        return True
    if rel_posix:
        parts = [p for p in Path(rel_posix).parts if p not in ("", ".")]
        for seg in parts[:-1]:
            if repo_intake._is_blocked_dir(seg):
                return True
    return False


def _sanitize_column_names(raw_cols: list[Any], *, max_cols: int = 32, anonymize_whole_row_on_hit: bool = True) -> tuple[list[str], bool]:
    """对 CSV/JSONL 列名做严格白名单脱敏：若首行任一单元格命中 PII/密钥或疑似无表头数据行，整行匿名化为 col_1..col_N。"""
    sliced = raw_cols[:max_cols]
    sanitized: list[str] = []
    redacted_any = False
    for idx, raw in enumerate(sliced):
        text = str(raw or "").strip()
        if not text:
            sanitized.append(f"col_{idx + 1}")
            continue
        if security_primitives.scan_string_for_pii_or_secret(text) or not _SAFE_COL_HEADER_RE.match(text):
            sanitized.append(f"col_{idx + 1}")
            redacted_any = True
        else:
            sanitized.append(text[:48])
    if redacted_any and anonymize_whole_row_on_hit:
        return [f"col_{i + 1}" for i in range(len(sliced))], True
    return sanitized, redacted_any


def _sha256_file_bounded(path: Path, *, max_bytes: int = MAX_DATA_FILE_BYTES) -> str:
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        while total < max_bytes:
            chunk = fh.read(min(65536, max_bytes - total))
            if not chunk:
                break
            h.update(chunk)
            total += len(chunk)
    return h.hexdigest()


def _profile_csv_file(fpath: Path, rel_posix: str) -> dict[str, Any]:
    """借助 Rust `bandi-edge` 流式预检 CSV 列画像、空值、首列重复与全文件 PII 类别计数（绝不回显原始值）。"""
    try:
        file_sha = _sha256_file_bounded(fpath)
    except OSError as exc:
        return {
            "kind": "csv",
            "rel_path": rel_posix,
            "sha256": "",
            "engine": "error_isolated",
            "rows_scanned": 0,
            "sampled_only": False,
            "columns_count": 0,
            "column_names": [],
            "empty_cell_count": 0,
            "duplicate_first_col_count": 0,
            "pii_counts_by_kind": {},
            "has_pii": False,
            "quality_score": 1,
            "issues": [f"读取 CSV 文件失败（单文件隔离，不中断摸底）：{type(exc).__name__}"],
        }

    # 无论 CSV 是否含表头或为空，先执行全文件（含第 1 行）PII/密钥扫描，杜绝无表头首行漏扫
    pii_counts_merged: dict[str, int] = {}
    try:
        full_pii = edge_bridge.scan_pii_fast(fpath, max_files=1)
        for k, v in (full_pii.get("counts_by_kind") or {}).items():
            if int(v or 0) > 0 and str(k) != "abs_path":
                pii_counts_merged[str(k)] = max(pii_counts_merged.get(str(k), 0), int(v))
    except (OSError, ValueError):
        pass

    try:
        csv_res = edge_bridge.scan_csv_fast(fpath, max_rows=50_000)
    except (ValueError, csv.Error, OSError, UnicodeError) as exc:
        issues_err = [f"CSV 结构预检降级（单文件隔离，不中断摸底）：{type(exc).__name__}"]
        if pii_counts_merged:
            pii_desc = ", ".join(f"{k}={v}" for k, v in sorted(pii_counts_merged.items()))
            issues_err.append(f"检出敏感 PII/凭据字段（零明文外泄）：{pii_desc}")
        return {
            "kind": "csv",
            "rel_path": rel_posix,
            "sha256": file_sha,
            "engine": "error_isolated",
            "rows_scanned": 0,
            "sampled_only": False,
            "columns_count": 0,
            "column_names": [],
            "empty_cell_count": 0,
            "duplicate_first_col_count": 0,
            "pii_counts_by_kind": pii_counts_merged,
            "has_pii": bool(pii_counts_merged),
            "quality_score": 1,
            "issues": issues_err,
        }

    for k, v in (csv_res.get("pii_counts_by_kind") or {}).items():
        if int(v or 0) > 0 and str(k) != "abs_path":
            pii_counts_merged[str(k)] = max(pii_counts_merged.get(str(k), 0), int(v))

    counts_by_kind = dict(sorted(pii_counts_merged.items()))
    rows_scanned = int(csv_res.get("rows_scanned") or 0)
    raw_columns = list(csv_res.get("columns") or [])
    safe_columns, header_redacted = _sanitize_column_names(raw_columns)
    null_counts_map = csv_res.get("null_counts")
    if isinstance(null_counts_map, Mapping):
        empty_cells = sum(int(v or 0) for v in null_counts_map.values())
    else:
        empty_cells = int(csv_res.get("total_empty_cells") or csv_res.get("empty_cell_count") or 0)
    dup_first = int(csv_res.get("duplicate_first_col_count") or csv_res.get("duplicate_key_rows") or 0)
    if empty_cells == 0 and isinstance(csv_res.get("column_stats"), list):
        empty_cells = sum(int(c.get("empty_count") or 0) for c in csv_res["column_stats"] if isinstance(c, Mapping))

    issues: list[str] = []
    score = 5
    if header_redacted:
        issues.append("首行包含非标识符或疑似明文 PII/数据值（已自动匿名化为 col_N，零明文回显）")
        score -= 1
    if counts_by_kind:
        pii_desc = ", ".join(f"{k}={v}" for k, v in sorted(counts_by_kind.items()))
        issues.append(f"检出敏感 PII/凭据字段（仅计类别与条数，零明文外泄）：{pii_desc}")
        score -= 2
    if dup_first > 0:
        issues.append(f"首列主键存在 {dup_first} 行重复记录")
        score -= 1
    if empty_cells > 0:
        issues.append(f"存在 {empty_cells} 个空值单元格")
        score -= 1
    if rows_scanned == 0:
        issues.append("CSV 数据行为空（仅首行或空文件）")
        score -= 1

    return {
        "kind": "csv",
        "rel_path": rel_posix,
        "sha256": file_sha,
        "engine": str(csv_res.get("engine") or "python_fallback"),
        "rows_scanned": rows_scanned,
        "sampled_only": bool(csv_res.get("sampled_only", False)),
        "columns_count": len(safe_columns) if safe_columns else int(csv_res.get("column_count") or 0),
        "column_names": safe_columns,
        "empty_cell_count": empty_cells,
        "duplicate_first_col_count": dup_first,
        "pii_counts_by_kind": counts_by_kind,
        "has_pii": bool(counts_by_kind),
        "quality_score": max(1, min(5, score)),
        "issues": issues,
    }


def _profile_jsonl_file(fpath: Path, rel_posix: str) -> dict[str, Any]:
    """流式体检 JSONL 坏行率、脱敏顶层键分布与 PII 类别计数（单文件异常隔离，零原值输出）。"""
    valid_lines = 0
    malformed_lines = 0
    malformed_line_numbers: list[int] = []
    key_counts: dict[str, int] = {}
    sampled_only = False
    read_error = ""

    try:
        file_sha = _sha256_file_bounded(fpath)
        with fpath.open("r", encoding="utf-8", errors="replace") as fh:
            for lineno, raw_line in enumerate(fh, start=1):
                if lineno > MAX_JSONL_LINES:
                    sampled_only = True
                    break
                if len(raw_line) > MAX_JSONL_LINE_CHARS:
                    malformed_lines += 1
                    if len(malformed_line_numbers) < 10:
                        malformed_line_numbers.append(lineno)
                    continue
                stripped = raw_line.strip()
                if not stripped:
                    continue
                try:
                    obj = json.loads(stripped)
                except (ValueError, RecursionError):
                    malformed_lines += 1
                    if len(malformed_line_numbers) < 10:
                        malformed_line_numbers.append(lineno)
                    continue
                valid_lines += 1
                if isinstance(obj, dict):
                    for k in list(obj.keys())[:32]:
                        sk = str(k)[:64]
                        key_counts[sk] = key_counts.get(sk, 0) + 1
    except (OSError, UnicodeError) as exc:
        file_sha = ""
        read_error = f"读取 JSONL 文件失败（单文件隔离）：{type(exc).__name__}"

    counts_by_kind: dict[str, int] = {}
    engine_name = "python_fallback"
    try:
        pii_res = edge_bridge.scan_pii_fast(fpath, max_files=1)
        engine_name = str(pii_res.get("engine") or "python_fallback")
        counts_by_kind = {
            str(k): int(v)
            for k, v in (pii_res.get("counts_by_kind") or {}).items()
            if int(v or 0) > 0 and str(k) != "abs_path"
        }
    except (OSError, ValueError):
        pass

    issues: list[str] = []
    score = 5
    if read_error:
        issues.append(read_error)
        score = 1
    if malformed_lines > 0:
        issues.append(
            f"存在 {malformed_lines} 行畸形或超限 JSON（样本行号：{', '.join(str(n) for n in malformed_line_numbers[:5])}）"
        )
        score -= 2
    if counts_by_kind:
        pii_desc = ", ".join(f"{k}={v}" for k, v in sorted(counts_by_kind.items()))
        issues.append(f"检出敏感 PII/凭据模式（仅计类别，零明文外泄）：{pii_desc}")
        score -= 2

    raw_top_keys = [k for k, _v in sorted(key_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:24]]
    safe_keys, _red = _sanitize_column_names(raw_top_keys, max_cols=24)
    return {
        "kind": "jsonl",
        "rel_path": rel_posix,
        "sha256": file_sha,
        "engine": engine_name,
        "rows_scanned": valid_lines + malformed_lines,
        "valid_lines": valid_lines,
        "malformed_lines": malformed_lines,
        "malformed_line_numbers": malformed_line_numbers,
        "sampled_only": sampled_only,
        "columns_count": len(safe_keys),
        "column_names": safe_keys,
        "pii_counts_by_kind": counts_by_kind,
        "has_pii": bool(counts_by_kind),
        "quality_score": max(1, min(5, score)),
        "issues": issues,
    }


def _inspect_sqlite_schema_readonly(fpath: Path, rel_posix: str) -> dict[str, Any]:
    """绝对只读无痕 URI（mode=ro&immutable=1）打开 SQLite 并仅提取表结构、行数与疑似 PII 列名，绝不写 WAL/SHM 也不读明细行。"""
    resolved = fpath.resolve()
    posix_path = resolved.as_posix()
    encoded_path = urllib.parse.quote(posix_path, safe="/:")
    uri = f"file:{encoded_path}?mode=ro&immutable=1"
    tables_out: list[dict[str, Any]] = []
    pii_column_hits: list[str] = []
    total_rows = 0
    error_note = ""

    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
        cur = conn.cursor()
        cur.execute("PRAGMA query_only = ON")
        raw_tables = cur.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        for row in raw_tables[:256]:
            tname = str(row[0] or "")
            if not tname or not _SAFE_SQL_IDENT_RE.match(tname):
                continue
            escaped_ident = '"' + tname.replace('"', '""') + '"'
            col_rows = cur.execute("PRAGMA table_info(" + escaped_ident + ")").fetchall()
            cols: list[dict[str, Any]] = []
            for cr in col_rows[:64]:
                cname = str(cr[1] or "")
                ctype = str(cr[2] or "")
                cols.append({"name": cname[:64], "type": ctype[:32], "notnull": bool(cr[3])})
                if _PII_COL_HINT_RE.search(cname):
                    pii_column_hits.append(f"{tname}.{cname}")
            cnt_sql = "SELECT COUNT(1) FROM " + escaped_ident
            cnt_row = cur.execute(cnt_sql).fetchone()
            row_count = int(cnt_row[0]) if cnt_row and cnt_row[0] is not None else 0
            total_rows += row_count
            tables_out.append(
                {
                    "table": tname,
                    "row_count": row_count,
                    "column_count": len(cols),
                    "columns": cols,
                }
            )
    except sqlite3.Error as exc:
        error_note = f"只读读取 SQLite 结构失败：{type(exc).__name__}"
    finally:
        if conn is not None:
            conn.close()

    issues: list[str] = []
    score = 5
    if error_note:
        issues.append(error_note)
        score = 2
    if pii_column_hits:
        issues.append(f"检测到疑似敏感 PII 列名（零行数据读取）：{', '.join(pii_column_hits[:10])}")
        score = min(score, 3)

    file_size = 0
    try:
        file_size = int(resolved.stat().st_size)
    except OSError:
        file_size = 0
    if file_size <= 4 * 1024 * 1024:
        db_sha = _sha256_file_bounded(fpath, max_bytes=MAX_SQLITE_FILE_BYTES)
    else:
        # B-005：GB 级生产 SQLite 仅做只读元数据扫描，跳过整文件 SHA-256 读盘，改为文件头 64 KiB + 体积 + 结构指纹
        h = hashlib.sha256()
        try:
            with resolved.open("rb") as fh:
                h.update(fh.read(65536))
        except OSError:
            pass
        h.update(str(file_size).encode("ascii"))
        h.update(json.dumps(tables_out, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        db_sha = h.hexdigest()

    return {
        "kind": "sqlite_schema",
        "rel_path": rel_posix,
        "sha256": db_sha,
        "file_size_bytes": file_size,
        "read_only": True,
        "row_values_read": False,
        "table_count": len(tables_out),
        "total_rows": total_rows,
        "tables": tables_out,
        "pii_column_hints": pii_column_hits[:20],
        "has_pii": bool(pii_column_hits),
        "quality_score": max(1, min(5, score)),
        "issues": issues,
    }


def _collect_auxiliary_assets(
    root: Path,
    *,
    include_sqlite_schema: bool,
    max_csv_files: int,
    max_sqlite_files: int,
    max_visits: int = 20_000,
) -> tuple[list[tuple[Path, str]], list[tuple[Path, str]], list[tuple[Path, str]], list[tuple[Path, str]], int, int]:
    """在统一安全边界与访问上限内收集候选 CSV、JSONL、只读 SQLite 与代码防注入样本文件。"""
    csv_files: list[tuple[Path, str]] = []
    jsonl_files: list[tuple[Path, str]] = []
    sqlite_files: list[tuple[Path, str]] = []
    code_files: list[tuple[Path, str]] = []
    skipped_sensitive = 0
    skipped_symlinks = 0
    visited = 0

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        if visited >= max_visits:
            break
        cur = Path(dirpath)
        if _is_reparse_or_symlink(cur):
            skipped_symlinks += 1
            dirnames[:] = []
            continue
        try:
            if not cur.resolve().is_relative_to(root):
                skipped_symlinks += 1
                dirnames[:] = []
                continue
        except OSError:
            skipped_symlinks += 1
            dirnames[:] = []
            continue

        kept: list[str] = []
        for d in sorted(dirnames):
            cand = cur / d
            if repo_intake._is_blocked_dir(d):
                skipped_sensitive += 1
                continue
            if _is_reparse_or_symlink(cand):
                skipped_symlinks += 1
                continue
            try:
                if not cand.resolve().is_relative_to(root):
                    skipped_symlinks += 1
                    continue
            except OSError:
                skipped_symlinks += 1
                continue
            kept.append(d)
        dirnames[:] = kept

        for fname in sorted(filenames):
            if visited >= max_visits:
                break
            visited += 1
            fpath = cur / fname
            if _is_reparse_or_symlink(fpath):
                skipped_symlinks += 1
                continue
            try:
                resolved = fpath.resolve()
                if not resolved.is_relative_to(root):
                    skipped_symlinks += 1
                    continue
                rel_posix = resolved.relative_to(root).as_posix()
            except OSError:
                skipped_symlinks += 1
                continue

            suffix = resolved.suffix.lower()
            if suffix in _SQLITE_EXTS:
                if not include_sqlite_schema:
                    continue
                if _is_secret_named_db(resolved, rel_posix):
                    skipped_sensitive += 1
                    continue
                try:
                    if resolved.stat().st_size <= MAX_SQLITE_FILE_BYTES and len(sqlite_files) < max_sqlite_files:
                        sqlite_files.append((resolved, rel_posix))
                except OSError:
                    continue
                continue

            if repo_intake._is_sensitive_file(fpath) or repo_intake._is_sensitive_file(resolved) or repo_intake._is_sensitive_relpath(rel_posix):
                skipped_sensitive += 1
                continue

            try:
                st_size = resolved.stat().st_size
            except OSError:
                continue

            if suffix == ".csv" and st_size <= MAX_DATA_FILE_BYTES and len(csv_files) < max_csv_files:
                csv_files.append((resolved, rel_posix))
            elif suffix == ".jsonl" and st_size <= MAX_DATA_FILE_BYTES and len(jsonl_files) < MAX_JSONL_FILES:
                jsonl_files.append((resolved, rel_posix))
            elif suffix in _CODE_INJ_EXTS and st_size <= MAX_CODE_FILE_BYTES and len(code_files) < MAX_CODE_INJ_FILES:
                code_files.append((resolved, rel_posix))

    return csv_files, jsonl_files, sqlite_files, code_files, skipped_sensitive, skipped_symlinks


def _build_safe_source_id(prefix: str, rel_posix: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", rel_posix).strip(".-")
    digest = hashlib.sha256(rel_posix.encode("utf-8")).hexdigest()[:8]
    raw = f"{prefix}-{slug[:48]}-{digest}" if slug else f"{prefix}-{digest}"
    return raw[:120]


def _apply_discovery_to_engagement(
    data_dir: Path,
    eid: str,
    *,
    intake_res: Mapping[str, Any],
    sop_conflicts: list[dict[str, Any]],
    data_findings: list[dict[str, Any]],
    injection_alerts: list[dict[str, Any]],
    actor: str,
) -> dict[str, Any]:
    """增量同步至 Context Ledger 与 Data Opportunity Map（严格不自动锁定 ARD、不晋升 Evidence）。"""
    summary = {
        "raw_sources_added": 0,
        "assumptions_added": 0,
        "open_questions_added": 0,
        "system_interfaces_added": 0,
        "data_sources_merged": 0,
    }
    # 先前置校验既有 data-opportunity-map.json 健康度（损坏时立即 fail-closed，避免半落盘或静默覆盖）
    if data_findings:
        probe_map = data_opportunity.load_data_opportunity_map(data_dir, eid)
        if isinstance(probe_map, Mapping) and probe_map.get("status") == "corrupt":
            raise FieldDiscoveryError("corrupt", "既有 data-opportunity-map.json 已损坏，拒绝静默覆盖；请先修复或恢复备份")

    try:
        for src in list(intake_res.get("raw_sources_draft") or [])[:40]:
            r = context_ledger.add_raw_source(
                data_dir,
                eid,
                kind=str(src.get("kind") or "repo_doc"),
                title=str(src.get("title") or src.get("ref") or "doc"),
                ref=str(src.get("ref") or ""),
                sha256=str(src.get("sha256") or ""),
                bytes_size=int(src.get("bytes_size") or 0),
                excerpt=str(src.get("excerpt") or ""),
                actor=actor,
                dedupe=True,
            )
            if not r.get("idempotent"):
                summary["raw_sources_added"] += 1

        for ac in list(intake_res.get("ard_ac_drafts") or [])[:15]:
            r = context_ledger.add_assumption(
                data_dir,
                eid,
                statement=f"候选验收标准 {ac['ac_id']}（来自 {ac['source_ref']}）：{ac['statement']}",
                verification_plan=str(ac.get("verification") or ""),
                linked_ac_ids=[str(ac["ac_id"])],
                actor=actor,
                dedupe=True,
            )
            if not r.get("idempotent"):
                summary["assumptions_added"] += 1

        extra_questions: list[tuple[str, str]] = []
        seen_q_body: set[str] = set()
        for cf in sop_conflicts[:10]:
            body = str(cf["summary"])
            seen_q_body.add(body)
            extra_questions.append((f"[SOP口径冲突] {body}", "high"))
        for alert in injection_alerts[:10]:
            if alert.get("verdict") == "blocked_sanitized":
                extra_questions.append(
                    (f"[提示注入隔离预警] 文件 {alert['ref']} 命中高危提示注入模式，进入 AI 上下文前须人工复核或隔离", "high")
                )
        raw_qs = list(intake_res.get("open_questions_draft") or [])
        write_qs = [str(q) for q in raw_qs if str(q).startswith("[写接口待审]")]
        normal_qs = [str(q) for q in raw_qs if not str(q).startswith("[写接口待审]")]
        for qs in write_qs[:12]:
            extra_questions.append((qs, "high"))
        for qs in normal_qs[:12]:
            # 去重：repo_intake 已附带 [口径冲突] 前缀的冲突项不再二次入账
            if qs.startswith("[口径冲突] ") and qs[len("[口径冲突] ") :] in seen_q_body:
                continue
            extra_questions.append((qs, "normal"))

        for q_text, sev in extra_questions:
            r = context_ledger.add_open_question(
                data_dir,
                eid,
                question=q_text[:480],
                owner="client_dri",
                severity=sev,
                actor=actor,
                dedupe=True,
            )
            if not r.get("idempotent"):
                summary["open_questions_added"] += 1

        # 复用 repo_intake 统一分流器：写路由候选绝不误写为 read_only 接口，只读路由透传 contract_meta
        readonly_ifcs, _write_ifcs = repo_intake.filter_readonly_interface_candidates(
            list(intake_res.get("system_interface_candidates") or []),
            limit=25,
        )
        for ifc in readonly_ifcs:
            r = context_ledger.add_system_interface(
                data_dir,
                eid,
                system_name=str(ifc.get("system_name") or "workspace"),
                interface_ref=str(ifc.get("interface_ref") or ""),
                protocol=str(ifc.get("protocol") or "rest"),
                access_mode="read_only",
                notes=str(ifc.get("notes") or ""),
                contract_meta=repo_intake.build_readonly_interface_contract_meta(ifc),
                actor=actor,
                dedupe=True,
            )
            if not r.get("idempotent"):
                summary["system_interfaces_added"] += 1

        # 增量合并数据机会地图（加跨进程锁覆盖读-合并-写临界区，保留既有条目与既有 summary）
        if data_findings:
            dom_path = data_opportunity.data_opportunity_path(data_dir, eid)
            with process_file_lock(store._fde_lock_path(dom_path)):
                existing_map = data_opportunity.load_data_opportunity_map(data_dir, eid)
                if isinstance(existing_map, Mapping) and existing_map.get("status") == "corrupt":
                    raise FieldDiscoveryError("corrupt", "既有 data-opportunity-map.json 已损坏，拒绝静默覆盖")
                existing_sources = (
                    list(existing_map.get("sources") or [])
                    if isinstance(existing_map, Mapping)
                    else []
                )
                existing_summary = str((existing_map or {}).get("summary") or "").strip() if isinstance(existing_map, Mapping) else ""
                by_id: dict[str, dict[str, Any]] = {
                    str(s.get("source_id") or ""): dict(s)
                    for s in existing_sources
                    if isinstance(s, Mapping) and s.get("source_id")
                }
                added_cnt = 0
                for df in data_findings[:12]:
                    kind = str(df.get("kind") or "csv")
                    rel = str(df.get("rel_path") or "")
                    sid = _build_safe_source_id(f"disc-{kind}", rel)
                    if sid in by_id:
                        continue
                    has_pii = bool(df.get("has_pii"))
                    sys_type = "database" if kind == "sqlite_schema" else ("logs" if kind == "jsonl" else "spreadsheet")
                    issues_list = [str(x)[:280] for x in (df.get("issues") or [])][:4]
                    by_id[sid] = {
                        "source_id": sid,
                        "name": f"{rel} ({kind})"[:180],
                        "system_type": sys_type,
                        "data_level": "L3" if has_pii else "L2",
                        "access_mode": "desensitized_export" if has_pii else "readonly_replica",
                        "quality_score": int(df.get("quality_score") or 3),
                        "opportunity_score": 4,
                        "pain_point": (issues_list[0] if issues_list else "Day-1 现场摸底发现待治理业务数据源")[:450],
                        "proposed_use_case": "经脱敏校验后纳入只读验收评测基准与业务对账基线",
                        "owner": "client_dri",
                        "blockers": ["需先完成脱敏导出审批再进入评测环境"] if has_pii else [],
                    }
                    added_cnt += 1
                if added_cnt > 0:
                    merged_summary = (
                        f"{existing_summary}；Day-1 现场摸底增量登记 {added_cnt} 处数据源"[:1800]
                        if existing_summary
                        else f"Day-1 多源现场摸底自动登记 {added_cnt} 处数据源（严格只读，未自动锁定 ARD）"
                    )
                    data_opportunity.save_data_opportunity_map(
                        data_dir,
                        eid,
                        sources=list(by_id.values()),
                        summary=merged_summary,
                        assessed_by=actor,
                    )
                    summary["data_sources_merged"] = added_cnt
    except (context_ledger.ContextLedgerError, data_opportunity.DataOpportunityError) as exc:
        raise FieldDiscoveryError(getattr(exc, "code", "invalid"), str(exc)) from exc

    return summary


def run_field_discovery(
    workspace: str | Path,
    *,
    data_dir: Path | None = None,
    engagement_id: str = "",
    apply: bool = False,
    include_sqlite_schema: bool = True,
    max_files: int = MAX_DISCOVERY_FILES,
    max_csv_files: int = MAX_CSV_FILES,
    max_sqlite_files: int = MAX_SQLITE_FILES,
    actor: str = "fde@local",
) -> dict[str, Any]:
    """单次只读编排 4 条现场摸底通道（代码+符号+SOP冲突 / 脏CSV+JSONL / 只读SQLite结构 / 提示注入预警）。"""
    raw_ws = str(workspace or "").strip()
    if not raw_ws:
        raise FieldDiscoveryError("invalid", "workspace 不能为空")
    ws_path = Path(raw_ws)
    if not ws_path.exists() or not ws_path.is_dir():
        raise FieldDiscoveryError("not_found", f"目标工作区目录不存在或不是目录：{raw_ws}")
    root = ws_path.resolve()

    clean_eid = str(engagement_id or "").strip()
    if apply and (not clean_eid or data_dir is None):
        raise FieldDiscoveryError("invalid", "apply=True 必须指定已存在的 engagement_id 与 data_dir")
    if clean_eid:
        if data_dir is None:
            raise FieldDiscoveryError("invalid", "指定 engagement_id 时必须提供 data_dir")
        try:
            clean_eid = store.validate_safe_id(clean_eid, "engagement_id")
        except ValueError as exc:
            raise FieldDiscoveryError("invalid", str(exc)) from exc
        if not store.engagement_exists(Path(data_dir), clean_eid):
            raise FieldDiscoveryError("not_found", f"Engagement 不存在：{clean_eid}")

    cap = max(10, min(int(max_files or MAX_DISCOVERY_FILES), 10_000))

    # 通道 1：代码 + 文档 + 5,000 文件 Rust 符号 + SOP 冲突（支持无 engagement 独立 CLI 预览模式）
    if clean_eid and data_dir is not None:
        try:
            intake_res = repo_intake.intake_repo(
                Path(data_dir),
                clean_eid,
                root,
                apply=False,
                actor=actor,
                max_files=cap,
            )
        except repo_intake.RepoIntakeError as exc:
            raise FieldDiscoveryError(exc.code, str(exc)) from exc
    else:
        intake_res = _standalone_repo_scan(root, max_files=cap)

    # 通道 2 & 3 & 4：收集多源数据文件与代码样本（严格软链/Junction 隔离与敏感黑名单）
    csv_files, jsonl_files, sqlite_files, code_files, aux_sensitive, aux_symlinks = _collect_auxiliary_assets(
        root,
        include_sqlite_schema=bool(include_sqlite_schema),
        max_csv_files=max(1, min(int(max_csv_files or MAX_CSV_FILES), 24)),
        max_sqlite_files=max(1, min(int(max_sqlite_files or MAX_SQLITE_FILES), 12)),
        max_visits=max(2000, min(cap * 4, 40_000)),
    )

    data_quality_findings: list[dict[str, Any]] = []
    sqlite_schemas: list[dict[str, Any]] = []
    for fpath, rel in csv_files:
        data_quality_findings.append(_profile_csv_file(fpath, rel))
    for fpath, rel in jsonl_files:
        data_quality_findings.append(_profile_jsonl_file(fpath, rel))
    for fpath, rel in sqlite_files:
        s_info = _inspect_sqlite_schema_readonly(fpath, rel)
        sqlite_schemas.append(s_info)
        data_quality_findings.append(s_info)

    # 通道 4：合并文档与源码防注入预警（严防污染下游 LLM 上下文）
    injection_alerts: list[dict[str, Any]] = []
    seen_inj_refs: set[str] = set()
    for doc_flag in list((intake_res.get("injection_guard") or {}).get("flagged_refs") or []):
        ref = str(doc_flag.get("ref") or "")
        if ref and ref not in seen_inj_refs:
            seen_inj_refs.add(ref)
            injection_alerts.append(
                {
                    "ref": ref,
                    "source_type": "document",
                    "verdict": str(doc_flag.get("verdict") or "warn"),
                    "severity": "high" if doc_flag.get("verdict") == "blocked_sanitized" else "medium",
                    "action": "已对文档摘录执行安全中和，建议人工核验是否隔离该来源",
                }
            )
    for fpath, rel in code_files:
        if rel in seen_inj_refs:
            continue
        try:
            inj = edge_bridge.scan_injection_fast(fpath)
        except (OSError, ValueError):
            continue
        verdict = str(inj.get("verdict") or "clean")
        if verdict in ("blocked_sanitized", "warn"):
            seen_inj_refs.add(rel)
            injection_alerts.append(
                {
                    "ref": rel,
                    "source_type": "code",
                    "verdict": verdict,
                    "severity": "high" if verdict == "blocked_sanitized" else "medium",
                    "high_count": int(inj.get("high_count") or 0),
                    "medium_count": int(inj.get("medium_count") or 0),
                    "counts_by_kind": dict(inj.get("counts_by_kind") or {}),
                    "engine": str(inj.get("engine") or "python_fallback"),
                    "action": "代码注释或字面量命中疑似提示注入模式，进入 AI 上下文前请人工复核",
                }
            )

    sop_conflicts = list(intake_res.get("conflict_signals") or [])
    pii_datasets = [d for d in data_quality_findings if d.get("has_pii")]
    dirty_datasets = [d for d in data_quality_findings if int(d.get("quality_score") or 5) <= 3]
    high_inj = [a for a in injection_alerts if a.get("severity") == "high"]

    high_risk_count = len(sop_conflicts) + len(high_inj) + len(pii_datasets)
    medium_risk_count = len(dirty_datasets) + (len(injection_alerts) - len(high_inj))
    overall_level = "high" if high_risk_count > 0 else ("medium" if medium_risk_count > 0 else "low")

    risk_heatmap = {
        "overall_level": overall_level,
        "high_count": high_risk_count,
        "medium_count": medium_risk_count,
        "categories": {
            "sop_conflicts": len(sop_conflicts),
            "pii_exposures": len(pii_datasets),
            "injection_alerts": len(injection_alerts),
            "dirty_datasets": len(dirty_datasets),
            "sensitive_files_skipped": max(
                int(intake_res.get("skipped_sensitive_count") or 0),
                aux_sensitive,
            ),
            "symlinks_skipped": max(
                int(intake_res.get("skipped_symlink_count") or 0),
                aux_symlinks,
            ),
        },
    }

    # 汇总候选 AC 草案（严格只做草案建议，绝不自动锁 ARD）
    ard_draft_candidates: list[dict[str, Any]] = list(intake_res.get("ard_ac_drafts") or [])
    seen_cand_ids = {str(a.get("ac_id") or "") for a in ard_draft_candidates}
    next_idx = len(ard_draft_candidates) + 1
    for cf in sop_conflicts[:4]:
        while f"AC-{next_idx}" in seen_cand_ids:
            next_idx += 1
        ac_id = f"AC-{next_idx}"
        seen_cand_ids.add(ac_id)
        ard_draft_candidates.append(
            {
                "ac_id": ac_id,
                "statement": f"裁定并统一「{cf['topic_label']}」权威口径（当前冲突：{' vs '.join(cf['values'])}）",
                "verification": f"客户业务 DRI 书面签认唯一标准并更新 {', '.join(cf['refs'][:3])}",
                "source_ref": cf["refs"][0] if cf.get("refs") else root.name,
            }
        )
    if dirty_datasets:
        while f"AC-{next_idx}" in seen_cand_ids:
            next_idx += 1
        ac_id = f"AC-{next_idx}"
        seen_cand_ids.add(ac_id)
        ard_draft_candidates.append(
            {
                "ac_id": ac_id,
                "statement": f"完成 {len(dirty_datasets)} 份现场脏数据表/库的脱敏与主键清洗验收",
                "verification": "经只读脱敏体检确认 PII 零明文外泄且重复主键/畸形行归零",
                "source_ref": str(dirty_datasets[0].get("rel_path") or root.name),
            }
        )

    next_actions: list[str] = []
    if sop_conflicts:
        next_actions.append(f"优先与客户 DRI 对齐 {len(sop_conflicts)} 项跨文档 SOP/SLA 口径冲突后再锁定 ARD")
    if high_inj:
        next_actions.append(f"隔离并人工复核 {len(high_inj)} 份命中高危提示注入的文档/代码文件，防止污染下游代理")
    if pii_datasets:
        next_actions.append(f"对 {len(pii_datasets)} 份含疑似 PII 字段的数据源执行 L3 脱敏导出审批")
    if not next_actions:
        next_actions.append("核对 Context Ledger 原始资料与候选 AC 草案，确认无误后由人工锁定 ARD 并启动 AC Worker")

    applied_summary: dict[str, Any] = {
        "raw_sources_added": 0,
        "assumptions_added": 0,
        "open_questions_added": 0,
        "system_interfaces_added": 0,
        "data_sources_merged": 0,
    }
    if apply and clean_eid and data_dir is not None:
        applied_summary = _apply_discovery_to_engagement(
            Path(data_dir),
            clean_eid,
            intake_res=intake_res,
            sop_conflicts=sop_conflicts,
            data_findings=data_quality_findings,
            injection_alerts=injection_alerts,
            actor=actor,
        )

    core_digest_payload = {
        "repo_name": root.name,
        "scanned_files_count": int(intake_res.get("scanned_files_count") or 0),
        "raw_sources": [s.get("sha256") for s in (intake_res.get("raw_sources_draft") or [])],
        "sop_conflicts": [(c.get("topic"), c.get("values"), c.get("refs")) for c in sop_conflicts],
        "data_findings": [(d.get("rel_path"), d.get("sha256"), d.get("quality_score")) for d in data_quality_findings],
        "injection_alerts": [(a.get("ref"), a.get("verdict")) for a in injection_alerts],
    }
    discovery_sha256 = hashlib.sha256(
        json.dumps(core_digest_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()

    return {
        "schema_version": "bandi-field-discovery/1.0",
        "engagement_id": clean_eid,
        "repo_name": root.name,
        "read_only": True,
        "ard_auto_locked": False,
        "discovery_sha256": discovery_sha256,
        "scanned_files_count": int(intake_res.get("scanned_files_count") or 0),
        "code_symbols_summary": intake_res.get("code_symbols_summary") or {},
        "risk_heatmap": risk_heatmap,
        "sop_conflicts": sop_conflicts,
        "data_quality_findings": data_quality_findings,
        "sqlite_schemas": sqlite_schemas,
        "injection_alerts": injection_alerts,
        "raw_sources_draft": list(intake_res.get("raw_sources_draft") or []),
        "system_interface_candidates": list(intake_res.get("system_interface_candidates") or []),
        "evidence_drafts": list(intake_res.get("evidence_drafts") or []),
        "external_receipt_candidates": list(intake_res.get("external_receipt_candidates") or []),
        "open_questions_draft": list(intake_res.get("open_questions_draft") or []),
        "ard_draft_candidates": ard_draft_candidates,
        "next_actions": next_actions,
        "applied": bool(apply),
        "applied_summary": applied_summary,
    }


def _standalone_repo_scan(root: Path, *, max_files: int) -> dict[str, Any]:
    """无 engagement 上下文时的纯本地只读预览扫描（供 `bandi discover --workspace ...` 离线开箱使用）。"""
    scanned_files = 0
    skipped_sensitive = 0
    skipped_symlink = 0
    raw_sources_draft: list[dict[str, Any]] = []
    ard_ac_drafts: list[dict[str, str]] = []
    system_interface_candidates: list[dict[str, Any]] = []
    open_questions_draft: list[str] = []
    doc_claims: list[dict[str, Any]] = []
    seen_ac_ids: set[str] = set()
    seen_q: set[str] = set()
    seen_interfaces: set[str] = set()
    injection_stats: dict[str, Any] = {
        "scanned_docs": 0,
        "blocked_sanitized_docs": 0,
        "warn_docs": 0,
        "sanitized_elements": 0,
        "flagged_refs": [],
    }

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        cur = Path(dirpath)
        kept: list[str] = []
        for d in sorted(dirnames):
            cand = cur / d
            if repo_intake._is_blocked_dir(d):
                skipped_sensitive += 1
                continue
            if _is_reparse_or_symlink(cand):
                skipped_symlink += 1
                continue
            try:
                if not cand.resolve().is_relative_to(root):
                    skipped_symlink += 1
                    continue
            except OSError:
                skipped_symlink += 1
                continue
            kept.append(d)
        dirnames[:] = kept

        for fname in sorted(filenames):
            if scanned_files >= max_files:
                break
            fpath = cur / fname
            if _is_reparse_or_symlink(fpath):
                skipped_symlink += 1
                continue
            try:
                resolved = fpath.resolve()
                if not resolved.is_relative_to(root):
                    skipped_symlink += 1
                    continue
                rel_posix = resolved.relative_to(root).as_posix()
            except OSError:
                skipped_symlink += 1
                continue
            if repo_intake._is_sensitive_file(fpath) or repo_intake._is_sensitive_file(resolved) or repo_intake._is_sensitive_relpath(rel_posix):
                skipped_sensitive += 1
                continue
            scanned_files += 1
            suffix = resolved.suffix.lower()
            name_low = fname.lower()
            try:
                st_size = resolved.stat().st_size
            except OSError:
                continue
            if suffix in repo_intake._DOC_EXTENSIONS and st_size <= repo_intake.MAX_DOC_BYTES and repo_intake._is_priority_doc(rel_posix, name_low):
                try:
                    raw = resolved.read_bytes()
                    text = raw.decode("utf-8", errors="replace")
                except OSError:
                    continue
                inj_res = edge_bridge.scan_and_neutralize_text(text, source="field_discovery")
                inj_info = inj_res["injection_guard"]
                injection_stats["scanned_docs"] += 1
                injection_stats["sanitized_elements"] += int(inj_info.get("sanitized_elements") or 0)
                if inj_info.get("verdict") == "blocked_sanitized":
                    injection_stats["blocked_sanitized_docs"] += 1
                    injection_stats["flagged_refs"].append({"ref": rel_posix, "verdict": "blocked_sanitized"})
                elif inj_info.get("verdict") == "warn":
                    injection_stats["warn_docs"] += 1
                    injection_stats["flagged_refs"].append({"ref": rel_posix, "verdict": "warn"})
                clean_text = str(inj_res["text"])
                excerpt, acs, qs = repo_intake._extract_doc_signals(rel_posix, clean_text)
                doc_claims.extend(repo_intake._extract_doc_claims(rel_posix, clean_text))
                if len(raw_sources_draft) < 40:
                    raw_sources_draft.append(
                        {
                            "kind": "spec" if ("spec" in name_low or "openspec" in rel_posix.lower()) else "repo_doc",
                            "title": fname,
                            "ref": rel_posix,
                            "sha256": hashlib.sha256(raw).hexdigest(),
                            "bytes_size": len(raw),
                            "excerpt": excerpt,
                        }
                    )
                for ac in acs:
                    if ac["ac_id"] not in seen_ac_ids and len(ard_ac_drafts) < 25:
                        seen_ac_ids.add(ac["ac_id"])
                        ard_ac_drafts.append(ac)
                for q in qs:
                    if q not in seen_q and len(open_questions_draft) < 20:
                        seen_q.add(q)
                        open_questions_draft.append(q)
            elif suffix in repo_intake._CODE_ROUTE_EXTS and st_size <= repo_intake.MAX_DOC_BYTES and len(system_interface_candidates) < 60:
                try:
                    code_text = resolved.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                for rt in repo_intake._extract_code_api_routes(rel_posix, suffix, code_text):
                    if len(system_interface_candidates) >= 60:
                        break
                    ifc_ref = f"{rt['http_method']} {rt['route_path']}"
                    dedupe_key = f"route:{ifc_ref}"
                    if dedupe_key in seen_interfaces:
                        continue
                    seen_interfaces.add(dedupe_key)
                    is_write = bool(rt["requires_approval_policy"])
                    system_interface_candidates.append(
                        {
                            "system_name": root.name,
                            "interface_ref": ifc_ref,
                            "protocol": "rest",
                            "http_method": rt["http_method"],
                            "route_path": rt["route_path"],
                            "source_file": rt["source_file"],
                            "line": rt["line"],
                            "access_mode": "read_only",
                            "detected_access_mode": rt["detected_access_mode"],
                            "requires_approval_policy": is_write,
                            "notes": (
                                f"离线静态抽出写路由候选（{rt['source_file']}:{rt['line']}），须人工补充 approval_policy 与 retry_safety 后方可转 write_action"
                                if is_write
                                else f"离线静态抽出只读路由（{rt['source_file']}:{rt['line']}）"
                            ),
                        }
                    )
                    if is_write:
                        wq = f"[写接口待审] 检出写路由 {ifc_ref}（{rt['source_file']}:{rt['line']}），请确认 approval_policy 与 retry_safety 后再转 write_action"
                        if wq not in seen_q and len(open_questions_draft) < 25:
                            seen_q.add(wq)
                            open_questions_draft.append(wq)
        if scanned_files >= max_files:
            break

    return {
        "repo_name": root.name,
        "scanned_files_count": scanned_files,
        "skipped_sensitive_count": skipped_sensitive,
        "skipped_symlink_count": skipped_symlink,
        "raw_sources_draft": raw_sources_draft,
        "ard_ac_drafts": ard_ac_drafts,
        "evidence_drafts": [],
        "external_receipt_candidates": [],
        "system_interface_candidates": system_interface_candidates,
        "open_questions_draft": open_questions_draft,
        "code_symbols_summary": repo_intake._summarize_code_symbols(root, max_files=max_files),
        "conflict_signals": repo_intake._detect_sop_conflicts(doc_claims),
        "injection_guard": injection_stats,
    }


__all__ = [
    "MAX_DISCOVERY_FILES",
    "FieldDiscoveryError",
    "run_field_discovery",
]
