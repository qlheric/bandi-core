"""Standard Webhooks 风格验签。

**签名内容**：`"{id}.{timestamp}.{body}"` —— HMAC-SHA256 → Base64 → 签名头。

参考口径：Standard Webhooks（`webhook-id` / `webhook-timestamp` / `webhook-signature`
三个头，签名内容为 `{id}.{timestamp}.{body}`）。
任务书 §3 指定：HMAC-SHA256、Base64、**常量时间比较**、时间戳容差 **300 秒**。

**失败原因分类**（任务书 §3 点名的四类，回执里要逐条验）：

| 分类 | 含义 |
|---|---|
| `missing_secret` | 环境变量 `V2_WEBHOOK_SECRET` 没设 ⇒ **fail closed，绝不放行** |
| `bad_format` | 头缺失 / 格式不对（不是合法的 `v1,<base64>` 形状） |
| `bad_signature` | 签名对不上（含 `v1,` 前缀剥掉后不匹配） |
| `stale_timestamp` | 时间戳超出 300 秒容差 |

**为什么常量时间比较**：签名比对若提前返回，攻击者能靠响应时间差逐字节猜出签名
⇒ 必须 `hmac.compare_digest`。

**为什么不自己实现幂等**（R2）：验签只回答「这条投递是不是可信的对端发的」，
**不回答「这件事处理过没有」** —— 后者归 M1 的幂等键。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import time
from dataclasses import dataclass
from typing import Mapping

#: 存放签名密钥的环境变量名。
SECRET_ENV_VAR = "V2_WEBHOOK_SECRET"

#: 时间戳容差（秒）。任务书指定 300。
TIMESTAMP_TOLERANCE_S = 300

#: 签名头的前缀（Standard Webhooks 用 `v1,` 开头，可带多段）。
SIGNATURE_VERSION = "v1"


class SignatureFailure(ValueError):
    """验签失败 —— **带分类**，调用方据此决定怎么处理。"""

    def __init__(self, reason: str, message: str) -> None:
        self.reason = reason
        super().__init__(message)


@dataclass(frozen=True)
class VerificationResult:
    """验签结果（成功时）。"""

    webhook_id: str
    timestamp: int
    signature: str
    #: 已用掉的秒数（测试/审计用）。
    age_s: int = 0


def sign(
    webhook_id: str,
    timestamp: int | str,
    body: bytes | str,
    *,
    secret: str | None = None,
) -> str:
    """算出一个签名（**`v1,<base64>`** 形状）。

    给测试与本地联调用；线上验签走 `verify`。
    """
    key = secret if secret is not None else os.environ.get(SECRET_ENV_VAR)
    if not key:
        raise SignatureFailure("missing_secret", f"环境变量 {SECRET_ENV_VAR} 没设 —— 不许签也不许验")
    body_bytes = body.encode("utf-8") if isinstance(body, str) else body
    signed = f"{webhook_id}.{timestamp}.".encode("utf-8") + body_bytes
    digest = hmac.new(key.encode("utf-8"), signed, hashlib.sha256).digest()
    return f"{SIGNATURE_VERSION},{base64.b64encode(digest).decode('ascii')}"


def _parse_signature_header(raw: str) -> str:
    """从 `v1,<base64>` 头里取出 base64 部分。

    Standard Webhooks 允许一个头里带多段（`v1,aaa v1,bbb`）⇒ 取所有 `v1,` 段。
    """
    segments = [seg.strip() for seg in raw.split(" ")]
    candidates = [seg[len(SIGNATURE_VERSION) + 1 :] for seg in segments if seg.startswith(SIGNATURE_VERSION + ",")]
    if not candidates:
        raise SignatureFailure("bad_format", f"签名头格式不对：{raw!r}")
    return candidates[0]


def verify(
    webhook_id: str,
    timestamp: str | int,
    body: bytes | str,
    signature: str | None,
    *,
    secret: str | None = None,
    now: float | None = None,
    tolerance_s: int = TIMESTAMP_TOLERANCE_S,
) -> VerificationResult:
    """验签；失败抛 `SignatureFailure`（带 `reason` 分类）。

    判定顺序（**顺序本身就是语义**）：

    1. **密钥缺失** ⇒ `missing_secret`（fail closed，绝不放行）；
    2. **头缺失 / 格式不对** ⇒ `bad_format`；
    3. **时间戳超容差** ⇒ `stale_timestamp`；
    4. **签名不匹配** ⇒ `bad_signature`。

    密钥缺失排在最前：**没有密钥就没有"正确签名"可言**，先判格式只会把
    「配置没做」误报成「投递被篡改」。
    """
    key = secret if secret is not None else os.environ.get(SECRET_ENV_VAR)
    if not key:
        raise SignatureFailure(
            "missing_secret",
            f"环境变量 {SECRET_ENV_VAR} 没设 —— fail closed，不放行",
        )

    if not signature:
        raise SignatureFailure("bad_format", "没有签名头")

    try:
        provided_b64 = _parse_signature_header(signature)
    except SignatureFailure:
        raise
    try:
        provided = base64.b64decode(provided_b64, validate=True)
    except (binascii.Error, ValueError):
        raise SignatureFailure("bad_format", f"签名不是合法的 Base64：{provided_b64!r}") from None

    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        raise SignatureFailure("bad_format", f"时间戳不是整数：{timestamp!r}") from None

    current = time.time() if now is None else now
    age = abs(current - ts)
    if age > tolerance_s:
        raise SignatureFailure(
            "stale_timestamp",
            f"时间戳超出 {tolerance_s} 秒容差（实际相差 {int(age)} 秒）",
        )

    body_bytes = body.encode("utf-8") if isinstance(body, str) else body
    signed = f"{webhook_id}.{timestamp}.".encode("utf-8") + body_bytes
    expected = hmac.new(key.encode("utf-8"), signed, hashlib.sha256).digest()

    # 常量时间比较：签名不匹配时不能提前返回（否则可按响应时间逐字节猜）。
    if not hmac.compare_digest(expected, provided):
        raise SignatureFailure("bad_signature", "签名不匹配")

    return VerificationResult(
        webhook_id=webhook_id,
        timestamp=ts,
        signature=signature,
        age_s=int(age),
    )


def verify_from_headers(
    headers: Mapping[str, str],
    body: bytes | str,
    *,
    secret: str | None = None,
    now: float | None = None,
    tolerance_s: int = TIMESTAMP_TOLERANCE_S,
) -> VerificationResult:
    """从 HTTP 头字典验签（头名大小写不敏感）。

    头名沿用 Standard Webhooks：`webhook-id` / `webhook-timestamp` / `webhook-signature`。
    """
    lowered = {str(key).lower(): value for key, value in headers.items()}
    webhook_id = lowered.get("webhook-id")
    timestamp = lowered.get("webhook-timestamp")
    signature = lowered.get("webhook-signature")

    if not webhook_id:
        raise SignatureFailure("bad_format", "缺少 webhook-id 头")
    if not timestamp:
        raise SignatureFailure("bad_format", "缺少 webhook-timestamp 头")

    return verify(
        webhook_id,
        timestamp,
        body,
        signature,
        secret=secret,
        now=now,
        tolerance_s=tolerance_s,
    )
