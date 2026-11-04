"""验签测试（T1 · Standard Webhooks 风格）。

覆盖：

* **阳性**：正确签名必须过。
* **阴性对照**（判据 §4.2 点名，三类失败原因 + 缺密钥）：
  * 签名篡改一个字节 ⇒ `bad_signature`；
  * 时间戳超 300s ⇒ `stale_timestamp`；
  * 不设 `V2_WEBHOOK_SECRET` ⇒ `missing_secret`（**绝不放行**）。

**「绝不放行」是硬要求** ⇒ 缺密钥那条测试必须确认异常抛出，
而不是「验不过但不抛」。
"""

from __future__ import annotations

import pytest

from v2.gate.signature import (
    SECRET_ENV_VAR,
    SignatureFailure,
    sign,
    verify,
    verify_from_headers,
)

SECRET = "test-secret-value"
WEBHOOK_ID = "wh-123"
BODY = '{"hello":"world"}'


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """每条用例都从「环境变量没设」开始 ⇒ 不会互相污染。"""
    monkeypatch.delenv(SECRET_ENV_VAR, raising=False)


def signed(secret: str = SECRET, timestamp: int = 1_762_000_000) -> str:
    return sign(WEBHOOK_ID, timestamp, BODY, secret=secret)


# ─── 阳性 ────────────────────────────────────────────────────────────────


def test_valid_signature_accepted() -> None:
    """正确签名必须过。"""
    result = verify(
        WEBHOOK_ID,
        1_762_000_000,
        BODY,
        signed(),
        secret=SECRET,
        now=1_762_000_000,
    )
    assert result.webhook_id == WEBHOOK_ID
    assert result.timestamp == 1_762_000_000


def test_verify_from_headers_accepted() -> None:
    """从 HTTP 头验签（头名大小写不敏感）。"""
    result = verify_from_headers(
        {
            "Webhook-Id": WEBHOOK_ID,
            "webhook-timestamp": "1762000000",
            "webhook-signature": signed(),
        },
        BODY,
        secret=SECRET,
        now=1_762_000_000,
    )
    assert result.webhook_id == WEBHOOK_ID


def test_signature_uses_id_timestamp_body_order() -> None:
    """签名内容是 `{id}.{timestamp}.{body}` —— 顺序不能变。"""
    signature = signed()
    payload = signature.split(",", 1)[1]
    import base64

    digest = base64.b64decode(payload)
    expected = __import__("hmac").new(
        SECRET.encode("utf-8"),
        f"{WEBHOOK_ID}.1762000000.".encode("utf-8") + BODY.encode("utf-8"),
        "sha256",
    ).digest()
    assert digest == expected


# ─── 阴性对照 ────────────────────────────────────────────────────────────


def test_tampered_signature_rejected() -> None:
    """**判据点名**：签名篡改一个字节 ⇒ `bad_signature`。"""
    signature = signed()
    prefix, payload = signature.split(",", 1)
    # 改 base64 的一个字符 ⇒ 解出来的字节不同 ⇒ 签名不匹配。
    flipped = ("B" if payload[0] != "B" else "C") + payload[1:]
    with pytest.raises(SignatureFailure) as exc:
        verify(
            WEBHOOK_ID,
            1_762_000_000,
            BODY,
            f"{prefix},{flipped}",
            secret=SECRET,
            now=1_762_000_000,
        )
    assert exc.value.reason == "bad_signature"


def test_tampered_body_rejected() -> None:
    """**判据点名**：正文被改 ⇒ 签名对不上 ⇒ `bad_signature`。"""
    with pytest.raises(SignatureFailure) as exc:
        verify(
            WEBHOOK_ID,
            1_762_000_000,
            BODY + " tampered",
            signed(),
            secret=SECRET,
            now=1_762_000_000,
        )
    assert exc.value.reason == "bad_signature"


def test_stale_timestamp_rejected() -> None:
    """**判据点名**：时间戳超 300s ⇒ `stale_timestamp`。"""
    timestamp = 1_762_000_000
    with pytest.raises(SignatureFailure) as exc:
        verify(
            WEBHOOK_ID,
            timestamp,
            BODY,
            signed(timestamp=timestamp),
            secret=SECRET,
            now=timestamp + 301,
        )
    assert exc.value.reason == "stale_timestamp"


def test_timestamp_within_tolerance_accepted() -> None:
    """容差内（≤300s）必须过。"""
    timestamp = 1_762_000_000
    verify(
        WEBHOOK_ID,
        timestamp,
        BODY,
        signed(timestamp=timestamp),
        secret=SECRET,
        now=timestamp + 300,
    )


def test_missing_secret_fails_closed() -> None:
    """**判据点名**：不设 `V2_WEBHOOK_SECRET` ⇒ `missing_secret`，**绝不放行**。

    「绝不放行」= 必须**抛异常**（不是「验不过但静默返回 False」）。
    """
    with pytest.raises(SignatureFailure) as exc:
        verify(WEBHOOK_ID, 1_762_000_000, BODY, signed(), now=1_762_000_000)
    assert exc.value.reason == "missing_secret"


def test_missing_secret_checked_before_format() -> None:
    """没密钥 ⇒ 先报 `missing_secret`（别把「配置没做」误报成「投递被篡改」）。"""
    with pytest.raises(SignatureFailure) as exc:
        verify(WEBHOOK_ID, 1_762_000_000, BODY, None, now=1_762_000_000)
    assert exc.value.reason == "missing_secret"


def test_missing_signature_header_rejected() -> None:
    """没有签名头 ⇒ `bad_format`。"""
    with pytest.raises(SignatureFailure) as exc:
        verify(WEBHOOK_ID, 1_762_000_000, BODY, None, secret=SECRET, now=1_762_000_000)
    assert exc.value.reason == "bad_format"


def test_bad_signature_format_rejected() -> None:
    """签名头不是 `v1,<base64>` 形状 ⇒ `bad_format`。"""
    with pytest.raises(SignatureFailure) as exc:
        verify(WEBHOOK_ID, 1_762_000_000, BODY, "garbage", secret=SECRET, now=1_762_000_000)
    assert exc.value.reason == "bad_format"


def test_non_base64_signature_rejected() -> None:
    """base64 非法 ⇒ `bad_format`。"""
    with pytest.raises(SignatureFailure) as exc:
        verify(
            WEBHOOK_ID,
            1_762_000_000,
            BODY,
            "v1,!!!not-base64!!!",
            secret=SECRET,
            now=1_762_000_000,
        )
    assert exc.value.reason == "bad_format"


def test_wrong_secret_rejected() -> None:
    """密钥不对 ⇒ `bad_signature`。"""
    with pytest.raises(SignatureFailure) as exc:
        verify(
            WEBHOOK_ID,
            1_762_000_000,
            BODY,
            signed(),
            secret="another-secret",
            now=1_762_000_000,
        )
    assert exc.value.reason == "bad_signature"


def test_missing_id_header_rejected() -> None:
    """缺 `webhook-id` 头 ⇒ `bad_format`。"""
    with pytest.raises(SignatureFailure) as exc:
        verify_from_headers(
            {"webhook-timestamp": "1762000000", "webhook-signature": signed()},
            BODY,
            secret=SECRET,
            now=1_762_000_000,
        )
    assert exc.value.reason == "bad_format"
