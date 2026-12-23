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

import ipaddress
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping

from . import secret_provider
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
LOCAL_LLM_TIMEOUT_ENV = "BANDI_LOCAL_LLM_TIMEOUT_S"

DEFAULT_TIMEOUT_S = 120.0
DEFAULT_PROBE_TIMEOUT_S = 3.0
MAX_RESPONSE_BYTES = 2 * 1024 * 1024  # 2 MiB 硬上限，防大响应打爆内存

_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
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


def validate_local_base_url(
    raw_url: str,
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    """严格校验私有化本地模型基址（防公网泄露与 SSRF，默认仅放行回环）。"""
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
        if ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified:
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

    # 非 IP 主机名：默认仅允许 localhost；内网服务名必须显式登记在 ALLOWED_HOSTS 且不是云域名
    if host in _LOOPBACK_HOSTS:
        return text.rstrip("/")
    if host in allowed_hosts:
        return text.rstrip("/")
    raise LocalExecutorError(
        "unsafe_endpoint",
        f"D-007 红线：主机 {host} 未登记在 {LOCAL_LLM_ALLOWED_HOSTS_ENV} 白名单中（默认仅放行回环）",
    )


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
    base_url = validate_local_base_url(raw_url, env=environ)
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

    api_key = _resolve_api_key(endpoint_cfg, env=environ, opener=opener)
    return {
        "profile": profile,
        "executor": f"worker:{profile}",
        "base_url": base_url,
        "base_url_host": urllib.parse.urlsplit(base_url).netloc,
        "model": model,
        "timeout_s": timeout_s,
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


def _write_isolated_output(cwd: Path | str | None, executor: str, model: str, text: str) -> str:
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
    header = (
        f"# Local Isolated Worker Output\n\n"
        f"- executor: {executor}\n"
        f"- model: {model}\n"
        f"- isolation: local_only\n\n"
        f"---\n\n"
    )
    atomic_write_text(out_file, header + text + ("\n" if not text.endswith("\n") else ""))
    return ".bandi/local-worker-output.md"


def run_local_chat_completion(
    prompt: str,
    *,
    executor_or_profile: str = "worker:local-qwen-airgap",
    system_prompt: str = "",
    cwd: Path | str | None = None,
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """向已校验的私有化本地 OpenAI-compatible 端点发送确定性推理请求（绝不执行模型输出）。"""
    clean_prompt = str(prompt or "").strip()
    if not clean_prompt:
        raise LocalExecutorError("invalid", "prompt 不能为空")
    cfg = resolve_local_endpoint(executor_or_profile, env=env, opener=opener)

    sys_msg = (
        str(system_prompt or "").strip()
        or "你是班底 FDE 私有化本地隔离执行器。严格遵守数据不出网边界，仅输出结构化分析、补丁建议或评审结论，不假装执行外部命令。"
    )
    body = json.dumps(
        {
            "model": cfg["model"],
            "messages": [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": clean_prompt},
            ],
            "temperature": 0.0,
            "stream": False,
        },
        ensure_ascii=False,
    ).encode("utf-8")

    url = f"{cfg['base_url']}/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if cfg["api_key"]:
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    open_fn = opener or urllib.request.urlopen

    try:
        with open_fn(req, timeout=cfg["timeout_s"]) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            if status != 200:
                raise LocalExecutorError("http_error", f"本地模型服务返回 HTTP {status}")
            payload = _read_bounded_json(resp)
    except LocalExecutorError:
        raise
    except urllib.error.HTTPError as exc:
        raise LocalExecutorError("http_error", f"本地模型服务拒绝请求：HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise LocalExecutorError("unreachable", f"无法连接本地隔离模型端点（{cfg['base_url_host']}）") from None

    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise LocalExecutorError("invalid_response", "本地模型响应缺少 choices[0]")
    message = choices[0].get("message")
    if not isinstance(message, dict) or not isinstance(message.get("content"), str):
        raise LocalExecutorError("invalid_response", "本地模型响应缺少 choices[0].message.content")
    content = message["content"]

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
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> Callable[[str], dict[str, Any]]:
    """构造供 `v2.console.jobs.JobRunner` 直接调用的私有化本地隔离 worker 闭包。"""
    # 构造期立即校验 executor 格式（拦截 ollama:* / 非 local-*）
    profile = _extract_local_profile(executor_or_profile)
    full_exec = f"worker:{profile}"

    def _worker(prompt: str) -> dict[str, Any]:
        try:
            return run_local_chat_completion(
                prompt,
                executor_or_profile=full_exec,
                cwd=cwd,
                env=env,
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
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """只读连通性探针（`GET /models`，不发送任何业务提示词或客户数据，绝不泄露密钥）。"""
    try:
        cfg = resolve_local_endpoint(executor_or_profile, env=env, opener=opener)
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

    url = f"{cfg['base_url']}/models"
    headers = {"Accept": "application/json"}
    if cfg["api_key"]:
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    req = urllib.request.Request(url, method="GET", headers=headers)
    open_fn = opener or urllib.request.urlopen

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
    "LocalExecutorError",
    "validate_local_base_url",
    "resolve_local_endpoint",
    "run_local_chat_completion",
    "make_local_worker",
    "probe_local_endpoint",
]
