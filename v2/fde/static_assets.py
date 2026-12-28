"""双前端静态资源加速层（v4.0 Wave 3 · 预压缩 `.br`/`.gz` + 强 `ETag` / `304 Not Modified` + 哈希资产 `immutable`）。

设计边界：
1. 纯 Python 标准库，零额外依赖，兼容 `FdeHandler._serve_fde_ui` 与 `portal.http_support.serve_portal_static`；
2. 强 `ETag` 基于 `(resolved_path, size, mtime_ns)` 进程内有界缓存（命中 304 时零文件字节读取）；
3. 支持 Vite 构建期生成的同目录预压缩 `<asset>.br` / `<asset>.gz`（按 `Accept-Encoding` 优先 `br` 再 `gzip`，
   设置 `Content-Encoding` + `Vary: Accept-Encoding` + 按编码区分 ETag 后缀符合 RFC 9110）；
4. 严守路径囚禁：预压缩伴生文件同样校验位于 `root` 内且非符号链接，`.html` 永不缓存（`no-store`），
   `assets/` 下带哈希指纹的静态文件设置 `private, max-age=31536000, immutable`。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
import threading
from typing import Any

COMPRESSIBLE_SUFFIXES: frozenset[str] = frozenset({".js", ".mjs", ".css", ".html", ".svg", ".json", ".txt"})

_ETAG_CACHE_LOCK = threading.Lock()
_ETAG_CACHE: dict[tuple[str, int, int], str] = {}


def _cached_sha16(path: Path) -> tuple[str, int, int]:
    st = path.stat()
    key = (str(path), int(st.st_size), int(st.st_mtime_ns))
    with _ETAG_CACHE_LOCK:
        hit = _ETAG_CACHE.get(key)
    if hit is not None:
        return hit, int(st.st_size), int(st.st_mtime_ns)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    with _ETAG_CACHE_LOCK:
        if len(_ETAG_CACHE) >= 512:
            _ETAG_CACHE.clear()
        _ETAG_CACHE[key] = digest
    return digest, int(st.st_size), int(st.st_mtime_ns)


def _etag_matches(if_none_match: str, etag: str) -> bool:
    raw = str(if_none_match or "").strip()
    if not raw:
        return False
    if raw == "*":
        return True
    target_core = etag.removeprefix("W/").strip()
    for part in raw.split(","):
        cand = part.strip().removeprefix("W/").strip()
        if cand == target_core:
            return True
    return False


def _choose_precompressed(
    root: Path,
    target: Path,
    *,
    suffix: str,
    accept_encoding: str,
) -> tuple[Path, str]:
    if suffix not in COMPRESSIBLE_SUFFIXES:
        return target, ""
    ae = str(accept_encoding or "").lower()
    if not ae:
        return target, ""
    tokens = {part.split(";", 1)[0].strip() for part in ae.split(",") if part.strip()}
    for enc, ext in (("br", ".br"), ("gzip", ".gz")):
        if enc not in tokens:
            continue
        cand = target.with_name(target.name + ext)
        try:
            if not cand.is_file() or cand.is_symlink():
                continue
            resolved = cand.resolve()
            if root not in resolved.parents and resolved != root:
                continue
            return resolved, enc
        except OSError:
            continue
    return target, ""


def is_hashed_asset(root: Path, target: Path) -> bool:
    try:
        rel = target.relative_to(root).as_posix()
    except ValueError:
        return False
    return rel.startswith("assets/") and target.suffix.lower() != ".html"


def resolve_static_response(
    root: Path,
    target: Path,
    *,
    accept_encoding: str = "",
    if_none_match: str = "",
) -> dict[str, Any]:
    """解析静态文件的协商编码、ETag、304 命中态与缓存头（不抛路径穿越，调用方已完成 root 校验）。"""
    suffix = target.suffix.lower()
    serve_path, encoding = _choose_precompressed(
        root,
        target,
        suffix=suffix,
        accept_encoding=accept_encoding,
    )
    sha16, _size, _mtime = _cached_sha16(serve_path)
    etag = f'"{sha16}-{encoding}"' if encoding else f'"{sha16}"'
    headers: list[tuple[str, str]] = [("ETag", etag)]
    if suffix in COMPRESSIBLE_SUFFIXES:
        headers.append(("Vary", "Accept-Encoding"))
    if encoding:
        headers.append(("Content-Encoding", encoding))
    if suffix == ".html":
        cache_control = "no-store, no-cache, must-revalidate"
    elif is_hashed_asset(root, target):
        cache_control = "private, max-age=31536000, immutable"
    else:
        cache_control = "private, max-age=300"

    if _etag_matches(if_none_match, etag):
        return {
            "status": 304,
            "body": b"",
            "headers": headers,
            "cache_control": cache_control,
            "encoding": encoding,
            "etag": etag,
        }
    return {
        "status": 200,
        "body": serve_path.read_bytes(),
        "headers": headers,
        "cache_control": cache_control,
        "encoding": encoding,
        "etag": etag,
    }


__all__ = [
    "COMPRESSIBLE_SUFFIXES",
    "is_hashed_asset",
    "resolve_static_response",
]
