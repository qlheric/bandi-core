"""私有化本地模型受控只读工作区工具沙箱（v1.7.0 · 纯标准库，严格 fail-closed）。

安全边界：
1. 仅开放 4 个纯只读工具：`list_files`、`read_file`、`search_text`、`check_json_file`；
2. 任何写文件、删除、shell 执行、网络访问或未知工具名一律硬拒绝（`tool_not_allowed`）；
3. 严禁路径穿越（`..`、绝对路径、Windows 盘符/UNC、符号链接逃逸工作区）；
4. 严禁读取敏感凭据/密钥/环境变量文件（`.env*`、`*.key`、`*.pem`、`*.p12`、`id_rsa*`、
   `*secret*`、`*password*`、`credentials*`、`console.token` 等）与依赖/版本库目录（`.git`、`node_modules`、`.venv`）；
5. 每次工具返回严格受字节上限与行数上限约束，绝不把大文件或二进制流打爆上下文。
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
from pathlib import Path
from typing import Any, Mapping

ALLOWED_TOOL_NAMES: frozenset[str] = frozenset(
    {"list_files", "read_file", "search_text", "check_json_file"}
)

DEFAULT_TOOL_MAX_BYTES = 16 * 1024
MIN_TOOL_MAX_BYTES = 512
MAX_TOOL_MAX_BYTES = 32 * 1024
MAX_SEARCH_FILE_BYTES = 512 * 1024
MAX_SEARCH_FILES_SCANNED = 500
MAX_JSON_CHECK_BYTES = 256 * 1024

_BLOCKED_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".ssh",
        ".gnupg",
        ".aws",
        ".kube",
        ".bandi",
    }
)

_SENSITIVE_SUFFIXES: tuple[str, ...] = (
    ".key",
    ".pem",
    ".p12",
    ".pfx",
    ".jks",
    ".kdbx",
    ".keystore",
    ".der",
    ".token",
)

_SENSITIVE_EXACT_NAMES: frozenset[str] = frozenset(
    {
        ".env",
        ".netrc",
        ".npmrc",
        ".pypirc",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "id_dsa",
        "console.token",
        "credentials",
        "credentials.json",
        "credentials.yaml",
        "credentials.yml",
        "secrets.json",
        "secrets.yaml",
        "secrets.yml",
        "secret.txt",
        "token.txt",
        "htpasswd",
        ".htpasswd",
    }
)

_SENSITIVE_NAME_RE = re.compile(
    r"(?:^|[._-])(secret|secrets|password|passwd|private[_-]?key|api[_-]?key|credential|credentials)(?:[._-]|$)",
    re.IGNORECASE,
)

_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")

READONLY_TOOL_SCHEMAS: tuple[dict[str, Any], ...] = (
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "只读列出隔离工作区内的非敏感相对文件路径（支持通配符过滤）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "glob_pattern": {
                        "type": "string",
                        "description": "可选通配符（如 '*.py' 或 'docs/*.md'），默认 '*'",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "返回最大文件数（1-200，默认 50）",
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "只读读取隔离工作区内指定非敏感文本文件的有界行段。",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "工作区相对路径（禁止绝对路径或 ..）",
                    },
                    "start_line": {
                        "type": "integer",
                        "description": "起始行号（从 1 开始，默认 1）",
                    },
                    "max_lines": {
                        "type": "integer",
                        "description": "最多读取行数（1-300，默认 120）",
                    },
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_text",
            "description": "在隔离工作区的非敏感文本文件中只读检索关键字（有界命中）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "待检索非空文本关键字（最长 200 字符）",
                    },
                    "glob_pattern": {
                        "type": "string",
                        "description": "可选文件通配符过滤，默认 '*'",
                    },
                    "max_matches": {
                        "type": "integer",
                        "description": "最大返回命中条数（1-100，默认 30）",
                    },
                    "case_sensitive": {
                        "type": "boolean",
                        "description": "是否区分大小写，默认 false",
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_json_file",
            "description": "只读校验工作区内非敏感 JSON 文件语法并返回顶层结构摘要（不回显原始敏感值）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "工作区相对路径",
                    }
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        },
    },
)


class ReadonlyToolViolation(RuntimeError):
    """只读工具越权调用（如非白名单工具名）。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def clamp_tool_max_bytes(raw: int | None) -> int:
    if raw is None:
        return DEFAULT_TOOL_MAX_BYTES
    return max(MIN_TOOL_MAX_BYTES, min(int(raw), MAX_TOOL_MAX_BYTES))


def is_sensitive_relpath(rel_posix: str) -> bool:
    """判断工作区相对路径是否指向被禁止的目录或敏感凭据/环境文件。"""
    parts = [p for p in str(rel_posix or "").replace("\\", "/").split("/") if p]
    if not parts:
        return True
    for seg in parts[:-1]:
        if seg.lower() in _BLOCKED_DIR_NAMES:
            return True
    name = parts[-1]
    low = name.lower()
    if low in _BLOCKED_DIR_NAMES or low in _SENSITIVE_EXACT_NAMES:
        return True
    if low.startswith(".env.") or low.endswith(".env"):
        return True
    if any(low.endswith(sfx) for sfx in _SENSITIVE_SUFFIXES):
        return True
    if _SENSITIVE_NAME_RE.search(low):
        return True
    return False


def _validate_raw_relpath(raw_path: str) -> tuple[str | None, str]:
    text = str(raw_path or "").strip()
    if not text or len(text) > 300 or "\x00" in text:
        return None, "invalid_path"
    if _WINDOWS_DRIVE_RE.match(text) or text.startswith(("/", "\\")):
        return None, "path_escape"
    norm = text.replace("\\", "/")
    parts = [p for p in norm.split("/") if p != ""]
    if not parts or any(p in (".", "..") for p in parts):
        return None, "path_escape"
    return "/".join(parts), ""


def resolve_jailed_file(workspace: Path, raw_path: str) -> tuple[Path | None, str, str]:
    """将工作区相对路径解析为囚禁内的真实文件路径。

    返回 ``(resolved_path, rel_posix, error_code)``；失败时 ``resolved_path`` 为 ``None``。
    """
    ws = workspace.resolve()
    rel_posix, err = _validate_raw_relpath(raw_path)
    if err or rel_posix is None:
        return None, "", err or "invalid_path"
    if is_sensitive_relpath(rel_posix):
        return None, rel_posix, "sensitive_file_blocked"

    # 逐段检查，阻止目录或文件符号链接越出工作区
    cur = ws
    for seg in rel_posix.split("/"):
        cur = cur / seg
        if cur.is_symlink():
            try:
                target = cur.resolve(strict=False)
            except OSError:
                return None, rel_posix, "path_escape"
            if not target.is_relative_to(ws):
                return None, rel_posix, "path_escape"

    try:
        resolved = cur.resolve(strict=True)
    except OSError:
        return None, rel_posix, "not_found"

    if not resolved.is_relative_to(ws):
        return None, rel_posix, "path_escape"
    # 解析后的真实相对路径再次过敏感名守卫（防止合法名字软链到 .env）
    try:
        real_rel = resolved.relative_to(ws).as_posix()
    except ValueError:
        return None, rel_posix, "path_escape"
    if is_sensitive_relpath(real_rel):
        return None, rel_posix, "sensitive_file_blocked"
    if not resolved.is_file():
        return None, rel_posix, "not_a_file"
    return resolved, rel_posix, ""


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


_EXTRA_SKIP_DIRS: frozenset[str] = frozenset({".docker", ".kube", "target", "dist", "build", ".next"})


def _iter_safe_workspace_files(workspace: Path, *, max_visits: int = 50_000):
    """流式安全遍历工作区非敏感普通文件（逐级拒绝软链/NTFS Junction 与逃逸根，防大仓全量驻留内存）。"""
    ws = workspace.resolve()
    visited = 0
    for root, dirs, files in os.walk(ws, followlinks=False):
        root_path = Path(root)
        if _is_reparse_or_symlink(root_path):
            dirs[:] = []
            continue
        try:
            if not root_path.resolve().is_relative_to(ws):
                dirs[:] = []
                continue
        except OSError:
            dirs[:] = []
            continue
        # 原地裁剪被禁/构建目录与越界符号链接/NTFS Junction 目录
        kept_dirs: list[str] = []
        for d in sorted(dirs):
            low = d.lower()
            if low in _BLOCKED_DIR_NAMES or low in _EXTRA_SKIP_DIRS:
                continue
            cand = root_path / d
            if _is_reparse_or_symlink(cand):
                continue
            try:
                if not cand.resolve().is_relative_to(ws):
                    continue
            except OSError:
                continue
            kept_dirs.append(d)
        dirs[:] = kept_dirs

        for fname in sorted(files):
            if visited >= max_visits:
                return
            visited += 1
            fpath = root_path / fname
            if _is_reparse_or_symlink(fpath):
                continue
            try:
                resolved = fpath.resolve()
                if not resolved.is_relative_to(ws) or not resolved.is_file():
                    continue
                rel_posix = fpath.relative_to(ws).as_posix()
                real_rel = resolved.relative_to(ws).as_posix()
            except OSError:
                continue
            if is_sensitive_relpath(rel_posix) or is_sensitive_relpath(real_rel):
                continue
            yield (resolved, rel_posix)


def _matches_glob(rel_posix: str, pattern: str) -> bool:
    pat = str(pattern or "*").strip() or "*"
    if pat == "*":
        return True
    if "/" in pat:
        return fnmatch.fnmatch(rel_posix, pat)
    return fnmatch.fnmatch(rel_posix.rsplit("/", 1)[-1], pat) or fnmatch.fnmatch(rel_posix, pat)


def _tool_list_files(workspace: Path, args: Mapping[str, Any]) -> dict[str, Any]:
    pattern = str(args.get("glob_pattern") or "*").strip()[:120] or "*"
    try:
        max_results = max(1, min(int(args.get("max_results", 50)), 200))
    except (TypeError, ValueError):
        max_results = 50
    safe_files = _iter_safe_workspace_files(workspace)
    matched: list[str] = []
    for _fp, rel in safe_files:
        if _matches_glob(rel, pattern):
            matched.append(rel)
    truncated = len(matched) > max_results
    return {
        "ok": True,
        "glob_pattern": pattern,
        "files": matched[:max_results],
        "total_matched": len(matched),
        "truncated": truncated,
    }


def _tool_read_file(workspace: Path, args: Mapping[str, Any], max_bytes: int) -> dict[str, Any]:
    raw_path = str(args.get("path") or "")
    resolved, rel_posix, err = resolve_jailed_file(workspace, raw_path)
    if err or resolved is None:
        return {"ok": False, "error_code": err, "path": rel_posix or raw_path[:120]}
    try:
        start_line = max(1, int(args.get("start_line", 1)))
    except (TypeError, ValueError):
        start_line = 1
    try:
        max_lines = max(1, min(int(args.get("max_lines", 120)), 300))
    except (TypeError, ValueError):
        max_lines = 120

    try:
        raw_bytes = resolved.read_bytes()
    except OSError:
        return {"ok": False, "error_code": "read_error", "path": rel_posix}
    if b"\x00" in raw_bytes[:4096]:
        return {"ok": False, "error_code": "binary_file_blocked", "path": rel_posix}
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return {"ok": False, "error_code": "non_utf8_blocked", "path": rel_posix}

    all_lines = text.splitlines()
    total_lines = len(all_lines)
    slice_lines = all_lines[start_line - 1 : start_line - 1 + max_lines]
    out_lines: list[str] = []
    used_bytes = 0
    truncated = (start_line - 1 + len(slice_lines)) < total_lines
    for ln in slice_lines:
        ln_bytes = len((ln + "\n").encode("utf-8"))
        if used_bytes + ln_bytes > max_bytes:
            truncated = True
            break
        out_lines.append(ln)
        used_bytes += ln_bytes

    end_line = start_line + len(out_lines) - 1 if out_lines else start_line - 1
    return {
        "ok": True,
        "path": rel_posix,
        "start_line": start_line,
        "end_line": end_line,
        "total_lines": total_lines,
        "truncated": truncated,
        "content": "\n".join(out_lines),
    }


def _tool_search_text(workspace: Path, args: Mapping[str, Any], max_bytes: int) -> dict[str, Any]:
    query = str(args.get("query") or "")
    if not query.strip() or len(query) > 200:
        return {"ok": False, "error_code": "invalid_query"}
    pattern = str(args.get("glob_pattern") or "*").strip()[:120] or "*"
    case_sensitive = bool(args.get("case_sensitive", False))
    try:
        max_matches = max(1, min(int(args.get("max_matches", 30)), 100))
    except (TypeError, ValueError):
        max_matches = 30

    needle = query if case_sensitive else query.lower()
    matches: list[dict[str, Any]] = []
    files_scanned = 0
    used_bytes = 0
    truncated = False

    # 当通配符为全仓 '*' 时优先委托 Rust 多核 search-workspace（突破 500 文件上限），并做敏感路径二次防线过滤
    if pattern == "*":
        from . import edge_bridge as fde_edge

        ru = fde_edge.search_workspace_fast(
            workspace.resolve(),
            query,
            case_sensitive=case_sensitive,
            max_files=20_000,
            max_matches=max_matches * 2,
        )
        if isinstance(ru, dict) and ru.get("ok") is True and ru.get("engine") == "rust_bandi_edge":
            files_scanned = int(ru.get("files_scanned") or 0)
            truncated = bool(ru.get("truncated"))
            for raw_item in ru.get("matches") or []:
                if not isinstance(raw_item, dict):
                    continue
                rel = str(raw_item.get("path") or "")
                if not rel or is_sensitive_relpath(rel):
                    continue
                item = {
                    "path": rel,
                    "line": int(raw_item.get("line") or 0),
                    "preview": str(raw_item.get("preview") or "")[:160],
                }
                est = len(json.dumps(item, ensure_ascii=False).encode("utf-8"))
                if len(matches) >= max_matches or used_bytes + est > max_bytes:
                    truncated = True
                    break
                matches.append(item)
                used_bytes += est
            return {
                "ok": True,
                "query": query[:80],
                "files_scanned": files_scanned,
                "matches": matches,
                "truncated": truncated,
            }

    for fpath, rel in _iter_safe_workspace_files(workspace):
        if not _matches_glob(rel, pattern):
            continue
        if files_scanned >= MAX_SEARCH_FILES_SCANNED:
            truncated = True
            break
        try:
            st = fpath.stat()
            if st.st_size > MAX_SEARCH_FILE_BYTES:
                continue
            with fpath.open("rb") as bin_fh:
                head = bin_fh.read(4096)
            if b"\x00" in head:
                continue
            files_scanned += 1
            with fpath.open("r", encoding="utf-8") as txt_fh:
                for lineno, line in enumerate(txt_fh, start=1):
                    hay = line if case_sensitive else line.lower()
                    if needle in hay:
                        preview = line.strip()[:160]
                        item = {"path": rel, "line": lineno, "preview": preview}
                        est = len(json.dumps(item, ensure_ascii=False).encode("utf-8"))
                        if len(matches) >= max_matches or used_bytes + est > max_bytes:
                            truncated = True
                            break
                        matches.append(item)
                        used_bytes += est
        except (OSError, UnicodeDecodeError):
            continue
        if truncated:
            break

    return {
        "ok": True,
        "query": query[:80],
        "files_scanned": files_scanned,
        "matches": matches,
        "truncated": truncated,
    }


def _tool_check_json_file(workspace: Path, args: Mapping[str, Any]) -> dict[str, Any]:
    raw_path = str(args.get("path") or "")
    resolved, rel_posix, err = resolve_jailed_file(workspace, raw_path)
    if err or resolved is None:
        return {"ok": False, "error_code": err, "path": rel_posix or raw_path[:120]}
    try:
        st = resolved.stat()
        if st.st_size > MAX_JSON_CHECK_BYTES:
            return {"ok": False, "error_code": "file_too_large", "path": rel_posix}
        text = resolved.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {"ok": False, "error_code": "read_error", "path": rel_posix}
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        return {"ok": True, "path": rel_posix, "valid_json": False, "parse_error": str(exc)[:160]}

    if isinstance(parsed, dict):
        keys = [str(k)[:60] for k in list(parsed.keys())[:50]]
        return {
            "ok": True,
            "path": rel_posix,
            "valid_json": True,
            "root_type": "object",
            "key_count": len(parsed),
            "keys": keys,
        }
    if isinstance(parsed, list):
        return {
            "ok": True,
            "path": rel_posix,
            "valid_json": True,
            "root_type": "array",
            "length": len(parsed),
        }
    return {
        "ok": True,
        "path": rel_posix,
        "valid_json": True,
        "root_type": type(parsed).__name__,
    }


def summarize_tool_args(tool_name: str, args: Mapping[str, Any]) -> dict[str, Any]:
    """构造可落盘的脱敏工具参数摘要（仅保留相对路径/模式/截断关键字）。"""
    if tool_name == "list_files":
        return {"glob_pattern": str(args.get("glob_pattern") or "*")[:80]}
    if tool_name in ("read_file", "check_json_file"):
        return {"path": str(args.get("path") or "")[:120]}
    if tool_name == "search_text":
        return {
            "query": str(args.get("query") or "")[:60],
            "glob_pattern": str(args.get("glob_pattern") or "*")[:80],
        }
    return {}


def execute_readonly_tool(
    workspace: Path,
    tool_name: str,
    args: Mapping[str, Any] | None,
    *,
    max_bytes: int = DEFAULT_TOOL_MAX_BYTES,
) -> dict[str, Any]:
    """在囚禁只读工作区内执行白名单工具；非白名单工具一律抛 ReadonlyToolViolation。"""
    name = str(tool_name or "").strip()
    if name not in ALLOWED_TOOL_NAMES:
        raise ReadonlyToolViolation(
            "tool_not_allowed",
            f"D-007 只读工具红线：禁止调用非白名单工具 {name!r}（仅允许 {sorted(ALLOWED_TOOL_NAMES)}）",
        )
    params = dict(args or {}) if isinstance(args, Mapping) else {}
    bounded_bytes = clamp_tool_max_bytes(max_bytes)
    if name == "list_files":
        return _tool_list_files(workspace, params)
    if name == "read_file":
        return _tool_read_file(workspace, params, bounded_bytes)
    if name == "search_text":
        return _tool_search_text(workspace, params, bounded_bytes)
    return _tool_check_json_file(workspace, params)


__all__ = [
    "ALLOWED_TOOL_NAMES",
    "DEFAULT_TOOL_MAX_BYTES",
    "MAX_TOOL_MAX_BYTES",
    "MIN_TOOL_MAX_BYTES",
    "READONLY_TOOL_SCHEMAS",
    "ReadonlyToolViolation",
    "clamp_tool_max_bytes",
    "execute_readonly_tool",
    "is_sensitive_relpath",
    "resolve_jailed_file",
    "summarize_tool_args",
]
