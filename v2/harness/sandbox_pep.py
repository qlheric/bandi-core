"""空白机无 Docker 安全隔离、凭据剥离环境与命令级 PEP（不可绕过 prompt-user）。"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
from typing import Any, Mapping

from v2.fde import patch_sandbox, workspace_clone

from .abi import HarnessError
from .providers import is_local_endpoint_url

SAFE_SUBPROCESS_ENV_KEYS: tuple[str, ...] = (
    "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP",
    "LANG", "LC_ALL", "PYTHONUTF8", "HOME", "USERPROFILE",
)
_SECRET_KEY_SUBSTRINGS: tuple[str, ...] = (
    "KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "COOKIE", "AUTH",
    "BANDI_", "OPENAI_", "ANTHROPIC_", "DEEPSEEK_", "AWS_", "AZURE_", "GCP_",
)
_DENY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("secret_file_access", re.compile(r"(?:^|[\s/\\])(?:\.env\b|id_rsa\b|\.ssh\b|\.aws\b|credentials\b|\.pem\b|\.key\b)", re.I)),
    ("destructive_root_op", re.compile(r"\b(?:rm\s+-rf\s+[/\\]|format\s+[a-z]:|mkfs\b|shutdown\b|reboot\b|del\s+/[sqf]\s+[a-z]:\\)", re.I)),
    ("parent_traversal", re.compile(r"(?:^|[\s'\"=/\\])\.\.(?:[/\\]|$)")),
)
_PROMPT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("network_command", re.compile(r"\b(?:curl|wget|invoke-webrequest|iwr|irm|nc|ncat|ssh|scp|sftp|ftp|telnet|ping)\b", re.I)),
    ("git_remote_or_rewrite", re.compile(r"\bgit\s+(?:push|pull|fetch|clone|remote|reset\s+--hard|clean\s+-f|rebase|commit|checkout\s+-f)\b", re.I)),
    ("package_install", re.compile(r"\b(?:pip|pip3|uv|npm|pnpm|yarn|cargo|go)\s+(?:install|add|publish|upgrade|uninstall)\b", re.I)),
    ("delete_or_shell_meta", re.compile(r"(?:\b(?:rm|del|rmdir|remove-item|powershell|pwsh|cmd|bash|sh)\b|[;&|`$<>])", re.I)),
)
_AUTO_ALLOW_HEADS: frozenset[str] = frozenset({
    "pytest", "python", "python3", "node", "ls", "dir", "cat", "head", "tail", "rg", "grep", "findstr", "git",
})
_SAFE_GIT_SUBCOMMANDS: frozenset[str] = frozenset({"status", "diff", "log", "show"})
_SAFE_PYTHON_MODULES: frozenset[str] = frozenset({"pytest", "unittest", "py_compile"})


def build_sanitized_env(base_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """构造零凭据子进程环境变量字典（物理剥离全部 API Key / Token / BANDI_*）。"""
    source = os.environ if base_env is None else base_env
    clean: dict[str, str] = {"PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    for k in SAFE_SUBPROCESS_ENV_KEYS:
        if k in source and source[k] and not any(s in k.upper() for s in _SECRET_KEY_SUBSTRINGS):
            clean[k] = str(source[k])
    return clean


def prepare_isolated_sandbox(
    *,
    data_dir: Path,
    engagement_id: str,
    session_id: str,
    source_workspace: Path | None,
    base_url: str,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """物理隔离执行目录：公网 BYO-API 绝不挂载原 workspace，强制走 workspace_clone 脱敏副本。"""
    is_local = is_local_endpoint_url(base_url)
    sandbox_root = Path(tempfile.mkdtemp(prefix=f"bandi-harness-{session_id[:12]}-")).resolve()
    if source_workspace is None:
        return {"sandbox_dir": str(sandbox_root), "workspace_mode": "empty_isolated_sandbox", "baseline_snapshot": {}, "clone_manifest": None}

    src = Path(source_workspace).resolve()
    if not src.is_dir():
        raise HarnessError("invalid_workspace", "目标工作区目录不存在")

    if not is_local:
        dest = sandbox_root / "sanitized_ws"
        try:
            manifest = workspace_clone.clone_clean_workspace(
                src, dest, pii_mode="redact", engagement_id=engagement_id, data_dir=Path(data_dir), env=env,
            )
        except workspace_clone.WorkspaceCloneError as exc:
            raise HarnessError(exc.code, f"公网模型沙箱脱敏克隆被拒：{exc}") from exc
        return {
            "sandbox_dir": str(dest), "workspace_mode": "sanitized_clone",
            "baseline_snapshot": patch_sandbox.snapshot_safe_workspace_tree(dest),
            "clone_manifest": {
                "copied_files": manifest.get("copied_files", 0),
                "stripped_total": manifest.get("stripped_total", 0),
                "pii_redacted_files": manifest.get("pii_redacted_files", 0),
            },
        }

    dest = sandbox_root / "shadow_ws"
    patch_sandbox.create_clean_shadow_copy(src, dest)
    return {
        "sandbox_dir": str(dest), "workspace_mode": "isolated_shadow_copy",
        "baseline_snapshot": patch_sandbox.snapshot_safe_workspace_tree(dest), "clone_manifest": None,
    }


def evaluate_shell_pep(command: str, sandbox_dir: Path) -> dict[str, str]:
    """命令级 PEP 裁决器：allow | prompt_user | deny（默认 fail-closed 走 prompt_user）。"""
    raw = str(command or "").strip()
    if not raw or len(raw) > 800:
        return {"decision": "deny", "reason": "空命令或长度超限（> 800 字符）"}
    for tag, pat in _DENY_PATTERNS:
        if pat.search(raw):
            return {"decision": "deny", "reason": f"PEP 物理阻断高危命令（{tag}）"}
    for tag, pat in _PROMPT_PATTERNS:
        if pat.search(raw):
            return {"decision": "prompt_user", "reason": f"涉及受控高风险动作（{tag}），需人类现时审批"}
    try:
        argv = shlex.split(raw, posix=(os.name != "nt"))
    except ValueError:
        return {"decision": "prompt_user", "reason": "命令引号解析异常，需人类审批"}
    if not argv:
        return {"decision": "deny", "reason": "命令参数为空"}

    head = Path(argv[0]).name.lower().removesuffix(".exe")
    if head not in _AUTO_ALLOW_HEADS:
        return {"decision": "prompt_user", "reason": f"命令 {head!r} 不在自动放行只读/测试白名单，需人类审批"}

    sb_resolved = Path(sandbox_dir).resolve()
    for arg in argv[1:]:
        clean_arg = arg.strip("\"'")
        if re.match(r"^[A-Za-z]:[/\\]|^/", clean_arg):
            try:
                if not Path(clean_arg).resolve().is_relative_to(sb_resolved):
                    return {"decision": "deny", "reason": f"命令参数指向沙箱外路径：{clean_arg}"}
            except OSError:
                return {"decision": "deny", "reason": "非法路径参数"}

    if head == "git":
        if len(argv) < 2 or argv[1].lower() not in _SAFE_GIT_SUBCOMMANDS:
            return {"decision": "prompt_user", "reason": "非只读 git 子命令需人类审批"}
        return {"decision": "allow", "reason": "只读 git 检查"}
    if head in ("python", "python3"):
        if len(argv) >= 3 and argv[1] == "-m" and argv[2] in _SAFE_PYTHON_MODULES:
            return {"decision": "allow", "reason": f"沙箱隔离测试模块 python -m {argv[2]}"}
        return {"decision": "prompt_user", "reason": "任意 Python 脚本执行需人类审批"}
    if head == "node":
        return {"decision": "allow", "reason": "沙箱隔离 node --test"} if "--test" in argv[1:] else {"decision": "prompt_user", "reason": "任意 Node 脚本执行需人类审批"}
    return {"decision": "allow", "reason": f"沙箱只读/测试白名单命令 {head}"}


def run_sandbox_command(command: str, sandbox_dir: Path, *, timeout_s: float = 30.0, approved: bool = False) -> dict[str, Any]:
    """在剥离凭据的隔离沙箱目录中受控执行 shell 命令（不可绕过 PEP）。"""
    sb = Path(sandbox_dir).resolve()
    if not sb.is_dir():
        raise HarnessError("invalid_sandbox", "沙箱目录不存在")
    verdict = evaluate_shell_pep(command, sb)
    if verdict["decision"] == "deny":
        raise HarnessError("pep_denied", verdict["reason"])
    if verdict["decision"] == "prompt_user" and not approved:
        return {"decision": "prompt_user", "reason": verdict["reason"], "command": str(command).strip()}

    raw_argv = shlex.split(str(command).strip(), posix=(os.name != "nt"))
    argv = [a[1:-1] if len(a) >= 2 and a[0] == a[-1] and a[0] in ('"', "'") else a for a in raw_argv]
    bounded = max(1.0, min(120.0, float(timeout_s)))
    try:
        proc = subprocess.Popen(
            argv, cwd=str(sb), env=build_sanitized_env(),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        )
        raw_out, _ = proc.communicate(timeout=bounded)
        exit_code = int(proc.wait())
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        return {"decision": "executed", "exit_code": -1, "timed_out": True, "output": f"[timeout] 命令超过 {bounded:.0f}s 上限（R4 outcome_unknown）"}
    except OSError as exc:
        return {"decision": "executed", "exit_code": 127, "timed_out": False, "output": f"[exec_error] {type(exc).__name__}: {exc}"}

    text = raw_out.decode("utf-8", errors="replace")
    if len(text) > 12_000:
        text = text[:8000] + "\n...[output truncated]...\n" + text[-3000:]
    return {"decision": "executed", "exit_code": exit_code, "timed_out": False, "output": text}
