"""班底 FDE 跨平台运行时与边缘环境探针（v4.3.0 Wave 1 · macOS / Linux / Windows）。

职责边界：
- 纯 Python 标准库实现，零外部依赖、零磁盘写入、零敏感凭据输出；
- 统一探测 OS/架构（识别 Apple Silicon `darwin/arm64`）、容器运行时（Docker Desktop / OrbStack /
  Colima / Rancher Desktop / Linux Docker）、本地回环模型引擎（Ollama / Apple Silicon MLX
  `mlx_lm.server` / LM Studio / vLLM）及双前端构建产物状态；
- 仅向 127.0.0.1 回环端口发起极短超时只读探活（可通过 `probe_network=False` 关闭），严禁触达外网或非回环主机。
"""

from __future__ import annotations

import os
from pathlib import Path
import platform
import shutil
import socket
import sys
from typing import Any, Mapping
import urllib.parse

_DOCKER_WELL_KNOWN_DIRS_POSIX: tuple[str, ...] = (
    "/opt/homebrew/bin",
    "/usr/local/bin",
    "/Applications/Docker.app/Contents/Resources/bin",
    "/usr/bin",
)
_DOCKER_WELL_KNOWN_DIRS_WIN: tuple[str, ...] = (
    r"C:\Program Files\Docker\Docker\resources\bin",
    r"C:\ProgramData\DockerDesktop\version-bin",
)
_LOCAL_LLM_LOOPBACK_CANDIDATES: tuple[tuple[str, str, int, str], ...] = (
    ("ollama", "Ollama (Local / MLX)", 11434, "http://127.0.0.1:11434/v1"),
    ("mlx_lm", "Apple Silicon MLX (mlx_lm.server)", 8080, "http://127.0.0.1:8080/v1"),
    ("lm_studio", "LM Studio", 1234, "http://127.0.0.1:1234/v1"),
    ("vllm", "vLLM OpenAI Server", 8000, "http://127.0.0.1:8000/v1"),
)


def _home_dir(environ: Mapping[str, str]) -> Path | None:
    raw = str(environ.get("HOME") or environ.get("USERPROFILE") or "").strip()
    if raw:
        return Path(raw)
    try:
        return Path.home()
    except RuntimeError:
        return None


def _augmented_docker_search_path(
    environ: Mapping[str, str],
    *,
    is_windows: bool,
) -> str:
    base_path = str(environ.get("PATH") or environ.get("Path") or "")
    sep = ";" if is_windows else ":"
    parts = [p for p in base_path.split(sep) if p]
    seen = {p.lower() if is_windows else p for p in parts}

    extras: list[str] = []
    if is_windows:
        extras.extend(_DOCKER_WELL_KNOWN_DIRS_WIN)
    else:
        home = _home_dir(environ)
        if home is not None:
            extras.append(str(home / ".orbstack" / "bin"))
            extras.append(str(home / ".rd" / "bin"))
            extras.append(str(home / ".local" / "bin"))
        extras.extend(_DOCKER_WELL_KNOWN_DIRS_POSIX)

    for item in extras:
        key = item.lower() if is_windows else item
        if key not in seen:
            parts.append(item)
            seen.add(key)
    return sep.join(parts)


def discover_docker_runtime(
    environ: Mapping[str, str] | None = None,
    *,
    platform_name: str | None = None,
    which_fn: Any = None,
    path_exists_fn: Any = None,
) -> dict[str, Any]:
    """跨平台发现 Docker CLI 与 macOS/Linux 容器套接字（绝不透传或打印业务密钥）。"""
    env = os.environ if environ is None else environ
    plat = (platform_name or sys.platform).lower()
    is_windows = plat.startswith("win")
    is_macos = plat == "darwin"
    which = shutil.which if which_fn is None else which_fn
    exists = (lambda p: Path(p).exists()) if path_exists_fn is None else path_exists_fn

    search_path = _augmented_docker_search_path(env, is_windows=is_windows)
    docker_bin = which("docker", path=search_path) or ""

    explicit_host = str(env.get("DOCKER_HOST") or "").strip()
    detected_host = explicit_host
    runtime_kind = "unavailable"
    socket_source = "none"

    if explicit_host:
        low_h = explicit_host.lower()
        socket_source = "env:DOCKER_HOST"
        if "orbstack" in low_h:
            runtime_kind = "orbstack"
        elif "colima" in low_h:
            runtime_kind = "colima"
        elif ".rd/" in low_h or "rancher" in low_h:
            runtime_kind = "rancher_desktop"
        else:
            runtime_kind = "docker_custom_host"
    elif is_windows:
        if docker_bin:
            runtime_kind = "docker_desktop"
            socket_source = "windows_named_pipe"
    else:
        home = _home_dir(env)
        posix_candidates: list[tuple[str, str]] = []
        if home is not None:
            posix_candidates.extend(
                [
                    ("orbstack", str(home / ".orbstack" / "run" / "docker.sock")),
                    ("colima", str(home / ".colima" / "default" / "docker.sock")),
                    ("rancher_desktop", str(home / ".rd" / "docker.sock")),
                    ("docker_desktop", str(home / ".docker" / "run" / "docker.sock")),
                ]
            )
        posix_candidates.append(("docker_engine", "/var/run/docker.sock"))
        for kind, sock_path in posix_candidates:
            try:
                if exists(sock_path):
                    runtime_kind = kind
                    detected_host = f"unix://{sock_path}"
                    socket_source = "auto_discovered_socket"
                    break
            except OSError:
                continue
        if runtime_kind == "unavailable" and docker_bin:
            runtime_kind = "docker_desktop" if is_macos else "docker_engine"
            socket_source = "cli_default"

    return {
        "available": bool(docker_bin),
        "docker_bin": docker_bin,
        "runtime_kind": runtime_kind,
        "docker_host": detected_host,
        "socket_source": socket_source,
        "search_path": search_path,
    }


def _tcp_loopback_open(port: int, timeout_s: float) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(max(0.05, min(float(timeout_s), 2.0)))
    try:
        return sock.connect_ex(("127.0.0.1", int(port))) == 0
    except OSError:
        return False
    finally:
        try:
            sock.close()
        except OSError:
            pass


def probe_local_llm_endpoints(
    environ: Mapping[str, str] | None = None,
    *,
    timeout_s: float = 0.25,
    probe_network: bool = True,
    tcp_probe_fn: Any = None,
) -> dict[str, Any]:
    """仅探测 127.0.0.1 本机模型推理端口（Ollama / Apple Silicon MLX / LM Studio / vLLM），绝不出网。"""
    env = os.environ if environ is None else environ
    configured_raw = str(env.get("BANDI_LOCAL_LLM_BASE_URL") or "").strip()
    configured_host = ""
    if configured_raw:
        try:
            parsed = urllib.parse.urlsplit(configured_raw)
            # 绝不直接回显 parsed.netloc（可能内嵌 user:pass@ 凭据），仅重组 hostname[:port]
            host_only = str(parsed.hostname or "").strip()
            if host_only:
                host_disp = f"[{host_only}]" if ":" in host_only else host_only
                configured_host = f"{host_disp}:{parsed.port}" if parsed.port else host_disp
            else:
                configured_host = "<invalid>"
        except ValueError:
            configured_host = "<invalid>"

    from . import security_primitives

    safe_model = security_primitives.scrub_text_pii_and_secrets(
        str(env.get("BANDI_LOCAL_LLM_MODEL") or "").strip(),
        max_len=120,
    )

    probe_fn = _tcp_loopback_open if tcp_probe_fn is None else tcp_probe_fn
    detected: list[dict[str, Any]] = []
    if probe_network:
        for engine_id, label, port, base_url in _LOCAL_LLM_LOOPBACK_CANDIDATES:
            if probe_fn(port, timeout_s):
                detected.append(
                    {
                        "engine": engine_id,
                        "label": label,
                        "port": port,
                        "recommended_base_url": base_url,
                    }
                )

    return {
        "configured": bool(configured_raw),
        "configured_host": configured_host,
        "configured_model": safe_model,
        "loopback_probed": bool(probe_network),
        "detected_engines": detected,
        "in_container": Path("/.dockerenv").exists()
        or str(env.get("BANDI_ALLOW_CONTAINER_HOST_BRIDGE") or "").strip().lower() in ("1", "true", "yes", "on"),
    }


def build_cross_platform_runtime_report(
    repo_root: Path | None,
    data_dir: Path,
    *,
    airgap: bool = False,
    probe_network: bool = True,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """构建跨平台（macOS / Linux / Windows）宿主机与交付就绪体检摘要。"""
    env = os.environ if environ is None else environ
    plat = sys.platform.lower()
    mach = (platform.machine() or "").lower()
    is_macos = plat == "darwin"
    is_apple_silicon = is_macos and mach in ("arm64", "aarch64")
    is_windows = plat.startswith("win")

    docker_info = discover_docker_runtime(env)
    llm_info = probe_local_llm_endpoints(env, probe_network=probe_network)

    ui_dist_override = str(env.get("BANDI_UI_DIST") or "").strip()
    portal_dist_override = str(env.get("BANDI_PORTAL_DIST") or "").strip()
    ui_dist_path = Path(ui_dist_override) if ui_dist_override else (repo_root / "fde-ui" / "dist" if repo_root else None)
    portal_dist_path = Path(portal_dist_override) if portal_dist_override else (repo_root / "fde-portal" / "dist" if repo_root else None)
    ui_dist_ready = bool(ui_dist_path and (ui_dist_path / "index.html").is_file())
    portal_dist_ready = bool(portal_dist_path and (portal_dist_path / "index.html").is_file())
    uv_available = bool(shutil.which("uv"))
    node_available = bool(shutil.which("node"))
    cargo_available = bool(shutil.which("cargo"))

    hints: list[str] = []
    if not ui_dist_ready or not portal_dist_ready:
        if repo_root is None:
            hints.append(
                "当前为独立 Python 包安装且未指定前端构建目录：请设置 BANDI_REPO_ROOT=<源码仓路径> 或 BANDI_UI_DIST / BANDI_PORTAL_DIST 指向已构建的 dist 目录（纯 API 模式不受影响）。"
            )
        elif is_windows:
            hints.append("请运行 `pwsh -NoProfile -File scripts/install.ps1` 构建双前端静态产物。")
        else:
            hints.append("请运行 `bash scripts/install.sh` 构建双前端静态产物。")
    if not docker_info["available"]:
        if is_macos:
            hints.append("未检测到 Docker：macOS 推荐安装 OrbStack (`brew install --cask orbstack`) 或 Docker Desktop。")
        elif is_windows:
            hints.append("未检测到 Docker：Windows 请安装 Docker Desktop 并确保 docker 在 PATH 中。")
        else:
            hints.append("未检测到 Docker：Linux 请安装 Docker Engine 并授权当前用户访问 /var/run/docker.sock。")
    if not llm_info["configured"] and llm_info["detected_engines"]:
        first = llm_info["detected_engines"][0]
        hints.append(
            f"检测到本机推理服务 {first['label']}，可设置 BANDI_LOCAL_LLM_BASE_URL={first['recommended_base_url']}。"
        )
    elif not llm_info["configured"] and is_apple_silicon:
        hints.append(
            "Apple Silicon 推荐启动 Ollama (`ollama serve`) 或 MLX (`mlx_lm.server --port 8080`) 并指向 127.0.0.1。"
        )

    return {
        "schema_version": "bandi-runtime-probe/1.0",
        "os": {
            "platform": plat,
            "system": platform.system(),
            "machine": mach,
            "is_macos": is_macos,
            "is_apple_silicon": is_apple_silicon,
            "is_windows": is_windows,
            "python_version": platform.python_version(),
        },
        "toolchains": {
            "uv": uv_available,
            "node": node_available,
            "cargo": cargo_available,
        },
        "frontends": {
            "fde_ui_dist_ready": ui_dist_ready,
            "fde_portal_dist_ready": portal_dist_ready,
        },
        "container_runtime": {
            "available": docker_info["available"],
            "runtime_kind": docker_info["runtime_kind"],
            "socket_source": docker_info["socket_source"],
            "has_docker_host": bool(docker_info["docker_host"]),
        },
        "local_llm": llm_info,
        "airgap_mode": bool(airgap),
        "data_dir_exists": Path(data_dir).is_dir(),
        "hints": hints,
    }
