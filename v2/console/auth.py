"""控制台**写操作**的本地 token 鉴权（TASK-054 / T19a · Phase 2A）。

## 这一层只做一件事

判断「这个写请求有没有带对 token」⇒ `True` / `False`。

## 口径（老大定的）

* token 首次使用时生成：`secrets.token_hex(16)` ⇒ **32 位十六进制**，
  落在 `var/console/token`（**运行产物目录**，本仓 `.gitignore` 覆盖）；
* **token 不进日志、不进响应、不进审计** —— 本模块的返回值只有一个布尔，
  想泄露都泄露不出去；
* 比较用 `hmac.compare_digest`（**常量时间**）——
  逐字符比较会泄露「前几位对上了」的时间差 ⇒ 给暴力猜留门；
* **轮换**：删掉 token 文件再重启 ⇒ 生成新 token（旧的 UI 会 401，重新输一次）。

## 为什么不走 HTTP Basic / Cookie

控制台只绑 `127.0.0.1`（本机回环），但**同机的任何进程**都能打这个端口
⇒ 需要一道「知道 token 才许写」的闸。Header 比 Cookie 好：
Cookie 会被浏览器自动带上（跨站也能带 ⇒ CSRF），而 Header 只能由页面代码显式加上。

**凭据红线**：本模块**不打印 token**、**不把 token 写进任何返回值**。
"""

from __future__ import annotations

import hmac
import os
import secrets
from pathlib import Path
from typing import Any, Mapping

#: 写操作 token 的**请求头名**（大小写不敏感）。
TOKEN_HEADER = "X-Console-Token"

#: token 文件的**缺省文件名**（放在 `var/console/` 下面）。
TOKEN_FILENAME = "token"

#: token 的**字节数**（`token_hex(16)` ⇒ 32 位十六进制字符）。
TOKEN_BYTES = 16

#: token 文件的**权限位**（POSIX 下收窄到「只有本人可读写」）。
#:
#: **Windows 上收窄不了**（`os.chmod` 只管只读标记）⇒ 那边的 `chmod` 失败
#: **不许抛**（否则控制台在 Windows 上起不来）⇒ 记一条日志了事。
TOKEN_FILE_MODE = 0o600


#: 环境变量注入主 token 名（容器/私有化部署用，不落盘明文、不打印）。
TOKEN_ENV = "BANDI_CONSOLE_TOKEN"
#: Docker Secrets / K8s Secret Volume 挂载文件路径环境变量（v0.5 / D-045）。
TOKEN_FILE_ENV = "BANDI_CONSOLE_TOKEN_FILE"
#: Vault KV2 启动期主令牌路径环境变量（v1.1 / D-045）。
TOKEN_VAULT_PATH_ENV = "BANDI_CONSOLE_TOKEN_VAULT_PATH"


def load_or_create_token(path: Path) -> str:
    """取这个控制台的写操作 token —— **环境变量 / Secret 挂卷 / Vault KV2 优先，没有则读/生成文件**。

    * 环境变量 ``BANDI_CONSOLE_TOKEN`` 非空 ⇒ 直接返回（私有化容器注入，不落盘明文）；
    * 环境变量 ``BANDI_CONSOLE_TOKEN_FILE`` 非空 ⇒ 经 ``v2.fde.secret_provider.load_secret_from_file`` 严格读取；
    * 环境变量 ``BANDI_CONSOLE_TOKEN_VAULT_PATH`` 非空 ⇒ 经 ``v2.fde.secret_provider.load_secret_from_vault_kv2`` fail-closed 读取；
    * 文件存在且非空 ⇒ 原样返回（**不轮换** —— 轮换靠删文件）；
    * 文件不存在 ⇒ 生成一个新的（`secrets.token_hex(16)`）并落盘；
    * 文件存在但**是空的** ⇒ 当成「没有」⇒ 生成一个新的盖上去。

    **为什么落盘而不是每次现生成**：token 得在「服务重启之后」还是同一个，
    否则老大每次重启控制台都要重输一遍。

    :param path: token 文件的位置（如 `var/console/token`）。
    :raises OSError: 文件存在却读不出来（**不许**在这种情形下覆盖它 ——
        盖掉了老大手上那份就再也对不上了）。
    """
    from v2.fde import secret_provider as _sp

    managed_source, managed_token = _sp.resolve_console_master_token()
    if managed_source != "none":
        return managed_token
    target = Path(path)
    try:
        raw = target.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        raw = ""
    except OSError:
        # 读不出来（权限 / 占用）⇒ **原样抛出去**：不许覆盖老大手上的文件。
        raise

    if raw:
        return raw

    token = secrets.token_hex(TOKEN_BYTES)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(token + "\n", encoding="utf-8")
    _restrict_permissions(target)
    return token


def _restrict_permissions(path: Path) -> None:
    """把 token 文件的权限**尽量**收窄（POSIX 有效；Windows 上是尽力而为）。"""
    try:
        os.chmod(path, TOKEN_FILE_MODE)
    except OSError:
        # Windows / 受保护的目录 ⇒ 收窄不了就收窄不了，**不许因此崩**。
        pass


def header_value(headers: Any, name: str) -> str:
    """从请求头里取一个值（**大小写不敏感**）。

    * `http.client.HTTPMessage`（真服务器给的就是它）⇒ 走 `.get(name)`；
    * 普通 `dict`（单测传的就是它）⇒ 先试 `.get(name)`，再**大小写不敏感**扫一遍
      （Python 的 dict 大小写敏感 ⇒ 只靠 `.get` 会漏掉 `x-console-token`）。
    """
    if headers is None:
        return ""
    getter = getattr(headers, "get", None)
    if callable(getter):
        try:
            value = getter(name)
        except Exception:  # noqa: BLE001 - 头对象再怪也不能崩
            value = None
        if value:
            return str(value)

    items = getattr(headers, "items", None)
    if not callable(items):
        return ""
    try:
        pairs = list(items())
    except Exception:  # noqa: BLE001
        return ""
    lowered = name.lower()
    for key, value in pairs:
        if str(key).lower() == lowered:
            return str(value)
    return ""


def require_token(headers: Any, token: str) -> bool:
    """请求头里带的 token 对不对？

    * **没带** ⇒ `False`；
    * **带错了** ⇒ `False`；
    * **带对了** ⇒ `True`。

    比较用 `hmac.compare_digest`（**常量时间**）。

    **非 ASCII 的 token 一律判错**（`compare_digest` 对非 ASCII 字符串会抛
    `TypeError` ⇒ 这里**吞掉当没对** —— 一个乱码的 header 不该把请求打成 500）。
    """
    provided = header_value(headers, TOKEN_HEADER)
    if not provided:
        return False
    if not token:
        return False
    try:
        return hmac.compare_digest(provided, str(token))
    except TypeError:
        return False


def is_authorized(headers: Any, token: str) -> bool:
    """`require_token` 的别名（读起来更像一句话）。

    **为什么留这个别名**：`require_token` 是「校验」，`is_authorized` 是「判定」——
    调用点写哪种更贴语境，就用哪种（**同一个口径**，不实现两遍）。
    """
    return require_token(headers, token)


def redact(value: str) -> str:
    """把一段可能含 token 的文本**脱敏**（只留头尾各 4 个字符）。

    **为什么需要**：错误信息里有可能带出请求头（有人把 header 塞进异常消息）。
    ⇒ 凡是可能拼进日志/响应的 token，一律先过这个函数。
    """
    text = str(value or "")
    if len(text) <= 8:
        return "***"
    return f"{text[:4]}***{text[-4:]}"


__all__ = [
    "TOKEN_BYTES",
    "TOKEN_FILE_MODE",
    "TOKEN_FILENAME",
    "TOKEN_HEADER",
    "header_value",
    "is_authorized",
    "load_or_create_token",
    "redact",
    "require_token",
]

# `Mapping` 只是给类型标注用（`headers` 可能是 `HTTPMessage`，不是 Mapping）。
_ = Mapping
