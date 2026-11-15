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
import urllib.request
from pathlib import Path
from typing import Any

from v2.console import agent_adapters

CLAUDE_PROVIDERS = Path(os.environ.get("BANDI_CLAUDE_PROVIDERS") or r"G:\CodexData\claude-providers.json")
CLAUDE_SETTINGS = Path(os.environ.get("BANDI_CLAUDE_SETTINGS") or (Path.home() / ".claude" / "settings.json"))
CODEX_HOME = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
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


def _claude_groups(agent_id: str = "claude-code", prefix: str = "claude:") -> list[dict[str, Any]]:
    try:
        data = json.loads(CLAUDE_PROVIDERS.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    groups = []
    for provider in data.get("providers") or []:
        if not isinstance(provider, dict):
            continue
        models = [str(item) for item in (provider.get("models") or []) if str(item).strip()]
        token = str(provider.get("token") or "")
        token_env = str(provider.get("tokenEnv") or "")
        available = bool(token) or (bool(token_env) and bool(os.environ.get(token_env)))
        if not models or not available:
            continue
        provider_id = str(provider.get("id") or "claude")
        label = str(provider.get("label") or provider_id)
        groups.append(_group(provider_id, "Claude · " + label, models,
                             prefix + provider_id + "@"))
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


_CODEX_PROVIDER_CACHE: dict[str, tuple[float, list[str]]] = {}


def _codex_provider_models(base_url: str, token: str, fallback: str) -> list[str]:
    if not base_url or not token:
        return [fallback] if fallback else []
    import time
    cached = _CODEX_PROVIDER_CACHE.get(base_url)
    if cached is not None and time.monotonic() - cached[0] < 60:
        return cached[1]
    try:
        request = urllib.request.Request(
            base_url.rstrip("/") + "/models",
            headers={"Authorization": "Bearer " + token},
        )
        with urllib.request.urlopen(request, timeout=6) as response:
            data = json.loads(response.read().decode("utf-8"))
        models = [str(item.get("id")) for item in (data.get("data") or [])
                  if isinstance(item, dict) and item.get("id")]
        models = [model for model in models if any(key in model.lower() for key in ("gpt", "codex", "o3", "o4"))]
        result = models or ([fallback] if fallback else [])
    except Exception:
        result = [fallback] if fallback else []
    _CODEX_PROVIDER_CACHE[base_url] = (time.monotonic(), result)
    return result


def _codex_groups() -> list[dict[str, Any]]:
    groups = []
    seen: set[tuple[str, str]] = set()
    for path in sorted(CODEX_HOME.glob("*.config.toml")):
        profile = path.name[:-len(".config.toml")]
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        model = ""
        provider = ""
        base_url = ""
        token = ""
        for line in text.splitlines():
            match = re.match(r"\s*model\s*=\s*[\"']([^\"']+)[\"']", line)
            if match:
                model = match.group(1).strip()
            match = re.match(r"\s*model_provider\s*=\s*[\"']([^\"']+)[\"']", line)
            if match:
                provider = match.group(1).strip()
            match = re.match(r"\s*base_url\s*=\s*[\"']([^\"']+)[\"']", line)
            if match:
                base_url = match.group(1).strip()
            match = re.match(r"\s*experimental_bearer_token\s*=\s*[\"']([^\"']+)[\"']", line)
            if match:
                token = match.group(1).strip()
        models = _codex_provider_models(base_url, token, model)
        if not models or (profile, models[0]) in seen:
            continue
        seen.add((profile, models[0]))
        label = f"Codex · {profile}" + (f" ({provider})" if provider else "")
        if profile == "4sapi":
            label += " · 需 API key 登录"
        groups.append(_group(profile, label, models, f"agent:codex-cli|{profile}@"))
    # 当前 config（无 profile）也保留，避免线上默认档消失。
    try:
        text = (CODEX_HOME / "config.toml").read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    current = ""
    for line in text.splitlines():
        match = re.match(r"\s*model\s*=\s*[\"']([^\"']+)[\"']", line)
        if match:
            current = match.group(1).strip()
    if current and ("config", current) not in seen:
        groups.append(_group("configured", "Codex · 当前 config", [current],
                             "agent:codex-cli|"))
    return groups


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
    claude_write = _claude_groups("claude-code-write", "agent:claude-code-write|")
    if claude_write:
        agents.append({"id": "claude-code-write", "label": "Claude Code（写）", "groups": claude_write})
    opencode = _opencode_groups()
    if opencode:
        agents.append({"id": "opencode", "label": "OpenCode", "groups": opencode})
    cursor = _cursor_groups()
    if cursor:
        agents.append({"id": "cursor-agent", "label": "Cursor Agent", "groups": cursor})
    codex = _codex_groups()
    if codex:
        agents.append({"id": "codex-cli", "label": "Codex CLI", "groups": codex})
    for agent_id in ("kimi-code", "hermes", "minimax-code", "zcode", "zai"):
        try:
            adapter = agent_adapters.get_adapter(agent_id)
        except agent_adapters.AgentAdapterError:
            continue
        models = [adapter.default_model] if adapter.default_model else []
        if agent_id == "minimax-code":
            models = ["MiniMax-M3", "MiniMax-M3.1-Flash[1m]"]
        if agent_id in ("zcode", "zai"):
            models = ["GLM-5.3"]
        if models:
            agents.append({
                "id": agent_id, "label": adapter.name,
                "groups": [_group("default", adapter.name + " · 默认", models,
                                  "agent:" + agent_id + "|")],
            })
    _cache = (now, agents)
    return agents


__all__ = ["CLAUDE_PROVIDERS", "catalog"]
