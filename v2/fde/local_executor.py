"""私有化本地隔离模型执行器桥（v1.1.0 · D-007 / D-022 / TASK-059）。

安全与架构边界（纯标准库，默认 fail-closed）：
1. **仅服务严格本地隔离执行器（`worker:local-*`）**：永久拒绝已退役的 `ollama:*`（TASK-059）与云端执行器；
2. **硬防数据出网与 SSRF（D-007）**：
   - 仅允许 `http` / `https` 协议，严禁内嵌 `user:pass@`、query 或 fragment；
   - 严禁云元数据地址（`169.254.0.0/16`、`fe80::/10`、`metadata.google.internal`）及已知公有云模型域名；
   - 默认**仅允许回环地址**（`127.0.0.1`、`localhost`、`::1`）；仅当显式配置
     `BANDI_LOCAL_LLM_ALLOW_PRIVATE_NET=1` 或在 `BANDI_LOCAL_LLM_ALLOWED_HOSTS` 白名单中声明时，
     才放行 RFC1918 私网 IP（`10/8`、`172.16/12`、`192.168/16`）或受控内网主机，**公网 IP 一律硬拒**；
3. **安全只读协议边界**：
   - 采用标准 OpenAI-compatible `POST /chat/completions`（兼容私有化部署的 vLLM / SGLang / llama.cpp）；
   - 绝不把模型返回文本当成 shell 命令执行；若传入隔离工作区 `cwd`，仅在校验不越界的前提下将脱敏输出
     写入 `<cwd>/.bandi/local-worker-output.md`，供 `EvalRun` 确定性断言核验；
4. **密钥零泄露**：支持 `BANDI_LOCAL_LLM_API_KEY` / `BANDI_LOCAL_LLM_API_KEY_FILE` / Vault KV2，
   异常文本、探针摘要与 job 结果绝不回显明文密钥。
"""

from __future__ import annotations

import atexit
from concurrent.futures import ThreadPoolExecutor
import hashlib
import ipaddress
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from . import local_readonly_tools as readonly_tools
from . import secret_provider, security_primitives
from .fs_lock import atomic_write_text

LOCAL_LLM_BASE_URL_ENV = "BANDI_LOCAL_LLM_BASE_URL"
LOCAL_LLM_MODEL_ENV = "BANDI_LOCAL_LLM_MODEL"
LOCAL_LLM_API_KEY_ENV = "BANDI_LOCAL_LLM_API_KEY"
LOCAL_LLM_API_KEY_FILE_ENV = "BANDI_LOCAL_LLM_API_KEY_FILE"
LOCAL_LLM_API_KEY_VAULT_PATH_ENV = "BANDI_LOCAL_LLM_API_KEY_VAULT_PATH"
LOCAL_LLM_API_KEY_VAULT_FIELD_ENV = "BANDI_LOCAL_LLM_API_KEY_VAULT_FIELD"
LOCAL_LLM_ENDPOINTS_JSON_ENV = "BANDI_LOCAL_LLM_ENDPOINTS_JSON"
LOCAL_LLM_ALLOWED_HOSTS_ENV = "BANDI_LOCAL_LLM_ALLOWED_HOSTS"
LOCAL_LLM_ALLOW_PRIVATE_NET_ENV = "BANDI_LOCAL_LLM_ALLOW_PRIVATE_NET"
LOCAL_LLM_ALLOW_CONTAINER_BRIDGE_ENV = "BANDI_ALLOW_CONTAINER_HOST_BRIDGE"
LOCAL_LLM_TIMEOUT_ENV = "BANDI_LOCAL_LLM_TIMEOUT_S"
LOCAL_LLM_READONLY_TOOLS_ENV = "BANDI_LOCAL_LLM_READONLY_TOOLS"
LOCAL_LLM_MAX_STEPS_ENV = "BANDI_LOCAL_LLM_MAX_STEPS"
LOCAL_LLM_TOOL_MAX_BYTES_ENV = "BANDI_LOCAL_LLM_TOOL_MAX_BYTES"
LOCAL_LLM_MAX_TOTAL_TOKENS_ENV = "BANDI_LOCAL_LLM_MAX_TOTAL_TOKENS"
LOCAL_LLM_REASONING_EFFORT_ENV = "BANDI_LOCAL_LLM_REASONING_EFFORT"
LOCAL_LLM_DISABLE_KEEPALIVE_ENV = "BANDI_LOCAL_LLM_DISABLE_KEEPALIVE"
_VALID_REASONING_EFFORTS: frozenset[str] = frozenset({"none", "low", "medium", "high"})
_THINK_BLOCK_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)

# 策略收口只读 MCP 工具 OpenAI function-calling schema（与 v2/fde/mcp_readonly_host.BUILTIN_TOOL_CATALOG 对齐）
MCP_READONLY_TOOL_SCHEMAS: tuple[dict[str, Any], ...] = (
    {
        "type": "function",
        "function": {
            "name": "edge_pii_csv_scan",
            "description": "只读扫描工作区目录/文件的 PII、密钥、宿主机路径或 CSV 结构质量（Rust bandi-edge 优先）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "enum": ["auto", "pii", "csv"]},
                    "rel_path": {"type": "string"},
                    "max_rows": {"type": "integer"},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "readonly_sqlite_inspect",
            "description": "只读检查隔离 SQLite 数据库 schema 或执行单条 SELECT/WITH/EXPLAIN 查询（结果自动脱敏）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "rel_path": {"type": "string"},
                    "action": {"type": "string", "enum": ["schema", "query"]},
                    "sql": {"type": "string"},
                    "max_rows": {"type": "integer"},
                },
                "required": ["rel_path"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "readonly_git_inspect",
            "description": "白名单执行只读 git status / log / diff_stat。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["status", "log", "diff_stat"]},
                    "limit": {"type": "integer"},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "readonly_docling_parse",
            "description": "只读解析工作区内办公文档（DOCX/XLSX/PPTX/PDF/MD/CSV）为脱敏 Markdown 预览与 SHA-256。",
            "parameters": {
                "type": "object",
                "properties": {
                    "rel_path": {"type": "string"},
                },
                "required": ["rel_path"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "wasm_sandbox_exec",
            "description": "在零文件系统/零网络/燃料计量 Rust WASM 沙箱中执行工作区内 .wasm 微工具。",
            "parameters": {
                "type": "object",
                "properties": {
                    "rel_path": {"type": "string"},
                    "func": {"type": "string"},
                    "int_args": {"type": "array", "items": {"type": "integer"}},
                    "fuel_limit": {"type": "integer"},
                    "input_text": {"type": "string"},
                },
                "required": ["rel_path", "func"],
                "additionalProperties": False,
            },
        },
    },
)
_MCP_TOOL_NAMES: frozenset[str] = frozenset(
    str((s.get("function") or {}).get("name") or "") for s in MCP_READONLY_TOOL_SCHEMAS
)
_HTTPX_CLIENTS_LOCK = threading.Lock()
_HTTPX_CLIENTS: dict[tuple[str, str], Any] = {}


def close_local_http_clients() -> None:
    """优雅关闭进程内缓存的本地模型 Keep-Alive HTTP 客户端池。"""
    with _HTTPX_CLIENTS_LOCK:
        clients = list(_HTTPX_CLIENTS.values())
        _HTTPX_CLIENTS.clear()
    for client in clients:
        try:
            client.close()
        except Exception as exc:  # noqa: BLE001
            _ = exc


atexit.register(close_local_http_clients)


def _get_keepalive_httpx_client(
    base_url: str,
    *,
    env: Mapping[str, str] | None = None,
) -> Any | None:
    """复用有界 Keep-Alive httpx.Client（trust_env=False 强制绕代理、follow_redirects=False 防 SSRF 重定向）。"""
    environ = os.environ if env is None else env
    if _is_truthy(str(environ.get(LOCAL_LLM_DISABLE_KEEPALIVE_ENV, ""))):
        return None
    try:
        import httpx  # noqa: PLC0415
    except ImportError:
        return None
    ca_raw = str(environ.get(security_primitives.CA_BUNDLE_ENV, "") or "").strip()
    ssl_ctx = security_primitives.resolve_ssl_context(ca_bundle=ca_raw, env=environ)
    key = (str(base_url).rstrip("/"), ca_raw)
    with _HTTPX_CLIENTS_LOCK:
        existing = _HTTPX_CLIENTS.get(key)
        if existing is not None and not getattr(existing, "is_closed", False):
            return existing
        if len(_HTTPX_CLIENTS) >= 16:
            stale = list(_HTTPX_CLIENTS.values())
            _HTTPX_CLIENTS.clear()
            for sc in stale:
                try:
                    sc.close()
                except Exception as exc:  # noqa: BLE001
                    _ = exc
        client = httpx.Client(
            verify=ssl_ctx if ssl_ctx is not None else True,
            trust_env=False,
            follow_redirects=False,
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=4, keepalive_expiry=60.0),
        )
        _HTTPX_CLIENTS[key] = client
        return client


def _parse_openai_sse_stream(
    lines_iter: Iterable[str],
    *,
    on_token: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """解析标准 OpenAI-compatible SSE 流（含 content delta 与 tool_calls 增量拼接），输出规范响应对象。"""
    content_parts: list[str] = []
    tool_calls_by_idx: dict[int, dict[str, Any]] = {}
    model_name = ""
    usage: dict[str, Any] = {}
    total_bytes = 0
    saw_data = False
    saw_done = False

    for raw_line in lines_iter:
        if saw_done:
            # 消费 [DONE] 后的收尾空行，确保 HTTP Keep-Alive 连接完整归还连接池
            continue
        line = str(raw_line or "").strip()
        if not line or line.startswith(":"):
            continue
        if not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        total_bytes += len(data_str.encode("utf-8"))
        if total_bytes > MAX_RESPONSE_BYTES:
            raise LocalExecutorError("response_too_large", "本地模型流式响应超过 2MB 上限")
        if data_str == "[DONE]":
            saw_done = True
            continue
        try:
            chunk = json.loads(data_str)
        except ValueError as exc:
            raise LocalExecutorError("invalid_response", "本地模型 SSE 流包含非法 JSON 分片") from exc
        if not isinstance(chunk, dict):
            continue
        saw_data = True
        if chunk.get("model"):
            model_name = str(chunk["model"])
        if isinstance(chunk.get("usage"), dict):
            usage = dict(chunk["usage"])
        choices = chunk.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            continue
        delta = choices[0].get("delta")
        if not isinstance(delta, dict):
            continue
        delta_content = delta.get("content")
        if isinstance(delta_content, str) and delta_content:
            content_parts.append(delta_content)
            if on_token is not None:
                on_token(delta_content)
        else:
            # 兼容 Ollama Qwen3 / DeepSeek-R1 等推理模型的流式 reasoning 片段：
            # 仅实时推送思考流给 on_token（保障亚秒级 TTFT），绝不混入最终 content_parts 以防破坏结构化 JSON 解析
            delta_reasoning = delta.get("reasoning") or delta.get("reasoning_content")
            if isinstance(delta_reasoning, str) and delta_reasoning and on_token is not None:
                on_token(delta_reasoning)
        delta_tcs = delta.get("tool_calls")
        if isinstance(delta_tcs, list):
            for tc_delta in delta_tcs:
                if not isinstance(tc_delta, dict):
                    continue
                idx = int(tc_delta.get("index") or 0)
                entry = tool_calls_by_idx.setdefault(
                    idx,
                    {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                )
                if tc_delta.get("id"):
                    entry["id"] = str(tc_delta["id"])
                fn_delta = tc_delta.get("function")
                if isinstance(fn_delta, dict):
                    if fn_delta.get("name"):
                        entry["function"]["name"] += str(fn_delta["name"])
                    if fn_delta.get("arguments"):
                        entry["function"]["arguments"] += str(fn_delta["arguments"])

    if not saw_data:
        raise LocalExecutorError("invalid_response", "本地模型 SSE 流未返回任何有效数据分片")

    msg: dict[str, Any] = {"role": "assistant", "content": "".join(content_parts)}
    if tool_calls_by_idx:
        msg["tool_calls"] = [tool_calls_by_idx[i] for i in sorted(tool_calls_by_idx.keys())]
    return {
        "model": model_name,
        "choices": [{"index": 0, "message": msg}],
        "usage": usage,
    }


def strip_reasoning_blocks(text: str) -> tuple[str, bool]:
    """剥离本地推理模型（如 Qwen3 / DeepSeek-R1）内嵌的 <think>...</think> 思考块，避免破坏结构化 JSON 解析。"""
    raw = str(text or "")
    if "<think>" not in raw.lower():
        return raw, False
    cleaned = _THINK_BLOCK_RE.sub("", raw)
    low_idx = cleaned.lower().find("<think>")
    if low_idx != -1:
        prefix = cleaned[:low_idx].strip()
        if prefix:
            cleaned = prefix
    cleaned = cleaned.strip()
    return (cleaned if cleaned else raw.strip()), True

DEFAULT_TIMEOUT_S = 120.0
DEFAULT_PROBE_TIMEOUT_S = 3.0
DEFAULT_MAX_TOOL_STEPS = 6
MAX_TOOL_STEPS_CAP = 12
DEFAULT_MAX_TOTAL_TOKENS = 64_000
MAX_CALLS_PER_TURN = 8
MAX_RESPONSE_BYTES = 2 * 1024 * 1024  # 2 MiB 硬上限，防大响应打爆内存

_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
_CONTAINER_HOST_BRIDGES: frozenset[str] = frozenset({"host.docker.internal", "host.orb.internal"})
_FORBIDDEN_CLOUD_SUFFIXES: tuple[str, ...] = (
    "openai.com",
    "anthropic.com",
    "googleapis.com",
    "generativelanguage.googleapis.com",
    "deepseek.com",
    "moonshot.cn",
    "dashscope.aliyuncs.com",
    "cohere.com",
    "groq.com",
    "openrouter.ai",
    "together.xyz",
    "bedrock.amazonaws.com",
    "azure.com",
    "metadata.google.internal",
)


class LocalExecutorError(RuntimeError):
    """本地隔离执行器配置、端点安全或调用失败（保证绝不含明文密钥）。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _is_truthy(raw: str) -> bool:
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")


def _parse_allowed_hosts(env: Mapping[str, str]) -> set[str]:
    raw = str(env.get(LOCAL_LLM_ALLOWED_HOSTS_ENV, "") or "").strip()
    if not raw:
        return set()
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def _is_forbidden_cloud_host(host: str) -> bool:
    h = host.strip().lower().rstrip(".")
    for suffix in _FORBIDDEN_CLOUD_SUFFIXES:
        if h == suffix or h.endswith("." + suffix):
            return True
    return False


def _is_container_bridge_enabled(environ: Mapping[str, str]) -> bool:
    return Path("/.dockerenv").exists() or _is_truthy(str(environ.get(LOCAL_LLM_ALLOW_CONTAINER_BRIDGE_ENV, "")))


def _resolve_host_ips(host: str) -> list[str]:
    ips: list[str] = []
    for entry in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM):
        addr = entry[4][0] if entry and len(entry) >= 5 and entry[4] else ""
        if addr and addr not in ips:
            ips.append(str(addr))
    return ips


def validate_local_base_url(
    raw_url: str,
    *,
    env: Mapping[str, str] | None = None,
    host_resolver: Callable[[str], Sequence[str]] | None = None,
    data_dir: Path | None = None,
    engagement_id: str = "",
) -> str:
    """严格校验私有化本地模型基址（防公网泄露与 SSRF，默认仅放行回环，联动统一出口守卫）。"""
    if data_dir is not None and engagement_id:
        from . import egress_guard as _egress_guard

        try:
            _egress_guard.enforce_egress(
                Path(data_dir),
                engagement_id,
                channel="external_llm",
                target_url=str(raw_url or "").strip(),
                env=env,
            )
        except _egress_guard.EgressGuardError as exc:
            raise LocalExecutorError("unsafe_endpoint", str(exc)) from None
    environ = os.environ if env is None else env
    text = str(raw_url or "").strip()
    if not text or len(text) > 500 or any(ch.isspace() for ch in text):
        raise LocalExecutorError("unsafe_endpoint", "本地模型 base_url 不能为空且不可含空白字符")
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError as exc:
        raise LocalExecutorError("unsafe_endpoint", "本地模型 base_url 格式非法") from exc
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise LocalExecutorError("unsafe_endpoint", "本地模型 base_url 必须是合法 http/https 地址")
    if parsed.username is not None or parsed.password is not None:
        raise LocalExecutorError("unsafe_endpoint", "本地模型 base_url 严禁内嵌凭据")
    if parsed.query or parsed.fragment:
        raise LocalExecutorError("unsafe_endpoint", "本地模型 base_url 不可携带 query 或 fragment")

    host = parsed.hostname.strip().lower()
    if _is_forbidden_cloud_host(host):
        raise LocalExecutorError(
            "unsafe_endpoint",
            f"D-007 红线：本地隔离执行器严禁指向公有云或元数据主机（{host}）",
        )

    allow_private = _is_truthy(str(environ.get(LOCAL_LLM_ALLOW_PRIVATE_NET_ENV, "")))
    allowed_hosts = _parse_allowed_hosts(environ)

    # 先判断是否为字面 IP 地址
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        # 展开 IPv4-mapped IPv6（如 ::ffff:169.254.169.254）防 SSRF 绕过
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
            ip_obj = ip_obj.ipv4_mapped
        is_ipv6_imds = isinstance(ip_obj, ipaddress.IPv6Address) and (
            ip_obj in ipaddress.IPv6Network("fd00:ec2::/32")
        )
        if ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified or is_ipv6_imds:
            raise LocalExecutorError(
                "unsafe_endpoint",
                f"D-007 红线：禁止访问链路本地/元数据或保留 IP（{host}）",
            )
        if ip_obj.is_loopback:
            return text.rstrip("/")
        if ip_obj.is_private and (allow_private or host in allowed_hosts):
            return text.rstrip("/")
        raise LocalExecutorError(
            "unsafe_endpoint",
            f"D-007 红线：IP {host} 不在本地回环或已授权私网白名单内（拒绝出网）",
        )

    # 非 IP 主机名：默认仅允许 localhost；容器内桥接宿主机 MLX/Ollama 需处于容器环境且解析 IP 严守非公网/非 IMDS/非 ULA
    if host in _LOOPBACK_HOSTS:
        return text.rstrip("/")
    if host in _CONTAINER_HOST_BRIDGES and _is_container_bridge_enabled(environ):
        _validate_container_bridge_ips(host, host_resolver=host_resolver)
        return text.rstrip("/")
    if host in allowed_hosts:
        return text.rstrip("/")
    raise LocalExecutorError(
        "unsafe_endpoint",
        f"D-007 红线：主机 {host} 未登记在 {LOCAL_LLM_ALLOWED_HOSTS_ENV} 白名单中（默认仅放行回环）",
    )


def _validate_container_bridge_ips(
    host: str,
    *,
    host_resolver: Callable[[str], Sequence[str]] | None = None,
) -> list[str]:
    """解析并校验容器宿主机桥接域名（仅放行回环与 RFC1918 私网 IPv4，拒绝公网/链路本地/IPv6 ULA 元数据段）。"""
    resolver = _resolve_host_ips if host_resolver is None else host_resolver
    try:
        resolved_ips = list(resolver(host))
    except OSError as exc:
        raise LocalExecutorError(
            "unsafe_endpoint",
            f"D-007 红线：容器宿主机桥接域名 {host} 无法解析（{type(exc).__name__}）",
        ) from None
    if not resolved_ips:
        raise LocalExecutorError("unsafe_endpoint", f"D-007 红线：容器宿主机桥接域名 {host} 未返回任何 IP")
    validated: list[str] = []
    for raw_ip in resolved_ips:
        try:
            rip = ipaddress.ip_address(str(raw_ip).strip())
        except ValueError as exc:
            raise LocalExecutorError("unsafe_endpoint", f"D-007 红线：桥接域名 {host} 返回非法 IP") from exc
        if isinstance(rip, ipaddress.IPv6Address) and rip.ipv4_mapped is not None:
            rip = rip.ipv4_mapped
        is_ipv6_ula = isinstance(rip, ipaddress.IPv6Address) and (rip in ipaddress.IPv6Network("fc00::/7"))
        if (
            rip.is_link_local
            or rip.is_multicast
            or rip.is_unspecified
            or is_ipv6_ula
            or not (rip.is_loopback or rip.is_private)
        ):
            raise LocalExecutorError(
                "unsafe_endpoint",
                f"D-007 红线：拒绝桥接域名 {host} 解析到公网或元数据/ULA 地址（{rip}）",
            )
        validated.append(str(rip))
    return validated


def _extract_local_profile(executor_or_profile: str) -> str:
    raw = str(executor_or_profile or "").strip()
    low = raw.lower()
    if low.startswith("ollama:"):
        raise LocalExecutorError("retired_executor", "遵循 TASK-059：禁止调用已退役的 ollama:* 执行器")
    if low.startswith("worker:"):
        profile = raw.split(":", 1)[1].strip()
    else:
        profile = raw
    if not profile.lower().startswith("local-") or len(profile) <= len("local-"):
        raise LocalExecutorError("invalid_executor", f"仅支持严格本地隔离执行器 worker:local-*，收到：{executor_or_profile!r}")
    return profile


def _resolve_api_key(
    endpoint_cfg: Mapping[str, Any],
    *,
    env: Mapping[str, str],
    opener: Callable[..., Any] | None = None,
) -> str:
    # 端点级自定义环境变量名优先（绝不把明文 key 写进 JSON 配置）
    custom_key_env = str(endpoint_cfg.get("api_key_env") or "").strip()
    if custom_key_env:
        val = str(env.get(custom_key_env, "") or "").strip()
        if val:
            return val
    direct = str(env.get(LOCAL_LLM_API_KEY_ENV, "") or "").strip()
    if direct:
        return direct
    key_file = str(env.get(LOCAL_LLM_API_KEY_FILE_ENV, "") or "").strip()
    if key_file:
        try:
            return secret_provider.load_secret_from_file(key_file)
        except secret_provider.SecretProviderError as exc:
            raise LocalExecutorError("secret_error", f"本地执行器 API Key 文件不可读（{exc.code}）") from None
    vault_path = str(env.get(LOCAL_LLM_API_KEY_VAULT_PATH_ENV, "") or "").strip()
    if vault_path:
        field = str(env.get(LOCAL_LLM_API_KEY_VAULT_FIELD_ENV, "api_key") or "api_key").strip()
        try:
            return secret_provider.load_secret_from_vault_kv2(vault_path, field, env=env, opener=opener)
        except secret_provider.SecretProviderError as exc:
            raise LocalExecutorError("secret_error", f"从 Vault 加载本地执行器密钥失败（{exc.code}）") from None
    return ""


def resolve_local_endpoint(
    executor_or_profile: str = "worker:local-qwen-airgap",
    *,
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
    data_dir: Path | str | None = None,
    engagement_id: str = "",
) -> dict[str, Any]:
    """解析并安全校验目标 `worker:local-*` 的私有化 OpenAI-compatible 端点配置。"""
    environ = os.environ if env is None else env
    profile = _extract_local_profile(executor_or_profile)

    endpoints_raw = str(environ.get(LOCAL_LLM_ENDPOINTS_JSON_ENV, "") or "").strip()
    endpoint_cfg: dict[str, Any] = {}
    if endpoints_raw:
        try:
            parsed_map = json.loads(endpoints_raw)
        except ValueError as exc:
            raise LocalExecutorError("invalid_config", f"{LOCAL_LLM_ENDPOINTS_JSON_ENV} 不是合法 JSON") from exc
        if not isinstance(parsed_map, dict):
            raise LocalExecutorError("invalid_config", f"{LOCAL_LLM_ENDPOINTS_JSON_ENV} 必须是对象")
        entry = parsed_map.get(profile) or parsed_map.get(f"worker:{profile}")
        if entry is not None:
            if not isinstance(entry, dict):
                raise LocalExecutorError("invalid_config", f"端点配置 {profile} 必须是对象")
            endpoint_cfg = dict(entry)

    raw_url = str(endpoint_cfg.get("base_url") or environ.get(LOCAL_LLM_BASE_URL_ENV, "") or "").strip()
    if not raw_url:
        raise LocalExecutorError(
            "not_configured",
            f"本地隔离执行器 {profile} 未配置私有化端点（请设置 {LOCAL_LLM_BASE_URL_ENV} 或 {LOCAL_LLM_ENDPOINTS_JSON_ENV}）",
        )
    base_url = validate_local_base_url(
        raw_url,
        env=environ,
        data_dir=Path(data_dir) if data_dir is not None else None,
        engagement_id=engagement_id,
    )
    model = str(endpoint_cfg.get("model") or environ.get(LOCAL_LLM_MODEL_ENV, "") or profile).strip()
    if not model:
        raise LocalExecutorError("invalid_config", "本地模型名称不能为空")

    timeout_raw = endpoint_cfg.get("timeout_s") or environ.get(LOCAL_LLM_TIMEOUT_ENV, "")
    timeout_s = DEFAULT_TIMEOUT_S
    if timeout_raw not in ("", None):
        try:
            timeout_s = float(timeout_raw)
            if timeout_s <= 0.0 or timeout_s > 600.0:
                raise ValueError("out of range")
        except (TypeError, ValueError) as exc:
            raise LocalExecutorError("invalid_config", "timeout_s 必须是 (0, 600] 数值") from exc

    reasoning_raw = str(
        endpoint_cfg.get("reasoning_effort") or environ.get(LOCAL_LLM_REASONING_EFFORT_ENV, "") or ""
    ).strip().lower()
    if reasoning_raw and reasoning_raw not in _VALID_REASONING_EFFORTS:
        raise LocalExecutorError(
            "invalid_config",
            f"reasoning_effort 必须是 {sorted(_VALID_REASONING_EFFORTS)} 之一，收到：{reasoning_raw!r}",
        )

    api_key = _resolve_api_key(endpoint_cfg, env=environ, opener=opener)
    # 对 HTTP 容器桥接域名固定已校验 IP + Host 头，消除校验与连接之间的 DNS Rebinding TOCTOU
    connect_base_url = base_url
    pinned_host_header = ""
    parsed_base = urllib.parse.urlsplit(base_url)
    base_host_lower = str(parsed_base.hostname or "").strip().lower()
    if parsed_base.scheme == "http" and base_host_lower in _CONTAINER_HOST_BRIDGES and _is_container_bridge_enabled(environ):
        pinned_ips = _validate_container_bridge_ips(base_host_lower)
        pinned_ip = pinned_ips[0]
        ip_literal = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
        port_part = f":{parsed_base.port}" if parsed_base.port else ""
        connect_base_url = urllib.parse.urlunsplit(
            (parsed_base.scheme, f"{ip_literal}{port_part}", parsed_base.path, "", "")
        ).rstrip("/")
        pinned_host_header = parsed_base.netloc
    return {
        "profile": profile,
        "executor": f"worker:{profile}",
        "base_url": base_url,
        "connect_base_url": connect_base_url,
        "pinned_host_header": pinned_host_header,
        "base_url_host": parsed_base.netloc,
        "model": model,
        "timeout_s": timeout_s,
        "reasoning_effort": reasoning_raw,
        "api_key": api_key,
    }


def _read_bounded_json(resp: Any) -> dict[str, Any]:
    raw = resp.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise LocalExecutorError("response_too_large", "本地模型响应超过 2MB 上限")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise LocalExecutorError("invalid_response", "本地模型返回的不是合法 UTF-8 JSON") from exc
    if not isinstance(parsed, dict):
        raise LocalExecutorError("invalid_response", "本地模型响应顶层必须是 JSON 对象")
    return parsed


def _write_isolated_output(
    cwd: Path | str | None,
    executor: str,
    model: str,
    text: str,
    *,
    tool_trace: list[dict[str, Any]] | None = None,
    output_sha256: str = "",
) -> str:
    """在校验不越界的前提下，将本地模型推理结果写入隔离工作区 `.bandi/local-worker-output.md`。"""
    if not cwd:
        return ""
    ws = Path(cwd).resolve()
    if not ws.is_dir():
        return ""
    bandi_dir = (ws / ".bandi").resolve()
    out_file = (ws / ".bandi" / "local-worker-output.md").resolve()
    if not bandi_dir.is_relative_to(ws) or not out_file.is_relative_to(ws):
        raise LocalExecutorError("invalid_workspace", "隔离工作区 .bandi 目录存在符号链接越界")
    header_lines = [
        "# Local Isolated Worker Output",
        "",
        f"- executor: {executor}",
        f"- model: {model}",
        "- isolation: local_only",
    ]
    if output_sha256:
        header_lines.append(f"- output_sha256: {output_sha256}")
    if tool_trace is not None:
        header_lines.append("- readonly_tools: true")
        header_lines.append(f"- tool_calls_count: {len(tool_trace)}")
        if tool_trace:
            header_lines.append("")
            header_lines.append("## Readonly Tool Trace")
            for item in tool_trace:
                header_lines.append(
                    f"- step {item['step']}: `{item['tool']}` ok={item['ok']} "
                    f"err={item['error_code'] or 'none'} bytes={item['bytes_returned']} "
                    f"args={json.dumps(item['args_summary'], ensure_ascii=False)}"
                )
    header_lines.extend(["", "---", "", ""])
    header = "\n".join(header_lines)
    atomic_write_text(out_file, header + text + ("\n" if not text.endswith("\n") else ""))
    return ".bandi/local-worker-output.md"


def _post_chat_completions(
    cfg: Mapping[str, Any],
    request_payload: Mapping[str, Any],
    *,
    timeout_s: float,
    opener: Callable[..., Any] | None = None,
    env: Mapping[str, str] | None = None,
    stream: bool = False,
    on_token: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    target_base = str(cfg.get("connect_base_url") or cfg["base_url"])
    url = f"{target_base}/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream" if stream else "application/json",
    }
    if cfg.get("pinned_host_header"):
        headers["Host"] = str(cfg["pinned_host_header"])
    if cfg["api_key"]:
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    body = json.dumps(request_payload, ensure_ascii=False).encode("utf-8")

    # 优先复用 Keep-Alive httpx.Client（当调用方未注入自定义 opener 且 httpx 可用时）
    if opener is None:
        try:
            client = _get_keepalive_httpx_client(target_base, env=env)
        except security_primitives.EnterpriseSecurityError as exc:
            raise LocalExecutorError(exc.code, str(exc)) from None
        if client is not None:
            import httpx  # noqa: PLC0415

            try:
                if stream:
                    with client.stream("POST", url, content=body, headers=headers, timeout=timeout_s) as resp:
                        if resp.status_code != 200:
                            raise LocalExecutorError("http_error", f"本地模型服务返回 HTTP {resp.status_code}")
                        ctype = str(resp.headers.get("content-type") or "").lower()
                        if "text/event-stream" not in ctype:
                            raw_bytes = resp.read()
                            if len(raw_bytes) > MAX_RESPONSE_BYTES:
                                raise LocalExecutorError("response_too_large", "本地模型响应超过 2MB 上限")
                            parsed = json.loads(raw_bytes.decode("utf-8"))
                            if not isinstance(parsed, dict):
                                raise LocalExecutorError("invalid_response", "本地模型响应顶层必须是 JSON 对象")
                            return parsed
                        return _parse_openai_sse_stream(resp.iter_lines(), on_token=on_token)
                resp = client.post(url, content=body, headers=headers, timeout=timeout_s)
                if resp.status_code != 200:
                    raise LocalExecutorError("http_error", f"本地模型服务返回 HTTP {resp.status_code}")
                raw_bytes = resp.content
                if len(raw_bytes) > MAX_RESPONSE_BYTES:
                    raise LocalExecutorError("response_too_large", "本地模型响应超过 2MB 上限")
                try:
                    parsed = json.loads(raw_bytes.decode("utf-8"))
                except (UnicodeDecodeError, ValueError) as exc:
                    raise LocalExecutorError("invalid_response", "本地模型返回的不是合法 UTF-8 JSON") from exc
                if not isinstance(parsed, dict):
                    raise LocalExecutorError("invalid_response", "本地模型响应顶层必须是 JSON 对象")
                return parsed
            except LocalExecutorError:
                raise
            except (httpx.TimeoutException, httpx.HTTPError, OSError):
                raise LocalExecutorError("unreachable", f"无法连接本地隔离模型端点（{cfg['base_url_host']}）") from None

    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    try:
        open_fn = opener or security_primitives.build_enterprise_opener(
            target_url=url,
            allow_proxy=False,
            env=env,
        )
    except security_primitives.EnterpriseSecurityError as exc:
        raise LocalExecutorError(exc.code, str(exc)) from None
    try:
        with open_fn(req, timeout=timeout_s) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            if status != 200:
                raise LocalExecutorError("http_error", f"本地模型服务返回 HTTP {status}")
            if stream:
                raw_bytes = resp.read(MAX_RESPONSE_BYTES + 1)
                if len(raw_bytes) > MAX_RESPONSE_BYTES:
                    raise LocalExecutorError("response_too_large", "本地模型流式响应超过 2MB 上限")
                decoded_text = raw_bytes.decode("utf-8", errors="replace")
                if "data:" in decoded_text:
                    return _parse_openai_sse_stream(decoded_text.splitlines(), on_token=on_token)
                try:
                    parsed = json.loads(decoded_text)
                except ValueError as exc:
                    raise LocalExecutorError("invalid_response", "本地模型返回的不是合法 UTF-8 JSON") from exc
                if not isinstance(parsed, dict):
                    raise LocalExecutorError("invalid_response", "本地模型响应顶层必须是 JSON 对象")
                return parsed
            return _read_bounded_json(resp)
    except LocalExecutorError:
        raise
    except urllib.error.HTTPError as exc:
        raise LocalExecutorError("http_error", f"本地模型服务拒绝请求：HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise LocalExecutorError("unreachable", f"无法连接本地隔离模型端点（{cfg['base_url_host']}）") from None


def _parse_int_setting(
    raw: Any,
    *,
    default: int,
    low: int,
    high: int,
) -> int:
    if raw in (None, ""):
        return default
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return default
    return max(low, min(val, high))


def run_local_readonly_tool_loop(
    prompt: str,
    *,
    workspace: Path | str,
    executor_or_profile: str = "worker:local-qwen-airgap",
    system_prompt: str = "",
    allowed_tool_names: Sequence[str] | None = None,
    max_steps: int | None = None,
    max_tool_bytes: int | None = None,
    total_timeout_s: float | None = None,
    max_total_tokens: int | None = None,
    fail_on_disallowed_tool: bool = True,
    write_output_file: bool = True,
    data_dir: Path | str | None = None,
    engagement_id: str = "",
    enable_mcp_readonly_tools: bool = False,
    actor: str = "fde@local",
    stream: bool = False,
    on_token: Callable[[str], None] | None = None,
    force_final_synthesis: bool = False,
    max_tokens: int | None = None,
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """在严格囚禁的只读工作区内执行本地模型多步 tool_calls 循环（v1.7.0，绝不写文件或执行命令）。"""
    clean_prompt = str(prompt or "").strip()
    if not clean_prompt:
        raise LocalExecutorError("invalid", "prompt 不能为空")
    ws = Path(workspace).resolve()
    if not ws.is_dir():
        raise LocalExecutorError("invalid_workspace", "workspace 必须是已存在的目录")

    environ = os.environ if env is None else env
    cfg = resolve_local_endpoint(
        executor_or_profile,
        env=environ,
        opener=opener,
        data_dir=data_dir,
        engagement_id=engagement_id,
    )

    bounded_steps = _parse_int_setting(
        max_steps if max_steps is not None else environ.get(LOCAL_LLM_MAX_STEPS_ENV),
        default=DEFAULT_MAX_TOOL_STEPS,
        low=1,
        high=MAX_TOOL_STEPS_CAP,
    )
    bounded_tool_bytes = readonly_tools.clamp_tool_max_bytes(
        max_tool_bytes
        if max_tool_bytes is not None
        else _parse_int_setting(
            environ.get(LOCAL_LLM_TOOL_MAX_BYTES_ENV),
            default=readonly_tools.DEFAULT_TOOL_MAX_BYTES,
            low=readonly_tools.MIN_TOOL_MAX_BYTES,
            high=readonly_tools.MAX_TOOL_MAX_BYTES,
        )
    )
    bounded_tokens = _parse_int_setting(
        max_total_tokens if max_total_tokens is not None else environ.get(LOCAL_LLM_MAX_TOTAL_TOKENS_ENV),
        default=DEFAULT_MAX_TOTAL_TOKENS,
        low=256,
        high=500_000,
    )
    deadline_s = float(total_timeout_s) if total_timeout_s is not None else float(cfg["timeout_s"])
    if deadline_s <= 0.0:
        raise LocalExecutorError("invalid_config", "total_timeout_s 必须大于 0")

    base_guard = (
        "你是班底 FDE 私有化本地只读执行器。仅允许调用提供的只读工作区工具检索证据，"
        "严禁越界路径、严禁读取密钥/.env、严禁假设写权限，最终输出结构化只读结论。"
    )
    extra_sys = str(system_prompt or "").strip()
    sys_msg = f"{base_guard}\n\n{extra_sys}" if extra_sys else base_guard

    all_known_tools = frozenset(readonly_tools.ALLOWED_TOOL_NAMES) | _MCP_TOOL_NAMES
    wants_mcp_tools = bool(enable_mcp_readonly_tools)
    if allowed_tool_names is None:
        selected_names: list[str] = list(readonly_tools.ALLOWED_TOOL_NAMES)
        if wants_mcp_tools:
            selected_names.extend(sorted(_MCP_TOOL_NAMES))
    else:
        selected_names = []
        for raw_t in allowed_tool_names:
            tname = str(raw_t or "").strip()
            if not tname or tname not in all_known_tools:
                raise LocalExecutorError(
                    "invalid_config",
                    f"allowed_tool_names 包含非内置只读工具：{raw_t!r}",
                )
            if tname in _MCP_TOOL_NAMES:
                wants_mcp_tools = True
            if tname not in selected_names:
                selected_names.append(tname)
        if not selected_names:
            raise LocalExecutorError("invalid_config", "allowed_tool_names 不能为空")

    # 接入策略收口只读 MCP 工具时强制经过 mcp_readonly_host 校验项目密级与插件钳制策略（fail-closed）
    mcp_enabled_ids: set[str] = set()
    mcp_host_mod: Any = None
    if wants_mcp_tools:
        if data_dir is None or not str(engagement_id or "").strip():
            raise LocalExecutorError(
                "invalid_config",
                "启用策略收口只读 MCP/WASM 工具时必须提供 data_dir 与 engagement_id 以执行密级与插件策略钳制",
            )
        from . import mcp_readonly_host as _mcp_host

        mcp_host_mod = _mcp_host
        try:
            catalog = mcp_host_mod.list_readonly_tools(Path(data_dir), str(engagement_id).strip())
        except mcp_host_mod.McpReadonlyError as exc:
            raise LocalExecutorError(exc.code, str(exc)) from None
        policy_enabled = {
            str(item.get("tool_id") or "")
            for item in (catalog.get("tools") or [])
            if isinstance(item, Mapping) and item.get("enabled")
        }
        filtered_names: list[str] = []
        for tname in selected_names:
            if tname in _MCP_TOOL_NAMES:
                if tname in policy_enabled:
                    filtered_names.append(tname)
                    mcp_enabled_ids.add(tname)
            else:
                filtered_names.append(tname)
        if not filtered_names:
            raise LocalExecutorError("policy_clamped", "所有请求的只读 MCP 工具均被当前项目插件策略禁用")
        active_allowed: frozenset[str] = frozenset(filtered_names)
    else:
        active_allowed = frozenset(selected_names)

    all_schemas = (*readonly_tools.READONLY_TOOL_SCHEMAS, *MCP_READONLY_TOOL_SCHEMAS)
    active_tool_schemas = [
        schema
        for schema in all_schemas
        if str((schema.get("function") or {}).get("name") or "") in active_allowed
    ]
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": sys_msg},
        {"role": "user", "content": clean_prompt},
    ]
    tool_trace: list[dict[str, Any]] = []
    usage_totals = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    started = time.monotonic()
    resolved_model = str(cfg["model"])

    def _summarize_any_tool_args(tname: str, pargs: Mapping[str, Any]) -> dict[str, Any]:
        if tname in readonly_tools.ALLOWED_TOOL_NAMES:
            return readonly_tools.summarize_tool_args(tname, pargs)
        out_sum: dict[str, Any] = {}
        for k in ("rel_path", "mode", "action", "func", "fuel_limit", "max_rows", "limit"):
            if k in pargs and pargs[k] not in (None, ""):
                out_sum[k] = str(pargs[k])[:120]
        return out_sum

    def _run_single_tool(tname: str, pargs: dict[str, Any]) -> dict[str, Any]:
        if tname in mcp_enabled_ids and mcp_host_mod is not None:
            try:
                res_obj = mcp_host_mod.run_readonly_tool(
                    Path(data_dir),  # type: ignore[arg-type]
                    str(engagement_id).strip(),
                    tname,
                    pargs,
                    workspace_root=ws,
                    actor=actor,
                )
                return {
                    "ok": True,
                    "tool_id": tname,
                    "verdict": res_obj.get("verdict", "PASS"),
                    "result": res_obj.get("result"),
                    "tool_receipt_preview": res_obj.get("tool_receipt_preview"),
                }
            except mcp_host_mod.McpReadonlyError as exc:
                return {"ok": False, "error_code": exc.code, "error": str(exc)}
        return readonly_tools.execute_readonly_tool(
            ws,
            tname,
            pargs,
            max_bytes=bounded_tool_bytes,
        )

    for step in range(1, bounded_steps + 1):
        elapsed = time.monotonic() - started
        remaining = deadline_s - elapsed
        if remaining <= 0.0:
            raise LocalExecutorError("timeout_exceeded", f"本地只读工具循环超过总时限 {deadline_s:.1f}s")

        effective_stream = bool(stream or on_token is not None)
        final_synth_turn = bool(force_final_synthesis and step == bounded_steps and len(tool_trace) > 0)
        if final_synth_turn:
            messages.append(
                {
                    "role": "user",
                    "content": "已到达只读工具调用上限。请立即基于已读取的文件内容直接输出最终答案或补丁提案，不要再调用工具。",
                }
            )
        req_body: dict[str, Any] = {
            "model": cfg["model"],
            "messages": messages,
            "tools": active_tool_schemas,
            "tool_choice": "none" if final_synth_turn else "auto",
            "temperature": 0.0,
            "stream": effective_stream,
        }
        if max_tokens is not None and int(max_tokens) > 0:
            req_body["max_tokens"] = int(max_tokens)
        if cfg.get("reasoning_effort"):
            req_body["reasoning_effort"] = cfg["reasoning_effort"]
        payload = _post_chat_completions(
            cfg,
            req_body,
            timeout_s=min(float(cfg["timeout_s"]), max(0.5, remaining)),
            opener=opener,
            env=environ,
            stream=effective_stream,
            on_token=on_token,
        )
        if payload.get("model"):
            resolved_model = str(payload["model"])

        usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
        p_tok = int(usage.get("prompt_tokens") or 0)
        c_tok = int(usage.get("completion_tokens") or 0)
        t_tok = int(usage.get("total_tokens") or (p_tok + c_tok))
        usage_totals["prompt_tokens"] += p_tok
        usage_totals["completion_tokens"] += c_tok
        usage_totals["total_tokens"] += t_tok
        if usage_totals["total_tokens"] > bounded_tokens:
            raise LocalExecutorError(
                "token_limit_exceeded",
                f"本地只读工具循环累计 token（{usage_totals['total_tokens']}）超出上限 {bounded_tokens}",
            )

        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise LocalExecutorError("invalid_response", "本地模型响应缺少 choices[0]")
        message = choices[0].get("message")
        if not isinstance(message, dict):
            raise LocalExecutorError("invalid_response", "本地模型响应缺少 choices[0].message")

        raw_calls = message.get("tool_calls")
        if isinstance(raw_calls, list) and raw_calls:
            bounded_calls = [c for c in raw_calls[:MAX_CALLS_PER_TURN] if isinstance(c, dict)]
            messages.append(
                {
                    "role": "assistant",
                    "content": str(message.get("content") or ""),
                    "tool_calls": bounded_calls,
                }
            )
            # 先按原序完成参数解析与白名单/策略硬门校验（违规立即 fail-closed 拦截）
            prepared: list[tuple[int, str, str, dict[str, Any], str, bool]] = []
            for idx, call in enumerate(bounded_calls):
                call_id = str(call.get("id") or f"call_{step}_{idx}")
                fn_obj = call.get("function") if isinstance(call.get("function"), dict) else {}
                tool_name = str(fn_obj.get("name") or "").strip()
                raw_args = fn_obj.get("arguments")
                parsed_args: dict[str, Any] = {}
                args_error = ""
                if isinstance(raw_args, dict):
                    parsed_args = dict(raw_args)
                elif isinstance(raw_args, str) and raw_args.strip():
                    try:
                        decoded = json.loads(raw_args)
                        if isinstance(decoded, dict):
                            parsed_args = decoded
                        else:
                            args_error = "invalid_arguments"
                    except ValueError:
                        args_error = "invalid_arguments"
                is_allowed = tool_name in active_allowed
                if not is_allowed and fail_on_disallowed_tool:
                    tool_trace.append(
                        {
                            "step": step,
                            "tool": tool_name or "<empty>",
                            "args_summary": {},
                            "ok": False,
                            "error_code": "tool_not_allowed",
                            "bytes_returned": 0,
                        }
                    )
                    raise LocalExecutorError(
                        "tool_not_allowed",
                        f"D-007 只读工具红线：拒绝调用非白名单工具 {tool_name!r}",
                    )
                prepared.append((idx, call_id, tool_name, parsed_args, args_error, is_allowed))

            # 同轮多个合法只读工具并发执行（有界 max_workers=4），结果严格按原索引顺序回填保证确定性
            runnable = [(idx, tname, pargs) for idx, _cid, tname, pargs, aerr, ok in prepared if ok and not aerr]
            exec_results: dict[int, dict[str, Any]] = {}
            if len(runnable) >= 2:
                with ThreadPoolExecutor(max_workers=min(4, len(runnable)), thread_name_prefix="bandi-rotool") as tpool:
                    futs = {tpool.submit(_run_single_tool, tname, pargs): idx for idx, tname, pargs in runnable}
                    for fut, idx in futs.items():
                        exec_results[idx] = fut.result()
            elif len(runnable) == 1:
                r_idx, r_name, r_args = runnable[0]
                exec_results[r_idx] = _run_single_tool(r_name, r_args)

            for idx, call_id, tool_name, parsed_args, args_error, is_allowed in prepared:
                if not is_allowed:
                    tool_trace.append(
                        {
                            "step": step,
                            "tool": tool_name or "<empty>",
                            "args_summary": {},
                            "ok": False,
                            "error_code": "tool_not_allowed",
                            "bytes_returned": 0,
                        }
                    )
                    tool_result: dict[str, Any] = {"ok": False, "error_code": "tool_not_allowed"}
                elif args_error:
                    tool_result = {"ok": False, "error_code": args_error}
                else:
                    tool_result = exec_results[idx]

                serialized = json.dumps(tool_result, ensure_ascii=False)
                ser_bytes = serialized.encode("utf-8")
                if len(ser_bytes) > bounded_tool_bytes:
                    truncated_res = {
                        "ok": bool(tool_result.get("ok", False)),
                        "truncated": True,
                        "preview": serialized[: max(256, bounded_tool_bytes // 2)],
                    }
                    serialized = json.dumps(truncated_res, ensure_ascii=False)
                    ser_bytes = serialized.encode("utf-8")
                if is_allowed:
                    tool_trace.append(
                        {
                            "step": step,
                            "tool": tool_name,
                            "args_summary": _summarize_any_tool_args(tool_name, parsed_args),
                            "ok": bool(tool_result.get("ok", False)),
                            "error_code": str(tool_result.get("error_code") or ""),
                            "bytes_returned": len(ser_bytes),
                        }
                    )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "name": tool_name or "blocked",
                        "content": serialized,
                    }
                )
            continue

        raw_content = message.get("content")
        if not isinstance(raw_content, str):
            raise LocalExecutorError("invalid_response", "本地模型最终响应缺少 choices[0].message.content")
        content, reasoning_stripped = strip_reasoning_blocks(raw_content)
        output_sha256 = hashlib.sha256(content.encode("utf-8")).hexdigest()
        artifacts: list[str] = []
        if write_output_file:
            rel_out = _write_isolated_output(
                ws,
                cfg["executor"],
                resolved_model,
                content,
                tool_trace=tool_trace,
                output_sha256=output_sha256,
            )
            if rel_out:
                artifacts.append(rel_out)
        return {
            "success": True,
            "reason_kind": "completed",
            "executor": cfg["executor"],
            "model": resolved_model,
            "base_url_host": cfg["base_url_host"],
            "local_isolated": True,
            "readonly_only": True,
            "reasoning_stripped": reasoning_stripped,
            "steps_used": step,
            "max_steps": bounded_steps,
            "tool_calls_count": len(tool_trace),
            "tool_trace": tool_trace,
            "output_sha256": output_sha256,
            "text": content,
            "artifacts": artifacts,
            "usage": usage_totals,
        }

    raise LocalExecutorError(
        "step_limit_exceeded",
        f"本地只读工具循环已达到 {bounded_steps} 步上限仍未产出最终结论（已熔断）",
    )


def run_local_chat_completion(
    prompt: str,
    *,
    executor_or_profile: str = "worker:local-qwen-airgap",
    system_prompt: str = "",
    cwd: Path | str | None = None,
    data_dir: Path | str | None = None,
    engagement_id: str = "",
    stream: bool = False,
    on_token: Callable[[str], None] | None = None,
    force_final_synthesis: bool = False,
    max_tokens: int | None = None,
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """向已校验的私有化本地 OpenAI-compatible 端点发送确定性推理请求（支持 Keep-Alive 与流式输出，绝不执行模型输出）。"""
    clean_prompt = str(prompt or "").strip()
    if not clean_prompt:
        raise LocalExecutorError("invalid", "prompt 不能为空")
    cfg = resolve_local_endpoint(
        executor_or_profile,
        env=env,
        opener=opener,
        data_dir=data_dir,
        engagement_id=engagement_id,
    )

    sys_msg = (
        str(system_prompt or "").strip()
        or "你是班底 FDE 私有化本地隔离执行器。严格遵守数据不出网边界，仅输出结构化分析、补丁建议或评审结论，不假装执行外部命令。"
    )
    if force_final_synthesis:
        sys_msg = (
            sys_msg
            + "\n请直接输出最终结构化结论，不再请求任何工具调用或额外轮次。"
        )
    req_obj: dict[str, Any] = {
        "model": cfg["model"],
        "messages": [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": clean_prompt},
        ],
        "temperature": 0.0,
        "stream": bool(stream),
    }
    if max_tokens is not None:
        bounded_max_tokens = int(max_tokens)
        if bounded_max_tokens <= 0:
            raise LocalExecutorError("invalid", "max_tokens 必须大于 0")
        req_obj["max_tokens"] = bounded_max_tokens
    if cfg.get("reasoning_effort"):
        req_obj["reasoning_effort"] = cfg["reasoning_effort"]

    payload = _post_chat_completions(
        cfg,
        req_obj,
        timeout_s=float(cfg["timeout_s"]),
        opener=opener,
        env=env,
        stream=bool(stream),
        on_token=on_token,
    )

    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise LocalExecutorError("invalid_response", "本地模型响应缺少 choices[0]")
    message = choices[0].get("message")
    if not isinstance(message, dict) or not isinstance(message.get("content"), str):
        raise LocalExecutorError("invalid_response", "本地模型响应缺少 choices[0].message.content")
    content, reasoning_stripped = strip_reasoning_blocks(message["content"])

    artifacts: list[str] = []
    rel_out = _write_isolated_output(cwd, cfg["executor"], cfg["model"], content)
    if rel_out:
        artifacts.append(rel_out)

    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    return {
        "success": True,
        "reason_kind": "completed",
        "executor": cfg["executor"],
        "model": str(payload.get("model") or cfg["model"]),
        "base_url_host": cfg["base_url_host"],
        "local_isolated": True,
        "reasoning_stripped": reasoning_stripped,
        "text": content,
        "artifacts": artifacts,
        "usage": {
            "prompt_tokens": int(usage.get("prompt_tokens") or 0),
            "completion_tokens": int(usage.get("completion_tokens") or 0),
            "total_tokens": int(usage.get("total_tokens") or 0),
        },
    }


def make_local_worker(
    executor_or_profile: str,
    *,
    cwd: Path | str | None = None,
    enable_readonly_tools: bool | None = None,
    max_steps: int | None = None,
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> Callable[[str], dict[str, Any]]:
    """构造供 `v2.console.jobs.JobRunner` 直接调用的私有化本地隔离 worker 闭包。"""
    # 构造期立即校验 executor 格式（拦截 ollama:* / 非 local-*）
    profile = _extract_local_profile(executor_or_profile)
    full_exec = f"worker:{profile}"

    def _worker(prompt: str) -> dict[str, Any]:
        environ = os.environ if env is None else env
        use_tools = (
            bool(enable_readonly_tools)
            if enable_readonly_tools is not None
            else _is_truthy(str(environ.get(LOCAL_LLM_READONLY_TOOLS_ENV, "")))
        )
        try:
            if use_tools and cwd:
                return run_local_readonly_tool_loop(
                    prompt,
                    workspace=cwd,
                    executor_or_profile=full_exec,
                    max_steps=max_steps,
                    env=environ,
                    opener=opener,
                )
            return run_local_chat_completion(
                prompt,
                executor_or_profile=full_exec,
                cwd=cwd,
                env=environ,
                opener=opener,
            )
        except LocalExecutorError as exc:
            return {
                "success": False,
                "reason_kind": exc.code,
                "executor": full_exec,
                "local_isolated": True,
                "error": str(exc),
                "text": "",
            }

    return _worker


def probe_local_endpoint(
    executor_or_profile: str = "worker:local-qwen-airgap",
    *,
    timeout_s: float = DEFAULT_PROBE_TIMEOUT_S,
    data_dir: Path | str | None = None,
    engagement_id: str = "",
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """只读连通性探针（`GET /models`，不发送任何业务提示词或客户数据，绝不泄露密钥）。"""
    try:
        cfg = resolve_local_endpoint(
            executor_or_profile,
            env=env,
            opener=opener,
            data_dir=data_dir,
            engagement_id=engagement_id,
        )
    except LocalExecutorError as exc:
        return {
            "configured": exc.code != "not_configured",
            "reachable": False,
            "executor": str(executor_or_profile),
            "base_url_host": "",
            "model": "",
            "models_count": 0,
            "error_code": exc.code,
            "error": str(exc),
        }

    target_base = str(cfg.get("connect_base_url") or cfg["base_url"])
    url = f"{target_base}/models"
    headers = {"Accept": "application/json"}
    if cfg.get("pinned_host_header"):
        headers["Host"] = str(cfg["pinned_host_header"])
    if cfg["api_key"]:
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    req = urllib.request.Request(url, method="GET", headers=headers)
    try:
        open_fn = opener or security_primitives.build_enterprise_opener(
            target_url=url,
            allow_proxy=False,
            env=env,
        )
    except security_primitives.EnterpriseSecurityError as exc:
        return {
            "configured": True,
            "reachable": False,
            "executor": cfg["executor"],
            "base_url_host": cfg["base_url_host"],
            "model": cfg["model"],
            "models_count": 0,
            "error_code": exc.code,
            "error": str(exc),
        }

    try:
        with open_fn(req, timeout=min(float(timeout_s), cfg["timeout_s"])) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            if status != 200:
                raise LocalExecutorError("http_error", f"探针返回 HTTP {status}")
            payload = _read_bounded_json(resp)
    except LocalExecutorError as exc:
        return {
            "configured": True,
            "reachable": False,
            "executor": cfg["executor"],
            "base_url_host": cfg["base_url_host"],
            "model": cfg["model"],
            "models_count": 0,
            "error_code": exc.code,
            "error": str(exc),
        }
    except urllib.error.HTTPError as exc:
        return {
            "configured": True,
            "reachable": False,
            "executor": cfg["executor"],
            "base_url_host": cfg["base_url_host"],
            "model": cfg["model"],
            "models_count": 0,
            "error_code": "http_error",
            "error": f"探针被拒绝：HTTP {exc.code}",
        }
    except (urllib.error.URLError, TimeoutError, OSError):
        return {
            "configured": True,
            "reachable": False,
            "executor": cfg["executor"],
            "base_url_host": cfg["base_url_host"],
            "model": cfg["model"],
            "models_count": 0,
            "error_code": "unreachable",
            "error": f"无法连接本地隔离端点（{cfg['base_url_host']}）",
        }

    data = payload.get("data")
    models = [str(m.get("id") or "") for m in data if isinstance(m, dict) and m.get("id")] if isinstance(data, list) else []
    return {
        "configured": True,
        "reachable": True,
        "executor": cfg["executor"],
        "base_url_host": cfg["base_url_host"],
        "model": cfg["model"],
        "models_count": len(models),
        "model_listed": (cfg["model"] in models) if models else False,
        "error_code": "",
        "error": "",
    }


__all__ = [
    "LOCAL_LLM_BASE_URL_ENV",
    "LOCAL_LLM_MODEL_ENV",
    "LOCAL_LLM_API_KEY_ENV",
    "LOCAL_LLM_API_KEY_FILE_ENV",
    "LOCAL_LLM_API_KEY_VAULT_PATH_ENV",
    "LOCAL_LLM_API_KEY_VAULT_FIELD_ENV",
    "LOCAL_LLM_ENDPOINTS_JSON_ENV",
    "LOCAL_LLM_ALLOWED_HOSTS_ENV",
    "LOCAL_LLM_ALLOW_PRIVATE_NET_ENV",
    "LOCAL_LLM_TIMEOUT_ENV",
    "LOCAL_LLM_READONLY_TOOLS_ENV",
    "LOCAL_LLM_MAX_STEPS_ENV",
    "LOCAL_LLM_TOOL_MAX_BYTES_ENV",
    "LOCAL_LLM_MAX_TOTAL_TOKENS_ENV",
    "LOCAL_LLM_DISABLE_KEEPALIVE_ENV",
    "MCP_READONLY_TOOL_SCHEMAS",
    "LocalExecutorError",
    "close_local_http_clients",
    "validate_local_base_url",
    "resolve_local_endpoint",
    "run_local_chat_completion",
    "run_local_readonly_tool_loop",
    "make_local_worker",
    "probe_local_endpoint",
]
