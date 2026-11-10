"""控制台写操作鉴权的测试（TASK-054 / T19a · Phase 2A）。

## 用例清单

| # | 用例 | 覆盖判据 |
|---|------|---------|
| 1 | token 文件不存在 ⇒ 生成一个（32 位 hex） | §2.1 |
| 2 | token 文件存在 ⇒ 原样读回（**不轮换**） | §2.1 |
| 3 | token 文件是空的 ⇒ 重新生成 | §2.1 |
| 4 | 读不出来（是目录）⇒ 抛 `OSError`（**不许覆盖**） | §2.1 |
| 5 | 对的 token ⇒ `require_token` 为真 | §2.1 |
| 6 | 错的 token ⇒ 假 | §2.1 |
| 7 | **没带头** ⇒ 假 | §2.1 |
| 8 | 头名字母大小写不同 ⇒ **照样认** | §2.1 |
| 9 | 非 ASCII 的 token ⇒ 假（**不许 500**） | §2.1 |
| 10 | 生成的 token **不在**返回值之外出现（**不回显**） | §2.1 |
| 11 | `redact` 脱敏（短串全遮、长串留头尾） | §2.1 |
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import auth  # noqa: E402


# ══════════════════════════ token 生成 ══════════════════════════


def test_token_is_generated_when_missing(tmp_path: Path) -> None:
    """判据 2.1：文件不存在 ⇒ 生成 32 位 hex 的 token 并落盘。"""
    path = tmp_path / "console" / "token"
    token = auth.load_or_create_token(path)
    assert re.fullmatch(r"[0-9a-f]{32}", token), token
    assert path.is_file()
    assert path.read_text(encoding="utf-8").strip() == token


def test_token_is_stable_across_calls(tmp_path: Path) -> None:
    """判据 2.1：文件存在 ⇒ 原样读回（**不轮换**）。"""
    path = tmp_path / "token"
    first = auth.load_or_create_token(path)
    second = auth.load_or_create_token(path)
    assert first == second


def test_empty_token_file_is_regenerated(tmp_path: Path) -> None:
    """判据 2.1：文件在但是空的 ⇒ 当成「没有」⇒ 重新生成。"""
    path = tmp_path / "token"
    path.write_text("   \n", encoding="utf-8")
    token = auth.load_or_create_token(path)
    assert re.fullmatch(r"[0-9a-f]{32}", token)


def test_unreadable_token_file_raises_and_is_not_overwritten(tmp_path: Path) -> None:
    """判据 2.1：token 文件**读不出来** ⇒ 抛 `OSError`（**不许覆盖**）。

    **为什么**：覆盖了 ⇒ 老大手上那份就再也对不上了。
    """
    path = tmp_path / "token"
    path.mkdir()  # 目录 ⇒ 读不了
    with pytest.raises(OSError):
        auth.load_or_create_token(path)
    assert path.is_dir(), "token 文件被覆盖了（不该发生）"


def test_token_never_appears_in_module_constants() -> None:
    """判据 2.1：**token 不写死、不进常量**（只有一个函数能生成它）。"""
    source = (REPO_ROOT / "v2" / "console" / "auth.py").read_text(encoding="utf-8")
    # 除 `token_hex` 之外，不许有别的 hex 串看着像 token。
    for match in re.finditer(r"[0-9a-f]{32}", source):
        raise AssertionError(f"源码里有个 32 位 hex 字面量：{match.group(0)}")


# ══════════════════════════ 校验 ══════════════════════════


def test_correct_token_passes() -> None:
    """判据 2.1：对的 token ⇒ 通过。"""
    assert auth.require_token({"X-Console-Token": "abc123"}, "abc123") is True


def test_wrong_token_fails() -> None:
    """判据 2.1：错的 token ⇒ 不通过。"""
    assert auth.require_token({"X-Console-Token": "abc123"}, "def456") is False


def test_missing_header_fails() -> None:
    """判据 2.1：**没带头** ⇒ 不通过。"""
    assert auth.require_token({}, "abc123") is False
    assert auth.require_token(None, "abc123") is False


def test_empty_header_fails() -> None:
    """判据 2.1：头是空串 ⇒ 不通过。"""
    assert auth.require_token({"X-Console-Token": ""}, "abc123") is False


def test_header_name_is_case_insensitive() -> None:
    """判据 2.1：头名**大小写不同也认**（HTTP 头本身不区分大小写）。"""
    assert auth.require_token({"x-console-token": "abc123"}, "abc123") is True
    assert auth.require_token({"X-CONSOLE-TOKEN": "abc123"}, "abc123") is True


def test_non_ascii_token_is_rejected_without_raising() -> None:
    """判据 2.1：非 ASCII 的 token ⇒ 判错（**不许抛异常打成 500**）。"""
    assert auth.require_token({"X-Console-Token": "密码"}, "abc123") is False


def test_empty_expected_token_rejects_everything() -> None:
    """判据 2.1：期望值是空 ⇒ 一律不通过（**不许「空 == 空」就放行**）。"""
    assert auth.require_token({"X-Console-Token": ""}, "") is False
    assert auth.require_token({"X-Console-Token": "x"}, "") is False


def test_is_authorized_is_the_same_gate() -> None:
    """判据 2.1：`is_authorized` 与 `require_token` **同一口径**。"""
    headers = {"X-Console-Token": "abc123"}
    assert auth.is_authorized(headers, "abc123") is auth.require_token(headers, "abc123")


def test_http_message_headers_work() -> None:
    """判据 2.1：真服务器给的 `HTTPMessage` 也能取到（**不只支持 dict**）。"""
    from email.message import Message

    message = Message()
    message["X-Console-Token"] = "abc123"
    assert auth.require_token(message, "abc123") is True


# ══════════════════════════ 脱敏 ══════════════════════════


def test_redact_hides_short_values_entirely() -> None:
    """判据 2.1：短串**全遮**（留头尾会露一半）。"""
    assert auth.redact("abc") == "***"
    assert auth.redact("") == "***"


def test_redact_keeps_only_head_and_tail() -> None:
    """判据 2.1：长串只留头尾各 4 个字符。"""
    masked = auth.redact("0123456789abcdef")
    assert masked.startswith("0123")
    assert masked.endswith("cdef")
    assert "56789ab" not in masked


def test_redact_is_idempotent_on_empty() -> None:
    """判据 2.1：脱敏空串不炸。"""
    assert auth.redact(None) == "***"
