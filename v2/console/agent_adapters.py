"""Agent 适配器（T4）——把 AgentCard 接到统一执行协议。

## 协议

每个适配器至少：
- `probe()` —— 版本/可用性（只读，不跑业务）
- `run(prompt, model, cwd, timeout_s, readonly)` —— 非交互执行，返回 `AdapterResult`

## 当前接入

| Agent | 实现 | readonly |
|---|---|---|
| Claude Code | 复用 `executors_adapters` 的只读适配器 | ✅ |
| Kimi Code | 复用只读 advisor 适配器 | ✅ |
| Hermes | `hermes chat -q … -Q` | ❌（未证明只读） |
| OpenCode | `opencode-cli run -m …` | ❌（未证明只读） |

**边界**：probe 只读；run 真跑 CLI，会消耗额度；readonly 任务只能交给
`readonly_supported=True` 的适配器，否则明确拒绝（不假装只读）。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from v2.console import executors_adapters
from v2.console.executors_adapters import AdapterResult


class AgentAdapterError(RuntimeError):
    """适配器不可用 / 参数不合法。"""


@dataclass(frozen=True)
class AgentAdapter:
    id: str
    name: str
    command: str
    readonly_supported: bool
    kind: str
    default_model: str = ""
    write_supported: bool = True
    headless: bool = True


_ADAPTERS: dict[str, AgentAdapter] = {
    "claude-code": AgentAdapter("claude-code", "Claude Code", "claude", True, "claude", "claude-opus-5-5", False),
    "kimi-code": AgentAdapter("kimi-code", "Kimi Code", "kimi", True, "kimi", "moonshot-cn/kimi-k3.1-pro", False),
    "codex-cli": AgentAdapter("codex-cli", "Codex CLI", "codex", True, "codex", "gpt-6-astra"),
    "hermes": AgentAdapter("hermes", "Hermes", "hermes", False, "hermes"),
    "opencode": AgentAdapter("opencode", "OpenCode", "opencode", False, "opencode", "opencode/deepseek-v4.1-flash-free"),
    # 以下没有可用的非交互 CLI：明确 unsupported，不假装可派活。
    "cursor-agent": AgentAdapter("cursor-agent", "Cursor Agent", "cursor-agent", True, "cursor", "",
                                 write_supported=True, headless=False),
    "minimax-code": AgentAdapter("minimax-code", "MiniMax Code", "", False, "unsupported", write_supported=False),
    "dsh-lead": AgentAdapter("dsh-lead", "DSH（脑）", "", False, "unsupported", write_supported=False),
}

_OPENCODE_FALLBACK = Path(r"G:\opencode\resources\opencode-cli.exe")
_CURSOR_AGENT_ROOT = Path(
    r"C:\Users\38628\AppData\Roaming\Cursor\User\globalStorage\anysphere.cursor-agent-worker\agent-cli\.local\share\cursor-agent\versions"
)


def _cursor_agent_fallback() -> Path:
    try:
        versions = sorted((item for item in _CURSOR_AGENT_ROOT.iterdir() if item.is_dir()), reverse=True)
    except OSError:
        return Path("")
    for version in versions:
        candidate = version / "cursor-agent.cmd"
        if candidate.is_file():
            return candidate
    return Path("")


def list_adapters() -> list[dict[str, Any]]:
    return [
        {"id": a.id, "name": a.name, "command": a.command,
         "headless": bool(a.command) and a.headless, "readonly_supported": a.readonly_supported,
         "write_supported": a.write_supported}
        for a in _ADAPTERS.values()
    ]


def parse_profile(profile: str) -> tuple[str, str]:
    """把 `agent:opencode|model` 的 profile 部分拆成 (agent_id, model)。"""
    text = str(profile or "").strip()
    agent_id, sep, model = text.partition("|")
    return agent_id.strip(), model.strip() if sep else ""


def get_adapter(agent_id: str) -> AgentAdapter:
    key = str(agent_id or "").strip()
    adapter = _ADAPTERS.get(key)
    if adapter is None:
        raise AgentAdapterError(f"没有这个 Agent 适配器：{agent_id!r}")
    return adapter


def _command_for(adapter: AgentAdapter) -> str:
    if adapter.kind == "opencode":
        if shutil.which(adapter.command):
            return adapter.command
        if _OPENCODE_FALLBACK.is_file():
            return str(_OPENCODE_FALLBACK)
        raise AgentAdapterError("找不到 opencode CLI（PATH 与 G:\\opencode 都没有）")
    if adapter.kind == "cursor":
        fallback = _cursor_agent_fallback()
        if fallback.is_file():
            return str(fallback)
    found = shutil.which(adapter.command)
    if not found:
        raise AgentAdapterError(f"找不到 {adapter.command}（不在 PATH）")
    return found


def probe_agent(agent_id: str, *, timeout_s: float = 15.0) -> dict[str, Any]:
    """只读探活：版本/命令存在；不跑业务。"""
    adapter = get_adapter(agent_id)
    if not adapter.command:
        return {"id": adapter.id, "ok": False, "version": "",
                "error": "仅桌面/人机协同，没有非交互 CLI；不要用 agent:<id> 自动派活"}
    try:
        cmd = _command_for(adapter)
    except AgentAdapterError as exc:
        return {"id": adapter.id, "ok": False, "version": "", "error": str(exc)}
    try:
        result = subprocess.run(
            [*_argv0(cmd), "--version"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout_s, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"id": adapter.id, "ok": False, "version": "", "error": f"{type(exc).__name__}: {exc}"}
    text = (result.stdout or result.stderr or "").strip().splitlines()
    return {
        "id": adapter.id,
        "ok": result.returncode == 0,
        "version": text[0] if text else "",
        "error": "" if result.returncode == 0 else f"exit={result.returncode}",
    }


def _collect_artifacts(cwd: Path | None) -> list[dict[str, Any]]:
    """收集工作区的改动文件（git status --porcelain；不是 git 仓 ⇒ 空）。"""
    if cwd is None:
        return []
    try:
        result = subprocess.run(
            ["git", "-C", str(cwd), "status", "--porcelain"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=10.0, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0:
        return []
    items: list[dict[str, Any]] = []
    for line in result.stdout.splitlines():
        if len(line) < 4:
            continue
        items.append({"path": line[3:].strip(), "status": line[:2].strip()})
    return items


def _argv0(cmd: str) -> list[str]:
    """Windows .cmd/.bat 需要经 cmd /c 启动。"""
    if os.name == "nt" and cmd.lower().endswith((".cmd", ".bat")):
        return ["cmd", "/c", cmd]
    return [cmd]


def _trace_env(cwd: Path | None) -> dict[str, str]:
    """从 worktree `.bandi/traceparent` 读 traceparent（fail-open）。"""
    if cwd is None:
        return {}
    try:
        value = (Path(cwd) / ".bandi" / "traceparent").read_text(encoding="utf-8").strip()
    except OSError:
        return {}
    return {"TRACEPARENT": value} if value.startswith("00-") else {}


def _run_cli(
    adapter: AgentAdapter,
    prompt: str,
    *,
    model: str,
    cwd: Path | None,
    timeout_s: float,
    readonly: bool = False,
) -> AdapterResult:
    started = time.monotonic()
    try:
        cmd = _command_for(adapter)
    except AgentAdapterError as exc:
        return AdapterResult(ok=False, error=str(exc), executor=adapter.id)
    base = _argv0(cmd)
    if adapter.kind == "hermes":
        argv = [*base, "chat", "-q", prompt, "-Q", "--format", "text"]
        if model:
            argv += ["-m", model]
    elif adapter.kind == "opencode":
        argv = [*base, "run", "-m", model or adapter.default_model, prompt]
    elif adapter.kind == "codex":
        argv = [*base, "exec", "--skip-git-repo-check",
                "--sandbox", "read-only" if readonly else "workspace-write"]
        if model:
            argv += ["-m", model]
        argv.append(prompt)
    elif adapter.kind == "cursor":
        argv = [*base, "-p", "--output-format", "text", "--trust"]
        if readonly:
            argv += ["--mode", "plan"]
        if model:
            argv += ["--model", model]
        argv.append(prompt)
    else:
        raise AgentAdapterError(f"{adapter.id} 应走 executors_adapters，不走 CLI 分支")
    env = dict(os.environ)
    env.update(_trace_env(cwd))
    try:
        result = subprocess.run(
            argv, cwd=str(cwd) if cwd is not None else None,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=float(timeout_s), check=False, env=env, stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return AdapterResult(ok=False, error="timeout", duration_ms=int((time.monotonic() - started) * 1000), executor=adapter.id)
    except OSError as exc:
        return AdapterResult(ok=False, error=f"{type(exc).__name__}: {exc}", executor=adapter.id)
    duration_ms = int((time.monotonic() - started) * 1000)
    text = (result.stdout or "").strip()
    error = (result.stderr or "").strip()[:500]
    return AdapterResult(
        ok=result.returncode == 0,
        exit=result.returncode,
        text=text[:200],
        duration_ms=duration_ms,
        error="" if result.returncode == 0 else (error or f"exit={result.returncode}"),
        executor=adapter.id,
        artifacts=_collect_artifacts(cwd) if result.returncode == 0 else [],
    )


def run_agent(
    agent_id: str,
    prompt: str,
    *,
    model: str = "",
    cwd: Path | str | None = None,
    timeout_s: float = 300.0,
    readonly: bool = False,
) -> AdapterResult:
    """按 Agent 卡片跑一条 prompt；readonly 必须由适配器真正支持。"""
    adapter = get_adapter(agent_id)
    if not adapter.command:
        raise AgentAdapterError(f"{adapter.name} 没有非交互 CLI，不能用 agent:<id> 自动派活")
    if not adapter.headless:
        raise AgentAdapterError(f"{adapter.name} 需要 TTY/PTY，当前不支持 headless 自动派活")
    if readonly and not adapter.readonly_supported:
        raise AgentAdapterError(f"{adapter.name} 未证明只读，拒绝 readonly 任务")
    workdir = Path(cwd) if cwd is not None else None
    if adapter.kind in ("claude", "kimi"):
        impl = executors_adapters.make_adapter(adapter.kind)
        result = impl.run(
            prompt,
            model=model or adapter.default_model,
            timeout_s=min(float(timeout_s), float(impl.timeout_s)),
            cwd=workdir,
        )
        result.artifacts = _collect_artifacts(workdir) if result.ok else []
        return result
    return _run_cli(adapter, prompt, model=model, cwd=workdir, timeout_s=timeout_s, readonly=readonly)


__all__ = [
    "AgentAdapter",
    "AgentAdapterError",
    "get_adapter",
    "list_adapters",
    "probe_agent",
    "run_agent",
]
