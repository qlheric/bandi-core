"""Agent 适配器（T4）——把 AgentCard 接到统一执行协议。

## 协议

每个适配器至少：
- `probe()` —— 版本/可用性（只读，不跑业务）
- `run(prompt, model, cwd, timeout_s, readonly)` —— 非交互执行，返回 `AdapterResult`

## 当前接入

| Agent | 实现 | readonly |
|---|---|---|
| Claude Code | 复用 `executors_adapters` 的只读适配器 | ✅ |
| Codex CLI | `codex exec --sandbox read-only` | ✅ |
| Antigravity | `agy --print --mode plan` | ✅（候选，待探针验收） |
| Kimi Code | 复用只读 advisor 适配器 | ✅ |
| Hermes | `hermes chat -q … -Q` | ❌（未证明只读） |
| OpenCode | `opencode-cli run -m …` | ❌（未证明只读） |

**边界**：probe 只读；run 真跑 CLI，会消耗额度；readonly 任务只能交给
`readonly_supported=True` 的适配器，否则明确拒绝（不假装只读）。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:  # Windows 系统代理（Codex 不会自动继承 IE 代理）
    import winreg
except ImportError:  # pragma: no cover - 非 Windows
    winreg = None

from v2.console import executors_adapters, spawn as spawn_mod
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
    "claude-code-write": AgentAdapter("claude-code-write", "Claude Code（写）", "claude", False,
                                      "claude-write", "claude-opus-5-5"),
    "zcode": AgentAdapter("zcode", "ZCode", "node", True, "zcode", "GLM-5.3"),
    "zai": AgentAdapter("zai", "Z.AI GLM", "zai", True, "zai", "GLM-5.3", write_supported=False),
    "kimi-code": AgentAdapter("kimi-code", "Kimi Code", "kimi", True, "kimi", "moonshot-cn/kimi-k3.1-pro", False),
    "codex-cli": AgentAdapter("codex-cli", "Codex CLI", "codex", True, "codex", "gpt-6.1-sol"),
    "antigravity": AgentAdapter("antigravity", "Antigravity", "agy", True, "agy",
                                "gemini-4-neon-high", write_supported=False),
    "hermes": AgentAdapter("hermes", "Hermes", "hermes", False, "hermes"),
    "opencode": AgentAdapter("opencode", "OpenCode", "opencode", False, "opencode", "opencode/deepseek-v4.1-flash-free"),
    # 以下没有可用的非交互 CLI：明确 unsupported，不假装可派活。
    "cursor-agent": AgentAdapter("cursor-agent", "Cursor Agent", "cursor-agent", True, "cursor", ""),
    "minimax-code": AgentAdapter("minimax-code", "MiniMax Code", "mmx", True, "minimax",
                                 "MiniMax-M3", write_supported=False),
    # 内部编排器：不走 CLI，由 server._make_agent_job_worker 特判。
    "orchestrator": AgentAdapter("orchestrator", "Orchestrator", "orchestrator", True, "orchestrator"),
    "dsh-lead": AgentAdapter("dsh-lead", "DSH（脑）", "", False, "unsupported", write_supported=False),
}

_OPENCODE_FALLBACK = Path(r"G:\opencode\resources\opencode-cli.exe")
MINIMAX_MMX_FALLBACK = Path(
    r"C:\Users\38628\mmx-cli\node_modules\.bin\mmx.ps1"
)


def _codex_fallback() -> Path:
    """Codex 桌面升级会换版本目录，PATH 可能仍指向旧目录；按目录重查。"""
    roots: list[Path] = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(Path(local) / "OpenAI" / "Codex" / "bin")
    roots.append(Path.home() / "AppData" / "Local" / "OpenAI" / "Codex" / "bin")
    candidates: list[Path] = []
    for root in roots:
        try:
            versions = sorted(
                (item for item in root.iterdir() if item.is_dir()),
                key=lambda item: item.stat().st_mtime,
                reverse=True,
            )
        except OSError:
            continue
        for version in versions:
            for name in ("codex.exe", "codex.cmd"):
                candidate = version / name
                if candidate.is_file():
                    candidates.append(candidate)
    return candidates[0] if candidates else Path("")


def _codex_proxy() -> str:
    """Codex 官方线路的代理：环境变量优先，其次 Windows IE 代理。"""
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        value = os.environ.get(key, "").strip()
        if value:
            return value
    if winreg is None:
        return ""
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
    except OSError:
        return ""
    if not enabled or not str(server).strip():
        return ""
    value = str(server).strip()
    return value if "://" in value else f"http://{value}"


def _codex_env(cwd: Path | None, *, official: bool) -> dict[str, str]:
    """Codex 子进程环境。

    官方 ChatGPT 登录必须清掉 ``OPENAI_BASE_URL``（否则会落到第三方中转），
    并显式带系统代理；自定义 profile 则保留调用方环境，不破坏中转配置。
    """
    env = dict(os.environ)
    env.update(_trace_env(cwd))
    if official:
        env.pop("OPENAI_BASE_URL", None)
        env.pop("OPENAI_API_BASE", None)
        proxy = _codex_proxy()
        if proxy:
            for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY"):
                env[key] = proxy
    return env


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
    if adapter.kind == "minimax":
        fallback = MINIMAX_MMX_FALLBACK
        if fallback.is_file():
            return str(fallback)
    if adapter.kind == "codex":
        # PATH 可能还指向升级前的旧版本目录；先重查桌面安装目录。
        fallback = _codex_fallback()
        if fallback.is_file():
            return str(fallback)
    if adapter.kind == "agy":
        fallback = Path.home() / ".antigravity-proxy" / "agy.cmd"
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
            encoding="utf-8", errors="replace", timeout=timeout_s, check=False, **spawn_mod.hidden_kwargs(),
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
            timeout=10.0, check=False, **spawn_mod.hidden_kwargs(),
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


# ── 只读源码身份（TASK-072）──────────────────────────────────────

#: 只读身份摘要**不扫**的目录（VCS 元数据 / 依赖 / 缓存 / 运行时数据）。
#: `var` 是控制台运行时流水目录（评审期间服务自己会写），不算工作区源码。
IDENTITY_EXCLUDED_DIRS: frozenset[str] = frozenset({
    ".git", "node_modules", ".venv", "__pycache__",
    ".pytest_cache", ".ruff_cache", ".mypy_cache", "var",
})

#: 工作区目录不存在 / 不是目录时的**稳定哨兵**（前后都不存在 ⇒ 一致）。
IDENTITY_MISSING = "missing"

#: 只读守卫失败时写进 `error` 的原因码。
READONLY_VIOLATION = "readonly_violation"


def workspace_source_identity(cwd: Path | str) -> str:
    """工作区源码的**确定性摘要**（sha256 十六进制）。

    * 覆盖所有普通文件的**相对路径 + 内容** ⇒ 新增 / 修改 / 删除都会改变摘要；
    * 纯文件系统遍历（**不调 git / subprocess** ⇒ 不干扰 monkeypatch 了 subprocess 的测试）；
    * 跳过 `IDENTITY_EXCLUDED_DIRS`；不跟随目录软链；
    * 单个文件读不了 ⇒ 记 `<unreadable>` 标记（仍参与摘要，前后一致即可）；
    * 目录不存在 ⇒ 返回 `IDENTITY_MISSING`。

    用法：只读评审跑前记 `before`、跑后记 `after`，不相等 ⇒ 判违规。
    """
    root = Path(cwd)
    if not root.is_dir():
        return IDENTITY_MISSING
    digest = hashlib.sha256()
    entries: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        # 原地裁剪 ⇒ os.walk 不再下钻被排除的目录；排序 ⇒ 遍历顺序确定。
        dirnames[:] = sorted(d for d in dirnames if d not in IDENTITY_EXCLUDED_DIRS)
        for name in filenames:
            full = Path(dirpath) / name
            rel = full.relative_to(root).as_posix()
            entries.append((rel, full))
    entries.sort(key=lambda item: item[0])
    for rel, full in entries:
        digest.update(b"P\0" + rel.encode("utf-8", "surrogatepass") + b"\0")
        try:
            with full.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1 << 20), b""):
                    digest.update(chunk)
        except OSError:
            digest.update(b"<unreadable>")
        digest.update(b"\0E\0")
    return digest.hexdigest()


def _argv0(cmd: str) -> list[str]:
    """Windows .cmd/.bat 需要经 cmd /c 启动。"""
    if os.name == "nt" and cmd.lower().endswith((".cmd", ".bat")):
        return ["cmd", "/c", cmd]
    if os.name == "nt" and cmd.lower().endswith(".ps1"):
        return ["pwsh", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", cmd]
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


_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*(?:\x07|\x1b\\)")


def _cursor_argv(base: list[str], prompt: str, model: str, readonly: bool) -> list[str]:
    argv = [*base, "-p", "--output-format", "text", "--trust"]
    if readonly:
        argv += ["--mode", "plan"]
    if model:
        argv += ["--model", model]
    argv.append(prompt)
    return argv


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", str(text or ""))


def _run_cursor_pty(
    adapter: AgentAdapter,
    prompt: str,
    *,
    model: str,
    cwd: Path | None,
    timeout_s: float,
    readonly: bool,
) -> AdapterResult:
    """Cursor CLI 需要 TTY；用 pywinpty 起伪终端，避免管道模式卡死。"""
    started = time.monotonic()
    try:
        from winpty import PtyProcess
    except ImportError:
        return AdapterResult(ok=False, error="Cursor 需要 pywinpty（pip install pywinpty）", executor=adapter.id)
    try:
        base = _argv0(_command_for(adapter))
        env = dict(os.environ)
        env.update(_trace_env(cwd))
        process = PtyProcess.spawn(
            _cursor_argv(base, prompt, model, readonly),
            cwd=str(cwd) if cwd is not None else None,
            env=env,
        )
    except (OSError, RuntimeError) as exc:
        return AdapterResult(ok=False, error=f"{type(exc).__name__}: {exc}", executor=adapter.id)
    chunks: list[str] = []

    def _reader() -> None:
        while True:
            try:
                data = process.read(4096)
            except EOFError:
                break
            except OSError:
                break
            if not data:
                break
            chunks.append(data)

    reader = threading.Thread(target=_reader, daemon=True)
    reader.start()
    deadline = time.monotonic() + max(1.0, float(timeout_s))
    while time.monotonic() < deadline and process.isalive():
        time.sleep(0.05)
    timed_out = process.isalive()
    if timed_out:
        try:
            process.terminate(force=True)
        except (OSError, RuntimeError):
            pass
    reader.join(timeout=2.0)
    text = _strip_ansi("".join(chunks)).strip()
    duration_ms = int((time.monotonic() - started) * 1000)
    exit_code = None if timed_out else process.exitstatus
    return AdapterResult(
        ok=(not timed_out and exit_code == 0),
        exit=exit_code,
        text=text[:200],
        duration_ms=duration_ms,
        error="timeout" if timed_out else ("" if exit_code == 0 else text[-500:]),
        executor=adapter.id,
        artifacts=_collect_artifacts(cwd) if (not timed_out and exit_code == 0 and not readonly) else [],
    )


def _run_cli(
    adapter: AgentAdapter,
    prompt: str,
    *,
    model: str,
    cwd: Path | None,
    timeout_s: float,
    readonly: bool = False,
    max_turns: int | None = None,
) -> AdapterResult:
    started = time.monotonic()
    try:
        cmd = _command_for(adapter)
    except AgentAdapterError as exc:
        return AdapterResult(ok=False, error=str(exc), executor=adapter.id)
    base = _argv0(cmd)
    official_codex = False
    if adapter.kind == "hermes":
        argv = [*base, "chat", "-q", prompt, "-Q", "--format", "text"]
        if model:
            argv += ["-m", model]
        if max_turns is not None and int(max_turns) > 0:
            argv += ["--max-turns", str(int(max_turns))]
    elif adapter.kind == "opencode":
        argv = [*base, "run", "-m", model or adapter.default_model, prompt]
    elif adapter.kind == "codex":
        # 兼容两种写法：
        # - "profile@model"：旧语义，profile 走 --profile，model 走 -m
        # - "model"：直接走 -m（gpt-6.3-astra 不是 profile，不能误当 --profile）
        effective_model = str(model or adapter.default_model or "").strip()
        profile, sep, codex_model = effective_model.partition("@")
        if not sep:
            profile, codex_model = "", effective_model
        official_codex = not bool(profile)
        argv = [*base, "exec", "--skip-git-repo-check",
                "--sandbox", "read-only" if readonly else "workspace-write"]
        if profile:
            argv += ["--profile", profile]
        if codex_model:
            argv += ["-m", codex_model]
        argv.append(prompt)
    elif adapter.kind == "agy":
        # Antigravity：print 模式；readonly 用 plan 模式（不落编辑）。
        argv = [*base, "--print", prompt,
                "--model", model or adapter.default_model,
                "--effort", "high"]
        if readonly:
            argv += ["--mode", "plan"]
    elif adapter.kind == "minimax":
        argv = [*base, "text", "chat", "--model", model or adapter.default_model,
                "--message", prompt, "--output", "json", "--non-interactive", "--no-color"]
    elif adapter.kind == "cursor":
        argv = _cursor_argv(base, prompt, model, readonly)
    else:
        raise AgentAdapterError(f"{adapter.id} 应走 executors_adapters，不走 CLI 分支")
    env = _codex_env(cwd, official=official_codex) if adapter.kind == "codex" else dict(os.environ)
    if adapter.kind != "codex":
        env.update(_trace_env(cwd))
    # TASK-072：只读 + 有工作区 ⇒ 启动前冻结源码身份（跑完再比，变了即违规）。
    guard_readonly = bool(readonly) and cwd is not None
    identity_before = workspace_source_identity(cwd) if guard_readonly else ""
    try:
        result = subprocess.run(
            argv, cwd=str(cwd) if cwd is not None else None,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=float(timeout_s), check=False, env=env, stdin=subprocess.DEVNULL, **spawn_mod.hidden_kwargs(),
        )
    except subprocess.TimeoutExpired:
        return AdapterResult(ok=False, error="timeout", duration_ms=int((time.monotonic() - started) * 1000), executor=adapter.id)
    except OSError as exc:
        return AdapterResult(ok=False, error=f"{type(exc).__name__}: {exc}", executor=adapter.id)
    duration_ms = int((time.monotonic() - started) * 1000)
    text = (result.stdout or "").strip()
    error = (result.stderr or "").strip()[:500]
    if adapter.kind == "minimax" and result.returncode == 0:
        try:
            payload = json.loads(text)
            blocks = payload.get("content") or []
            text = "".join(str(block.get("text") or "") for block in blocks if isinstance(block, dict))
        except (ValueError, TypeError):
            pass
    if guard_readonly:
        identity_after = workspace_source_identity(cwd)
        if identity_after != identity_before:
            # 只读评审期间工作区被改 ⇒ 无论退出码 / 自述，一律失败，不留产物。
            return AdapterResult(
                ok=False,
                exit=result.returncode,
                text=text[:200],
                duration_ms=duration_ms,
                error=(
                    f"{READONLY_VIOLATION}: 只读运行期间工作区源码被改动"
                    f"（before={identity_before[:12]} after={identity_after[:12]}）"
                ),
                executor=adapter.id,
                artifacts=[],
            )
    return AdapterResult(
        ok=result.returncode == 0,
        exit=result.returncode,
        text=text[:200],
        duration_ms=duration_ms,
        error="" if result.returncode == 0 else (error or f"exit={result.returncode}"),
        executor=adapter.id,
        artifacts=_collect_artifacts(cwd) if (result.returncode == 0 and not readonly) else [],
    )


def run_agent(
    agent_id: str,
    prompt: str,
    *,
    model: str = "",
    cwd: Path | str | None = None,
    timeout_s: float = 300.0,
    readonly: bool = False,
    max_cost_usd: float | None = None,
    max_turns: int | None = None,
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
    if adapter.kind == "cursor":
        return _run_cursor_pty(adapter, prompt, model=model, cwd=workdir,
                               timeout_s=timeout_s, readonly=readonly)
    if adapter.kind == "zai":
        from v2.console import zai_api
        result = zai_api.run_zai(prompt, model=model or adapter.default_model,
                                 timeout_s=timeout_s, cwd=workdir)
        result.artifacts = []
        return result
    if adapter.kind == "zcode":
        result = executors_adapters.run_zcode(
            prompt, model=model or adapter.default_model, cwd=workdir,
            timeout_s=timeout_s, allow_write=not readonly,
        )
        result.artifacts = _collect_artifacts(workdir) if result.ok else []
        return result
    if adapter.kind in ("claude", "kimi", "claude-write"):
        impl = executors_adapters.make_adapter(adapter.kind)
        kwargs = {
            "model": model or adapter.default_model,
            "timeout_s": min(float(timeout_s), float(impl.timeout_s)),
            "cwd": workdir,
        }
        if max_cost_usd is not None:
            kwargs["max_cost_usd"] = float(max_cost_usd)
        try:
            result = impl.run(prompt, **kwargs)
        except TypeError:
            # 注入的假 runner / 旧实现不吃 max_cost_usd ⇒ 退回原调用，不假装有预算。
            kwargs.pop("max_cost_usd", None)
            result = impl.run(prompt, **kwargs)
        result.artifacts = _collect_artifacts(workdir) if result.ok else []
        return result
    return _run_cli(adapter, prompt, model=model, cwd=workdir, timeout_s=timeout_s, readonly=readonly, max_turns=max_turns)


__all__ = [
    "AgentAdapter",
    "AgentAdapterError",
    "IDENTITY_EXCLUDED_DIRS",
    "IDENTITY_MISSING",
    "READONLY_VIOLATION",
    "get_adapter",
    "list_adapters",
    "probe_agent",
    "run_agent",
    "workspace_source_identity",
]

