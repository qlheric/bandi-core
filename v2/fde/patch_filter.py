"""沙箱补丁路径过滤、`.bandi-patch-ignore` 规则解析与大文件透明诊断（v4.4 Change 3 · D-035）。

职责：
1. 统一维护符号链接 / Windows NTFS Junction 越界拦截与敏感目录/后缀黑名单，供 `patch_sandbox` 与
   `workspace_clone` 共享；
2. 安全解析目标工作区根目录可选 `.bandi-patch-ignore`（严禁绝对路径、驱动器盘符与 `..` 越界规则）；
3. 精确记录超过 `MAX_SINGLE_FILE_BYTES`（512 KiB）被跳过的文件明细（路径 + 实际字节数 + 上限 + 忽略建议），
   杜绝编辑超大文件时返回误导性的 `search_not_found`（D-035）。
"""

from __future__ import annotations

import fnmatch
import shutil
import os
from pathlib import Path
import re
from typing import Any, Iterator, Mapping, Sequence

from . import local_readonly_tools

MAX_SHADOW_FILES = 2_000
MAX_SHADOW_BYTES = 32 * 1024 * 1024  # 32 MiB
MAX_SINGLE_FILE_BYTES = 512 * 1024   # 512 KiB
PATCH_IGNORE_FILENAME = ".bandi-patch-ignore"
MAX_IGNORE_RULES = 256
MAX_IGNORE_FILE_BYTES = 32 * 1024

_SAFE_REL_PATH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,239}$")
_SAFE_IGNORE_GLOB_RE = re.compile(r"^[A-Za-z0-9._/*?\[\]-]{1,180}$")
_EXTRA_BLOCKED_SUFFIXES: tuple[str, ...] = (
    ".db", ".db-wal", ".db-shm", ".db-journal",
    ".sqlite", ".sqlite-wal", ".sqlite-shm", ".sqlite-journal",
    ".sqlite3", ".sqlite3-wal", ".sqlite3-shm", ".sqlite3-journal",
    ".dump", ".bak", ".bak.gz", ".sql.gz", ".sql.bz2", ".sql.xz",
    ".exe", ".dll", ".so", ".dylib", ".p8", ".ppk", ".tfstate", ".tfvars",
)
_EXTRA_BLOCKED_DIRS: frozenset[str] = frozenset({".docker", ".kube"})
_EXTRA_BLOCKED_EXACT: frozenset[str] = frozenset({".git", "kubeconfig"})


class PatchFilterError(ValueError):
    """补丁路径过滤或 `.bandi-patch-ignore` 规则非法错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def is_reparse_or_symlink(path: Path) -> bool:
    """拦截 POSIX 符号链接与 Windows NTFS Junction（防止跨工作区目录逃逸）。"""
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


def is_blocked_dir_name(name: str) -> bool:
    low = str(name or "").strip().lower()
    return low in local_readonly_tools._BLOCKED_DIR_NAMES or low in _EXTRA_BLOCKED_DIRS


def is_sensitive_or_blocked_relpath(rel_posix: str) -> tuple[bool, str]:
    clean = str(rel_posix or "").strip().replace("\\", "/")
    if not clean or clean.startswith("/") or ":" in clean or not _SAFE_REL_PATH_RE.match(clean):
        return True, "unsafe_path"
    parts = [p for p in clean.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        return True, "unsafe_path"
    for seg in parts[:-1]:
        if is_blocked_dir_name(seg):
            return True, "sensitive_path_blocked"
    leaf = parts[-1]
    low = leaf.lower()
    if low in local_readonly_tools._SENSITIVE_EXACT_NAMES or low in _EXTRA_BLOCKED_EXACT:
        return True, "sensitive_path_blocked"
    if low == ".env" or low.startswith(".env."):
        if not any(low.endswith(sfx) for sfx in (".example", ".sample", ".template")):
            return True, "sensitive_path_blocked"
    if any(low.endswith(sfx) for sfx in local_readonly_tools._SENSITIVE_SUFFIXES):
        return True, "sensitive_path_blocked"
    if any(low.endswith(sfx) for sfx in _EXTRA_BLOCKED_SUFFIXES):
        return True, "sensitive_path_blocked"
    if local_readonly_tools._SENSITIVE_NAME_RE.search(leaf):
        return True, "sensitive_path_blocked"
    return False, ""


def validate_ignore_pattern(raw_line: str) -> str:
    """校验单条 `.bandi-patch-ignore` 相对通配规则，严禁绝对路径、盘符、反斜杠越界与 `..`。"""
    text = str(raw_line or "").strip()
    if not text or text.startswith("#"):
        return ""
    if "\\" in text or ":" in text or text.startswith(("/", "~")):
        raise PatchFilterError("unsafe_ignore_rule", f".bandi-patch-ignore 禁止绝对路径或盘符规则：{text!r}")
    parts = [p for p in text.rstrip("/").split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        raise PatchFilterError("unsafe_ignore_rule", f".bandi-patch-ignore 禁止包含相对父目录跳转（..）：{text!r}")
    if not _SAFE_IGNORE_GLOB_RE.match(text):
        raise PatchFilterError("unsafe_ignore_rule", f".bandi-patch-ignore 规则含非法字符：{text!r}")
    return text


def load_patch_ignore_rules(workspace: Path) -> tuple[str, ...]:
    """安全加载 `<workspace>/.bandi-patch-ignore`；文件不存在返回空元组，含非法规则 fail-closed 报错。"""
    ws = Path(workspace).resolve()
    cfg = ws / PATCH_IGNORE_FILENAME
    if not cfg.exists() and not cfg.is_symlink():
        return ()
    if is_reparse_or_symlink(cfg):
        raise PatchFilterError("unsafe_ignore_rule", f"{PATCH_IGNORE_FILENAME} 不允许为符号链接")
    resolved = cfg.resolve()
    if not resolved.is_relative_to(ws) or not resolved.is_file():
        raise PatchFilterError("unsafe_ignore_rule", f"{PATCH_IGNORE_FILENAME} 越界或不是普通文件")
    try:
        raw_bytes = resolved.read_bytes()
    except OSError as exc:
        raise PatchFilterError("io_error", f"读取 {PATCH_IGNORE_FILENAME} 失败：{type(exc).__name__}") from None
    if len(raw_bytes) > MAX_IGNORE_FILE_BYTES:
        raise PatchFilterError("unsafe_ignore_rule", f"{PATCH_IGNORE_FILENAME} 超过 {MAX_IGNORE_FILE_BYTES} 字节上限")
    try:
        content = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PatchFilterError("unsafe_ignore_rule", f"{PATCH_IGNORE_FILENAME} 必须为 UTF-8 编码") from exc
    rules: list[str] = []
    for raw_line in content.splitlines():
        rule = validate_ignore_pattern(raw_line)
        if rule:
            rules.append(rule)
            if len(rules) > MAX_IGNORE_RULES:
                raise PatchFilterError("unsafe_ignore_rule", f"{PATCH_IGNORE_FILENAME} 规则条数超过上限 {MAX_IGNORE_RULES}")
    return tuple(rules)


def matches_ignore_rules(rel_posix: str, rules: Sequence[str]) -> bool:
    """判断相对路径（文件或目录）是否命中 `.bandi-patch-ignore` 规则。"""
    if not rules:
        return False
    clean = str(rel_posix or "").strip().replace("\\", "/").lstrip("/")
    if not clean:
        return False
    parts = [p for p in clean.split("/") if p]
    for raw_rule in rules:
        rule = raw_rule.rstrip("/")
        if raw_rule.endswith("/"):
            if clean == rule or clean.startswith(rule + "/"):
                return True
            if "/" not in rule and any(fnmatch.fnmatchcase(seg, rule) for seg in parts):
                return True
            continue
        if "/" in rule:
            if fnmatch.fnmatchcase(clean, rule) or clean.startswith(rule + "/"):
                return True
        else:
            if fnmatch.fnmatchcase(clean, rule) or any(fnmatch.fnmatchcase(seg, rule) for seg in parts):
                return True
    return False


def make_skipped_large_entry(rel_posix: str, size_bytes: int, *, limit_bytes: int = MAX_SINGLE_FILE_BYTES) -> dict[str, Any]:
    return {
        "path": rel_posix,
        "size_bytes": int(size_bytes),
        "limit_bytes": int(limit_bytes),
        "ignore_hint": f"可在 {PATCH_IGNORE_FILENAME} 中添加 `{rel_posix}` 显式忽略，或将大文件拆分为 <= {limit_bytes} 字节模块",
    }


def detect_skipped_large_target(
    rel_posix: str,
    *,
    skipped_large_files: Sequence[Mapping[str, Any]] | None = None,
    workspace: Path | None = None,
    max_single_file_bytes: int = MAX_SINGLE_FILE_BYTES,
) -> dict[str, Any] | None:
    """识别编辑目标是否命中被 512 KiB 单文件上限跳过的超大文件（根治 D-035 误导性 search_not_found）。"""
    clean = str(rel_posix or "").strip().replace("\\", "/")
    if skipped_large_files:
        for item in skipped_large_files:
            if isinstance(item, Mapping) and str(item.get("path") or "").strip().replace("\\", "/") == clean:
                return dict(item)
    if workspace is not None:
        try:
            ws = Path(workspace).resolve()
            cand = ws / clean
            if cand.exists() and not is_reparse_or_symlink(cand):
                resolved = cand.resolve()
                if resolved.is_relative_to(ws) and resolved.is_file():
                    sz = int(resolved.stat().st_size)
                    if sz > max_single_file_bytes:
                        return make_skipped_large_entry(clean, sz, limit_bytes=max_single_file_bytes)
        except OSError:
            return None
    return None


def iter_safe_shadow_source_files(
    ws: Path,
    *,
    stats: dict[str, int] | None = None,
    skipped_large_files: list[dict[str, Any]] | None = None,
    ignore_rules: Sequence[str] = (),
    max_single_file_bytes: int = MAX_SINGLE_FILE_BYTES,
) -> Iterator[tuple[Path, str, int]]:
    """流式遍历工作区内所有合法非符号链接/非敏感/未越界普通文件，并透明记录超大文件明细。"""
    root = Path(ws).resolve()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        cur = Path(dirpath)
        if is_reparse_or_symlink(cur):
            if stats is not None:
                stats["skipped_symlinks"] += 1
            dirnames[:] = []
            continue
        try:
            if not cur.resolve().is_relative_to(root):
                if stats is not None:
                    stats["skipped_symlinks"] += 1
                dirnames[:] = []
                continue
        except OSError:
            if stats is not None:
                stats["skipped_symlinks"] += 1
            dirnames[:] = []
            continue
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            cand = cur / d
            if is_reparse_or_symlink(cand):
                if stats is not None:
                    stats["skipped_symlinks"] += 1
                continue
            if is_blocked_dir_name(d):
                if stats is not None:
                    stats["skipped_sensitive"] += 1
                continue
            try:
                resolved_dir = cand.resolve()
                if not resolved_dir.is_relative_to(root):
                    if stats is not None:
                        stats["skipped_symlinks"] += 1
                    continue
                rel_dir = resolved_dir.relative_to(root).as_posix()
            except (OSError, ValueError):
                if stats is not None:
                    stats["skipped_symlinks"] += 1
                continue
            if ignore_rules and matches_ignore_rules(rel_dir, ignore_rules):
                if stats is not None and "skipped_ignored" in stats:
                    stats["skipped_ignored"] += 1
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for fname in sorted(filenames):
            src = cur / fname
            if is_reparse_or_symlink(src):
                if stats is not None:
                    stats["skipped_symlinks"] += 1
                continue
            try:
                resolved_file = src.resolve()
                if not resolved_file.is_relative_to(root):
                    if stats is not None:
                        stats["skipped_symlinks"] += 1
                    continue
                rel = resolved_file.relative_to(root).as_posix()
            except (OSError, ValueError):
                continue
            if rel == PATCH_IGNORE_FILENAME:
                continue
            if ignore_rules and matches_ignore_rules(rel, ignore_rules):
                if stats is not None and "skipped_ignored" in stats:
                    stats["skipped_ignored"] += 1
                continue
            blocked, _code = is_sensitive_or_blocked_relpath(rel)
            if blocked:
                if stats is not None:
                    stats["skipped_sensitive"] += 1
                continue
            try:
                st = src.stat()
            except OSError:
                continue
            if st.st_size > max_single_file_bytes:
                if stats is not None:
                    stats["skipped_large"] += 1
                if skipped_large_files is not None:
                    skipped_large_files.append(
                        make_skipped_large_entry(rel, int(st.st_size), limit_bytes=max_single_file_bytes)
                    )
                continue
            yield src, rel, int(st.st_size)


def snapshot_safe_tree(
    workspace: Path,
    *,
    max_files: int = MAX_SHADOW_FILES,
    error_cls: type[Exception] = PatchFilterError,
) -> dict[str, str]:
    """计算目标工作区所有非敏感普通文件的相对路径 -> SHA-256 映射。"""
    import hashlib

    ws = Path(workspace).resolve()
    if not ws.is_dir():
        raise error_cls("not_found", f"workspace 目录不存在：{workspace}")  # type: ignore[call-arg]
    hashes: dict[str, str] = {}
    for src, rel, _size in iter_safe_shadow_source_files(ws):
        try:
            hashes[rel] = hashlib.sha256(src.read_bytes()).hexdigest()
        except OSError:
            continue
        if len(hashes) >= max_files:
            return hashes
    return hashes


def copy_clean_shadow_tree(
    workspace: Path,
    shadow_dir: Path,
    *,
    max_files: int = MAX_SHADOW_FILES,
    max_bytes: int = MAX_SHADOW_BYTES,
    error_cls: type[Exception] = PatchFilterError,
) -> dict[str, Any]:
    """创建 `.git`-stripped 洁净影子树并透明记录超大文件与 `.bandi-patch-ignore` 跳过明细。"""
    ws = Path(workspace).resolve()
    if not ws.is_dir():
        raise error_cls("not_found", f"workspace 目录不存在：{workspace}")  # type: ignore[call-arg]
    try:
        ignore_rules = load_patch_ignore_rules(ws)
    except PatchFilterError as exc:
        raise error_cls(exc.code, str(exc)) from None  # type: ignore[call-arg]
    dst_root = Path(shadow_dir).resolve()
    dst_root.mkdir(parents=True, exist_ok=True)
    stats = {
        "copied_files": 0,
        "copied_bytes": 0,
        "skipped_symlinks": 0,
        "skipped_sensitive": 0,
        "skipped_large": 0,
        "skipped_ignored": 0,
    }
    skipped_large_files: list[dict[str, Any]] = []
    for src, rel, fsize in iter_safe_shadow_source_files(
        ws,
        stats=stats,
        skipped_large_files=skipped_large_files,
        ignore_rules=ignore_rules,
    ):
        if stats["copied_files"] + 1 > max_files or stats["copied_bytes"] + fsize > max_bytes:
            raise error_cls(  # type: ignore[call-arg]
                "shadow_limit_exceeded",
                f"工作区安全文件超出沙箱影子树上限（files<={max_files}, bytes<={max_bytes}）",
            )
        dst = (dst_root / rel).resolve()
        if not dst.is_relative_to(dst_root):
            raise error_cls("unsafe_path", f"影子树目标路径越界：{rel}")  # type: ignore[call-arg]
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        stats["copied_files"] += 1
        stats["copied_bytes"] += fsize
    return {
        "shadow_dir": str(dst_root),
        **stats,
        "skipped_large_files": skipped_large_files,
        "ignore_rules_count": len(ignore_rules),
    }


__all__ = [
    "MAX_SHADOW_FILES",
    "MAX_SHADOW_BYTES",
    "MAX_SINGLE_FILE_BYTES",
    "PATCH_IGNORE_FILENAME",
    "PatchFilterError",
    "is_reparse_or_symlink",
    "is_blocked_dir_name",
    "is_sensitive_or_blocked_relpath",
    "validate_ignore_pattern",
    "load_patch_ignore_rules",
    "matches_ignore_rules",
    "make_skipped_large_entry",
    "detect_skipped_large_target",
    "iter_safe_shadow_source_files",
    "snapshot_safe_tree",
    "copy_clean_shadow_tree",
]
