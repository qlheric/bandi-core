"""飞书**发送** API 抽象 —— 纯标准库（`urllib`），零第三方依赖，传输可注入。

本模块只做两件事：

1. 取并**内存缓存** `tenant_access_token`（过期前 60 秒刷新）；
2. 发消息（文本 / 交互卡），返回 `message_id`。

**红线**：

* **凭据只进内存** —— `app_secret` 与 token 都只存在实例属性里，
  **不落盘、不打印**（`__repr__` 只显示 app_id 与「有没有缓存到 token」）；
* **不 import `lark_oapi`** —— 本单（T11b-1）不引入任何新依赖；
* **失败抛 `FeishuApiError`** —— 带飞书返回的 `code` 与 `msg`，
  业务层据此判断是「重试」还是「永久失败」。

**传输注入**：构造参数 `transport` 的签名是
`(url: str, body: dict, token: str | None) -> dict`：

* 取 token 的那次调用 `token` 为 `None`；
* 发消息时 `token` 是当前租户 token；
* 返回值是**已解析的 JSON dict**（飞书的 `{"code":…, "msg":…, "data":…}`）。

单测注入假 transport ⇒ **不连真飞书**。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
import urllib.error
import urllib.request
from typing import Any, Callable, Mapping

#: 取 tenant_access_token 的接口。
TOKEN_URL = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"

#: 发消息的接口（`receive_id_type=chat_id` ⇒ `receive_id` 传的是会话 id）。
MESSAGE_URL = "https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type=chat_id"

#: token 提前多少秒刷新（避免边界上拿到刚失效的 token）。
TOKEN_REFRESH_MARGIN_S = 60.0

#: 飞书 tenant_access_token 的默认有效期（秒）。
DEFAULT_TOKEN_TTL_S = 7200

#: 传输函数类型：`(url, body, token) -> 已解析的 JSON dict`。
Transport = Callable[[str, dict, "str | None"], dict]


class FeishuApiError(RuntimeError):
    """飞书接口返回了失败（`code != 0`）或响应不合法。

    带两个字段：

    * `code` —— 飞书返回码（`0` 是成功；非 0 是业务错误）；
    * `msg` —— 飞书的文字说明。
    """

    def __init__(self, code: int, msg: str, *, url: str = "") -> None:
        self.code = int(code)
        self.msg = str(msg)
        self.url = str(url)
        # 消息里**必须含 code** —— 排查时一眼能对上飞书的错误号。
        super().__init__(f"飞书接口返回错误 code={self.code} msg={self.msg}")

    def __repr__(self) -> str:  # pragma: no cover - 仅调试用
        return f"FeishuApiError(code={self.code!r}, msg={self.msg!r})"


class FeishuApi:
    """飞书发送端。

    :param app_id: 应用 id（`cli_xxx`）。
    :param app_secret: 应用密钥 —— **只留内存，绝不落盘/打印**。
    :param timeout_s: 单次 HTTP 超时（秒）。
    :param transport: 可选的传输函数（测试用假实现；缺省走 `urllib`）。
    """

    def __init__(
        self,
        app_id: str,
        app_secret: str,
        *,
        timeout_s: float = 10.0,
        transport: Transport | None = None,
    ) -> None:
        self._app_id = str(app_id)
        self._app_secret = str(app_secret)
        self._timeout_s = float(timeout_s)
        self._transport: Transport = transport if transport is not None else self._urllib_transport

        # token 缓存（**只在内存**）
        self._token: str | None = None
        self._token_expire_at: float = 0.0

    # ── 对外：读 ──
    @property
    def app_id(self) -> str:
        return self._app_id

    @property
    def has_cached_token(self) -> bool:
        """当前内存里有没有可用 token（**只报有无，不报内容**）。"""
        return self._token is not None and time.monotonic() < self._token_expire_at

    def __repr__(self) -> str:
        # 刻意**不**含 app_secret / token —— 打印 repr 不等于泄密。
        return f"FeishuApi(app_id={self._app_id!r}, token_cached={self.has_cached_token})"

    # ── 对外：发 ──
    def send_text(self, chat_id: str, text: str) -> str:
        """发一条**文本**消息，返回 `message_id`。

        `content` 是**JSON 字符串**（飞书要求：`{"text":"…"}`）。
        """
        content = json.dumps({"text": str(text)}, ensure_ascii=False)
        return self._send(chat_id, "text", content)

    def send_file(self, chat_id: str, path: Path | str, *, file_name: str = "") -> str:
        """上传一个本地文件并作为文件消息发到会话；返回 message_id。"""
        file_path = Path(path)
        try:
            data = file_path.read_bytes()
        except OSError as exc:
            raise FeishuApiError(-1, f"读不到文件：{exc}", url="") from exc
        if not data:
            raise FeishuApiError(-1, "文件为空", url="")
        name = str(file_name or file_path.name)
        boundary = "----bandi" + format(int(time.time() * 1000), "x")
        chunks = [
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file_type\"\r\n\r\nstream\r\n".encode(),
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file_name\"\r\n\r\n{name}\r\n".encode(),
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\nContent-Type: text/markdown; charset=utf-8\r\n\r\n".encode(),
            data,
            f"\r\n--{boundary}--\r\n".encode(),
        ]
        body = b"".join(chunks)
        token = self._tenant_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        }
        request = urllib.request.Request(
            "https://open.feishu.cn/open-apis/im/v1/files",
            data=body, headers=headers, method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout_s) as response:
                raw = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            raise FeishuApiError(exc.code, f"HTTP {exc.code}: {raw[:200]}", url="") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise FeishuApiError(-1, f"连不上飞书：{exc}", url="") from exc
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise FeishuApiError(-1, f"上传响应不是 JSON：{raw[:200]}", url="") from exc
        code = self._response_code(parsed)
        if code != 0:
            raise FeishuApiError(code, self._response_msg(parsed), url="")
        payload = parsed.get("data") if isinstance(parsed, Mapping) else None
        file_key = payload.get("file_key") if isinstance(payload, Mapping) else None
        if not file_key:
            raise FeishuApiError(-1, "上传响应没有 file_key", url="")
        content = json.dumps({"file_key": str(file_key)}, ensure_ascii=False)
        return self._send(chat_id, "file", content)

    def send_card(self, chat_id: str, card: Mapping[str, Any]) -> str:
        """发一张**交互卡**，返回 `message_id`。

        `content` 是卡片的 **JSON 字符串**（飞书要求）。
        """
        content = json.dumps(card, ensure_ascii=False)
        return self._send(chat_id, "interactive", content)

    # ── 内部：发 ──
    def _send(self, chat_id: str, msg_type: str, content: str) -> str:
        """真正的发送：取 token → POST → 校验返回码 → 掏 `message_id`。"""
        token = self._tenant_token()
        body = {
            "receive_id": str(chat_id),
            "msg_type": msg_type,
            "content": content,
        }
        response = self._transport(MESSAGE_URL, body, token)
        code = self._response_code(response)
        if code != 0:
            raise FeishuApiError(code, self._response_msg(response), url=MESSAGE_URL)
        data = response.get("data") if isinstance(response, Mapping) else None
        message_id = data.get("message_id") if isinstance(data, Mapping) else None
        if not message_id:
            # 没有 message_id 就是没发成；不能返回空串让上层当成功。
            raise FeishuApiError(-1, "发送响应没有 message_id", url=MESSAGE_URL)
        return str(message_id)

    # ── 内部：token ──
    def _tenant_token(self) -> str:
        """取 tenant_access_token（**内存缓存**，提前 60 秒刷新）。

        第二次调用直接命中缓存 ⇒ **不再打网络**（单测据此断言「token 复用」）。
        """
        now = time.monotonic()
        if self._token is not None and now < self._token_expire_at:
            return self._token

        body = {"app_id": self._app_id, "app_secret": self._app_secret}
        response = self._transport(TOKEN_URL, body, None)
        code = self._response_code(response)
        if code != 0:
            raise FeishuApiError(code, self._response_msg(response), url=TOKEN_URL)

        token = response.get("tenant_access_token") if isinstance(response, Mapping) else None
        if not isinstance(token, str) or not token:
            # 没有 token 却没报错 —— 视为失败，别拿空串去发消息。
            raise FeishuApiError(-1, "响应里没有 tenant_access_token", url=TOKEN_URL)

        ttl = response.get("expire") if isinstance(response, Mapping) else None
        try:
            ttl_s = int(ttl) if ttl is not None else DEFAULT_TOKEN_TTL_S
        except (TypeError, ValueError):
            ttl_s = DEFAULT_TOKEN_TTL_S

        self._token = token
        # 提前 60 秒过期 ⇒ 不会在边界上拿到刚失效的 token。
        self._token_expire_at = time.monotonic() + max(ttl_s - TOKEN_REFRESH_MARGIN_S, 0.0)
        return token

    # ── 内部：返回码 ──
    @staticmethod
    def _response_code(response: Any) -> int:
        """从飞书响应里取 `code`；缺 `code`/不是整数 ⇒ `-1`（不能当成功）。"""
        if not isinstance(response, Mapping) or "code" not in response:
            return -1
        try:
            return int(response.get("code"))
        except (TypeError, ValueError):
            return -1

    @staticmethod
    def _response_msg(response: Any) -> str:
        if not isinstance(response, Mapping):
            return "响应不是 JSON 对象"
        return str(response.get("msg") or "")

    # ── 内部：默认传输（urllib）──
    def _urllib_transport(self, url: str, body: dict, token: str | None) -> dict:
        """默认传输：`urllib.request` POST JSON，返回**已解析的 JSON dict**。

        任何传输层故障（连不上 / 超时 / 返回不是 JSON）都转成 `FeishuApiError`，
        `code=-1`（**不是飞书的业务码**，表示「压根没送达」）。
        """
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout_s) as response:
                raw = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            raise FeishuApiError(exc.code, f"HTTP {exc.code}: {raw[:200]}", url=url) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise FeishuApiError(-1, f"连不上飞书：{exc}", url=url) from exc

        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise FeishuApiError(-1, f"响应不是合法 JSON：{raw[:200]}", url=url) from exc
        if not isinstance(parsed, dict):
            raise FeishuApiError(-1, "响应不是 JSON 对象", url=url)
        return parsed
