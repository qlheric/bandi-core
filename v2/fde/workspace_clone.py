"""面向外部 Agent 或隔离容器的洁净工作区脱敏克隆内核（v4.4 Change 3 · Layer 2）。

安全边界（纯 Python 标准库，严格 fail-closed，严守 R1 / R2 / R6 纪律）：
1. **物理剥离高敏资产与历史**：剥离 `.git`（目录与 worktree 指针文件）、`.gitmodules`、`.git-credentials`、
   `.env`（除示例模板外）、密钥/证书、云凭据目录（`.aws`/`.ssh`/`.kube`/`.docker`/`.gnupg`）、
   全部数据库与转储文件（`*.db`/`*.sqlite*`/`*.sql*`/`*.dump`/`*.bak`/`*.parquet`/`*.rdb`）、
   构建/依赖缓存（`node_modules`/`.venv`/`venv`/`__pycache__`/`dist`/`build`/`logs`）与符号链接/NTFS Junction；
2. **Fixtures / 样例数据 PII 扫描与双档脱敏**：
   - `redact`（默认）：对命中邮箱、手机号、身份证、密钥或宿主机绝对路径的样例文本文件就地替换为 `[REDACTED_PII]`；
   - `strip`：命中任何 PII/密钥的文件直接整文件剥离不拷贝；
3. **统一出口策略门禁**：当绑定 `engagement_id` 与 `data_dir` 时，克隆前强制经 `egress_guard.enforce_egress(..., channel="workspace_export")`；
4. **零绝对路径清单**：输出确定性 `clone-manifest.json`（含分类剥离计数、脱敏文件记录与 `manifest_sha256`，绝不含宿主机绝对路径）。
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from typing import Any, Mapping

from . import egress_guard
from . import patch_filter
from . import security_primitives

SCHEMA_VERSION = "bandi-workspace-clone/1.0"
MANIFEST_FILENAME = "clone-manifest.json"
PII_MODES: tuple[str, ...] = ("redact", "strip")
DEFAULT_MAX_FILES = 10_000
DEFAULT_MAX_BYTES = 128 * 1024 * 1024  # 128 MiB
MAX_TEXT_SCAN_BYTES = 2 * 1024 * 1024  # 2 MiB

_CLONE_STRIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".aws",
        ".ssh",
        ".kube",
        ".docker",
        ".gnupg",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
        ".next",
        ".nuxt",
        "target",
        "logs",
        ".tox",
        ".eggs",
    }
)
_CLONE_STRIP_EXACT: frozenset[str] = frozenset(
    {
        ".git",
        ".gitmodules",
        ".git-credentials",
        ".netrc",
        "kubeconfig",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "id_dsa",
        "credentials.json",
    }
)
_CLONE_DB_DUMP_SUFFIXES: tuple[str, ...] = (
    ".db",
    ".db-wal",
    ".db-shm",
    ".db-journal",
    ".sqlite",
    ".sqlite-wal",
    ".sqlite-shm",
    ".sqlite-journal",
    ".sqlite3",
    ".sqlite3-wal",
    ".sqlite3-shm",
    ".sqlite3-journal",
    ".sql",
    ".sql.gz",
    ".sql.bz2",
    ".sql.xz",
    ".dump",
    ".bak",
    ".bak.gz",
    ".mdb",
    ".parquet",
    ".rdb",
)
_CLONE_CACHE_SUFFIXES: tuple[str, ...] = (".log", ".pyc", ".pyo", ".tmp")
_FIXTURE_DIR_HINTS: frozenset[str] = frozenset(
    {"fixtures", "fixture", "testdata", "samples", "sample", "mocks", "mock", "seeds", "seed"}
)
_TEXT_SCAN_SUFFIXES: tuple[str, ...] = (
    ".csv",
    ".tsv",
    ".json",
    ".jsonl",
    ".txt",
    ".md",
    ".yaml",
    ".yml",
    ".ini",
    ".cfg",
    ".toml",
    ".example",
    ".sample",
    ".template",
)
_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.IGNORECASE,
)
_BANK_CARD_RE = re.compile(r"(?<!\d)(?:[3456]\d{3}[\s-]?\d{4}[\s-]?\d{4}[\s-]?\d{4}(?:[\s-]?\d{1,3})?)(?!\d)")
_ENV_SECRET_ASSIGN_RE = re.compile(
    r"(?im)^([ \t]*[A-Za-z0-9_]*(?:SECRET|PASSWORD|PASSWD|API_KEY|ACCESS_TOKEN|PRIVATE_KEY|AUTH_TOKEN)[A-Za-z0-9_]*[ \t]*[=:][ \t]*)"
    r"(?!placeholder|changeme|example|dummy|your_|<|\[REDACTED|env:)([^\r\n#\"'\s]{6,}|\"[^\r\n\"]{6,}\"|'[^\r\n']{6,}')"
)
_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pem_private_key", _PEM_BLOCK_RE),
    ("secret_token", security_primitives.SECRET_PATTERN_RE),
    ("email", security_primitives.EMAIL_RE),
    ("cn_phone", security_primitives.CN_PHONE_RE),
    ("cn_id", security_primitives.CN_ID_RE),
    ("abs_path", security_primitives.ABS_PATH_ANYWHERE_RE),
)


def _luhn_valid(digits: str) -> bool:
    if not digits.isdigit() or not (16 <= len(digits) <= 19):
        return False
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        d = int(ch)
        if idx % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


class WorkspaceCloneError(ValueError):
    """洁净工作区克隆路径防呆、出口策略拦截或 IO 错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _classify_strip_reason(rel_posix: str) -> str:
    clean = str(rel_posix or "").strip().replace("\\", "/")
    if not clean or clean.startswith("/") or ":" in clean or any(ord(c) < 32 for c in clean):
        return "unsafe_path"
    parts = [p for p in clean.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        return "unsafe_path"
    for seg in parts[:-1]:
        low_seg = seg.lower()
        if low_seg == ".git":
            return "git_history"
        if low_seg in _CLONE_STRIP_DIRS or patch_filter.is_blocked_dir_name(seg):
            if low_seg in (".aws", ".ssh", ".kube", ".docker", ".gnupg"):
                return "credentials_dir"
            return "cache_or_build_artifact"
    leaf = parts[-1]
    low = leaf.lower()
    if low in (".git", ".gitmodules", ".git-credentials"):
        return "git_history"
    if low == ".env" or low.startswith(".env."):
        if any(low.endswith(sfx) for sfx in (".example", ".sample", ".template")):
            return ""
        return "env_secret"
    if low in _CLONE_STRIP_EXACT or low in patch_filter.local_readonly_tools._SENSITIVE_EXACT_NAMES:
        return "credentials_file"
    if any(low.endswith(sfx) for sfx in _CLONE_DB_DUMP_SUFFIXES):
        return "db_or_dump"
    if any(low.endswith(sfx) for sfx in _CLONE_CACHE_SUFFIXES):
        return "cache_or_build_artifact"
    if any(low.endswith(sfx) for sfx in patch_filter.local_readonly_tools._SENSITIVE_SUFFIXES):
        return "credentials_file"
    if any(low.endswith(sfx) for sfx in patch_filter._EXTRA_BLOCKED_SUFFIXES):
        return "credentials_file"
    if patch_filter.local_readonly_tools._SENSITIVE_NAME_RE.search(leaf):
        return "credentials_file"
    return ""


def _is_fixture_dir_relpath(rel_posix: str) -> bool:
    parts = [p.lower() for p in rel_posix.split("/") if p]
    return any(seg in _FIXTURE_DIR_HINTS for seg in parts[:-1])


def _should_scan_text_for_pii(rel_posix: str) -> bool:
    parts = [p.lower() for p in rel_posix.split("/") if p]
    if not parts:
        return False
    leaf = parts[-1]
    if _is_fixture_dir_relpath(rel_posix):
        return True
    return any(leaf.endswith(sfx) for sfx in _TEXT_SCAN_SUFFIXES)


def _decode_scannable_text(raw: bytes) -> tuple[str | None, str]:
    """解码 UTF-8 / UTF-16 文本；若属于不可扫描二进制返回 (None, '')。"""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16"), "utf-16"
        except UnicodeDecodeError:
            return None, ""
    if b"\x00" in raw[:4096]:
        return None, ""
    return raw.decode("utf-8", errors="replace"), "utf-8"


def _redact_text_pii(text: str) -> tuple[str, int, list[str]]:
    redacted = text
    total_hits = 0
    kinds: list[str] = []
    for kind, pattern in _PII_PATTERNS:
        redacted, count = pattern.subn("[REDACTED_PII]", redacted)
        if count > 0:
            total_hits += count
            kinds.append(kind)
    # 银行卡号（16-19 位经 Luhn 校验，防误伤普通时间戳/长 ID）
    card_hits = 0

    def _card_sub(m: re.Match[str]) -> str:
        nonlocal card_hits
        digits = re.sub(r"[\s-]", "", m.group(0))
        if _luhn_valid(digits):
            card_hits += 1
            return "[REDACTED_PII]"
        return m.group(0)

    redacted = _BANK_CARD_RE.sub(_card_sub, redacted)
    if card_hits > 0:
        total_hits += card_hits
        kinds.append("bank_card")

    # 通用密钥/口令赋值（保留键名，仅脱敏非占位符值）
    assign_hits = 0

    def _assign_sub(m: re.Match[str]) -> str:
        nonlocal assign_hits
        assign_hits += 1
        return f"{m.group(1)}[REDACTED_PII]"

    redacted = _ENV_SECRET_ASSIGN_RE.sub(_assign_sub, redacted)
    if assign_hits > 0:
        total_hits += assign_hits
        kinds.append("secret_assignment")

    return redacted, total_hits, kinds


def _canonical_sha256(payload: Mapping[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def clone_clean_workspace(
    source_dir: Path,
    dest_dir: Path,
    *,
    pii_mode: str = "redact",
    engagement_id: str = "",
    data_dir: Path | None = None,
    max_files: int = DEFAULT_MAX_FILES,
    max_bytes: int = DEFAULT_MAX_BYTES,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """生成剥离 `.git`/凭据/数据库转储/缓存且脱敏 fixtures PII 的洁净工作区副本。"""
    clean_mode = str(pii_mode or "redact").strip().lower()
    if clean_mode not in PII_MODES:
        raise WorkspaceCloneError("invalid", f"pii_mode 必须是 {PII_MODES}")

    src_root = Path(source_dir).resolve()
    if not src_root.is_dir():
        raise WorkspaceCloneError("not_found", "源工作区目录不存在")
    dst_root = Path(dest_dir).resolve()
    if dst_root == src_root or dst_root.is_relative_to(src_root) or src_root.is_relative_to(dst_root):
        raise WorkspaceCloneError("unsafe_destination", "目标目录不得与源工作区相同或互相包含")
    if dst_root.exists():
        if patch_filter.is_reparse_or_symlink(dst_root) or not dst_root.is_dir():
            raise WorkspaceCloneError("unsafe_destination", "目标路径已存在且不是普通空目录")
        if any(dst_root.iterdir()):
            raise WorkspaceCloneError("destination_not_empty", "目标目录非空，请指定全新或空白目录")

    egress_decision: dict[str, Any] | None = None
    if engagement_id:
        if data_dir is None:
            raise WorkspaceCloneError("invalid", "绑定 engagement_id 时必须提供 data_dir")
        try:
            egress_decision = egress_guard.enforce_egress(
                Path(data_dir),
                engagement_id,
                channel="workspace_export",
                env=env,
            )
        except egress_guard.EgressGuardError as exc:
            raise WorkspaceCloneError(exc.code, str(exc)) from None

    dst_root.mkdir(parents=True, exist_ok=True)
    stripped_counts: dict[str, int] = {}
    stripped_samples: list[dict[str, str]] = []
    redacted_files: list[dict[str, Any]] = []
    copied_files = 0
    copied_bytes = 0

    def _record_strip(rel: str, reason: str) -> None:
        stripped_counts[reason] = stripped_counts.get(reason, 0) + 1
        if len(stripped_samples) < 200:
            stripped_samples.append({"path": rel, "reason": reason})

    for dirpath, dirnames, filenames in os.walk(src_root, followlinks=False):
        cur = Path(dirpath)
        if patch_filter.is_reparse_or_symlink(cur):
            dirnames[:] = []
            continue
        try:
            if not cur.resolve().is_relative_to(src_root):
                dirnames[:] = []
                continue
        except OSError:
            dirnames[:] = []
            continue

        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            cand = cur / d
            rel_d = cand.relative_to(src_root).as_posix()
            if patch_filter.is_reparse_or_symlink(cand):
                _record_strip(rel_d, "symlink_or_junction")
                continue
            low_d = d.lower()
            if low_d == ".git":
                _record_strip(rel_d, "git_history")
                continue
            if low_d in _CLONE_STRIP_DIRS or patch_filter.is_blocked_dir_name(d):
                reason = "credentials_dir" if low_d in (".aws", ".ssh", ".kube", ".docker", ".gnupg") else "cache_or_build_artifact"
                _record_strip(rel_d, reason)
                continue
            try:
                if not cand.resolve().is_relative_to(src_root):
                    _record_strip(rel_d, "symlink_or_junction")
                    continue
            except OSError:
                _record_strip(rel_d, "symlink_or_junction")
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            src = cur / fname
            rel = src.relative_to(src_root).as_posix()
            if rel == MANIFEST_FILENAME:
                continue
            if patch_filter.is_reparse_or_symlink(src):
                _record_strip(rel, "symlink_or_junction")
                continue
            try:
                if not src.resolve().is_relative_to(src_root):
                    _record_strip(rel, "symlink_or_junction")
                    continue
            except OSError:
                _record_strip(rel, "symlink_or_junction")
                continue

            strip_reason = _classify_strip_reason(rel)
            if strip_reason:
                _record_strip(rel, strip_reason)
                continue

            try:
                fsize = int(src.stat().st_size)
            except OSError:
                _record_strip(rel, "unreadable")
                continue

            out_bytes: bytes | None = None
            is_fixture = _is_fixture_dir_relpath(rel)
            if _should_scan_text_for_pii(rel):
                if fsize > MAX_TEXT_SCAN_BYTES:
                    # 超过文本扫描上限的样例/数据文件无法确认无 PII，fail-closed 剥离绝不静默出境
                    _record_strip(rel, "fixture_unscannable_stripped")
                    continue
                try:
                    raw = src.read_bytes()
                except OSError:
                    _record_strip(rel, "unreadable")
                    continue
                decoded_text, enc = _decode_scannable_text(raw)
                if decoded_text is None:
                    if is_fixture:
                        # 二进制 fixture（如 xlsx/docx/zip）无法安全就地脱敏，fail-closed 剥离
                        _record_strip(rel, "fixture_unscannable_stripped")
                        continue
                else:
                    cleaned_text, hits, kinds = _redact_text_pii(decoded_text)
                    if hits > 0:
                        if clean_mode == "strip":
                            _record_strip(rel, "fixture_pii_stripped")
                            continue
                        out_bytes = cleaned_text.encode(enc)
                        redacted_files.append({"path": rel, "redactions": hits, "kinds": kinds})
                    else:
                        out_bytes = raw

            write_size = len(out_bytes) if out_bytes is not None else fsize
            if copied_files + 1 > max_files or copied_bytes + write_size > max_bytes:
                shutil.rmtree(dst_root, ignore_errors=True)
                raise WorkspaceCloneError(
                    "clone_limit_exceeded",
                    f"克隆文件超过上限（files<={max_files}, bytes<={max_bytes}）",
                )

            dst = (dst_root / rel).resolve()
            if not dst.is_relative_to(dst_root):
                shutil.rmtree(dst_root, ignore_errors=True)
                raise WorkspaceCloneError("unsafe_path", f"目标相对路径越界：{rel}")
            dst.parent.mkdir(parents=True, exist_ok=True)
            if out_bytes is not None:
                dst.write_bytes(out_bytes)
            else:
                shutil.copyfile(src, dst)
            copied_files += 1
            copied_bytes += write_size

    manifest_core: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "pii_mode": clean_mode,
        "engagement_id": engagement_id or "",
        "egress_policy_applied": (egress_decision or {}).get("effective_policy", "unbound"),
        "zdr_claim_forbidden": True,
        "copied_files": copied_files,
        "copied_bytes": copied_bytes,
        "stripped_total": sum(stripped_counts.values()),
        "stripped_counts": dict(sorted(stripped_counts.items())),
        "stripped_samples": stripped_samples,
        "redacted_files_count": len(redacted_files),
        "redacted_files": redacted_files,
    }
    manifest = {**manifest_core, "manifest_sha256": _canonical_sha256(manifest_core)}
    (dst_root / MANIFEST_FILENAME).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return {"ok": True, "manifest_relpath": MANIFEST_FILENAME, "manifest": manifest}


__all__ = [
    "SCHEMA_VERSION",
    "MANIFEST_FILENAME",
    "PII_MODES",
    "WorkspaceCloneError",
    "clone_clean_workspace",
]
