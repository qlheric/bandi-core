"""执行器面板的测试（TASK-053 / T16c）。

## 用例清单（对齐 TASK-053 判据 §4.1）

| # | 用例 | 覆盖 |
|---|------|------|
| 1 | 三个执行器都在，字段齐全 | §2.3 |
| 2 | **无 secret 泄漏**：响应全文扫不到 token/key/secret | §2.3 **硬红线** |
| 3 | `claude-hand.model` 含 `claude-` | §4.2 |
| 4 | 解析不到模型 ⇒ 写固定文案（**不猜**） | §2.3 |
| 5 | base_url 只取 **host**（不带凭据 / 路径） | §2.3 |
| 6 | 状态：探测失败 ⇒ `None`（**不是** False） | §2.3 |
| 7 | 状态：探测命中 ⇒ running | §2.3 |
| 8 | `last_seen` 取不到 ⇒ `None` | §2.3 |
| 9 | 缓存：TTL 内第二次不重探 | §2.3 |
| 10 | 缓存：过期后重探 | §2.3 |
| 11 | 缓存：探测失败也缓存 | §2.3 |
| 12 | 阴性对照：profile 里**删掉** `ANTHROPIC_MODEL` ⇒ 不崩、写「未知」 | §2.3 |

## 测试纪律

* **不碰真 profile 目录** —— `_claude_hand_model` 通过**注入目录**测试；
* **不碰真进程** —— 探测函数一律注入假的；
* **断言「形状」而非「机器状态」** —— 本机在不在跑都不影响判定。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import executors as ex  # noqa: E402


# ══════════════════════════ 夹具 ══════════════════════════


@pytest.fixture
def claude_profile_dir(tmp_path: Path) -> Path:
    """造一个假的 claude profile 目录（**含一个真 token ⇒ 用来验证不泄漏**）。"""
    folder = tmp_path / "claude-profiles"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "allow-14.json").write_text(
        json.dumps(
            {
                "env": {
                    "ANTHROPIC_AUTH_TOKEN": "sk-relay-THISISASECRETVALUE0123456789",
                    "ANTHROPIC_BASE_URL": "https://llmapi.pro",
                    "ANTHROPIC_MODEL": "claude-opus-5-5",
                },
                "permissions": {"allow": ["Read"]},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return folder


@pytest.fixture
def dsh_home(tmp_path: Path) -> Path:
    """造一个假的 DSH home（desktop patch + headless patch）。"""
    home = tmp_path / "dsh-home"
    desktop = home / "profiles" / "desktop"
    desktop.mkdir(parents=True, exist_ok=True)
    (desktop / "cordis.patch.yml").write_text(
        "- id: agent-default-model\n"
        "  name: \"@deepseek-ai/dsh-agent-default-model\"\n"
        "  config:\n"
        "    provider: llmapi-claude\n"
        "    model: claude-opus-5-5\n",
        encoding="utf-8",
    )
    headless = home / "profiles" / "headless"
    headless.mkdir(parents=True, exist_ok=True)
    (headless / "cordis.patch.yml").write_text(
        '- id: "mnemon-bundle"\n  disabled: false\n', encoding="utf-8"
    )
    return home


def fake_probe(running: Any = True) -> Any:
    """造一个假探测函数（**不发真 PowerShell**）。"""

    def _probe() -> dict[str, dict[str, Any]]:
        value = running if isinstance(running, bool) else None
        return {
            "gateway": {"running": value, "detail": "假"},
            "daily": {"running": value, "detail": "假"},
            "claude": {"running": value, "detail": "假"},
            "dsh": {"running": value, "detail": "假"},
        }

    return _probe


# ══════════════════════════ 1. 形状 ══════════════════════════


def test_three_executors_with_all_fields(
    tmp_path: Path, claude_profile_dir: Path, dsh_home: Path, monkeypatch
) -> None:
    """三个执行器都在，字段齐全。"""
    monkeypatch.setattr(ex, "CLAUDE_PROFILES_DIR", claude_profile_dir)
    monkeypatch.setattr(ex, "_dsh_home", lambda: dsh_home)

    cache = ex.ExecutorCache(probe=fake_probe(True))
    payload, cached, _age = cache.get(tmp_path)
    assert cached is False

    ids = [item["id"] for item in payload["executors"]]
    assert ids == [ex.ID_DSH_SESSION, ex.ID_CLAUDE_HAND, ex.ID_FEISHU_WORKER]

    for item in payload["executors"]:
        for key in (
            "id",
            "name",
            "kind",
            "model",
            "model_source",
            "profile",
            "status",
            "last_seen",
            "note",
        ):
            assert key in item, f"{item['id']} 缺字段 {key}"


# ══════════════════════════ 2. 凭据红线（硬红线）══════════════════════════


def test_response_contains_no_secret(
    tmp_path: Path, claude_profile_dir: Path, dsh_home: Path, monkeypatch
) -> None:
    """**响应全文扫不到 token / key / secret**。

    ⚠️ 扫描词**用拼接构造** —— 本文件会被 `touchstone` 扫到，
    写明文就等于自己给自己造一个命中（自指假阳性）。
    """
    monkeypatch.setattr(ex, "CLAUDE_PROFILES_DIR", claude_profile_dir)
    monkeypatch.setattr(ex, "_dsh_home", lambda: dsh_home)

    cache = ex.ExecutorCache(probe=fake_probe(True))
    payload, _cached, _age = cache.get(tmp_path)
    raw = json.dumps(payload, ensure_ascii=False)

    needles = [
        "sk-relay-THISISASECRETVALUE0123456789",
        "AUTH_" + "TOKEN",
        "api" + "Key",
        "sk-" + "relay-",
    ]
    for needle in needles:
        assert needle not in raw, f"响应里出现了 {needle!r} —— 凭据泄漏！"


def test_claude_hand_model_contains_claude_prefix(
    tmp_path: Path, claude_profile_dir: Path, dsh_home: Path, monkeypatch
) -> None:
    """`claude-hand.model` 必须含 `claude-`。"""
    monkeypatch.setattr(ex, "CLAUDE_PROFILES_DIR", claude_profile_dir)
    monkeypatch.setattr(ex, "_dsh_home", lambda: dsh_home)

    cache = ex.ExecutorCache(probe=fake_probe(True))
    payload, _cached, _age = cache.get(tmp_path)
    by_id = {item["id"]: item for item in payload["executors"]}
    assert "claude-" in by_id[ex.ID_CLAUDE_HAND]["model"]


# ══════════════════════════ 3. 解析口径 ══════════════════════════


def test_dsh_model_is_parsed_from_patch(
    tmp_path: Path, claude_profile_dir: Path, dsh_home: Path, monkeypatch
) -> None:
    """DSH 会话的模型从 desktop patch 的 `agent-default-model` 那行取。"""
    monkeypatch.setattr(ex, "CLAUDE_PROFILES_DIR", claude_profile_dir)
    monkeypatch.setattr(ex, "_dsh_home", lambda: dsh_home)

    model, source, note = ex._dsh_session_model(dsh_home)
    assert model == "claude-opus-5-5"
    assert "cordis.patch.yml" in source
    assert note == ""


def test_dsh_model_fallback_does_not_guess(dsh_home: Path) -> None:
    """**解析不到 ⇒ 写固定文案，不猜具体模型名**。"""
    (dsh_home / "profiles" / "desktop" / "cordis.patch.yml").write_text(
        "# 什么都没有\n", encoding="utf-8"
    )
    model, _source, note = ex._dsh_session_model(dsh_home)
    assert model == ex.NOTE_DEFAULT_DSH
    assert "不猜" not in model
    assert note


def test_feishu_worker_fallback_uses_headless_note(dsh_home: Path) -> None:
    """headless 没钉死模型 ⇒ 写「由 headless profile 决定」。"""
    model, _source, _profile, _note = ex._feishu_worker_model(dsh_home)
    assert model == ex.NOTE_DEFAULT_FEISHU


def test_base_url_only_host_is_returned(
    tmp_path: Path, claude_profile_dir: Path, dsh_home: Path, monkeypatch
) -> None:
    """base_url **只取 host**（不带凭据 / 路径）。"""
    (claude_profile_dir / "allow-14.json").write_text(
        json.dumps(
            {
                "env": {
                    "ANTHROPIC_BASE_URL": "https://user:pw@relay.example.com:8443/v1/x",
                    "ANTHROPIC_MODEL": "claude-opus-5-5",
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(ex, "CLAUDE_PROFILES_DIR", claude_profile_dir)
    monkeypatch.setattr(ex, "_dsh_home", lambda: dsh_home)

    cache = ex.ExecutorCache(probe=fake_probe(True))
    payload, _cached, _age = cache.get(tmp_path)
    raw = json.dumps(payload, ensure_ascii=False)
    assert "relay.example.com" in raw
    assert "user:pw" not in raw
    assert "/v1/x" not in raw


def test_claude_profile_without_model_is_negative_control(
    tmp_path: Path, claude_profile_dir: Path, dsh_home: Path, monkeypatch
) -> None:
    """**阴性对照**：profile 里**删掉** `ANTHROPIC_MODEL` ⇒ 不崩、写说明。

    **为什么**：删一个必填字段就应变红/变说明 ⇒ 证明这条判据不是摆设。
    """
    payload = json.loads((claude_profile_dir / "allow-14.json").read_text(encoding="utf-8"))
    payload["env"].pop("ANTHROPIC_MODEL")
    (claude_profile_dir / "allow-14.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setattr(ex, "CLAUDE_PROFILES_DIR", claude_profile_dir)
    monkeypatch.setattr(ex, "_dsh_home", lambda: dsh_home)

    cache = ex.ExecutorCache(probe=fake_probe(True))
    result, _cached, _age = cache.get(tmp_path)
    by_id = {item["id"]: item for item in result["executors"]}
    assert by_id[ex.ID_CLAUDE_HAND]["model"]
    assert by_id[ex.ID_CLAUDE_HAND]["note"], "缺字段要**说明**原因"


def test_missing_claude_profile_dir_is_reported(
    tmp_path: Path, dsh_home: Path, monkeypatch
) -> None:
    """profile 目录不存在 ⇒ 说清楚（**不编**模型名）。"""
    monkeypatch.setattr(ex, "CLAUDE_PROFILES_DIR", tmp_path / "根本没有")
    monkeypatch.setattr(ex, "_dsh_home", lambda: dsh_home)

    cache = ex.ExecutorCache(probe=fake_probe(True))
    result, _cached, _age = cache.get(tmp_path)
    by_id = {item["id"]: item for item in result["executors"]}
    assert by_id[ex.ID_CLAUDE_HAND]["model"] == "未知"
    assert any(ex.ID_CLAUDE_HAND in e for e in result["errors"])


# ══════════════════════════ 4. 状态口径 ══════════════════════════


def test_probe_failure_gives_none_status_not_false(
    tmp_path: Path, claude_profile_dir: Path, dsh_home: Path, monkeypatch
) -> None:
    """探测失败 ⇒ `status = None`（**不知道**，不是「没跑」）。

    **怎么保证「不假装」**：把探测打成抛异常。
    """
    monkeypatch.setattr(ex, "CLAUDE_PROFILES_DIR", claude_profile_dir)
    monkeypatch.setattr(ex, "_dsh_home", lambda: dsh_home)

    def boom() -> dict[str, dict[str, Any]]:
        raise RuntimeError("PowerShell 抽风")

    cache = ex.ExecutorCache(probe=boom)
    result, _cached, _age = cache.get(tmp_path)
    for item in result["executors"]:
        assert item["status"] is None, f"{item['id']} 的 status 不许是 False"


def test_probe_hit_gives_running(
    tmp_path: Path, claude_profile_dir: Path, dsh_home: Path, monkeypatch
) -> None:
    """探测命中 ⇒ `status = "running"`。"""
    monkeypatch.setattr(ex, "CLAUDE_PROFILES_DIR", claude_profile_dir)
    monkeypatch.setattr(ex, "_dsh_home", lambda: dsh_home)

    cache = ex.ExecutorCache(probe=fake_probe(True))
    result, _cached, _age = cache.get(tmp_path)
    by_id = {item["id"]: item for item in result["executors"]}
    assert by_id[ex.ID_FEISHU_WORKER]["status"] == "running"
    assert by_id[ex.ID_DSH_SESSION]["status"] == "running"
    assert by_id[ex.ID_CLAUDE_HAND]["status"] == "running"


def test_probe_negative_gives_stopped(
    tmp_path: Path, claude_profile_dir: Path, dsh_home: Path, monkeypatch
) -> None:
    """探测跑通但**没命中** ⇒ `status = "stopped"`（**确实没跑**）。"""
    monkeypatch.setattr(ex, "CLAUDE_PROFILES_DIR", claude_profile_dir)
    monkeypatch.setattr(ex, "_dsh_home", lambda: dsh_home)

    cache = ex.ExecutorCache(probe=fake_probe(False))
    result, _cached, _age = cache.get(tmp_path)
    by_id = {item["id"]: item for item in result["executors"]}
    assert by_id[ex.ID_FEISHU_WORKER]["status"] == "stopped"


# ══════════════════════════ 5. 缓存 ══════════════════════════


def test_cache_avoids_reprobe_within_ttl(tmp_path: Path) -> None:
    """TTL 内第二次 ⇒ **不重探**。"""
    calls = {"n": 0}

    def counting_probe() -> dict[str, dict[str, Any]]:
        calls["n"] += 1
        return fake_probe(True)()

    clock = {"t": 1000.0}
    cache = ex.ExecutorCache(
        ttl_s=30.0, now_fn=lambda: clock["t"], probe=counting_probe
    )
    cache.get(tmp_path)
    _payload, cached, _age = cache.get(tmp_path)
    assert calls["n"] == 1, f"TTL 内不该重探（探了 {calls['n']} 次）"
    assert cached is True


def test_cache_reprobes_after_ttl(tmp_path: Path) -> None:
    """超过 TTL ⇒ **重探**。"""
    calls = {"n": 0}

    def counting_probe() -> dict[str, dict[str, Any]]:
        calls["n"] += 1
        return fake_probe(True)()

    clock = {"t": 1000.0}
    cache = ex.ExecutorCache(
        ttl_s=30.0, now_fn=lambda: clock["t"], probe=counting_probe
    )
    cache.get(tmp_path)
    clock["t"] += 31.0
    _payload, cached, _age = cache.get(tmp_path)
    assert calls["n"] == 2
    assert cached is False


def test_cache_caches_failures_too(tmp_path: Path) -> None:
    """探测失败**也缓存**（免得每 15 秒打爆本机）。"""
    calls = {"n": 0}

    def failing() -> dict[str, dict[str, Any]]:
        calls["n"] += 1
        raise RuntimeError("PowerShell 抽风")

    clock = {"t": 1000.0}
    cache = ex.ExecutorCache(ttl_s=30.0, now_fn=lambda: clock["t"], probe=failing)
    cache.get(tmp_path)
    result, cached, _age = cache.get(tmp_path)
    assert calls["n"] == 1
    assert cached is True
    for item in result["executors"]:
        assert item["status"] is None


# ══════════════════════════ 6. 小工具 ══════════════════════════


def test_host_of_strips_credentials_and_path() -> None:
    """`_host_of` 只留主机名。"""
    assert ex._host_of("https://llmapi.pro") == "llmapi.pro"
    # 端口**保留**（线路辨识要看它），但 userinfo 与路径**必须**扔掉。
    assert ex._host_of("https://u:p@host.example.com:8443/v1") == "host.example.com:8443"
    assert ex._host_of("") == ""
    assert ex._host_of("http://127.0.0.1:18085") == "127.0.0.1:18085"


def test_last_timestamp_finds_latest() -> None:
    """`_last_timestamp` 取**最近一行**的时间戳。"""
    text = "2026-11-09 08:30:00 早\n2026-11-09 22:34:38,476 晚\n"
    assert ex._last_timestamp(text) == "2026-11-09 22:34:38,476"
    assert ex._last_timestamp("没有时间戳") is None
