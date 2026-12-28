"""沙箱化可验证代码补丁提案引擎（v4.1.0 Wave 2 · Tier-0 零宿主机 RCE + Tier-1 Opt-In Docker）。

安全架构与红线（严格 fail-closed，绝不违反 R3）：
1. **绝对零污染原仓**：永远不修改客户原始工作区，不执行 `git worktree`（杜绝共享父仓 `.git/hooks` 逃逸），
   仅通过白名单逐文件复制创建 `.git`-stripped 洁净临时影子树（跳过全部符号链接与敏感凭据文件）；
2. **面向 8B 本地模型友好的精准编辑协议**：支持结构化 JSON `edits` 或 `SEARCH/REPLACE` 锚定块
   （自动剥离 `<think>` 思考块），要求每个 `search` 片段在目标文件中**精确唯一匹配（==1）**，
   通过标准库 `difflib.unified_diff` 确定性生成规范 `unified.diff` 与 `patch_sha256`；
3. **Tier-0 默认零宿主机命令执行**：
   - Python AST 静态核验（语法、`DP-01` 动态拼接 SQL、`AT-04` 静默吞异常、高危系统命令直调与动态代码求值），
     严格基于语法树节点而非裸关键词（遵守 `keyword-scan-detector` 纪律，注释/文档提及绝不误报）；
   - JSON/TOML 结构校验；
   - Rust `bandi-edge v3.0` 新增行 PII/密钥扫描、修改后文件防注入扫描与符号影响面比对；
   - 可选 Rust WASM 燃料沙箱校验；
   - 诚实分级：显式标注 `verification_tier="tier0_static_and_wasm"`、`runtime_tests_executed=False`；
4. **Tier-1 Opt-In 强隔离 Docker 容器单测验证**：
   - 仅当服务端显式设置 `BANDI_PATCH_DOCKER_VERIFIER=1` 且请求开启时才执行；
   - 镜像名仅由服务端白名单环境变量控制，严禁客户端传入任意镜像；
   - 强制 `--network=none --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m --cap-drop=ALL
     --security-opt no-new-privileges:true --pids-limit=128 --memory=512m --cpus=1.0`，
     零宿主机敏感环境变量透传，超时强杀残留容器。
"""

from __future__ import annotations

import ast
import difflib
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import tomllib
from typing import Any, Mapping, Sequence
import uuid

from . import edge_bridge, local_executor, local_readonly_tools, security_primitives, wasm_sandbox

DOCKER_VERIFIER_ENV = "BANDI_PATCH_DOCKER_VERIFIER"
DOCKER_IMAGE_ENV = "BANDI_PATCH_DOCKER_IMAGE"
DOCKER_ALLOWED_IMAGES_ENV = "BANDI_PATCH_DOCKER_ALLOWED_IMAGES"
DEFAULT_DOCKER_IMAGE = "python:3.14-slim"
DEFAULT_DOCKER_IMAGE_PREFIXES: tuple[str, ...] = (
    "python:3.",
    "bandi-verifier:",
)

MAX_SHADOW_FILES = 2_000
MAX_SHADOW_BYTES = 32 * 1024 * 1024  # 32 MiB
MAX_SINGLE_FILE_BYTES = 512 * 1024   # 512 KiB
MAX_PATCH_FILES = 8
MAX_DIFF_BYTES = 256 * 1024          # 256 KiB
MAX_DIFF_CHANGED_LINES = 800
DEFAULT_DOCKER_TIMEOUT_S = 45.0
MAX_DOCKER_TIMEOUT_S = 120.0
MAX_DOCKER_OUTPUT_CHARS = 4_000

_LOGGER = logging.getLogger(__name__)
_SAFE_REL_PATH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,239}$")
_SAFE_TEST_ARG_RE = re.compile(r"^[A-Za-z0-9._/-]{1,160}$")
_SAFE_IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{1,127}$")
_EXTRA_BLOCKED_SUFFIXES: tuple[str, ...] = (
    ".db",
    ".sqlite",
    ".sqlite3",
    ".dump",
    ".bak",
    ".sql.gz",
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".p8",
    ".ppk",
    ".tfstate",
    ".tfvars",
)
_EXTRA_BLOCKED_DIRS: frozenset[str] = frozenset({".docker", ".kube"})
_EXTRA_BLOCKED_EXACT: frozenset[str] = frozenset({".git", "kubeconfig"})
_SEARCH_REPLACE_BLOCK_RE = re.compile(
    r"(?:^|\n)(?:FILE|PATH)\s*:\s*([^\r\n]+)\r?\n"
    r"<{5,9}\s*SEARCH\r?\n([\s\S]*?)\r?\n={5,9}\r?\n([\s\S]*?)\r?\n>{5,9}\s*REPLACE",
    re.MULTILINE,
)
_DANGEROUS_CALL_NAMES: frozenset[str] = frozenset({"eval", "exec", "compile", "__import__"})
_OS_DANGEROUS_ATTRS: frozenset[str] = frozenset(
    {
        "system",
        "popen",
        "execl",
        "execle",
        "execlp",
        "execlpe",
        "execv",
        "execve",
        "execvp",
        "execvpe",
        "spawnl",
        "spawnle",
        "spawnlp",
        "spawnlpe",
        "spawnv",
        "spawnve",
        "spawnvp",
        "spawnvpe",
    }
)
_SUBPROCESS_CALL_ATTRS: frozenset[str] = frozenset(
    {"run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput"}
)
_SUBPROCESS_ALWAYS_SHELL_ATTRS: frozenset[str] = frozenset({"getoutput", "getstatusoutput"})
_SQL_KW_NAMES: frozenset[str] = frozenset({"sql", "query", "statement", "stmt", "command"})
_UNITTEST_RAN_RE = re.compile(r"\bRan\s+(\d+)\s+tests?\b")
_PYTEST_PASSED_RE = re.compile(r"\b(\d+)\s+passed\b")


def _is_reparse_or_symlink(path: Path) -> bool:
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


def _is_blocked_dir_name(name: str) -> bool:
    low = str(name or "").strip().lower()
    return low in local_readonly_tools._BLOCKED_DIR_NAMES or low in _EXTRA_BLOCKED_DIRS


class PatchSandboxError(ValueError):
    """补丁沙箱路径边界、匹配冲突、静态阻断或容器隔离错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _env_truthy(environ: Mapping[str, str], name: str) -> bool:
    return str(environ.get(name, "") or "").strip().lower() in ("1", "true", "yes", "on")


def _is_sensitive_or_blocked_relpath(rel_posix: str) -> tuple[bool, str]:
    clean = str(rel_posix or "").strip().replace("\\", "/")
    if not clean or clean.startswith("/") or ":" in clean or not _SAFE_REL_PATH_RE.match(clean):
        return True, "unsafe_path"
    parts = [p for p in clean.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        return True, "unsafe_path"
    for seg in parts[:-1]:
        if _is_blocked_dir_name(seg):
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


def _resolve_allowed_docker_image(environ: Mapping[str, str]) -> str:
    raw = str(environ.get(DOCKER_IMAGE_ENV, "") or DEFAULT_DOCKER_IMAGE).strip()
    if not raw or not _SAFE_IMAGE_RE.match(raw):
        raise PatchSandboxError("docker_image_blocked", f"非法 Docker 验证镜像名：{raw!r}")
    custom_allowed_raw = str(environ.get(DOCKER_ALLOWED_IMAGES_ENV, "") or "").strip()
    if custom_allowed_raw:
        allowed_exact = {item.strip() for item in custom_allowed_raw.split(",") if item.strip()}
        if raw in allowed_exact:
            return raw
        raise PatchSandboxError(
            "docker_image_blocked",
            f"镜像 {raw} 不在管理员配置的 {DOCKER_ALLOWED_IMAGES_ENV} 白名单内",
        )
    if any(raw.startswith(pfx) for pfx in DEFAULT_DOCKER_IMAGE_PREFIXES):
        return raw
    raise PatchSandboxError(
        "docker_image_blocked",
        f"镜像 {raw} 不在默认安全白名单前缀（{', '.join(DEFAULT_DOCKER_IMAGE_PREFIXES)}）内",
    )


def _minimal_host_env_for_docker(environ: Mapping[str, str]) -> dict[str, str]:
    """构造零宿主机业务密钥透传的极简 docker CLI 启动环境。"""
    keep_keys = (
        "PATH",
        "Path",
        "SYSTEMROOT",
        "SystemRoot",
        "WINDIR",
        "COMSPEC",
        "DOCKER_HOST",
        "DOCKER_TLS_VERIFY",
        "DOCKER_CERT_PATH",
        "HOME",
        "USERPROFILE",
        "LOCALAPPDATA",
    )
    out: dict[str, str] = {}
    for k in keep_keys:
        val = environ.get(k)
        if val:
            out[k] = val
    return out


def patch_docker_verifier_status(*, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """只读返回 Tier-1 Docker 容器单测验证器开关与受控镜像配置状态（绝不泄露密钥）。"""
    environ = os.environ if env is None else env
    enabled = _env_truthy(environ, DOCKER_VERIFIER_ENV)
    image = str(environ.get(DOCKER_IMAGE_ENV, "") or DEFAULT_DOCKER_IMAGE).strip()
    docker_bin = shutil.which("docker", path=environ.get("PATH") or environ.get("Path"))
    return {
        "enabled": enabled,
        "env_var": DOCKER_VERIFIER_ENV,
        "docker_binary_found": bool(docker_bin),
        "configured_image": image,
        "runners": ["unittest", "pytest"],
        "isolation": {
            "network": "none",
            "rootfs_read_only": True,
            "workspace_mount": "ro",
            "non_root_user": "65534:65534",
            "cap_drop": "ALL",
            "no_new_privileges": True,
            "pids_limit": 128,
            "memory": "512m",
            "host_secrets_passthrough": False,
        },
    }


def snapshot_safe_workspace_tree(workspace: Path, *, max_files: int = MAX_SHADOW_FILES) -> dict[str, str]:
    """计算目标工作区所有非敏感普通文件的相对路径 -> SHA-256 映射（用于验证原仓零污染）。"""
    ws = Path(workspace).resolve()
    if not ws.is_dir():
        raise PatchSandboxError("not_found", f"workspace 目录不存在：{workspace}")
    hashes: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(ws, followlinks=False):
        cur = Path(dirpath)
        if _is_reparse_or_symlink(cur):
            dirnames[:] = []
            continue
        try:
            if not cur.resolve().is_relative_to(ws):
                dirnames[:] = []
                continue
        except OSError:
            dirnames[:] = []
            continue
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            cand = cur / d
            if _is_blocked_dir_name(d) or _is_reparse_or_symlink(cand):
                continue
            try:
                if not cand.resolve().is_relative_to(ws):
                    continue
            except OSError:
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for fname in sorted(filenames):
            fpath = cur / fname
            if _is_reparse_or_symlink(fpath):
                continue
            try:
                if not fpath.resolve().is_relative_to(ws):
                    continue
            except OSError:
                continue
            try:
                rel = fpath.relative_to(ws).as_posix()
            except ValueError:
                continue
            blocked, _code = _is_sensitive_or_blocked_relpath(rel)
            if blocked:
                continue
            try:
                st = fpath.stat()
                if st.st_size > MAX_SINGLE_FILE_BYTES:
                    continue
                hashes[rel] = hashlib.sha256(fpath.read_bytes()).hexdigest()
            except OSError:
                continue
            if len(hashes) >= max_files:
                return hashes
    return hashes


def create_clean_shadow_copy(
    workspace: Path,
    shadow_dir: Path,
    *,
    max_files: int = MAX_SHADOW_FILES,
    max_bytes: int = MAX_SHADOW_BYTES,
) -> dict[str, Any]:
    """创建 `.git`-stripped 洁净影子树：严禁拷贝 .git、符号链接与任何敏感凭据文件。"""
    ws = Path(workspace).resolve()
    if not ws.is_dir():
        raise PatchSandboxError("not_found", f"workspace 目录不存在：{workspace}")
    dst_root = Path(shadow_dir).resolve()
    dst_root.mkdir(parents=True, exist_ok=True)

    copied_files = 0
    copied_bytes = 0
    skipped_symlinks = 0
    skipped_sensitive = 0
    skipped_large = 0

    for dirpath, dirnames, filenames in os.walk(ws, followlinks=False):
        cur = Path(dirpath)
        if _is_reparse_or_symlink(cur):
            skipped_symlinks += 1
            dirnames[:] = []
            continue
        try:
            if not cur.resolve().is_relative_to(ws):
                skipped_symlinks += 1
                dirnames[:] = []
                continue
        except OSError:
            skipped_symlinks += 1
            dirnames[:] = []
            continue
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            cand = cur / d
            if _is_reparse_or_symlink(cand):
                skipped_symlinks += 1
                continue
            if _is_blocked_dir_name(d):
                skipped_sensitive += 1
                continue
            try:
                if not cand.resolve().is_relative_to(ws):
                    skipped_symlinks += 1
                    continue
            except OSError:
                skipped_symlinks += 1
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            src = cur / fname
            if _is_reparse_or_symlink(src):
                skipped_symlinks += 1
                continue
            try:
                if not src.resolve().is_relative_to(ws):
                    skipped_symlinks += 1
                    continue
            except OSError:
                skipped_symlinks += 1
                continue
            try:
                rel = src.relative_to(ws).as_posix()
            except ValueError:
                continue
            blocked, _code = _is_sensitive_or_blocked_relpath(rel)
            if blocked:
                skipped_sensitive += 1
                continue
            try:
                st = src.stat()
            except OSError:
                continue
            if st.st_size > MAX_SINGLE_FILE_BYTES:
                skipped_large += 1
                continue
            if copied_files + 1 > max_files or copied_bytes + st.st_size > max_bytes:
                raise PatchSandboxError(
                    "shadow_limit_exceeded",
                    f"工作区安全文件超出沙箱影子树上限（files<={max_files}, bytes<={max_bytes}）",
                )
            dst = (dst_root / rel).resolve()
            if not dst.is_relative_to(dst_root):
                raise PatchSandboxError("unsafe_path", f"影子树目标路径越界：{rel}")
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            copied_files += 1
            copied_bytes += int(st.st_size)

    return {
        "shadow_dir": str(dst_root),
        "copied_files": copied_files,
        "copied_bytes": copied_bytes,
        "skipped_symlinks": skipped_symlinks,
        "skipped_sensitive": skipped_sensitive,
        "skipped_large": skipped_large,
    }


def parse_patch_edits_from_text(raw_text: str) -> tuple[list[dict[str, str]], str]:
    """从本地模型回复解析规范 SEARCH/REPLACE 编辑清单（支持 JSON 与锚定块双格式，自动剥离 <think>）。"""
    cleaned, _had_think = local_executor.strip_reasoning_blocks(str(raw_text or ""))
    text = cleaned.strip()
    if not text:
        raise PatchSandboxError("invalid", "模型未返回任何补丁编辑指令")

    # 1) 尝试解析 fenced 或裸 JSON（{"edits": [...], "summary": "..."} 或 [...]）
    json_candidates: list[str] = []
    for m in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE):
        json_candidates.append(m.group(1).strip())
    m_obj = re.search(r"\{[\s\S]*\}", text)
    if m_obj:
        json_candidates.append(m_obj.group(0).strip())

    for cand in json_candidates:
        try:
            parsed = json.loads(cand)
        except ValueError:
            continue
        summary = ""
        raw_edits: Any = None
        if isinstance(parsed, dict) and isinstance(parsed.get("edits"), list):
            raw_edits = parsed.get("edits")
            summary = str(parsed.get("summary") or "").strip()[:400]
        elif isinstance(parsed, list):
            raw_edits = parsed
        if isinstance(raw_edits, list) and raw_edits:
            edits = _normalize_edits_list(raw_edits)
            return edits, summary

    # 2) 回退解析锚定块：FILE: path \n <<<<<<< SEARCH \n ... \n ======= \n ... \n >>>>>>> REPLACE
    blocks = list(_SEARCH_REPLACE_BLOCK_RE.finditer(text))
    if blocks:
        raw_list = [
            {
                "path": m.group(1).strip().strip("`'\""),
                "search": m.group(2),
                "replace": m.group(3),
                "rationale": "",
            }
            for m in blocks
        ]
        return _normalize_edits_list(raw_list), ""

    raise PatchSandboxError(
        "invalid_patch_format",
        "无法解析补丁提案：请输出 JSON `{\"edits\":[{\"path\":\"...\",\"search\":\"...\",\"replace\":\"...\"}]}` 或 `FILE: ... <<<<<<< SEARCH ... ======= ... >>>>>>> REPLACE` 块",
    )


def _normalize_edits_list(raw_edits: Sequence[Any]) -> list[dict[str, str]]:
    if not raw_edits:
        raise PatchSandboxError("invalid", "edits 列表不能为空")
    out: list[dict[str, str]] = []
    for idx, item in enumerate(raw_edits):
        if not isinstance(item, Mapping):
            raise PatchSandboxError("invalid", f"edits[{idx}] 必须是对象")
        rel = str(item.get("path") or "").strip().replace("\\", "/")
        blocked, code = _is_sensitive_or_blocked_relpath(rel)
        if blocked:
            raise PatchSandboxError(code, f"禁止修改非法或敏感路径：{rel}")
        if "search" not in item or "replace" not in item:
            raise PatchSandboxError("invalid", f"edits[{idx}] 必须包含 search 与 replace 字段")
        search_val = str(item.get("search") if item.get("search") is not None else "")
        replace_val = str(item.get("replace") if item.get("replace") is not None else "")
        rationale = str(item.get("rationale") or "").strip()[:300]
        if search_val == replace_val:
            raise PatchSandboxError("invalid", f"edits[{idx}] ({rel}) 的 search 与 replace 完全一致，无有效修改")
        out.append(
            {
                "path": rel,
                "search": search_val,
                "replace": replace_val,
                "rationale": rationale,
            }
        )
    unique_files = {e["path"] for e in out}
    if len(unique_files) > MAX_PATCH_FILES:
        raise PatchSandboxError("patch_too_large", f"单次补丁最多修改 {MAX_PATCH_FILES} 个文件（当前 {len(unique_files)} 个）")
    return out


def apply_edits_to_shadow(
    shadow_dir: Path,
    edits: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """在洁净影子树内执行严格唯一匹配 SEARCH/REPLACE，确定性生成规范 unified.diff 与 patch_sha256。"""
    root = Path(shadow_dir).resolve()
    if not root.is_dir():
        raise PatchSandboxError("not_found", "影子树目录不存在")
    norm_edits = _normalize_edits_list(edits)

    # 按文件分组，先读原始内容，全部匹配成功后才一次性写入影子树
    originals: dict[str, str | None] = {}
    working: dict[str, str] = {}
    file_eols: dict[str, str] = {}
    ordered_files: list[str] = []

    for edit in norm_edits:
        rel = edit["path"]
        raw_target = root / rel
        # 逐级拒绝符号链接 / NTFS Junction，防路径逃逸
        probe = root
        for part in Path(rel).parts:
            probe = probe / part
            if probe.exists() and _is_reparse_or_symlink(probe):
                raise PatchSandboxError("unsafe_path", f"禁止通过符号链接或目录联接写入：{rel}")
        target = raw_target.resolve()
        if not target.is_relative_to(root):
            raise PatchSandboxError("unsafe_path", f"目标文件路径越界：{rel}")
        if _is_reparse_or_symlink(target):
            raise PatchSandboxError("unsafe_path", f"禁止通过符号链接写入：{rel}")

        if rel not in originals:
            ordered_files.append(rel)
            if target.exists() and not target.is_file():
                raise PatchSandboxError("invalid", f"目标路径已存在且不是普通文件（例如目录）：{rel}")
            if target.is_file():
                try:
                    raw_bytes = target.read_bytes()
                except OSError as exc:
                    raise PatchSandboxError("io_error", f"读取影子树文件 {rel} 失败：{type(exc).__name__}") from exc
                if len(raw_bytes) > MAX_SINGLE_FILE_BYTES:
                    raise PatchSandboxError("patch_too_large", f"目标文件 {rel} 超过 {MAX_SINGLE_FILE_BYTES} 字节上限")
                if b"\x00" in raw_bytes[:4096]:
                    raise PatchSandboxError("invalid", f"禁止对二进制文件生成文本补丁：{rel}")
                file_eols[rel] = "\r\n" if b"\r\n" in raw_bytes else "\n"
                content = raw_bytes.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
                originals[rel] = content
                working[rel] = content
            else:
                file_eols[rel] = "\n"
                originals[rel] = None
                working[rel] = ""

        search_s = edit["search"].replace("\r\n", "\n").replace("\r", "\n")
        replace_s = edit["replace"].replace("\r\n", "\n").replace("\r", "\n")
        cur_text = working[rel]
        if originals[rel] is None and cur_text == "" and search_s == "":
            working[rel] = replace_s
            continue
        if not search_s:
            raise PatchSandboxError("invalid", f"修改已有文件 {rel} 时 search 锚定文本不能为空")
        count = cur_text.count(search_s)
        if count == 0:
            raise PatchSandboxError(
                "search_not_found",
                f"文件 {rel} 中未找到精确匹配的 search 锚定块，请核对原文缩进与上下文后重试",
            )
        if count > 1:
            raise PatchSandboxError(
                "search_ambiguous",
                f"文件 {rel} 中 search 锚定块命中 {count} 处（必须严格唯一匹配），请补充更多上下文行",
            )
        working[rel] = cur_text.replace(search_s, replace_s, 1)

    diff_sections: list[str] = []
    added_lines_by_file: dict[str, list[tuple[int, str]]] = {}
    total_added = 0
    total_removed = 0

    for rel in ordered_files:
        old_text = originals[rel]
        new_text = working[rel]
        eol = file_eols.get(rel, "\n")
        if len(new_text.encode("utf-8")) > MAX_SINGLE_FILE_BYTES:
            raise PatchSandboxError("patch_too_large", f"修改后的文件 {rel} 超过 {MAX_SINGLE_FILE_BYTES} 字节上限")
        old_lines = (
            []
            if old_text is None
            else [ln + eol for ln in old_text.splitlines()]
        )
        new_lines = [ln + eol for ln in new_text.splitlines()]
        from_label = "/dev/null" if old_text is None else f"a/{rel}"
        to_label = f"b/{rel}"
        udiff = list(
            difflib.unified_diff(
                old_lines,
                new_lines,
                fromfile=from_label,
                tofile=to_label,
                n=3,
            )
        )
        if not udiff:
            continue
        diff_sections.append("".join(udiff))
        added_rows: list[tuple[int, str]] = []
        new_lineno = 0
        in_hunk = False
        for line in udiff:
            if not in_hunk:
                if line.startswith("@@"):
                    in_hunk = True
                    m_hunk = re.search(r"\+(\d+)", line)
                    new_lineno = int(m_hunk.group(1)) if m_hunk else 0
                continue
            if line.startswith("@@"):
                m_hunk = re.search(r"\+(\d+)", line)
                new_lineno = int(m_hunk.group(1)) if m_hunk else 0
                continue
            if line.startswith("\\"):
                continue
            if line.startswith("+"):
                total_added += 1
                added_rows.append((new_lineno, line[1:].rstrip("\r\n")))
                new_lineno += 1
            elif line.startswith("-"):
                total_removed += 1
            else:
                new_lineno += 1
        added_lines_by_file[rel] = added_rows

    if not diff_sections:
        raise PatchSandboxError("invalid", "补丁未产生任何有效文本变更")

    unified_diff = "".join(
        s if s.endswith("\n") else (s + "\n") for s in diff_sections
    )
    diff_bytes = unified_diff.encode("utf-8")
    if len(diff_bytes) > MAX_DIFF_BYTES:
        raise PatchSandboxError("patch_too_large", f"unified.diff 超过 {MAX_DIFF_BYTES} 字节上限")
    if (total_added + total_removed) > MAX_DIFF_CHANGED_LINES:
        raise PatchSandboxError(
            "patch_too_large",
            f"补丁总变更行数 {total_added + total_removed} 超过上限 {MAX_DIFF_CHANGED_LINES}",
        )

    # 校验全部通过后落盘影子树（原仓零触碰；保留原文件行尾风格以便与原仓一致）
    for rel in ordered_files:
        target = (root / rel).resolve()
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(working[rel], encoding="utf-8", newline=file_eols.get(rel, "\n"))
        except OSError as exc:
            raise PatchSandboxError("io_error", f"写入影子树文件 {rel} 失败：{type(exc).__name__}") from exc

    return {
        "unified_diff": unified_diff,
        "patch_sha256": hashlib.sha256(diff_bytes).hexdigest(),
        "changed_files": ordered_files,
        "added_lines_by_file": added_lines_by_file,
        "has_crlf_files": any(v == "\r\n" for v in file_eols.values()),
        "diff_stats": {
            "files_changed": len(ordered_files),
            "lines_added": total_added,
            "lines_removed": total_removed,
            "diff_bytes": len(diff_bytes),
        },
        "edits_applied": len(norm_edits),
    }


def _is_dynamic_sql_arg(node: ast.AST, *, tainted_vars: frozenset[str] = frozenset()) -> bool:
    """判定 SQL execute 参数是否为动态拼接/格式化构造或污点变量（基于 AST 节点，注释零误报）。"""
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        return True
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("format", "join")
    ):
        return True
    if isinstance(node, ast.Name) and node.id in tainted_vars:
        return True
    return False


def _is_silent_except_handler(handler: ast.ExceptHandler) -> bool:
    """判定 Python ExceptHandler 是否仅含 pass / 省略号占位而无日志、重抛或状态处理。"""
    if not handler.body:
        return True
    for stmt in handler.body:
        if isinstance(stmt, ast.Pass):
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis:
            continue
        return False
    return True


def _check_python_ast_redlines(
    rel: str,
    source_text: str,
    added_line_numbers: set[int] | None = None,
) -> list[dict[str, Any]]:
    """纯 Python AST 红线检查（严守 keyword-scan-detector：只检查真实语法树节点，注释/文档字符串绝不误报）。"""
    findings: list[dict[str, Any]] = []
    try:
        tree = ast.parse(source_text, filename=rel)
    except SyntaxError as exc:
        return [
            {
                "rule": "PY-SYNTAX",
                "severity": "error",
                "path": rel,
                "line": int(exc.lineno or 1),
                "message": f"Python 语法错误：{exc.msg}",
            }
        ]

    def _touches_added(node: ast.AST) -> bool:
        if added_line_numbers is None:
            return True
        if not added_line_numbers:
            return False
        start = int(getattr(node, "lineno", 0) or 0)
        end = int(getattr(node, "end_lineno", start) or start)
        return any(start <= ln <= end for ln in added_line_numbers)

    # 追踪模块别名与局部动态拼接 SQL 变量（防止 import os as o / from os import system / 先赋变量再 execute 绕过）
    os_aliases: set[str] = {"os"}
    subprocess_aliases: set[str] = {"subprocess"}
    builtins_aliases: set[str] = {"builtins", "__builtins__"}
    direct_dangerous_funcs: dict[str, str] = {}
    direct_subprocess_funcs: dict[str, str] = {}
    tainted_sql_vars: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound = alias.asname or alias.name
                if alias.name == "os":
                    os_aliases.add(bound)
                elif alias.name == "subprocess":
                    subprocess_aliases.add(bound)
                elif alias.name == "builtins":
                    builtins_aliases.add(bound)
        elif isinstance(node, ast.ImportFrom):
            mod = str(node.module or "")
            for alias in node.names:
                orig = alias.name
                bound = alias.asname or orig
                if mod == "os" and orig in _OS_DANGEROUS_ATTRS:
                    direct_dangerous_funcs[bound] = f"os.{orig}"
                elif mod == "subprocess" and orig in _SUBPROCESS_CALL_ATTRS:
                    direct_subprocess_funcs[bound] = orig
                elif mod == "builtins" and orig in _DANGEROUS_CALL_NAMES:
                    direct_dangerous_funcs[bound] = f"builtins.{orig}"
        elif isinstance(node, ast.Assign):
            if _is_dynamic_sql_arg(node.value):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        tainted_sql_vars.add(tgt.id)
        elif isinstance(node, ast.AugAssign):
            if isinstance(node.target, ast.Name) and isinstance(node.op, ast.Add):
                tainted_sql_vars.add(node.target.id)

    tainted_frozen = frozenset(tainted_sql_vars)

    for node in ast.walk(tree):
        # 1) DP-01: cursor.execute(f"..." / "..." + x / "..." % x / "...".format / "".join / 污点变量 / sql=关键字参数)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("execute", "executemany"):
            if _touches_added(node):
                sql_candidates: list[ast.AST] = []
                if node.args:
                    sql_candidates.append(node.args[0])
                for kw in node.keywords:
                    if kw.arg in _SQL_KW_NAMES:
                        sql_candidates.append(kw.value)
                if any(_is_dynamic_sql_arg(c, tainted_vars=tainted_frozen) for c in sql_candidates):
                    findings.append(
                        {
                            "rule": "DP-01",
                            "severity": "error",
                            "path": rel,
                            "line": int(getattr(node, "lineno", 1) or 1),
                            "message": "检测到非参数化动态拼接 SQL 调用，必须改用占位符参数绑定",
                        }
                    )
        # 2) AT-04: 新增裸 except: pass / except Exception: ...
        if isinstance(node, ast.ExceptHandler) and _is_silent_except_handler(node) and _touches_added(node):
            findings.append(
                {
                    "rule": "AT-04",
                    "severity": "error",
                    "path": rel,
                    "line": int(getattr(node, "lineno", 1) or 1),
                    "message": "检测到静默吞异常（except: pass），必须记录日志、显式处理或重抛",
                }
            )
        # 3) 高危动态代码/Shell 执行器（含别名与间接 getattr 绕过防护）
        if isinstance(node, ast.Call) and _touches_added(node):
            if isinstance(node.func, ast.Name):
                fn = node.func.id
                if fn in _DANGEROUS_CALL_NAMES:
                    findings.append(
                        {
                            "rule": "DP-EXEC",
                            "severity": "error",
                            "path": rel,
                            "line": int(getattr(node, "lineno", 1) or 1),
                            "message": f"补丁引入高危动态执行调用 `{fn}(...)`",
                        }
                    )
                elif fn in direct_dangerous_funcs:
                    findings.append(
                        {
                            "rule": "DP-EXEC",
                            "severity": "error",
                            "path": rel,
                            "line": int(getattr(node, "lineno", 1) or 1),
                            "message": f"补丁通过直接导入引入高危调用 `{direct_dangerous_funcs[fn]}(...)`",
                        }
                    )
                elif fn in direct_subprocess_funcs:
                    orig_attr = direct_subprocess_funcs[fn]
                    has_unsafe_shell = orig_attr in _SUBPROCESS_ALWAYS_SHELL_ATTRS or any(
                        kw.arg == "shell"
                        and not (isinstance(kw.value, ast.Constant) and kw.value.value is False)
                        for kw in node.keywords
                    )
                    if has_unsafe_shell:
                        findings.append(
                            {
                                "rule": "DP-EXEC",
                                "severity": "error",
                                "path": rel,
                                "line": int(getattr(node, "lineno", 1) or 1),
                                "message": f"补丁引入高危子进程 shell 调用 `{orig_attr}(...)`",
                            }
                        )
                elif fn == "getattr" and len(node.args) >= 2:
                    attr_arg = node.args[1]
                    if (
                        isinstance(attr_arg, ast.Constant)
                        and isinstance(attr_arg.value, str)
                        and (attr_arg.value in _DANGEROUS_CALL_NAMES or attr_arg.value in _OS_DANGEROUS_ATTRS)
                    ):
                        findings.append(
                            {
                                "rule": "DP-EXEC",
                                "severity": "error",
                                "path": rel,
                                "line": int(getattr(node, "lineno", 1) or 1),
                                "message": f"补丁通过 getattr 间接引用高危执行函数 `{attr_arg.value}`",
                            }
                        )
            elif isinstance(node.func, ast.Attribute):
                val_id = node.func.value.id if isinstance(node.func.value, ast.Name) else ""
                if val_id in os_aliases and node.func.attr in _OS_DANGEROUS_ATTRS:
                    findings.append(
                        {
                            "rule": "DP-EXEC",
                            "severity": "error",
                            "path": rel,
                            "line": int(getattr(node, "lineno", 1) or 1),
                            "message": f"补丁引入高危进程/命令调用 `{val_id}.{node.func.attr}(...)`",
                        }
                    )
                elif val_id in builtins_aliases and node.func.attr in _DANGEROUS_CALL_NAMES:
                    findings.append(
                        {
                            "rule": "DP-EXEC",
                            "severity": "error",
                            "path": rel,
                            "line": int(getattr(node, "lineno", 1) or 1),
                            "message": f"补丁引入高危动态执行调用 `{val_id}.{node.func.attr}(...)`",
                        }
                    )
                elif (val_id in subprocess_aliases or not val_id) and node.func.attr in _SUBPROCESS_CALL_ATTRS:
                    has_unsafe_shell = node.func.attr in _SUBPROCESS_ALWAYS_SHELL_ATTRS or any(
                        kw.arg == "shell"
                        and not (isinstance(kw.value, ast.Constant) and kw.value.value is False)
                        for kw in node.keywords
                    )
                    if has_unsafe_shell:
                        findings.append(
                            {
                                "rule": "DP-EXEC",
                                "severity": "error",
                                "path": rel,
                                "line": int(getattr(node, "lineno", 1) or 1),
                                "message": "补丁引入 subprocess 启用 shell 模式的命令注入风险面",
                            }
                        )
            elif (
                isinstance(node.func, ast.Call)
                and isinstance(node.func.func, ast.Name)
                and node.func.func.id == "getattr"
                and len(node.func.args) >= 2
            ):
                # 兜底检测 getattr(__builtins__, "eval")("...") 直接调用形态
                attr_arg = node.func.args[1]
                if (
                    isinstance(attr_arg, ast.Constant)
                    and isinstance(attr_arg.value, str)
                    and (attr_arg.value in _DANGEROUS_CALL_NAMES or attr_arg.value in _OS_DANGEROUS_ATTRS)
                ):
                    findings.append(
                        {
                            "rule": "DP-EXEC",
                            "severity": "error",
                            "path": rel,
                            "line": int(getattr(node, "lineno", 1) or 1),
                            "message": f"补丁通过 getattr(...)() 动态调用高危执行函数 `{attr_arg.value}`",
                        }
                    )
    return findings


def verify_patch_tier0(
    shadow_dir: Path,
    *,
    changed_files: Sequence[str],
    added_lines_by_file: Mapping[str, Sequence[tuple[int, str]]],
    before_symbols: Mapping[str, Any] | None = None,
    wasm_check: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Tier-0 默认零宿主机 RCE 静态/AST/Rust/WASM 多维验真（绝不执行目标仓任何脚本）。"""
    root = Path(shadow_dir).resolve()
    blockers: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    for rel in changed_files:
        fpath = (root / rel).resolve()
        if not fpath.is_relative_to(root) or not fpath.is_file():
            blockers.append({"rule": "PATH", "severity": "error", "path": rel, "line": 1, "message": "影子树缺少目标文件"})
            continue
        text = fpath.read_text(encoding="utf-8", errors="replace")
        low = rel.lower()
        added_rows = list(added_lines_by_file.get(rel) or [])
        added_line_nums = {int(ln) for ln, _txt in added_rows if int(ln) > 0}

        # 1) 语法与 AST 静态红线（空集合表示纯删除补丁，不回退扫描既有存量代码）
        if low.endswith(".py"):
            blockers.extend(_check_python_ast_redlines(rel, text, added_line_nums))
        elif low.endswith(".json"):
            try:
                json.loads(text)
            except ValueError as exc:
                blockers.append({"rule": "JSON-SYNTAX", "severity": "error", "path": rel, "line": 1, "message": f"JSON 语法错误：{exc}"})
        elif low.endswith(".toml"):
            try:
                tomllib.loads(text)
            except ValueError as exc:
                blockers.append({"rule": "TOML-SYNTAX", "severity": "error", "path": rel, "line": 1, "message": f"TOML 语法错误：{exc}"})

        # 2) DP-02 & 3) 防注入：均仅对本次真实新增行扫描（防止遗留文件既有注释误拦合法删减补丁）
        for ln_num, ln_text in added_rows:
            if security_primitives.SECRET_PATTERN_RE.search(ln_text):
                blockers.append(
                    {
                        "rule": "DP-02",
                        "severity": "error",
                        "path": rel,
                        "line": ln_num,
                        "message": "新增代码命中疑似硬编码密钥/令牌模式（DP-02 阻断）",
                    }
                )
        if added_rows:
            added_joined = "\n".join(txt for _ln, txt in added_rows) + "\n"
            with tempfile.TemporaryDirectory(prefix="bandi-tier0-pii-") as pii_tmp:
                added_file = Path(pii_tmp) / "added_lines.txt"
                added_file.write_text(added_joined, encoding="utf-8", newline="\n")
                pii_res = edge_bridge.scan_pii_fast(added_file)
                inj = edge_bridge.scan_injection_fast(added_file)
            counts_by_kind = dict(pii_res.get("counts_by_kind") or {})
            blocking_pii = [k for k, v in counts_by_kind.items() if int(v or 0) > 0 and str(k) != "abs_path"]
            if blocking_pii:
                blockers.append(
                    {
                        "rule": "DP-02-PII",
                        "severity": "error",
                        "path": rel,
                        "line": added_rows[0][0],
                        "message": f"新增代码命中敏感 PII/凭据类型：{', '.join(str(k) for k in blocking_pii[:6])}",
                    }
                )
            elif int(counts_by_kind.get("abs_path") or 0) > 0:
                warnings.append(
                    {
                        "rule": "DP-02-PATH-WARN",
                        "severity": "warn",
                        "path": rel,
                        "line": added_rows[0][0],
                        "message": "新增代码包含疑似绝对路径字面量，请人工复核是否硬编码宿主机路径",
                    }
                )

            verdict = str(inj.get("verdict") or "clean")
            if verdict == "blocked_sanitized":
                blockers.append(
                    {
                        "rule": "PROMPT-INJECTION",
                        "severity": "error",
                        "path": rel,
                        "line": added_rows[0][0],
                        "message": f"补丁新增行命中高危提示注入模式（findings={inj.get('total_findings', 1)}）",
                    }
                )
            elif verdict == "warn":
                warnings.append(
                    {
                        "rule": "PROMPT-INJECTION-WARN",
                        "severity": "warn",
                        "path": rel,
                        "line": added_rows[0][0],
                        "message": "补丁新增行包含中危提示语模式，请在人工复核 Diff 时核对注释内容",
                    }
                )

    # 4) Rust bandi-edge 符号影响面比对
    after_sym_res = edge_bridge.list_symbols_fast(root, max_files=2000, max_symbols=2000)
    symbol_impact: dict[str, Any] = {
        "engine": str(after_sym_res.get("engine") or "python_fallback"),
        "changed_file_symbols": [
            {"path": s.get("path"), "kind": s.get("kind"), "name": s.get("name"), "line": s.get("line")}
            for s in (after_sym_res.get("symbols") or [])
            if str(s.get("path") or "") in set(changed_files)
        ][:40],
    }
    if isinstance(before_symbols, Mapping):
        before_set = {
            (str(s.get("path") or ""), str(s.get("kind") or ""), str(s.get("name") or ""))
            for s in (before_symbols.get("symbols") or [])
            if str(s.get("path") or "") in set(changed_files)
        }
        after_set = {
            (str(s.get("path") or ""), str(s.get("kind") or ""), str(s.get("name") or ""))
            for s in (after_sym_res.get("symbols") or [])
            if str(s.get("path") or "") in set(changed_files)
        }
        symbol_impact["added_symbols"] = [f"{p}::{k}:{n}" for p, k, n in sorted(after_set - before_set)][:20]
        symbol_impact["removed_symbols"] = [f"{p}::{k}:{n}" for p, k, n in sorted(before_set - after_set)][:20]

    # 5) 可选 WASM 燃料沙箱校验
    wasm_report: dict[str, Any] | None = None
    if isinstance(wasm_check, Mapping) and wasm_check.get("rel_path") and wasm_check.get("func"):
        rel_w = str(wasm_check["rel_path"]).strip().replace("\\", "/")
        blocked_w, _c = _is_sensitive_or_blocked_relpath(rel_w)
        if blocked_w or not rel_w.lower().endswith(".wasm"):
            blockers.append({"rule": "WASM-PATH", "severity": "error", "path": rel_w, "line": 1, "message": "WASM 路径非法"})
        else:
            wpath = (root / rel_w).resolve()
            if not wpath.is_relative_to(root) or not wpath.is_file():
                blockers.append({"rule": "WASM-MISSING", "severity": "error", "path": rel_w, "line": 1, "message": "WASM 模块不存在"})
            else:
                try:
                    wres = wasm_sandbox.execute_wasm_module(
                        wpath,
                        func=str(wasm_check["func"]),
                        int_args=[int(x) for x in (wasm_check.get("int_args") or ())],
                        fuel_limit=int(wasm_check.get("fuel_limit") or wasm_sandbox.DEFAULT_FUEL_LIMIT),
                    )
                    wasm_report = {"ok": bool(wres.get("ok")), "result": wres.get("result"), "fuel_used": wres.get("fuel_used")}
                    if not wres.get("ok"):
                        blockers.append({"rule": "WASM-FAIL", "severity": "error", "path": rel_w, "line": 1, "message": "WASM 断言执行未通过"})
                except wasm_sandbox.WasmSandboxError as exc:
                    wasm_report = {"ok": False, "code": exc.code, "error": str(exc)}
                    if exc.code == "sandbox_binary_missing":
                        warnings.append({"rule": "WASM-UNAVAILABLE", "severity": "warn", "path": rel_w, "line": 1, "message": str(exc)})
                    else:
                        blockers.append({"rule": "WASM-ERROR", "severity": "error", "path": rel_w, "line": 1, "message": str(exc)})

    passed = len(blockers) == 0
    return {
        "schema_version": "bandi-patch-tier0/1.0",
        "verification_tier": "tier0_static_and_wasm",
        "runtime_tests_executed": False,
        "passed": passed,
        "blocker_count": len(blockers),
        "warning_count": len(warnings),
        "blockers": blockers[:30],
        "warnings": warnings[:20],
        "symbol_impact": symbol_impact,
        "wasm_report": wasm_report,
        "honest_note": "Tier-0 仅执行零宿主机 RCE 的静态 AST/红线/Rust/WASM 验真，未在宿主机运行项目动态单测。",
    }


def _validate_safe_test_targets(targets: Sequence[str]) -> list[str]:
    clean: list[str] = []
    for raw in targets:
        item = str(raw or "").strip().replace("\\", "/")
        if not item:
            continue
        if (
            item.startswith(("/", "-"))
            or ":" in item
            or ".." in item.split("/")
            or not _SAFE_TEST_ARG_RE.match(item)
        ):
            raise PatchSandboxError("unsafe_path", f"非法测试目标路径：{raw!r}")
        clean.append(item)
    return clean[:16]


def verify_patch_tier1_docker(
    shadow_dir: Path,
    *,
    runner: str = "unittest",
    test_targets: Sequence[str] = (),
    timeout_s: float = DEFAULT_DOCKER_TIMEOUT_S,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Tier-1 Opt-In 隔离 Docker 容器单测验证（--network=none --read-only --cap-drop=ALL，零宿主机密钥透传）。"""
    environ = os.environ if env is None else env
    if not _env_truthy(environ, DOCKER_VERIFIER_ENV):
        return {
            "schema_version": "bandi-patch-tier1/1.0",
            "verification_tier": "tier1_docker_isolated",
            "status": "disabled",
            "executed": False,
            "passed": False,
            "reason": f"未启用 {DOCKER_VERIFIER_ENV}=1，已按默认安全策略跳过动态容器单测（仅使用 Tier-0）",
        }

    image = _resolve_allowed_docker_image(environ)
    clean_runner = str(runner or "unittest").strip().lower()
    if clean_runner not in ("unittest", "pytest"):
        raise PatchSandboxError("invalid", "Tier-1 Docker runner 仅允许 unittest 或 pytest")
    safe_targets = _validate_safe_test_targets(test_targets)
    bounded_timeout = max(5.0, min(float(timeout_s), MAX_DOCKER_TIMEOUT_S))

    host_env = _minimal_host_env_for_docker(environ)
    docker_bin = shutil.which("docker", path=host_env.get("PATH") or host_env.get("Path"))
    if not docker_bin:
        return {
            "schema_version": "bandi-patch-tier1/1.0",
            "verification_tier": "tier1_docker_isolated",
            "status": "docker_unavailable",
            "executed": False,
            "passed": False,
            "image": image,
            "reason": "宿主机未找到 docker 可执行文件，无法执行 Tier-1 容器隔离验证",
        }

    container_name = f"bandi-pv-{uuid.uuid4().hex[:12]}"
    mount_src = str(Path(shadow_dir).resolve())
    if clean_runner == "pytest":
        test_cmd = ["python", "-m", "pytest", "-q", "-o", "cache_dir=/tmp/.pytest_cache", *safe_targets]
    else:
        if safe_targets:
            # 统一将 path/to/test_foo.py 转为 unittest 模块或文件路径参数
            test_cmd = ["python", "-m", "unittest", "-v", *safe_targets]
        else:
            test_cmd = ["python", "-m", "unittest", "discover", "-s", ".", "-p", "test_*.py", "-v"]

    cmd = [
        docker_bin,
        "run",
        "--rm",
        "--name",
        container_name,
        "--user",
        "65534:65534",
        "--network=none",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=64m,mode=1777",
        "--cap-drop=ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--pids-limit=128",
        "--memory=512m",
        "--cpus=1.0",
        "-e",
        "PYTHONDONTWRITEBYTECODE=1",
        "-e",
        "HOME=/tmp",
        "-e",
        "PYTHONPATH=/workspace",
        "-v",
        f"{mount_src}:/workspace:ro",
        "-w",
        "/workspace",
        image,
        *test_cmd,
    ]

    started = time.monotonic()
    timed_out = False
    raw_output = ""
    exit_code = -1
    container_started = False

    def _force_remove_container() -> None:
        rm_proc: subprocess.Popen[bytes] | None = None
        try:
            rm_proc = subprocess.Popen(
                [docker_bin, "rm", "-f", container_name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                env=host_env,
            )
            rm_proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            if rm_proc is not None:
                rm_proc.kill()
            _LOGGER.warning("清理隔离容器超时 name=%s", container_name)
        except (OSError, subprocess.SubprocessError) as rm_exc:
            _LOGGER.warning("清理隔离容器失败 name=%s err=%s", container_name, type(rm_exc).__name__)

    try:
        # 严格只读进程退出码判成败（R6 洁净），合并输出仅做脱敏留痕与防零测试伪绿核验
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=host_env,
        )
        container_started = True
        try:
            out_bytes, _ = proc.communicate(timeout=bounded_timeout)
            exit_code = int(proc.wait(timeout=2.0))
            raw_output = (out_bytes or b"").decode("utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            try:
                out_bytes, _ = proc.communicate(timeout=3.0)
                raw_output = (out_bytes or b"").decode("utf-8", errors="replace")
            except subprocess.TimeoutExpired:
                raw_output = ""
    except OSError as exc:
        return {
            "schema_version": "bandi-patch-tier1/1.0",
            "verification_tier": "tier1_docker_isolated",
            "status": "docker_unavailable",
            "executed": False,
            "passed": False,
            "image": image,
            "reason": f"启动隔离 Docker 容器失败：{type(exc).__name__}",
        }
    finally:
        if container_started and (timed_out or exit_code != 0):
            _force_remove_container()

    duration_ms = int((time.monotonic() - started) * 1000)
    safe_excerpt = security_primitives.scrub_text_pii_and_secrets(
        raw_output[-MAX_DOCKER_OUTPUT_CHARS:],
        max_len=MAX_DOCKER_OUTPUT_CHARS,
    )
    tests_executed: int | None = None
    reason = ""
    if clean_runner == "unittest":
        m_ran = _UNITTEST_RAN_RE.search(raw_output)
        if m_ran:
            tests_executed = int(m_ran.group(1))
    else:
        m_pass = _PYTEST_PASSED_RE.search(raw_output)
        if m_pass:
            tests_executed = int(m_pass.group(1))

    if timed_out:
        status = "timeout"
        passed = False
        reason = f"隔离容器单测超过 {bounded_timeout:.0f}s 上限已强杀清理"
    elif exit_code == 125 and ("Cannot connect to the Docker daemon" in raw_output or "Unable to find image" in raw_output):
        status = "docker_unavailable"
        passed = False
        reason = "Docker 守护进程不可达或验证镜像缺失"
    elif (exit_code in (0, 5)) and (tests_executed is None or tests_executed <= 0):
        status = "no_tests"
        passed = False
        reason = "容器内未发现可执行测试用例（Ran 0 tests），拒绝伪绿通过"
    else:
        status = "passed" if exit_code == 0 else "failed"
        passed = exit_code == 0

    return {
        "schema_version": "bandi-patch-tier1/1.0",
        "verification_tier": "tier1_docker_isolated",
        "status": status,
        "executed": status in ("passed", "failed", "timeout", "no_tests"),
        "passed": passed,
        "tests_executed": tests_executed if tests_executed is not None else 0,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "duration_ms": duration_ms,
        "image": image,
        "runner": clean_runner,
        "test_targets": safe_targets,
        "reason": reason,
        "isolation": {
            "network": "none",
            "read_only_rootfs": True,
            "workspace_ro": True,
            "non_root_user": "65534:65534",
            "cap_drop_all": True,
            "host_secrets_stripped": True,
        },
        "output_excerpt": safe_excerpt,
    }


def run_patch_proposal_pipeline(
    workspace: Path,
    edits_or_raw: Sequence[Mapping[str, Any]] | str,
    *,
    run_docker_tests: bool = False,
    docker_runner: str = "unittest",
    docker_test_targets: Sequence[str] = (),
    docker_timeout_s: float = DEFAULT_DOCKER_TIMEOUT_S,
    wasm_check: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """端到端无痕补丁提案流水线：影子树克隆 -> 唯一匹配 Diff -> Tier-0 -> 可选 Tier-1 -> 销毁影子树。"""
    ws = Path(workspace).resolve()
    if not ws.is_dir():
        raise PatchSandboxError("not_found", f"workspace 目录不存在：{workspace}")

    summary_note = ""
    if isinstance(edits_or_raw, str):
        edits, summary_note = parse_patch_edits_from_text(edits_or_raw)
    else:
        edits = _normalize_edits_list(edits_or_raw)

    tmp_root = Path(tempfile.mkdtemp(prefix="bandi-patch-shadow-"))
    shadow_dir = tmp_root / "workspace"
    try:
        shadow_meta = create_clean_shadow_copy(ws, shadow_dir)
        before_symbols = edge_bridge.list_symbols_fast(shadow_dir, max_files=2000, max_symbols=2000)
        applied = apply_edits_to_shadow(shadow_dir, edits)
        tier0 = verify_patch_tier0(
            shadow_dir,
            changed_files=applied["changed_files"],
            added_lines_by_file=applied["added_lines_by_file"],
            before_symbols=before_symbols,
            wasm_check=wasm_check,
        )
        tier1: dict[str, Any] | None = None
        if run_docker_tests:
            if tier0["passed"]:
                tier1 = verify_patch_tier1_docker(
                    shadow_dir,
                    runner=docker_runner,
                    test_targets=docker_test_targets,
                    timeout_s=docker_timeout_s,
                    env=env,
                )
            else:
                tier1 = {
                    "schema_version": "bandi-patch-tier1/1.0",
                    "verification_tier": "tier1_docker_isolated",
                    "status": "skipped_tier0_failed",
                    "executed": False,
                    "passed": False,
                    "reason": "Tier-0 静态/红线校验未通过，已阻断进入 Tier-1 容器执行",
                }

        overall_passed = bool(tier0["passed"]) and (
            True if tier1 is None else (tier1.get("status") == "disabled" or bool(tier1.get("passed")))
        )
        return {
            "schema_version": "bandi-patch-proposal/1.0",
            "readonly_original_workspace": True,
            "auto_applied": False,
            "passed": overall_passed,
            "summary_note": summary_note,
            "unified_diff": applied["unified_diff"],
            "patch_sha256": applied["patch_sha256"],
            "changed_files": applied["changed_files"],
            "diff_stats": applied["diff_stats"],
            "edits_applied": applied["edits_applied"],
            "shadow_meta": {
                "copied_files": shadow_meta["copied_files"],
                "copied_bytes": shadow_meta["copied_bytes"],
                "skipped_symlinks": shadow_meta["skipped_symlinks"],
                "skipped_sensitive": shadow_meta["skipped_sensitive"],
            },
            "tier0_report": tier0,
            "tier1_report": tier1,
            "apply_command_hint": "git apply --check <patch.diff> && git apply <patch.diff>  # 仅在独立人类复核批准后线下手动执行",
        }
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


__all__ = [
    "DOCKER_VERIFIER_ENV",
    "DOCKER_IMAGE_ENV",
    "DOCKER_ALLOWED_IMAGES_ENV",
    "DEFAULT_DOCKER_IMAGE",
    "MAX_SHADOW_FILES",
    "MAX_SHADOW_BYTES",
    "MAX_PATCH_FILES",
    "MAX_DIFF_BYTES",
    "MAX_DIFF_CHANGED_LINES",
    "PatchSandboxError",
    "patch_docker_verifier_status",
    "snapshot_safe_workspace_tree",
    "create_clean_shadow_copy",
    "parse_patch_edits_from_text",
    "apply_edits_to_shadow",
    "verify_patch_tier0",
    "verify_patch_tier1_docker",
    "run_patch_proposal_pipeline",
]
