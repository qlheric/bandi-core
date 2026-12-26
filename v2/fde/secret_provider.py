"""企业私有化受控秘密解析器（v0.5 / D-045：Env / File Mount / Vault KV2）。

安全边界：
- 纯标准库、默认 fail-closed，绝不把明文秘密、VAULT_TOKEN 或凭据内容写入异常文本或返回值摘要；
- 支持三种受控后端：
  1. `env`：读取指定环境变量；
  2. `file`：读取 Docker Secrets / Kubernetes Secret Volume 挂载文件（如 `/run/secrets/bandi_console_token`），
     强制绝对路径、存在、非空且限制单文件大小 <= 64KB；
  3. `vault_kv2`：通过标准 HashiCorp Vault KV v2 HTTP API 读取（`VAULT_ADDR` + `VAULT_TOKEN` + 可选 `VAULT_NAMESPACE`），
     支持依赖注入自定义 `urlopen` 以便离线单测，HTTP/网络/结构错误全部 fail-closed 抛出 `SecretProviderError`。
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping

from . import security_primitives

SECRET_PROVIDER_ENV = "BANDI_SECRET_PROVIDER"
VAULT_ADDR_ENV = "VAULT_ADDR"
VAULT_TOKEN_ENV = "VAULT_TOKEN"
VAULT_NAMESPACE_ENV = "VAULT_NAMESPACE"
CONSOLE_TOKEN_ENV = "BANDI_CONSOLE_TOKEN"
CONSOLE_TOKEN_FILE_ENV = "BANDI_CONSOLE_TOKEN_FILE"
CONSOLE_TOKEN_VAULT_PATH_ENV = "BANDI_CONSOLE_TOKEN_VAULT_PATH"
CONSOLE_TOKEN_VAULT_FIELD_ENV = "BANDI_CONSOLE_TOKEN_VAULT_FIELD"
MAX_SECRET_FILE_BYTES = 65536


class SecretProviderError(RuntimeError):
    """受控秘密加载失败（保证消息绝不含任何明文凭据或 token）。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def load_secret_from_env(
    var_name: str,
    *,
    env: Mapping[str, str] | None = None,
    required: bool = True,
) -> str:
    """从受控环境变量读取秘密。"""
    clean_name = str(var_name or "").strip()
    if not clean_name:
        raise SecretProviderError("invalid", "环境变量名不能为空")
    environ = os.environ if env is None else env
    val = str(environ.get(clean_name, "") or "").strip()
    if not val and required:
        raise SecretProviderError("secret_missing", f"环境变量 {clean_name} 未配置或为空")
    return val


def load_secret_from_file(file_path: str | Path) -> str:
    """从 Docker/K8s Secret 挂载文件读取秘密（强制绝对路径且 <= 64KB）。"""
    raw_str = str(file_path or "").strip()
    if not raw_str:
        raise SecretProviderError("invalid", "secret 文件路径不能为空")
    path = Path(raw_str)
    if not path.is_absolute():
        raise SecretProviderError("invalid_path", "secret 挂载路径必须是绝对路径")
    if not path.is_file():
        raise SecretProviderError("secret_missing", "secret 文件不存在或不可读")
    try:
        size = path.stat().st_size
        if size <= 0 or size > MAX_SECRET_FILE_BYTES:
            raise SecretProviderError("invalid_secret", "secret 文件为空或超过 64KB 上限")
        value = path.read_text(encoding="utf-8").strip()
    except SecretProviderError:
        raise
    except (OSError, UnicodeDecodeError) as exc:
        raise SecretProviderError("io_error", "读取 secret 文件失败") from exc
    if not value:
        raise SecretProviderError("invalid_secret", "secret 文件内容为空")
    return value


def load_secret_from_vault_kv2(
    secret_path: str,
    field: str,
    *,
    vault_addr: str | None = None,
    vault_token: str | None = None,
    vault_namespace: str | None = None,
    env: Mapping[str, str] | None = None,
    timeout_s: float = 5.0,
    opener: Callable[..., Any] | None = None,
) -> str:
    """从 HashiCorp Vault KV v2 读取单个受控字段（例如 `secret/data/bandi/console` 的 `console_token`）。"""
    environ = os.environ if env is None else env
    addr = str(vault_addr if vault_addr is not None else environ.get(VAULT_ADDR_ENV, "")).strip().rstrip("/")
    tok = str(vault_token if vault_token is not None else environ.get(VAULT_TOKEN_ENV, "")).strip()
    ns = str(vault_namespace if vault_namespace is not None else environ.get(VAULT_NAMESPACE_ENV, "")).strip()
    clean_path = str(secret_path or "").strip().lstrip("/")
    clean_field = str(field or "").strip()

    parsed = urllib.parse.urlsplit(addr)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise SecretProviderError("vault_misconfigured", "VAULT_ADDR 必须是合法 http/https 地址")
    if not tok:
        raise SecretProviderError("vault_misconfigured", "VAULT_TOKEN 未配置")
    if not clean_path or ".." in clean_path or not clean_field:
        raise SecretProviderError("invalid", "Vault secret_path 与 field 不能为空且不可含路径穿越")

    url = f"{addr}/v1/{clean_path}"
    headers = {"X-Vault-Token": tok, "Accept": "application/json"}
    if ns:
        headers["X-Vault-Namespace"] = ns
    req = urllib.request.Request(url, method="GET", headers=headers)
    try:
        open_fn = opener or security_primitives.build_enterprise_opener(target_url=url, env=environ)
    except security_primitives.EnterpriseSecurityError as exc:
        raise SecretProviderError(exc.code, str(exc)) from None

    try:
        with open_fn(req, timeout=timeout_s) as resp:
            status = getattr(resp, "status", 200)
            if status != 200:
                raise SecretProviderError("vault_http_error", f"Vault 返回非 200 状态码：{status}")
            payload = json.loads(resp.read().decode("utf-8"))
    except SecretProviderError:
        raise
    except urllib.error.HTTPError as exc:
        raise SecretProviderError("vault_http_error", f"Vault 拒绝访问：HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise SecretProviderError("vault_unreachable", "无法连接 Vault 服务（fail-closed）") from None
    except (ValueError, UnicodeDecodeError):
        raise SecretProviderError("vault_invalid_response", "Vault 响应 JSON 非法") from None

    # Vault KV v2 结构：{"data": {"data": {"<field>": "<value>"}, "metadata": {...}}}
    outer = payload.get("data") if isinstance(payload, dict) else None
    inner = outer.get("data") if isinstance(outer, dict) else None
    if not isinstance(inner, dict) or clean_field not in inner:
        raise SecretProviderError("secret_missing", f"Vault 路径缺少字段：{clean_field}")
    value = str(inner.get(clean_field) or "").strip()
    if not value:
        raise SecretProviderError("invalid_secret", f"Vault 字段 {clean_field} 为空")
    return value


def resolve_secret(
    spec: Mapping[str, Any],
    *,
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> str:
    """按声明式规范路由秘密后端：`{"provider": "env"|"file"|"vault_kv2", ...}`。"""
    if not isinstance(spec, Mapping):
        raise SecretProviderError("invalid", "secret spec 必须是对象")
    provider = str(spec.get("provider") or "env").strip().lower()
    if provider == "env":
        return load_secret_from_env(str(spec.get("env_var") or ""), env=env)
    if provider == "file":
        return load_secret_from_file(str(spec.get("path") or ""))
    if provider == "vault_kv2":
        return load_secret_from_vault_kv2(
            str(spec.get("secret_path") or ""),
            str(spec.get("field") or ""),
            env=env,
            opener=opener,
        )
    raise SecretProviderError("unsupported_provider", f"不支持的秘密后端：{provider}")


def resolve_managed_secret(
    *,
    env_var: str,
    file_env_var: str = "",
    vault_path_env_var: str = "",
    vault_field_env_var: str = "",
    default_vault_field: str = "value",
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> tuple[str, str]:
    """按优先级解析受控秘密：env → secret_file → vault_kv2；已配置但读取失败时 fail-closed 抛错。"""
    environ = os.environ if env is None else env
    if env_var:
        direct = str(environ.get(env_var, "") or "").strip()
        if direct:
            return "env", direct
    if file_env_var:
        fpath = str(environ.get(file_env_var, "") or "").strip()
        if fpath:
            return "secret_file", load_secret_from_file(fpath)
    if vault_path_env_var:
        vpath = str(environ.get(vault_path_env_var, "") or "").strip()
        if vpath:
            field = (
                str(environ.get(vault_field_env_var, "") or "").strip()
                if vault_field_env_var
                else ""
            ) or default_vault_field
            return "vault_kv2", load_secret_from_vault_kv2(
                vpath, field, env=environ, opener=opener,
            )
    return "none", ""


def resolve_console_master_token(
    *,
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> tuple[str, str]:
    """解析启动期 Console 主令牌受控来源（env → secret_file → vault_kv2；均未配置返回 ('none', '')）。"""
    return resolve_managed_secret(
        env_var=CONSOLE_TOKEN_ENV,
        file_env_var=CONSOLE_TOKEN_FILE_ENV,
        vault_path_env_var=CONSOLE_TOKEN_VAULT_PATH_ENV,
        vault_field_env_var=CONSOLE_TOKEN_VAULT_FIELD_ENV,
        default_vault_field="console_token",
        env=env,
        opener=opener,
    )


def provider_health_summary(*, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """返回脱敏配置摘要（绝不含任何秘密值，仅供诊断/运维核查）。"""
    environ = os.environ if env is None else env
    provider = str(environ.get(SECRET_PROVIDER_ENV, "env") or "env").strip().lower()
    vault_addr = str(environ.get(VAULT_ADDR_ENV, "") or "").strip()
    return {
        "provider": provider,
        "vault_configured": bool(vault_addr and str(environ.get(VAULT_TOKEN_ENV, "") or "").strip()),
        "vault_addr_host": urllib.parse.urlsplit(vault_addr).netloc if vault_addr else "",
        "console_token_vault_configured": bool(str(environ.get(CONSOLE_TOKEN_VAULT_PATH_ENV, "") or "").strip()),
    }


__all__ = [
    "SECRET_PROVIDER_ENV",
    "VAULT_ADDR_ENV",
    "VAULT_TOKEN_ENV",
    "VAULT_NAMESPACE_ENV",
    "CONSOLE_TOKEN_ENV",
    "CONSOLE_TOKEN_FILE_ENV",
    "CONSOLE_TOKEN_VAULT_PATH_ENV",
    "CONSOLE_TOKEN_VAULT_FIELD_ENV",
    "SecretProviderError",
    "load_secret_from_env",
    "load_secret_from_file",
    "load_secret_from_vault_kv2",
    "resolve_secret",
    "resolve_managed_secret",
    "resolve_console_master_token",
    "provider_health_summary",
]
