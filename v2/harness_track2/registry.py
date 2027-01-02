"""轨道 2 四大本机强 Agent 注册表、自动探测与安全命令行构建（严禁 OpenCode 与跳过权限开关）。"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
from typing import Any, Mapping

from v2.fde import egress_guard
from v2.harness.abi import HarnessError

TRACK2_DEPTH_ENV = "BANDI_TRACK2_DEPTH"
TRACK2_MAX_DEPTH = 1
TRACK2_ENGINES: tuple[str, ...] = ("agy", "claude", "codex", "dsh")


@dataclass(frozen=True)
class EngineSpec:
    engine_id: str
    display_name: str
    model_family: str
    binary: str
    transport: str = "stream_cli"
    supports_acp_future: bool = False
    requires_cloud_egress: bool = True
    cloud_probe_url: str = ""
    own_key_env: str = ""


_SPECS: dict[str, EngineSpec] = {
    "agy": EngineSpec(
        engine_id="agy",
        display_name="Antigravity (agy)",
        model_family="gemini",
        binary="agy",
        transport="stream_cli",
        supports_acp_future=True,
        requires_cloud_egress=True,
        cloud_probe_url="https://antigravity.google/v1",
        own_key_env="",
    ),
    "claude": EngineSpec(
        engine_id="claude",
        display_name="Claude Code (claude)",
        model_family="anthropic",
        binary="claude",
        transport="stream_cli",
        supports_acp_future=False,
        requires_cloud_egress=True,
        cloud_probe_url="https://api.anthropic.com/v1",
        own_key_env="ANTHROPIC_API_KEY",
    ),
    "codex": EngineSpec(
        engine_id="codex",
        display_name="OpenAI Codex (codex)",
        model_family="openai",
        binary="codex",
        transport="stream_cli",
        supports_acp_future=False,
        requires_cloud_egress=True,
        cloud_probe_url="https://api.openai.com/v1",
        own_key_env="OPENAI_API_KEY",
    ),
    "dsh": EngineSpec(
        engine_id="dsh",
        display_name="DeepSeek Harness (dsh)",
        model_family="deepseek",
        binary="dsh",
        transport="stream_cli",
        supports_acp_future=False,
        requires_cloud_egress=True,
        cloud_probe_url="https://api.deepseek.com/v1",
        own_key_env="DEEPSEEK_API_KEY",
    ),
}


def get_engine_spec(engine_id: str) -> EngineSpec:
    clean = str(engine_id or "").strip().lower()
    spec = _SPECS.get(clean)
    if spec is None:
        raise HarnessError("unknown_engine", f"不支持的轨道 2 引擎：{engine_id!r}（仅允许 {', '.join(TRACK2_ENGINES)}）")
    return spec


def infer_builder_family(provider_kind: str, model: str = "") -> str:
    pk = str(provider_kind or "").strip().lower()
    if pk.startswith("track2:"):
        eid = pk.split(":", 1)[1]
        if eid in _SPECS:
            return _SPECS[eid].model_family
    if pk == "anthropic":
        return "anthropic"
    low_m = str(model or "").strip().lower()
    for token, fam in (("claude", "anthropic"), ("gemini", "gemini"), ("agy", "gemini"), ("deepseek", "deepseek"), ("gpt", "openai"), ("codex", "openai"), ("o1", "openai"), ("o3", "openai"), ("qwen", "qwen")):
        if token in low_m:
            return fam
    return "unknown"


def _resolve_binary(binary: str, env: Mapping[str, str] | None = None) -> str:
    path_val = (os.environ if env is None else env).get("PATH")
    found = shutil.which(binary, path=path_val)
    return str(found or "")


def probe_track2_engines(
    data_dir: Path,
    engagement_id: str,
    *,
    env: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """探测本机已安装的轨道 2 引擎并结合项目密级/出口策略给出人话可用性清单。"""
    environ = os.environ if env is None else env
    depth_raw = str(environ.get(TRACK2_DEPTH_ENV) or "0").strip()
    try:
        depth = int(depth_raw) if depth_raw else 0
    except ValueError:
        depth = 1

    items: list[dict[str, Any]] = [
        {
            "engine_id": "builtin",
            "display_name": "内置主权核（轨道 1 · 零依赖）",
            "track": "track1",
            "model_family": "byo_api_or_local",
            "transport": "stdlib_http",
            "installed": True,
            "allowed": True,
            "available": True,
            "blocked_reason": "",
            "supports_acp_future": False,
        }
    ]
    for eid in TRACK2_ENGINES:
        spec = _SPECS[eid]
        exe = _resolve_binary(spec.binary, environ)
        installed = bool(exe)
        allowed = True
        reason = ""
        if depth >= TRACK2_MAX_DEPTH:
            allowed, reason = False, "当前处于嵌套子会话中，防套娃深度闸已禁止再次拉起外部引擎"
        elif not installed:
            allowed, reason = False, f"本机未检测到 `{spec.binary}` 可执行命令"
        elif spec.requires_cloud_egress:
            try:
                egress_guard.enforce_egress(
                    Path(data_dir), engagement_id, channel="external_llm", target_url=spec.cloud_probe_url, env=environ
                )
            except egress_guard.EgressGuardError as exc:
                allowed = False
                reason = f"当前项目密级或出口策略已锁定云端引擎（{exc.code}），请改用内置本地核或由负责人放行 L1 审批策略"
        items.append(
            {
                "engine_id": spec.engine_id,
                "display_name": spec.display_name,
                "track": "track2",
                "model_family": spec.model_family,
                "transport": spec.transport,
                "installed": installed,
                "allowed": allowed,
                "available": installed and allowed,
                "blocked_reason": reason,
                "supports_acp_future": spec.supports_acp_future,
            }
        )
    return items


def build_engine_command(
    engine_id: str,
    *,
    mode: str,
    sandbox_dir: Path,
    prompt_text: str,
    task_rel_path: str = "",
    model: str = "",
    timeout_s: float = 240.0,
    env: Mapping[str, str] | None = None,
) -> tuple[list[str], str]:
    """构建受原生沙箱与最小权限约束的无状态流式 CLI 参数列表与 stdin 文本。"""
    spec = get_engine_spec(engine_id)
    if mode not in ("write", "readonly"):
        raise HarnessError("invalid", f"mode 必须是 write 或 readonly：{mode!r}")
    exe = _resolve_binary(spec.binary, env) or spec.binary
    clean_model = str(model or "").strip()
    secs = max(15, min(900, int(timeout_s)))

    if spec.engine_id == "agy":
        # 通过单行安全指令引导 agy 读取沙箱内任务文件，仅使用文件工具编辑（不触发无头模式禁止的 shell 审批；验真统一由班底洁净影子树执行）
        if mode == "write":
            inline_prompt = (
                f"Read {task_rel_path} in this workspace and edit only the required workspace files directly using file tools. "
                "Do NOT run shell commands; Bandi will independently run verification in a fresh clean shadow tree."
            ) if task_rel_path else "Edit only the required workspace files using file tools without running shell commands."
        else:
            inline_prompt = (
                f"Read {task_rel_path} in this workspace in strictly read-only mode (do NOT modify files or run shell commands) and output the requested JSON verdict."
            ) if task_rel_path else "Review the workspace in read-only mode without modifying files or running shell commands."
        argv = [
            exe, "-p", inline_prompt,
            "--output-format", "stream-json",
            "--sandbox",
            "--mode", "accept-edits" if mode == "write" else "plan",
            "--print-timeout", f"{secs}s",
            "--disable-slash-commands",
        ]
        if clean_model:
            argv.extend(["--model", clean_model])
        return argv, ""

    if spec.engine_id == "claude":
        allowed = "Read,Edit,Write,Glob,Grep,Bash(python -m unittest *)" if mode == "write" else "Read,Glob,Grep"
        argv = [
            exe, "-p",
            "--output-format", "stream-json",
            "--verbose",
            "--bare",
            "--permission-mode", "acceptEdits" if mode == "write" else "plan",
            "--allowedTools", allowed,
        ]
        if clean_model:
            argv.extend(["--model", clean_model])
        return argv, prompt_text

    if spec.engine_id == "codex":
        argv = [
            exe, "exec",
            "--json",
            "--ephemeral",
            "--skip-git-repo-check",
            "--sandbox", "workspace-write" if mode == "write" else "read-only",
            "-C", str(Path(sandbox_dir).resolve()),
        ]
        if clean_model:
            argv.extend(["-m", clean_model])
        argv.append("-")
        return argv, prompt_text

    # dsh headless
    argv = [
        exe, "--profile", "headless",
        "--json",
        "--permission-mode", "workspace-write" if mode == "write" else "read-only",
        "--approval-policy", "never",
        "-",
    ]
    return argv, prompt_text
