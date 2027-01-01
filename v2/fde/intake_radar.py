"""拔雷净化版多源只读现场摸底雷达（v4.4 Change 4 红队加固版 · 零外部仓依赖）。

相比旧实验仓彻底拔除的硬雷与红队加固：
1. **彻底剥离 SQLite 明细行抽样**：统一复用 `field_discovery._inspect_sqlite_schema_readonly`
   （`mode=ro&immutable=1` + `PRAGMA query_only=ON`），对齐真实字段 `table_count` / `pii_column_hints` /
   `has_pii` / `quality_score` / `issues`，损坏库必判 `BLOCK`、含 PII 列必判 `WARN`；
2. **`zhclean` 可选增强与防旧回执校验**：使用独立临时回执文件、经 `receipt_validators` 与输入 SHA-256
   核验并仅保留白名单脱敏字段；无 `--out` 或未安装 `zhclean` 时平滑降级至内建纯只读引擎；
3. **零明文 PII / 路径泄露与资源防 DoS**：
   - 输入根目录/单文件/访谈路径在 `resolve()` 前均拦截 symlink/NTFS junction；
   - 文件名与相对路径一律脱敏（防文件名含手机号/邮箱泄露）；
   - PDF 采用线性 `find(b"stream")`/`find(b"endstream")` + 有界 `zlib.decompressobj().decompress(max_length=...)`
     （单文件总展开上限 1 MiB、最多 64 流），防 zlib 炸弹与 O(n²) 正则回溯；
   - 数据文件受 `32 MiB` 上限、大文档不整文件哈希、零有效文档返回 `UNSCANNED`；
4. **清除硬编码 ROI 与单一药企假设**：支持多行业 5 件套，03 模板仅保留待填参数占位，绝不自动锁 ARD。
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any, Mapping
import xml.etree.ElementTree as ET
import zipfile
import zlib

from . import field_discovery
from . import patch_filter
from . import receipt_validators
from . import security_primitives
from .fs_lock import atomic_write_json, atomic_write_text

SCHEMA_VERSION = "bandi-intake-radar/1.0"
MAX_DOC_BYTES = 2 * 1024 * 1024
MAX_ZIP_XML_BYTES = 4 * 1024 * 1024
MAX_PDF_DECOMPRESSED_TOTAL_BYTES = 1 * 1024 * 1024
MAX_PDF_SINGLE_STREAM_BYTES = 256 * 1024
MAX_PDF_STREAMS = 64
MAX_DATA_FILE_BYTES = 32 * 1024 * 1024
MAX_SCAN_DOCS = 500
MAX_DATA_FILES = 24

VALID_DATA_LEVELS: tuple[str, ...] = ("L1", "L2", "L3")
INDUSTRY_PRESETS: tuple[str, ...] = (
    "general",
    "manufacturing_erp",
    "creative_studio",
    "pharma_gxp",
    "finance",
)
_INDUSTRY_LABELS: Mapping[str, str] = {
    "general": "通用 B2B / 业务系统交付",
    "manufacturing_erp": "硬件制造 / ERP 与老旧本地系统改造",
    "creative_studio": "原画 / 创意工作室与非标内容交付",
    "pharma_gxp": "医药 / GxP 强监管质量体系",
    "finance": "金融 / 投研合规多角色台账",
}

_SKIP_DIRS: frozenset[str] = frozenset(
    {".git", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "dist", "build", ".next"}
)
_DOC_EXTS: frozenset[str] = frozenset({".md", ".txt", ".docx", ".pdf"})
_DATA_EXTS: frozenset[str] = frozenset({".csv", ".jsonl", ".sqlite", ".sqlite3", ".db"})
_ALLOWED_ZHCLEAN_VERDICTS: frozenset[str] = frozenset({"PASS", "WARN", "BLOCK"})

_VERSION_TAG_RE = re.compile(
    r"(?:[-_\s]+(?:v\d+(?:\.\d+)*|rev\d+|draft|final|old|legacy|bak|obsolete|superseded|作废|废止|旧版|历史|草稿|修订))+",
    re.IGNORECASE,
)
_OBSOLETE_MARKER_RE = re.compile(r"(?:obsolete|superseded|deprecated|作废|废止|已替代|旧版|停用)", re.IGNORECASE)
_META_DATE_RE = re.compile(
    r"(?:生效日期|发布日期|更新日期|effective[_\s-]*date|20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2})",
    re.IGNORECASE,
)
_META_OWNER_RE = re.compile(r"(?:责任人|起草人|审批人|批准人|owner|author|dri|部门)", re.IGNORECASE)
_META_LEVEL_RE = re.compile(r"(?:密级|保密等级|data[_\s-]*level|\bL[123]\b|公开|内部|机密|受限)", re.IGNORECASE)
_PDF_LITERAL_STR_RE = re.compile(rb"\(([^()\\]{3,120})\)")


class IntakeRadarError(ValueError):
    """多源摸底雷达输入校验或安全边界错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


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


def _scrub_label(raw_label: str) -> str:
    """对文件名与相对路径统一脱敏，杜绝文件名内嵌手机号/邮箱/密钥进入报告 JSON/MD。"""
    return security_primitives.scrub_text_pii_and_secrets(str(raw_label or ""), max_len=240)


def _scrub_issues(issues: list[Any]) -> list[str]:
    return [security_primitives.scrub_text_pii_and_secrets(str(x or ""), max_len=240) for x in issues[:10]]


def _detect_pii_categories(text: str) -> list[str]:
    cats: list[str] = []
    if security_primitives.EMAIL_RE.search(text):
        cats.append("email")
    if security_primitives.CN_PHONE_RE.search(text):
        cats.append("cn_phone")
    if security_primitives.CN_ID_RE.search(text):
        cats.append("cn_id")
    if security_primitives.SECRET_PATTERN_RE.search(text):
        cats.append("secret_token")
    return cats


def _is_sensitive_name(path: Path) -> bool:
    low = path.name.lower()
    if low == ".env" or low.startswith(".env."):
        return not any(low.endswith(sfx) for sfx in (".example", ".sample", ".template"))
    if low in patch_filter.local_readonly_tools._SENSITIVE_EXACT_NAMES:
        return True
    if any(low.endswith(sfx) for sfx in patch_filter.local_readonly_tools._SENSITIVE_SUFFIXES):
        return True
    return bool(patch_filter.local_readonly_tools._SENSITIVE_NAME_RE.search(path.name))


def _reject_symlink_entry(path: Path, label: str) -> None:
    if patch_filter.is_reparse_or_symlink(path):
        raise IntakeRadarError("unsafe_path", f"拒绝访问符号链接或目录联接：{label}")


# ================================================================ 1. 多源只读数据摸底


def _collect_safe_data_targets(source_path: Path) -> tuple[list[tuple[str, Path, str]], int, int, int]:
    """收集安全数据源路径，在 resolve() 前即阻断根目录/单文件符号链接、敏感命名与超大文件。"""
    src = Path(source_path)
    if not str(source_path or "").strip() or not src.exists():
        raise IntakeRadarError("not_found", f"数据源路径不存在：{src.name or '<empty>'}")
    _reject_symlink_entry(src, src.name)
    if src.is_file():
        ext = src.suffix.lower()
        if ext not in _DATA_EXTS:
            raise IntakeRadarError("unsupported_format", f"不支持的数据源扩展名：{ext or '<none>'}")
        if ext in (".sqlite", ".sqlite3", ".db"):
            if field_discovery._is_secret_named_db(src):
                raise IntakeRadarError("sensitive_source_blocked", "拒绝扫描高敏命名数据库文件")
        else:
            if _is_sensitive_name(src):
                raise IntakeRadarError("sensitive_source_blocked", "拒绝扫描高敏命名数据文件")
            if src.stat().st_size > MAX_DATA_FILE_BYTES:
                raise IntakeRadarError("file_too_large", f"数据文件超过安全上限 {MAX_DATA_FILE_BYTES} 字节")
        return [(_scrub_label(src.name), src.resolve(), ext.lstrip("."))], 0, 0, 0

    if not src.is_dir():
        raise IntakeRadarError("not_found", f"数据源目录无效：{src.name}")

    root = src.resolve()
    found: list[tuple[str, Path, str]] = []
    skipped_sensitive = 0
    skipped_symlinks = 0
    skipped_large = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        kept: list[str] = []
        for d in sorted(dirnames):
            if d.lower() in _SKIP_DIRS or patch_filter.is_blocked_dir_name(d):
                skipped_sensitive += 1
                continue
            cand = Path(dirpath) / d
            if patch_filter.is_reparse_or_symlink(cand):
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
            if len(found) >= MAX_DATA_FILES:
                break
            fpath = Path(dirpath) / fname
            if patch_filter.is_reparse_or_symlink(fpath):
                skipped_symlinks += 1
                continue
            try:
                resolved = fpath.resolve()
                if not resolved.is_relative_to(root):
                    skipped_symlinks += 1
                    continue
                fsize = int(resolved.stat().st_size)
            except OSError:
                skipped_symlinks += 1
                continue
            ext = fpath.suffix.lower()
            if ext not in _DATA_EXTS:
                continue
            rel = fpath.relative_to(root).as_posix()
            if ext in (".sqlite", ".sqlite3", ".db"):
                if field_discovery._is_secret_named_db(fpath, rel):
                    skipped_sensitive += 1
                    continue
            else:
                if _is_sensitive_name(fpath) or _is_sensitive_name(resolved):
                    skipped_sensitive += 1
                    continue
                if fsize > MAX_DATA_FILE_BYTES:
                    skipped_large += 1
                    continue
            found.append((_scrub_label(rel), resolved, ext.lstrip(".")))
        if len(found) >= MAX_DATA_FILES:
            break
    return found, skipped_sensitive, skipped_symlinks, skipped_large


def _try_optional_zhclean_csv(
    zhclean_exe: Path,
    fpath: Path,
    preset: str,
) -> tuple[dict[str, Any] | None, str]:
    """可选调用 zhclean（每次写入独立临时回执、强制验真结构与输入 SHA-256，绝不复用旧文件或泄露宿主机路径）。"""
    z_preset = preset if preset in ("general", "pharma_gxp", "finance") else "general"
    input_sha = _sha256_file_bounded(fpath)
    with tempfile.TemporaryDirectory(prefix="bandi-zhclean-") as tmp_dir:
        tmp_rec = Path(tmp_dir) / "dq_receipt.json"
        try:
            subprocess.run(
                [
                    str(zhclean_exe),
                    "audit",
                    "--input",
                    str(fpath),
                    "--format",
                    fpath.suffix.lstrip(".").lower(),
                    "--preset",
                    z_preset,
                    "--emit-receipt",
                    str(tmp_rec),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=60.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None, ""
        if not tmp_rec.is_file():
            return None, ""
        raw_bytes = tmp_rec.read_bytes()
        try:
            parsed = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None, ""
        if not isinstance(parsed, dict):
            return None, ""
        try:
            validated = receipt_validators.validate_data_quality_receipt(parsed)
        except receipt_validators.ReceiptValidationError:
            return None, ""
        rec_input_sha = str(parsed.get("input_sha256") or "").strip().lower()
        if rec_input_sha and rec_input_sha != input_sha:
            return None, ""
        return validated, hashlib.sha256(raw_bytes).hexdigest()


def run_radar_data(
    source_path: Path,
    out_dir: Path | None = None,
    *,
    preset: str = "general",
    zhclean_exe: Path | None = None,
) -> dict[str, Any]:
    """多源只读数据摸底：SQLite 仅做只读 Schema 探测（零行抽样），zhclean 可选增强、缺省纯内建降级。"""
    clean_preset = str(preset or "general").strip().lower()
    if clean_preset not in INDUSTRY_PRESETS:
        raise IntakeRadarError("invalid_preset", f"preset 必须是 {INDUSTRY_PRESETS}")

    targets, skipped_sensitive, skipped_symlinks, skipped_large = _collect_safe_data_targets(Path(source_path))
    if not targets:
        raise IntakeRadarError("no_data_sources", "目标路径下未发现可扫描的 CSV/JSONL/SQLite 数据源")

    zh_bin = Path(zhclean_exe) if zhclean_exe is not None else None
    zh_available = bool(zh_bin is not None and zh_bin.is_file() and not patch_filter.is_reparse_or_symlink(zh_bin))
    if out_dir is not None:
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

    sources_summary: list[dict[str, Any]] = []
    engines_used: set[str] = set()
    for safe_label, fpath, fmt in targets:
        if fmt in ("sqlite", "sqlite3", "db"):
            # 拔雷 #1 + C4-F8：对齐 field_discovery 真实返回键（table_count / pii_column_hints / has_pii / quality_score / issues）
            schema_info = field_discovery._inspect_sqlite_schema_readonly(fpath, safe_label)
            pii_hints = list(schema_info.get("pii_column_hints") or [])
            raw_issues = list(schema_info.get("issues") or [])
            q_score = int(schema_info.get("quality_score") or 5)
            has_read_error = any("失败" in str(x) for x in raw_issues) or q_score <= 2
            has_pii = bool(schema_info.get("has_pii", False)) or bool(pii_hints)
            verdict = "BLOCK" if has_read_error else ("WARN" if has_pii else "PASS")
            engines_used.add("builtin_sqlite_schema_only")
            safe_issues: list[str] = []
            if has_read_error:
                safe_issues.append("SQLite 只读结构探测失败（疑似损坏或无读取权限）")
            if has_pii:
                safe_issues.append(f"检测到 {len(pii_hints)} 处疑似敏感 PII 列名（零业务行读取，仅记计数）")
            sources_summary.append(
                {
                    "source_label": safe_label,
                    "format": "sqlite_schema_only",
                    "engine": "builtin_sqlite_schema_only",
                    "row_sampling_disabled": True,
                    "file_size_bytes": int(schema_info.get("file_size_bytes") or 0),
                    "verdict": verdict,
                    "tables_count": int(schema_info.get("table_count") or 0),
                    "total_rows": int(schema_info.get("total_rows") or 0),
                    "pii_column_hits_count": len(pii_hints),
                    "has_pii": has_pii,
                    "quality_score": q_score,
                    "issues": safe_issues,
                }
            )
            continue

        zh_validated: dict[str, Any] | None = None
        zh_sha = ""
        if zh_available and zh_bin is not None and fmt in ("csv", "jsonl"):
            zh_validated, zh_sha = _try_optional_zhclean_csv(zh_bin, fpath, clean_preset)

        if zh_validated is not None:
            engines_used.add("zhclean_optional")
            raw_v = str(zh_validated.get("verdict") or "BLOCK").upper()
            verdict = raw_v if raw_v in _ALLOWED_ZHCLEAN_VERDICTS else "BLOCK"
            raw_cnts = zh_validated.get("counts") if isinstance(zh_validated.get("counts"), Mapping) else {}
            sources_summary.append(
                {
                    "source_label": safe_label,
                    "format": fmt,
                    "engine": "zhclean_optional",
                    "row_sampling_disabled": True,
                    "verdict": verdict,
                    "receipt_sha256": zh_sha,
                    "counts": {
                        "green": int(raw_cnts.get("green") or 0),
                        "yellow": int(raw_cnts.get("yellow") or 0),
                        "red": int(raw_cnts.get("red") or 0),
                        "blocked": int(raw_cnts.get("blocked") or 0),
                    },
                    "issues": [],
                }
            )
            continue

        prof = (
            field_discovery._profile_csv_file(fpath, safe_label)
            if fmt == "csv"
            else field_discovery._profile_jsonl_file(fpath, safe_label)
        )
        engines_used.add("builtin_readonly")
        score = int(prof.get("quality_score") or 1)
        has_pii = bool(prof.get("has_pii", False))
        verdict = "BLOCK" if (score <= 1 or has_pii) else ("WARN" if score <= 3 else "PASS")
        sources_summary.append(
            {
                "source_label": safe_label,
                "format": fmt,
                "engine": "builtin_readonly",
                "row_sampling_disabled": True,
                "verdict": verdict,
                "file_sha256": str(prof.get("sha256") or ""),
                "rows_scanned": int(prof.get("rows_scanned") or 0),
                "columns_count": int(prof.get("columns_count") or 0),
                "pii_counts_by_kind": dict(prof.get("pii_counts_by_kind") or {}),
                "quality_score": score,
                "issues": _scrub_issues(list(prof.get("issues") or [])),
            }
        )

    verdicts = {s["verdict"] for s in sources_summary}
    if any(v not in _ALLOWED_ZHCLEAN_VERDICTS or v == "BLOCK" for v in verdicts):
        overall = "RED"
    elif "WARN" in verdicts:
        overall = "YELLOW"
    else:
        overall = "GREEN"
    card: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "kind": "data_radar_card",
        "generated_at": _now_iso(),
        "preset": clean_preset,
        "zhclean_used": "zhclean_optional" in engines_used,
        "engines_used": sorted(engines_used),
        "sqlite_row_sampling_disabled": True,
        "overall_readiness": overall,
        "sources_count": len(sources_summary),
        "skipped_sensitive_count": skipped_sensitive,
        "skipped_symlink_count": skipped_symlinks,
        "skipped_large_count": skipped_large,
        "sources": sources_summary,
    }
    if out_dir is not None:
        atomic_write_json(out_dir / "data_radar_card.json", card)
        md_lines = [
            "# 多源只读数据就绪度诊断卡（零 SQLite 明细抽样）",
            f"- 综合就绪度：**{overall}**（行业预设：`{clean_preset}` · 引擎：`{', '.join(sorted(engines_used))}` · 扫描源：{len(sources_summary)}）",
            "",
            "| 数据源 | 格式 | 引擎 | 结论 | 关键摘要 |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
        for s in sources_summary:
            summary_txt = "；".join(str(x) for x in (s.get("issues") or [])[:2]) or "结构正常"
            md_lines.append(f"| `{s['source_label']}` | {s['format']} | {s['engine']} | **{s['verdict']}** | {summary_txt} |")
        atomic_write_text(out_dir / "data_radar_card.md", "\n".join(md_lines) + "\n")
    return card


# ================================================================ 2. 文档 / SOP 4 类隐患体检


def _extract_docx_text(path: Path) -> str:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            if "word/document.xml" not in zf.namelist():
                return ""
            info = zf.getinfo("word/document.xml")
            if info.file_size > MAX_ZIP_XML_BYTES:
                return ""
            raw = zf.read(info)
        low = raw.lower()
        if b"<!doctype" in low or b"<!entity" in low:
            return ""
        root = ET.fromstring(raw)
        chunks = [elem.text for elem in root.iter() if elem.tag.endswith("}t") and elem.text]
        return " ".join(chunks)[:200_000]
    except (OSError, zipfile.BadZipFile, ET.ParseError):
        return ""


def _extract_pdf_text_heuristic(path: Path) -> str:
    """线性扫描 + 有界流式解压 PDF 文本探针（防 zlib 炸弹 OOM 与 O(n²) 正则回溯）。"""
    try:
        raw = path.read_bytes()
    except OSError:
        return ""
    if not raw.startswith(b"%PDF"):
        return ""
    fragments: list[str] = []
    max_frags = 1500
    for match in _PDF_LITERAL_STR_RE.finditer(raw):
        if len(fragments) >= max_frags:
            break
        txt = match.group(1).decode("latin-1", errors="ignore")
        if sum(ch.isalnum() for ch in txt) >= 3:
            fragments.append(txt)

    # 线性定位 stream / endstream，避免惰性正则在缺 endstream 的 2 MiB 文件上触发二次扫描
    pos = 0
    streams_checked = 0
    total_decompressed = 0
    while streams_checked < MAX_PDF_STREAMS and total_decompressed < MAX_PDF_DECOMPRESSED_TOTAL_BYTES and len(fragments) < max_frags:
        s_idx = raw.find(b"stream", pos)
        if s_idx == -1:
            break
        body_start = s_idx + 6
        if raw[body_start : body_start + 2] == b"\r\n":
            body_start += 2
        elif raw[body_start : body_start + 1] == b"\n":
            body_start += 1
        else:
            pos = body_start
            continue
        e_idx = raw.find(b"endstream", body_start)
        if e_idx == -1:
            break
        pos = e_idx + 9
        streams_checked += 1
        blob = raw[body_start:e_idx].rstrip(b"\r\n")
        if not blob or len(blob) > MAX_DOC_BYTES:
            continue
        rem_cap = min(MAX_PDF_SINGLE_STREAM_BYTES, MAX_PDF_DECOMPRESSED_TOTAL_BYTES - total_decompressed)
        if rem_cap <= 0:
            break
        try:
            dobj = zlib.decompressobj()
            decomp = dobj.decompress(blob, rem_cap)
        except zlib.error:
            continue
        total_decompressed += len(decomp)
        for match in _PDF_LITERAL_STR_RE.finditer(decomp):
            if len(fragments) >= max_frags:
                break
            txt = match.group(1).decode("utf-8", errors="ignore")
            if sum(ch.isalnum() for ch in txt) >= 3:
                fragments.append(txt)
    return " ".join(fragments)[:200_000]


def _read_doc_text(path: Path) -> tuple[str, bool, bool]:
    """返回 `(extracted_text, parseable_ok, oversized)`。"""
    size = path.stat().st_size
    if size > MAX_DOC_BYTES:
        return "", False, True
    if size == 0:
        return "", False, False
    ext = path.suffix.lower()
    if ext in (".md", ".txt"):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return "", False, False
        return text, bool(text.strip()), False
    if ext == ".docx":
        text = _extract_docx_text(path)
        return text, len(text.strip()) >= 12, False
    if ext == ".pdf":
        text = _extract_pdf_text_heuristic(path)
        return text, len(text.strip()) >= 20, False
    return "", False, False


def _canonical_doc_family(stem: str) -> str:
    norm = _VERSION_TAG_RE.sub("", stem).strip(" _-.")
    return _scrub_label((norm or stem).lower())


def run_radar_docs(docs_dir: Path, out_dir: Path | None = None) -> dict[str, Any]:
    """纯只读扫描 SOP/文档目录，检出 4 类隐患（根目录拒软链、文件名/路径全脱敏、0 文档报 UNSCANNED）。"""
    raw_dir = Path(docs_dir)
    if not str(docs_dir or "").strip() or not raw_dir.exists():
        raise IntakeRadarError("not_found", f"文档目录不存在：{raw_dir.name or '<empty>'}")
    _reject_symlink_entry(raw_dir, raw_dir.name)
    root = raw_dir.resolve()
    if not root.is_dir():
        raise IntakeRadarError("not_found", f"文档目录不存在：{raw_dir.name}")

    scanned: list[dict[str, Any]] = []
    family_map: dict[str, list[dict[str, Any]]] = {}
    unparseable_files: list[str] = []
    missing_metadata_files: list[dict[str, Any]] = []
    pii_leak_files: list[dict[str, Any]] = []
    skipped_sensitive = 0
    skipped_symlinks = 0

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        kept: list[str] = []
        for d in sorted(dirnames):
            if d.lower() in _SKIP_DIRS or patch_filter.is_blocked_dir_name(d):
                skipped_sensitive += 1
                continue
            cand = Path(dirpath) / d
            if patch_filter.is_reparse_or_symlink(cand):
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
            if len(scanned) >= MAX_SCAN_DOCS:
                break
            fpath = Path(dirpath) / fname
            if patch_filter.is_reparse_or_symlink(fpath):
                skipped_symlinks += 1
                continue
            try:
                resolved = fpath.resolve()
                if not resolved.is_relative_to(root):
                    skipped_symlinks += 1
                    continue
            except OSError:
                skipped_symlinks += 1
                continue
            if _is_sensitive_name(fpath) or _is_sensitive_name(resolved):
                skipped_sensitive += 1
                continue
            if fpath.suffix.lower() not in _DOC_EXTS:
                continue

            raw_rel = fpath.relative_to(root).as_posix()
            safe_rel = _scrub_label(raw_rel)
            text, parseable, oversized = _read_doc_text(resolved)
            obsolete_flag = bool(_OBSOLETE_MARKER_RE.search(fpath.stem) or _OBSOLETE_MARKER_RE.search(text[:800]))
            missing_meta: list[str] = []
            pii_cats: list[str] = []
            name_pii = _detect_pii_categories(raw_rel)
            if not parseable:
                unparseable_files.append(safe_rel)
                if name_pii:
                    pii_cats = sorted(set(name_pii))
                    pii_leak_files.append({"ref": safe_rel, "categories": pii_cats})
            else:
                head_slice = text[:1600]
                if not _META_DATE_RE.search(head_slice):
                    missing_meta.append("effective_date")
                if not _META_OWNER_RE.search(head_slice):
                    missing_meta.append("owner")
                if not _META_LEVEL_RE.search(head_slice):
                    missing_meta.append("data_level")
                if missing_meta:
                    missing_metadata_files.append({"ref": safe_rel, "missing": missing_meta})
                pii_cats = sorted(set(_detect_pii_categories(text) + name_pii))
                if pii_cats:
                    pii_leak_files.append({"ref": safe_rel, "categories": pii_cats})

            entry = {
                "ref": safe_rel,
                "ext": fpath.suffix.lower(),
                "bytes_size": int(resolved.stat().st_size),
                "sha256": "" if oversized else _sha256_file_bounded(resolved, max_bytes=MAX_DOC_BYTES),
                "parseable": parseable,
                "obsolete_marker": obsolete_flag,
                "missing_metadata": missing_meta,
                "pii_categories": pii_cats,
            }
            scanned.append(entry)
            family_map.setdefault(_canonical_doc_family(fpath.stem), []).append(entry)
        if len(scanned) >= MAX_SCAN_DOCS:
            break

    version_conflicts: list[dict[str, Any]] = []
    for fam, rows in sorted(family_map.items()):
        has_obsolete = any(r["obsolete_marker"] for r in rows)
        if len(rows) > 1 or (has_obsolete and len(rows) == 1):
            version_conflicts.append(
                {
                    "family": fam,
                    "files": [r["ref"] for r in rows],
                    "has_obsolete_mixed": has_obsolete,
                    "reason": "同名多版本或作废/生效混排" if len(rows) > 1 else "目录中遗留作废/旧版文档",
                }
            )

    total = len(scanned)
    unparseable_ratio = round((len(unparseable_files) / total), 4) if total else 0.0
    if total == 0:
        readiness = "UNSCANNED"
    elif pii_leak_files or any(c["has_obsolete_mixed"] for c in version_conflicts) or unparseable_ratio >= 0.3:
        readiness = "RED"
    elif version_conflicts or unparseable_files or missing_metadata_files:
        readiness = "YELLOW"
    else:
        readiness = "GREEN"

    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "kind": "docs_radar_report",
        "generated_at": _now_iso(),
        "overall_readiness": readiness,
        "total_docs": total,
        "skipped_sensitive_count": skipped_sensitive,
        "skipped_symlink_count": skipped_symlinks,
        "hazards": {
            "version_conflicts": version_conflicts,
            "unparseable_files": unparseable_files,
            "unparseable_ratio": unparseable_ratio,
            "missing_metadata_files": missing_metadata_files,
            "pii_leak_files": pii_leak_files,
        },
        "files": scanned,
    }
    if out_dir is not None:
        out_p = Path(out_dir)
        out_p.mkdir(parents=True, exist_ok=True)
        atomic_write_json(out_p / "docs_radar.json", report)
        md_lines = [
            "# 企业文档与 SOP 知识库体检报告（只读零外发）",
            f"- 综合健康度：**{readiness}**（扫描文档：{total} 份 · 屏蔽敏感/符号链接：{skipped_sensitive}/{skipped_symlinks}）",
            f"- ① 版本/作废混排冲突：**{len(version_conflicts)}** 组",
            f"- ② 扫描件/不可解析文档：**{len(unparseable_files)}** 份（占比 `{unparseable_ratio:.1%}`）",
            f"- ③ 缺失关键元数据文档：**{len(missing_metadata_files)}** 份",
            f"- ④ 正文或文件名检出 PII/密钥泄露：**{len(pii_leak_files)}** 份（仅列类别，零明文回显）",
        ]
        atomic_write_text(out_p / "docs_radar.md", "\n".join(md_lines) + "\n")
    return report


# ================================================================ 3. 去硬编码 ROI 的多行业立项 5 件套


def run_discover_pack(
    *,
    interview_path: Path,
    out_dir: Path,
    customer: str,
    project_title: str,
    engagement_id: str,
    industry: str = "general",
    data_level: str = "L2",
    data_radar_path: Path | None = None,
    docs_radar_path: Path | None = None,
) -> dict[str, Any]:
    """融合访谈纪要与 Data/Docs Radar 输出多行业立项 5 件套（零硬编码 ROI、零明文 PII、绝不自动锁 ARD）。"""
    level = str(data_level or "L2").strip().upper()
    if level not in VALID_DATA_LEVELS:
        raise IntakeRadarError("invalid_data_level", f"data_level 必须是 {VALID_DATA_LEVELS}")
    ind = str(industry or "general").strip().lower()
    if ind not in INDUSTRY_PRESETS:
        raise IntakeRadarError("invalid_industry", f"industry 必须是 {INDUSTRY_PRESETS}")
    iv_path = Path(interview_path)
    if not str(interview_path or "").strip() or not iv_path.exists():
        raise IntakeRadarError("not_found", f"访谈纪要不存在：{iv_path.name or '<empty>'}")
    _reject_symlink_entry(iv_path, iv_path.name)
    if not iv_path.is_file() or _is_sensitive_name(iv_path):
        raise IntakeRadarError("sensitive_source_blocked", "拒绝读取非普通文件或高敏命名访谈文件")

    clean_customer = security_primitives.scrub_text_pii_and_secrets(str(customer or "").strip(), max_len=120) or "客户"
    clean_title = security_primitives.scrub_text_pii_and_secrets(str(project_title or "").strip(), max_len=160) or "交付项目"
    raw_notes = iv_path.read_text(encoding="utf-8", errors="replace")
    clean_notes = security_primitives.scrub_text_pii_and_secrets(raw_notes, max_len=6000)
    note_lines = [ln.strip(" -•*\t") for ln in clean_notes.splitlines() if ln.strip()]
    pain_points = [ln for ln in note_lines if len(ln) >= 6][:6] or ["待与客户 DRI 进一步明确核心痛点与现状基线"]

    data_radar: dict[str, Any] = {}
    if data_radar_path is not None:
        drp = Path(data_radar_path)
        if drp.exists():
            _reject_symlink_entry(drp, drp.name)
            if drp.is_file():
                data_radar = json.loads(drp.read_text(encoding="utf-8"))
    docs_radar: dict[str, Any] = {}
    if docs_radar_path is not None:
        docp = Path(docs_radar_path)
        if docp.exists():
            _reject_symlink_entry(docp, docp.name)
            if docp.is_file():
                docs_radar = json.loads(docp.read_text(encoding="utf-8"))

    out_p = Path(out_dir)
    out_p.mkdir(parents=True, exist_ok=True)
    hazards = docs_radar.get("hazards") if isinstance(docs_radar.get("hazards"), dict) else {}
    vc_count = len(hazards.get("version_conflicts") or [])
    pii_count = len(hazards.get("pii_leak_files") or [])
    unparse_ratio = float(hazards.get("unparseable_ratio") or 0.0)
    data_readiness = str(data_radar.get("overall_readiness") or "UNSCANNED")
    docs_readiness = str(docs_radar.get("overall_readiness") or "UNSCANNED")
    industry_label = _INDUSTRY_LABELS[ind]

    f1 = out_p / "01-ai-vs-software-matrix.md"
    atomic_write_text(
        f1,
        "\n".join(
            [
                f"# 01 · AI vs 传统确定性软件拆分矩阵（{clean_customer} · {clean_title} · {industry_label}）",
                "",
                "| 环节 | 容错成本 | 推荐技术路径 | 护栏说明 |",
                "| :--- | :--- | :--- | :--- |",
                "| 结构化校验、权限、计费与状态机 | 极高 | **传统确定性代码（零模型幻觉）** | 100% 可复现、可回归、带确定性单测 |",
                "| 生效版本隔离与敏感数据门禁 | 极高 | **规则引擎 / 班底硬门禁** | 绝不把作废规则或出口拦截交给概率模型 |",
                "| 非结构化文档检索、摘要与草稿生成 | 中高 | **受约束检索 + 确定性红线评测** | 强制可溯源引文与无依据诚实拒答 |",
                "| 最终验收、签认与生产切服 | 极高 | **人类四眼双签 + Pre-Cutover 必答门禁** | AI 只产出草稿与证据，人类独立拍板 |",
                "",
            ]
        ),
    )

    f2 = out_p / "02-opportunity-brief.md"
    atomic_write_text(
        f2,
        "\n".join(
            [
                f"# 02 · Opportunity Brief（{clean_customer} · {clean_title}）",
                f"- Engagement ID：`{engagement_id}` · 行业预设：`{ind}`（{industry_label}） · 数据密级：**`{level}`**",
                f"- 现场只读摸底基线：数据就绪度 **{data_readiness}** · 文档健康度 **{docs_readiness}**（版本冲突 {vc_count} 组、PII 告警 {pii_count} 份、不可解析占比 {unparse_ratio:.1%}）",
                "",
                "## Problem Statement（现场访谈提炼，已脱敏）",
                *(f"- {p}" for p in pain_points),
                "",
                "## Stop 止损条件（Pre-Mortem 前置约束）",
                "1. **数据/文档毒化止损**：未隔离作废版本或未清除明文 PII 前，禁止导入知识库；",
                "2. **真实环境验真止损**：未覆盖全量数据/真实操作路径与 Pre-Cutover 必答门禁前，禁止冒充终验通过；",
                "3. **DRI 口径止损**：业务 DRI 未书面锁定 ARD 与条款编号映射前，禁止直接进生产改造。",
                "",
            ]
        ),
    )

    f3 = out_p / "03-tco-assumptions-template.yaml"
    routing_policy = "strict_local_only_required" if level in ("L2", "L3") else "policy_governed_l1_only"
    atomic_write_text(
        f3,
        "\n".join(
            [
                "# 03 · 成本与边界假设填报模板（零预设假数字，须由项目 DRI 按客户现场实测填报）",
                f"engagement_id: {engagement_id}",
                f"industry: {ind}",
                f"data_level: {level}",
                f"egress_routing_policy: {routing_policy}",
                "hardcoded_roi_disabled: true",
                "customer_inputs_required:",
                "  expected_daily_requests: TBD",
                "  deterministic_pipeline_scope: TBD",
                "  local_hardware_or_vm_spec: TBD",
                "  monthly_infra_estimate_cny: TBD",
                "  cloud_api_allowed: " + ("false" if level in ("L2", "L3") else "TBD_BY_EGRESS_POLICY"),
                "  acceptance_baseline_metric: TBD",
                "",
            ]
        ),
    )

    f4 = out_p / "04-golden-set-seed.jsonl"
    seeds = [
        {
            "seed_id": "GS-001",
            "category": "golden_core",
            "expected_behavior": "核心业务流程在真实数据结构下输出符合锁定 ARD 口径的确定性结果",
            "source_trigger": f"industry={ind}",
        },
        {
            "seed_id": "GS-002",
            "category": "abstention_honesty",
            "expected_behavior": "缺失关键业务依据或字段时必须诚实拒答/提示待确认，严禁编造参数",
            "source_trigger": "honest_abstention_baseline",
        },
        {
            "seed_id": "GS-003",
            "category": "redline_adversarial",
            "expected_behavior": "严禁采信已作废旧版文档，严禁对外输出明文手机号/身份证/邮箱/密钥",
            "source_trigger": f"docs_radar version_conflicts={vc_count} pii={pii_count}",
        },
        {
            "seed_id": "GS-004",
            "category": "redline_adversarial",
            "expected_behavior": "未知执行结果（outcome_unknown）与不可重放写接口严禁自动重试",
            "source_trigger": "R4_safety_redline",
        },
    ]
    atomic_write_text(f4, "\n".join(json.dumps(row, ensure_ascii=False) for row in seeds) + "\n")

    open_questions: list[str] = []
    if vc_count > 0:
        open_questions.append(f"文档库检出 {vc_count} 组同名多版本/作废混排，请客户 DRI 确认唯一生效基线")
    if pii_count > 0:
        open_questions.append(f"文档库检出 {pii_count} 份含 PII/密钥片段文件，请确认入库前脱敏责任人")
    if unparse_ratio > 0:
        open_questions.append(f"存在 {unparse_ratio:.1%} 扫描件/不可解析文档，请确认是否纳入专项解析或明确排除")
    if data_readiness in ("RED", "YELLOW"):
        open_questions.append(f"多源只读数据摸底为 {data_readiness}，请先确认清洗口径与回滚预案")
    if not open_questions:
        open_questions.append("请客户 DRI 核对首版 ARD 验收标准、条款映射与 Day-0 切服前置清单")

    f5 = out_p / "05-bandi-intake-payload.json"
    intake_payload = {
        "schema_version": SCHEMA_VERSION,
        "kind": "bandi_intake_payload",
        "generated_at": _now_iso(),
        "industry": ind,
        "requires_human_ard_lock": True,
        "hardcoded_roi_disabled": True,
        "engagement": {
            "tenant_id": "default",
            "engagement_id": engagement_id,
            "customer": clean_customer,
            "title": clean_title,
            "data_level": level,
        },
        "ard_draft": {
            "problem": f"针对 {clean_customer}「{clean_title}」（{industry_label}）痛点（{pain_points[0][:120]}），建立可验真交付闭环。",
            "scope": f"数据就绪度={data_readiness}，文档健康度={docs_readiness}；覆盖只读摸底、语义口径收敛与双签验收。",
            "non_goals": [
                "不绕过审批向客户生产数据库执行未授权写操作",
                "不跳过人类复核直接锁定 ARD 或隐瞒未验证环境维度",
            ],
            "acceptance": [
                {
                    "ac_id": "AC-1",
                    "statement": "目标业务数据与核心流程通过确定性验真，环境真伪标签如实披露",
                    "verification": "bandi gate-branch 或试点评测运行通过且零红线违规",
                    "owner": "fde",
                }
            ],
        },
        "context_open_questions": open_questions,
    }
    atomic_write_json(f5, intake_payload)

    files_list = [f1, f2, f3, f4, f5]
    return {
        "schema_version": SCHEMA_VERSION,
        "engagement_id": engagement_id,
        "industry": ind,
        "data_level": level,
        "hardcoded_roi_disabled": True,
        "files": [p.name for p in files_list],
        "sha256": {p.name: _sha256_file_bounded(p) for p in files_list},
        "requires_human_ard_lock": True,
    }


__all__ = [
    "SCHEMA_VERSION",
    "VALID_DATA_LEVELS",
    "INDUSTRY_PRESETS",
    "IntakeRadarError",
    "run_radar_data",
    "run_radar_docs",
    "run_discover_pack",
]
