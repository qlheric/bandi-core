r"""各 Agent CLI 的模型目录（只读、无 token）。

数据源：
- Claude Code：`G:\CodexData\claude-providers.json`（cc 脚本同一份清单）
- OpenCode：`opencode models`
- Codex：`~/.codex/config.toml` 当前 model（不做模型猜测）
- Kimi/Hermes：adapter 当前默认模型

**不返回 token/baseUrl/密钥**；前端只拿模型 id/label。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from v2.console import agent_adapters

CLAUDE_PROVIDERS = Path(os.environ.get("BANDI_CLAUDE_PROVIDERS") or r"G:\CodexData\claude-providers.json")
CLAUDE_SETTINGS = Path(os.environ.get("BANDI_CLAUDE_SETTINGS") or (Path.home() / ".claude" / "settings.json"))
OPENCODE_FALLBACK = Path(r"G:\opencode\resources\opencode-cli.exe")
CACHE_TTL_S = 30.0
_cache: tuple[float, list[dict[str, Any]]] | None = None


def _group(group_id: str, label: str, models: list[str], prefix: str) -> dict[str, Any]:
    return {
        "id": group_id,
        "label": label,
        "models": [{"id": model, "label": model, "value": prefix + model} for model in models],
    }


def _active_claude_base() -> str:
    try:
        settings = json.loads(CLAUDE_SETTINGS.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    return str(((settings.get("env") or {}).get("ANTHROPIC_BASE_URL")) or "").rstrip("/")


def _claude_groups() -> list[dict[str, Any]]:
    try:
        data = json.loads(CLAUDE_PROVIDERS.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    active = _active_claude_base()
    groups = []
    for provider in data.get("providers") or []:
        if not isinstance(provider, dict):
            continue
        # 只暴露当前 Claude settings 实际指向的线路；切线路走 cc，避免选了一个跑不通的模型。
        if active and str(provider.get("baseUrl") or "").rstrip("/") != active:
            continue
        models = [str(item) for item in (provider.get("models") or []) if str(item).strip()]
        if models:
            groups.append(_group(str(provider.get("id") or "claude"),
                                 str(provider.get("label") or "Claude"),
                                 models, "agent:claude-code|"))
    return groups


def _opencode_groups() -> list[dict[str, Any]]:
    command = shutil.which("opencode") or (str(OPENCODE_FALLBACK) if OPENCODE_FALLBACK.is_file() else "")
    if not command:
        return []
    try:
        result = subprocess.run([command, "models"], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=10,
                                stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return []
    lines = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
    grouped: dict[str, list[str]] = {}
    for line in lines:
        provider, sep, model = line.partition("/")
        if not sep or not model:
            continue
        grouped.setdefault(provider, []).append(line)
    return [_group(provider, "OpenCode · " + provider, models, "agent:opencode|")
            for provider, models in sorted(grouped.items())]


def _cursor_groups() -> list[dict[str, Any]]:
    command = shutil.which("cursor-agent")
    if not command:
        try:
            fallback = agent_adapters._cursor_agent_fallback()
        except Exception:
            fallback = Path("")
        command = str(fallback) if fallback and fallback.is_file() else ""
    if not command:
        return []
    try:
        result = subprocess.run([command, "--list-models"], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=10,
                                stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return []
    lines = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
    models = []
    for line in lines:
        lowered = line.lower()
        if lowered.startswith(("error", "authentication", "usage", "available models", "tip:")):
            continue
        model = line.split(" - ", 1)[0].strip()
        if model and model not in models:
            models.append(model)
    return [_group("cursor", "Cursor · 已登录模型", models[:80], "agent:cursor-agent|")] if models else []


def _codex_groups() -> list[dict[str, Any]]:
    config = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex")) / "config.toml"
    model = ""
    try:
        text = config.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    for line in text.splitlines():
        match = re.match(r"\s*model\s*=\s*[\"']([^\"']+)[\"']", line)
        if match:
            model = match.group(1).strip()
            break
    return [_group("configured", "Codex · 当前 config", [model], "agent:codex-cli|")] if model else []


def catalog(force: bool = False) -> list[dict[str, Any]]:
    """按 Agent 分组；每组内再按 provider 分组。"""
    global _cache
    import time
    now = time.monotonic()
    if not force and _cache is not None and now - _cache[0] < CACHE_TTL_S:
        return _cache[1]
    agents = []
    claude = _claude_groups()
    if claude:
        agents.append({"id": "claude-code", "label": "Claude Code", "groups": claude})
    opencode = _opencode_groups()
    if opencode:
        agents.append({"id": "opencode", "label": "OpenCode", "groups": opencode})
    cursor = _cursor_groups()
    if cursor:
        agents.append({"id": "cursor-agent", "label": "Cursor Agent", "headless": False,
                       "note": "需要 TTY/PTY，暂不自动派活", "groups": cursor})
    codex = _codex_groups()
    if codex:
        agents.append({"id": "codex-cli", "label": "Codex CLI", "groups": codex})
    for agent_id in ("kimi-code", "hermes"):
        try:
            adapter = agent_adapters.get_adapter(agent_id)
        except agent_adapters.AgentAdapterError:
            continue
        if adapter.default_model:
            agents.append({
                "id": agent_id, "label": adapter.name,
                "groups": [_group("default", adapter.name + " · 默认", [adapter.default_model],
                                  "agent:" + agent_id + "|")],
            })
    _cache = (now, agents)
    return agents


__all__ = ["CLAUDE_PROVIDERS", "catalog"]
