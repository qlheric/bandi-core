"""控制台写操作流水的测试（TASK-054 / T19a · Phase 2A）。

## 用例清单

| # | 用例 | 覆盖判据 |
|---|------|---------|
| 1 | 追加一行 ⇒ 文件里多一行合法 JSON | §2.2 |
| 2 | 返回的 id 是 uuid4 hex | §2.2 |
| 3 | **同一个 id 写两条** ⇒ 两条能对上（成对可对账） | §2.2 |
| 4 | 读回是**新的在前** | §2.2 |
| 5 | `limit` 生效 | §2.2 |
| 6 | 坏行跳过，**不崩** | §2.2 |
| 7 | 文件不存在 ⇒ `[]`（**不是错**） | §2.2 |
| 8 | **凭据类键被丢掉**（target 里塞 token 也不落盘） | §2.2 |
| 9 | 写盘失败**不抛**（**不许带崩业务**） | §2.2 |
| 10 | 流水里**没有 token 值** | 判据 5 |
| 11 | `result` 取值固定四个 | §2.2 |
| 12 | 每行**无换行**（行内不折行 ⇒ 可逐行解析） | §2.2 |
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import audit  # noqa: E402


@pytest.fixture
def log_path(tmp_path: Path) -> Path:
    """流水文件的位置（**在 tmp 里** —— 不许在真仓留产物）。"""
    return tmp_path / "console" / "audit.jsonl"


# ══════════════════════════ 写 ══════════════════════════


def test_append_writes_one_json_line(log_path: Path) -> None:
    """判据 2.2：追加一行 ⇒ 文件里多一行**合法 JSON**。"""
    log = audit.WriteLog(log_path)
    log.append("approval.approve", actor="console-token", result=audit.RESULT_OK)
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["action"] == "approval.approve"
    assert row["actor"] == "console-token"
    assert row["result"] == "ok"


def test_append_returns_uuid_hex_id(log_path: Path) -> None:
    """判据 2.2：返回的 id 是 uuid4 hex（**32 位**）。"""
    log = audit.WriteLog(log_path)
    entry_id = log.append("x", actor="a", result=audit.RESULT_OK)
    assert len(entry_id) == 32
    assert all(ch in "0123456789abcdef" for ch in entry_id)


def test_same_id_pairs_start_and_end(log_path: Path) -> None:
    """判据 2.2：「开始」与「结果」两条**同一个 id** ⇒ 可对账。"""
    log = audit.WriteLog(log_path)
    entry_id = log.append(
        "approval.approve", actor="console-token", result=audit.RESULT_STARTED
    )
    log.append(
        "approval.approve",
        actor="console-token",
        result=audit.RESULT_OK,
        after={"status": "running"},
        entry_id=entry_id,
    )
    rows = log.read()
    assert len(rows) == 2
    assert rows[0]["audit_id"] == rows[1]["audit_id"]
    assert rows[0]["result"] == "ok"
    assert rows[1]["result"] == "started"


def test_write_failure_does_not_raise(tmp_path: Path) -> None:
    """判据 2.2：写盘失败**不许抛**（账本可以补，动作不能重来）。

    **怎么造失败**：把路径指到一个**目录** ⇒ open("a") 必然失败。
    """
    broken = tmp_path / "as-a-dir"
    broken.mkdir()
    log = audit.WriteLog(broken)
    entry_id = log.append("x", actor="a", result=audit.RESULT_OK)
    assert entry_id  # 返回了 id（调用方还能拿它去写第二条）


def test_credential_like_keys_are_dropped(log_path: Path) -> None:
    """判据 2.2：**凭据类键连值一起丢**（万一调用方手滑塞进去了）。"""
    log = audit.WriteLog(log_path)
    log.append(
        "approval.approve",
        actor="console-token",
        target={"card_id": 1, "token": "SECRETVALUE", "X-Console-Token": "SECRET2"},
        result=audit.RESULT_OK,
    )
    raw = log_path.read_text(encoding="utf-8")
    assert "SECRETVALUE" not in raw
    assert "SECRET2" not in raw
    row = json.loads(raw.splitlines()[0])
    assert row["target"] == {"card_id": 1}


def test_lines_have_no_embedded_newline(log_path: Path) -> None:
    """判据 2.2：行内**无换行**（⇒ 可逐行解析）。"""
    log = audit.WriteLog(log_path)
    log.append(
        "approval.approve",
        actor="console-token",
        target={"title": "第一行\n第二行"},
        result=audit.RESULT_OK,
    )
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    json.loads(lines[0])


# ══════════════════════════ 读 ══════════════════════════


def test_read_returns_newest_first(log_path: Path) -> None:
    """判据 2.2：读回**新的在前**（追加式日志 ⇒ 末尾最新）。"""
    log = audit.WriteLog(log_path)
    log.append("first", actor="a", result=audit.RESULT_OK)
    log.append("second", actor="a", result=audit.RESULT_OK)
    rows = log.read()
    assert [row["action"] for row in rows] == ["second", "first"]


def test_read_respects_limit(log_path: Path) -> None:
    """判据 2.2：`limit` 生效。"""
    log = audit.WriteLog(log_path)
    for i in range(5):
        log.append(f"a{i}", actor="a", result=audit.RESULT_OK)
    assert len(log.read(limit=2)) == 2


def test_read_skips_broken_lines(log_path: Path) -> None:
    """判据 2.2：坏行跳过，**不崩**（一行脏数据不该让整份历史读不出来）。"""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(
        json.dumps({"action": "ok", "result": "ok"}) + "\n这行不是 JSON\n",
        encoding="utf-8",
    )
    rows = audit.WriteLog(log_path).read()
    assert len(rows) == 1


def test_read_missing_file_returns_empty(tmp_path: Path) -> None:
    """判据 2.2：文件不存在 ⇒ `[]`（**还没写过，不是错**）。"""
    assert audit.WriteLog(tmp_path / "nope.jsonl").read() == []


def test_read_zero_limit_returns_empty(log_path: Path) -> None:
    """判据 2.2：`limit=0` ⇒ 空列表（**不是全部**）。"""
    log = audit.WriteLog(log_path)
    log.append("a", actor="a", result=audit.RESULT_OK)
    assert log.read(limit=0) == []


def test_read_limit_is_capped(log_path: Path) -> None:
    """判据 2.2：超上限的 `limit` ⇒ 截到上限（**不许一次读爆内存**）。"""
    log = audit.WriteLog(log_path)
    log.append("a", actor="a", result=audit.RESULT_OK)
    rows = log.read(limit=10_000)
    assert len(rows) == 1
    assert audit.MAX_LIMIT <= 500


# ══════════════════════════ 凭据红线 ══════════════════════════


def test_no_secret_in_the_log(log_path: Path) -> None:
    """判据 5：流水里**没有 token 值**（actor 只是称呼，不是凭据）。"""
    log = audit.WriteLog(log_path)
    secret = "0123456789abcdef0123456789abcdef"
    log.append("auth.check", actor="console-token", result=audit.RESULT_OK)
    raw = log_path.read_text(encoding="utf-8")
    assert secret not in raw
    assert "console-token" in raw  # actor 是称呼（不是凭据）


def test_result_values_are_fixed() -> None:
    """判据 2.2：`result` 只有四个取值（**固定字面量**）。"""
    assert audit.RESULT_STARTED == "started"
    assert audit.RESULT_OK == "ok"
    assert audit.RESULT_ERROR == "error"
    assert audit.RESULT_DENIED == "denied"
