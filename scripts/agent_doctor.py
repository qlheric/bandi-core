"""班底 Agent CLI 体检（agent doctor）。

只做只读探测：命令是否存在、能否跑 ``--version``、是否在 Orca 的 detectCmd 名单里，
以及登录入口提示。不会登录、不会改配置、不会启动 agent。

用法::

    python scripts/agent_doctor.py
    python scripts/agent_doctor.py --json
    python scripts/agent_doctor.py --strict   # 有核心 CLI 缺失时 exit 1

Orca 的检测名来自 1.4.261 源码中的 ``detectCmd``；``opencode2`` 是本机桌面
OpenCode 2.3.0 的 CLI 入口，不是 npm 包。
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence


@dataclass(frozen=True)
class AgentSpec:
    name: str
    command: str
    label: str
    login: str = ""
    core: bool = False


#: 覆盖本机已装 + Orca 常用支持项；未装项也列出来，避免“看不见就以为没有”。
AGENTS: tuple[AgentSpec, ...] = (
    AgentSpec("claude", "claude", "Claude Code", "claude / login", core=True),
    AgentSpec("codex", "codex", "Codex", "codex login", core=True),
    AgentSpec("cursor", "cursor-agent", "Cursor", "cursor-agent login", core=True),
    AgentSpec("opencode", "opencode", "OpenCode", "opencode auth login", core=True),
    AgentSpec("opencode2", "opencode2", "OpenCode 2 (desktop CLI)", "opencode2 auth login"),
    AgentSpec("kimi", "kimi", "Kimi", "kimi", core=True),
    AgentSpec("hermes", "hermes", "Hermes Agent", "hermes", core=True),
    AgentSpec("qoder", "qodercli", "Qoder CLI", "qodercli"),
    AgentSpec("grok", "grok", "Grok", "grok login"),
    AgentSpec("dsh", "dsh", "DeepSeek Harness", "dsh"),
    AgentSpec("dsh-tui", "dsh-tui", "DSH TUI", "dsh-tui"),
    AgentSpec("zcode", "zcode", "ZCode", "zcode"),
    AgentSpec("gemini", "gemini", "Gemini", "gemini"),
    AgentSpec("qwen", "qwen", "Qwen Code", "qwen"),
    AgentSpec("amp", "amp", "Amp", "amp"),
    AgentSpec("aider", "aider", "Aider", "aider"),
    AgentSpec("goose", "goose", "Goose", "goose"),
    AgentSpec("cline", "cline", "Cline", "cline"),
    AgentSpec("crush", "crush", "Charm Crush", "crush"),
    AgentSpec("droid", "droid", "Droid", "droid"),
    AgentSpec("kilo", "kilo", "Kilocode", "kilo"),
    AgentSpec("pi", "pi", "Pi", "pi"),
    AgentSpec("omp", "omp", "oh-my-pi", "omp"),
    AgentSpec("devin", "devin", "Devin", "devin"),
    AgentSpec("auggie", "auggie", "Auggie", "auggie"),
    AgentSpec("continue", "continue", "Continue", "continue"),
    AgentSpec("codebuff", "codebuff", "Codebuff", "codebuff"),
    AgentSpec("mimo", "mimo", "MiMo Code", "mimo"),
    AgentSpec("antigravity", "agy", "Antigravity", "agy"),
    AgentSpec("copilot", "copilot", "GitHub Copilot", "copilot"),
    AgentSpec("muse", "muse", "Muse", "muse"),
    AgentSpec("freebuff", "freebuff", "Freebuff", "freebuff"),
    AgentSpec("commandcode", "command-code", "Command Code", "command-code"),
    AgentSpec("kiro", "kiro-cli", "Kiro", "kiro-cli"),
    AgentSpec("vibe", "vibe", "Mistral Vibe", "vibe"),
    AgentSpec("openclaude", "openclaude", "OpenClaude", "openclaude"),
    AgentSpec("openclaw", "openclaw", "OpenClaw", "openclaw"),
)

Which = Callable[[str], str | None]
Runner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


def _run_version(cmd: str, *, timeout: int = 8) -> tuple[str, str]:
    """跑 ``--version``；返回 ``(version, error)``。"""

    try:
        path = Path(cmd)
        suffix = path.suffix.lower()
        if suffix in {".cmd", ".bat"}:
            argv = ["cmd", "/c", cmd, "--version"]
        elif suffix == ".ps1":
            argv = [
                "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", cmd, "--version",
            ]
        else:
            argv = [cmd, "--version"]
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return "", f"{type(exc).__name__}: {exc}"
    text = (proc.stdout or proc.stderr or "").strip().splitlines()
    if not text:
        return "", "no version output"
    return text[0].strip()[:120], ""


def probe_agent(
    spec: AgentSpec,
    *,
    which: Which = shutil.which,
    runner: Runner | None = None,
) -> dict[str, object]:
    if runner is None:
        # 保持可注入；默认仍走 _run_version 的 Windows 后缀处理。
        path = which(spec.command)
        if not path:
            return {
                "name": spec.name,
                "command": spec.command,
                "label": spec.label,
                "installed": False,
                "path": "",
                "version": "",
                "error": "not found",
                "login": spec.login,
                "core": spec.core,
            }
        version, error = _run_version(path)
        return {
            "name": spec.name,
            "command": spec.command,
            "label": spec.label,
            "installed": True,
            "path": path,
            "version": version,
            "error": error,
            "login": spec.login,
            "core": spec.core,
        }
    path = which(spec.command)
    if not path:
        return {
            "name": spec.name, "command": spec.command, "label": spec.label,
            "installed": False, "path": "", "version": "", "error": "not found",
            "login": spec.login, "core": spec.core,
        }
    proc = runner([path, "--version"])
    text = (proc.stdout or "").strip().splitlines()
    return {
        "name": spec.name,
        "command": spec.command,
        "label": spec.label,
        "installed": True,
        "path": path,
        "version": text[0].strip()[:120] if text else "",
        "error": "" if text else "no version output",
        "login": spec.login,
        "core": spec.core,
    }


def doctor(
    specs: Iterable[AgentSpec] = AGENTS,
    *,
    which: Which = shutil.which,
    runner: Runner | None = None,
) -> dict[str, object]:
    rows = [probe_agent(spec, which=which, runner=runner) for spec in specs]
    return {
        "rows": rows,
        "installed": sum(1 for row in rows if row["installed"]),
        "missing": sum(1 for row in rows if not row["installed"]),
        "core_missing": [
            str(row["name"]) for row in rows if row["core"] and not row["installed"]
        ],
    }


def render(payload: dict[str, object]) -> str:
    rows = payload.get("rows") or []
    lines = [
        f"{'AGENT':<14} {'INSTALL':<7} {'VERSION':<28} PATH",
        "-" * 96,
    ]
    for row in rows:
        if not isinstance(row, dict):
            continue
        installed = "yes" if row.get("installed") else "NO"
        version = str(row.get("version") or row.get("error") or "")
        lines.append(
            f"{str(row.get('name')):<14} {installed:<7} {version[:28]:<28} {row.get('path') or ''}"
        )
    lines.append("-" * 96)
    lines.append(
        f"installed={payload.get('installed')} missing={payload.get('missing')} "
        f"core_missing={','.join(payload.get('core_missing') or []) or 'none'}"
    )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="班底 Agent CLI 体检")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--strict", action="store_true", help="核心 CLI 缺失时 exit 1")
    args = parser.parse_args(argv)
    payload = doctor()
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render(payload))
    if args.strict and payload.get("core_missing"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
