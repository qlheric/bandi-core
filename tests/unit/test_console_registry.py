"""控制台**执行器注册表**的测试（TASK-055 / T19b · Phase 2C）。

## 用例清单（判据 §5 逐条对齐）

| # | 用例 | 覆盖判据 |
|---|------|---------|
| 1 | 注册表不存在 ⇒ GET 返回可选项 +「未设置」，**不写文件** | 5-1 |
| 2 | 注册表存在 ⇒ GET 返回注册表内容 | 5-1 |
| 3 | 手 profile 只取 `allow-*.json` 的文件名 | §2 |
| 4 | worker profile 只保留含 `cordis.patch.yml`/`cordis.yml` 的目录 | §2 |
| 5 | worker profile 排除 `node_modules` / `desktop` / `agentteam-web` | §2（排除规则写死） |
| 6 | 会话模型**只读**（不可改字段） | §2 |
| 7 | 无 token POST ⇒ 401 + 流水 denied | 5-2 |
| 8 | 错值 POST ⇒ 400，**不产生快照、不改文件** | 5-2 |
| 9 | 正常 POST ⇒ 文件写对 + 快照存在（内容=旧值） | 5-3 |
| 10 | 正常 POST ⇒ 流水 `started`/`ok` **同一 audit_id** | 5-3 |
| 11 | 回滚 ⇒ 文件**逐字节**等于快照 | 5-4 |
| 12 | 回滚 ⇒ 流水有 `executors.rollback` 记录 | 5-4 |
| 13 | 非法 snapshot 名（`../x`）⇒ 400，**什么都不动** | 5-4 |
| 14 | 快照不存在 ⇒ 404 | §3 |
| 15 | 流水里**不含任何凭据** | §3 |
| 16 | 会话模型字段被 POST ⇒ 400（不许改） | §2 |
| 17 | `GET /api/snapshots` 列表（只读） | §3 |
| 18 | 2D 的 `POST /api/dispatch` **继续 501** | §6 |

## 测试纪律

* **不碰真 DSH / Claude 配置** —— 选项扫描全部用**假目录**注入；
* **不在真仓 `var/` 里留产物** —— `data_dir` 一律指到 `tmp_path`。
"""

from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import registry as reg  # noqa: E402
from v2.console import server as console  # noqa: E402


# ══════════════════════════ 假目录夹具 ══════════════════════════


@pytest.fixture
def fake_home(tmp_path: Path) -> Path:
    """造一个假的「手 profile 目录」+「DSH home」。

    * `hand/` 里有 `allow-14.json`、`allow-9.json` 与两个**不是**手线路的文件；
    * `dsh/profiles/` 里有 `headless`（有标记）、`web`（有标记）、
      `node_modules`（没标记）、`desktop`（有标记但**排除**）、`plain`（没标记）。
    """
    home = tmp_path / "fake-home"

    hand = home / "hand"
    hand.mkdir(parents=True)
    (hand / "allow-14.json").write_text("{}", encoding="utf-8")
    (hand / "allow-9.json").write_text("{}", encoding="utf-8")
    (hand / "active-settings.json").write_text("{}", encoding="utf-8")
    (hand / "settings-baseline.json").write_text("{}", encoding="utf-8")

    profiles = home / "dsh" / "profiles"
    for name, marks in (
        ("headless", ("cordis.patch.yml",)),
        ("web", ("cordis.yml",)),
        ("desktop", ("cordis.patch.yml", "cordis.yml")),
        ("agentteam-web", ("cordis.patch.yml",)),
        ("node_modules", ()),
        ("plain", ()),
    ):
        folder = profiles / name
        folder.mkdir(parents=True)
        for mark in marks:
            (folder / mark).write_text("x: 1\n", encoding="utf-8")
    # `plain` 目录里放一个别的文件（**不该**被当成 profile 标记）。
    (profiles / "plain" / "notes.txt").write_text("x", encoding="utf-8")

    return home


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """控制台的运行产物目录（**指向 tmp** ⇒ 不在真仓留产物）。"""
    folder = tmp_path / "var"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


@pytest.fixture
def fake_options(monkeypatch, fake_home: Path) -> None:
    """把选项扫描**指向假目录**（不读真机配置）。"""
    monkeypatch.setattr(
        reg, "list_hand_profiles", lambda *a, **k: ["allow-14", "allow-9"]
    )
    monkeypatch.setattr(
        reg, "list_worker_profiles", lambda *a, **k: ["headless", "web"]
    )
    monkeypatch.setattr(
        reg, "session_model", lambda: ("fake-session-model", "假来源")
    )


def _fake_job_runner(tmp_path: Path) -> Any:
    """造一个**假**派活执行器（**不真跑 dsh** —— 单测不许烧 token）。"""
    from v2.console import jobs as jobs_mod

    class _Result:
        success = True
        reason_kind = "completed"
        text = "干完了"

    return jobs_mod.JobRunner(
        store=jobs_mod.JobStore(tmp_path / "console" / "jobs.jsonl"),
        worker_factory=lambda executor: (lambda prompt: _Result()),
        profiles_fn=lambda: ["headless", "web"],
        default_profile_fn=lambda: "headless",
        timeout_s=360.0,
    )


# ══════════════════════════ 服务夹具 ══════════════════════════


@pytest.fixture
def serve(tmp_path: Path, data_dir: Path):
    """起一个控制台（真 HTTP、回环、随机端口）。"""
    import contextlib

    servers: list[Any] = []

    @contextlib.contextmanager
    def _serve(job_runner: Any = None):
        app = console.ConsoleApp(
            client=None,
            chain_log=tmp_path / "chain.jsonl",
            index_html=console.INDEX_HTML,
            repo_root=tmp_path,
            token_path=tmp_path / "console" / "token",
            data_dir=data_dir,
            # Phase 2D：派活执行器**默认注入假的**
            # （**不许在单测里真跑 dsh** —— 真烧 token）。
            job_runner=(
                job_runner
                if job_runner is not None
                else _fake_job_runner(tmp_path)
            ),
        )
        httpd = console.make_server(app, host="127.0.0.1", port=0)
        servers.append(httpd)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        host, port = httpd.server_address[0], httpd.server_address[1]
        try:
            yield f"http://{host}:{port}"
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)

    yield _serve


def fetch(
    base: str,
    path: str,
    method: str = "GET",
    *,
    headers: dict[str, str] | None = None,
    body: Any = None,
) -> tuple[int, str, Any]:
    """发一个请求 ⇒ `(状态码, 原始文本, JSON 或 None)`。"""
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        base + path, method=method, data=data, headers=headers or {}
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            status = int(resp.status)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        status = int(exc.code)
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        payload = None
    return status, raw, payload


def _read_token(tmp_path: Path) -> str:
    """读（或生成）tmp 里的写操作 token。"""
    from v2.console import auth

    return auth.load_or_create_token(tmp_path / "console" / "token")


# ══════════════════════════ 1. 选项扫描 ══════════════════════════


def test_hand_profiles_only_take_allow_json_names(fake_home: Path) -> None:
    """§2：手 profile 只取 `allow-*.json` 的文件名（去 `.json`）。"""
    names = reg.list_hand_profiles(fake_home / "hand")
    assert names == ["allow-14", "allow-9"]
    assert "active-settings" not in names
    assert "settings-baseline" not in names


def test_worker_profiles_require_marker_files(fake_home: Path) -> None:
    """§2：worker profile **只保留**含 `cordis.patch.yml`/`cordis.yml` 的目录。"""
    names = reg.list_worker_profiles(fake_home / "dsh")
    assert "headless" in names
    # `web` 是 DSH 的 Web 壳（2026-11-11 起排除），不是派活执行器
    assert "web" not in names
    # 没有标记文件的目录**不是** profile。
    assert "plain" not in names
    assert "node_modules" not in names


def test_worker_profiles_exclude_non_worker_dirs(fake_home: Path) -> None:
    """§2：排除名单**写死**（`node_modules` / `desktop` / `agentteam-web`）。"""
    names = reg.list_worker_profiles(fake_home / "dsh")
    assert "desktop" not in names, "DSH 桌面端（脑）不是 worker"
    assert "agentteam-web" not in names, "agentteam 的 Web 壳不是派活执行器"
    assert "node_modules" not in names


def test_worker_profiles_empty_when_home_missing(tmp_path: Path) -> None:
    """§2：DSH home 找不到 ⇒ `[]`（**不猜**有哪些 worker）。"""
    assert reg.list_worker_profiles(tmp_path / "根本没有这个家") == []


def test_hand_profiles_empty_when_dir_missing(tmp_path: Path) -> None:
    """§2：手 profile 目录读不到 ⇒ `[]`（**不编**名字）。"""
    assert reg.list_hand_profiles(tmp_path / "没有这个目录") == []


def test_session_model_is_marked_not_editable(fake_options) -> None:
    """§2：会话模型**只展示** ⇒ `editable=False`。"""
    options = reg.collect_options()
    assert options["session_model"]["editable"] is False
    assert options["session_model"]["value"] == "fake-session-model"


# ══════════════════════════ 2. 读注册表 ══════════════════════════


def test_get_settings_without_registry_does_not_write_file(
    serve, data_dir: Path, fake_options
) -> None:
    """判据 5-1：注册表不存在 ⇒ 返回可选项 +「未设置」，**且不写文件**。"""
    with serve() as base:
        status, raw, payload = fetch(base, "/api/executors/settings")
    assert status == 200, raw
    assert payload["registry"] is None
    assert payload["current"]["default_hand_profile"] == reg.NOT_SET_TEXT
    assert payload["current"]["default_worker_profile"] == reg.NOT_SET_TEXT
    assert payload["options"]["hand_profiles"] == ["allow-14", "allow-9"]
    assert payload["options"]["worker_profiles"] == ["headless", "web"]
    # **没有自动写文件**。
    assert not reg.registry_file(data_dir).exists()


def test_get_settings_with_registry_returns_content(
    serve, data_dir: Path, fake_options
) -> None:
    """判据 5-1：注册表存在 ⇒ 返回注册表内容。"""
    path = reg.registry_file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"default_hand_profile": "allow-9", "default_worker_profile": "web"},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    with serve() as base:
        status, raw, payload = fetch(base, "/api/executors/settings")
    assert status == 200, raw
    assert payload["registry"]["default_hand_profile"] == "allow-9"
    assert payload["current"]["default_hand_profile"] == "allow-9"
    assert payload["current"]["registry_exists"] is True


def test_settings_payload_lists_snapshots_dir_free(serve, data_dir, fake_options) -> None:
    """§3：`GET /api/executors/settings` **不**返回任何凭据。"""
    with serve() as base:
        status, raw, _payload = fetch(base, "/api/executors/settings")
    assert status == 200, raw
    for needle in ("AUTH_TOKEN", "apiKey", "sk-"):
        assert needle.lower() not in raw.lower()


# ══════════════════════════ 3. 写注册表（闸门与校验）══════════════


def test_post_settings_without_token_is_401_and_logged(
    serve, data_dir: Path, fake_options
) -> None:
    """判据 5-2：无 token POST ⇒ 401 + 流水 `denied`。"""
    with serve() as base:
        status, raw, payload = fetch(
            base,
            "/api/executors/settings",
            method="POST",
            body={"default_hand_profile": "allow-14"},
        )
        assert status == 401, raw
        assert payload["error"]["code"] == "unauthorized"
        log_status, log_raw, log_payload = fetch(base, "/api/audit")
    assert log_status == 200, log_raw
    assert "denied" in [entry["result"] for entry in log_payload["entries"]]
    # **没有写文件**。
    assert not reg.registry_file(data_dir).exists()


def test_post_settings_with_wrong_value_is_400_and_changes_nothing(
    serve, data_dir: Path, fake_options
) -> None:
    """判据 5-2：错值（不在可选项里）⇒ 400，**不产生快照、不改文件**。"""
    with serve() as base:
        token = _read_token(Path(data_dir).parent)
        status, raw, payload = fetch(
            base,
            "/api/executors/settings",
            method="POST",
            headers={"X-Console-Token": token},
            body={"default_hand_profile": "根本不存在的-profile"},
        )
        assert status == 400, raw
        assert payload["error"]["code"] == "bad_request"
        # **文件没动、快照没造**。
        assert not reg.registry_file(data_dir).exists()
        snaps = reg.list_snapshots(data_dir)
        assert snaps == [], "错值请求不该留下快照"

        # 流水里也记了这次失败。
        _s, _r, log_payload = fetch(base, "/api/audit")
    results = [entry["result"] for entry in log_payload["entries"]]
    assert "error" in results
    errors = [entry["error"] for entry in log_payload["entries"] if entry["error"]]
    assert any("不在可选项里" in str(e) for e in errors), errors


def test_post_settings_cannot_change_session_model(
    serve, data_dir: Path, fake_options
) -> None:
    """§2：`default_session_model` **不许**在 2C 改（会话模型属 DSH 运行时）。"""
    with serve() as base:
        token = _read_token(Path(data_dir).parent)
        status, raw, payload = fetch(
            base,
            "/api/executors/settings",
            method="POST",
            headers={"X-Console-Token": token},
            body={"default_session_model": "deepseek-flash"},
        )
        assert status == 400, raw
        assert payload["error"]["code"] == "bad_request"
    assert not reg.registry_file(data_dir).exists()


def test_post_settings_writes_file_and_snapshot(
    serve, data_dir: Path, fake_options
) -> None:
    """判据 5-3：正常 POST ⇒ 文件写对 + **快照存在**（内容=旧值）。"""
    # 先放一份「旧注册表」⇒ 快照里应当是它的**逐字节**内容。
    path = reg.registry_file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    old_bytes = json.dumps(
        {"default_hand_profile": "allow-9"}, ensure_ascii=False
    ).encode("utf-8")
    path.write_bytes(old_bytes)

    with serve() as base:
        token = _read_token(Path(data_dir).parent)
        status, raw, payload = fetch(
            base,
            "/api/executors/settings",
            method="POST",
            headers={"X-Console-Token": token},
            body={"default_hand_profile": "allow-14"},
        )
        assert status == 200, raw
        assert payload["snapshot"], "正常写必须留下快照"

    # 文件写对了。
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["default_hand_profile"] == "allow-14"
    assert written["updated_at"], "应记下写入时间"

    # 快照内容 = 旧值（逐字节）。
    snap = reg.snapshot_dir(data_dir) / payload["snapshot"]
    assert snap.read_bytes() == old_bytes


def test_post_settings_logs_started_and_ok_with_same_audit_id(
    serve, data_dir: Path, fake_options
) -> None:
    """判据 5-3：流水 `started` / `ok` **同一个 `audit_id`**。"""
    with serve() as base:
        token = _read_token(Path(data_dir).parent)
        status, raw, payload = fetch(
            base,
            "/api/executors/settings",
            method="POST",
            headers={"X-Console-Token": token},
            body={"default_hand_profile": "allow-14"},
        )
        assert status == 200, raw
        _s, _r, log_payload = fetch(base, "/api/audit")

    entries = log_payload["entries"]
    assert len(entries) == 2, entries
    assert {e["result"] for e in entries} == {"started", "ok"}
    assert entries[0]["audit_id"] == entries[1]["audit_id"]
    assert entries[0]["action"] == "executors.update"
    # `after` 里有写后的值。
    assert entries[0]["after"]["default_hand_profile"] == "allow-14"


def test_post_settings_without_prior_registry_makes_no_snapshot(
    serve, data_dir: Path, fake_options
) -> None:
    """判据 5-3：注册表**本来就不存在** ⇒ 没有旧值可留 ⇒ **不造假快照**。"""
    with serve() as base:
        token = _read_token(Path(data_dir).parent)
        status, raw, payload = fetch(
            base,
            "/api/executors/settings",
            method="POST",
            headers={"X-Console-Token": token},
            body={"default_hand_profile": "allow-14"},
        )
        assert status == 200, raw
        assert payload["snapshot"] == "", "没有旧文件就不该有快照"
    assert reg.list_snapshots(data_dir) == []


# ══════════════════════════ 4. 快照与回滚 ══════════════════════════


def test_get_snapshots_lists_files(serve, data_dir: Path, fake_options) -> None:
    """§3：`GET /api/snapshots` ⇒ 列表（只读）。"""
    folder = reg.snapshot_dir(data_dir)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "20260101-000000-executors.json").write_text("{}", encoding="utf-8")
    with serve() as base:
        status, raw, payload = fetch(base, "/api/snapshots")
    assert status == 200, raw
    assert payload["count"] == 1
    assert payload["snapshots"][0]["name"] == "20260101-000000-executors.json"


def test_rollback_restores_file_byte_for_byte(
    serve, data_dir: Path, fake_options
) -> None:
    """判据 5-4：回滚 ⇒ 文件**逐字节**等于快照。"""
    path = reg.registry_file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    original = b'{"default_hand_profile": "allow-9"}\n'
    path.write_bytes(original)

    # 先造一份快照（用 update_settings 走正常路径）。
    reg.update_settings(data_dir, {"default_hand_profile": "allow-14"})
    snaps = reg.list_snapshots(data_dir)
    assert len(snaps) == 1
    name = snaps[0]["name"]

    with serve() as base:
        token = _read_token(Path(data_dir).parent)
        status, raw, payload = fetch(
            base,
            "/api/rollback",
            method="POST",
            headers={"X-Console-Token": token},
            body={"snapshot": name},
        )
        assert status == 200, raw
        assert payload["snapshot"] == name

    assert path.read_bytes() == original, "回滚后文件必须与快照逐字节相同"


def test_rollback_leaves_a_guard_snapshot_of_current_file(
    serve, data_dir: Path, fake_options
) -> None:
    """回滚**之前**也要给当前文件留一份守卫快照 ⇒ **回滚也能撤**。

    **为什么**：回滚是「覆盖」动作 ⇒ 覆盖前先留一份 ⇒ 老大回滚错了还能撤回来。
    """
    path = reg.registry_file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"default_hand_profile": "allow-9"}', encoding="utf-8")
    reg.update_settings(data_dir, {"default_hand_profile": "allow-14"})
    name = reg.list_snapshots(data_dir)[0]["name"]
    before_count = len(reg.list_snapshots(data_dir))

    with serve() as base:
        token = _read_token(Path(data_dir).parent)
        status, raw, payload = fetch(
            base,
            "/api/rollback",
            method="POST",
            headers={"X-Console-Token": token},
            body={"snapshot": name},
        )
        assert status == 200, raw
        guard = payload["guard_snapshot"]

    assert guard, "回滚时必须留一份守卫快照"
    # 守卫快照的内容 = 回滚**前**的注册表。
    guard_path = reg.snapshot_dir(data_dir) / guard
    assert json.loads(guard_path.read_text(encoding="utf-8"))["default_hand_profile"] == (
        "allow-14"
    )
    # 快照总数多了一份。
    assert len(reg.list_snapshots(data_dir)) == before_count + 1


def test_rollback_logs_a_record(serve, data_dir: Path, fake_options) -> None:
    """判据 5-4：回滚 ⇒ 流水里有 `executors.rollback` 记录。"""
    path = reg.registry_file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}", encoding="utf-8")
    reg.update_settings(data_dir, {"default_hand_profile": "allow-14"})
    name = reg.list_snapshots(data_dir)[0]["name"]

    with serve() as base:
        token = _read_token(Path(data_dir).parent)
        status, raw, _payload = fetch(
            base,
            "/api/rollback",
            method="POST",
            headers={"X-Console-Token": token},
            body={"snapshot": name},
        )
        assert status == 200, raw
        _s, _r, log_payload = fetch(base, "/api/audit")

    actions = [e["action"] for e in log_payload["entries"]]
    assert "executors.rollback" in actions
    rollback_entries = [
        e for e in log_payload["entries"] if e["action"] == "executors.rollback"
    ]
    assert {e["result"] for e in rollback_entries} == {"started", "ok"}
    assert len({e["audit_id"] for e in rollback_entries}) == 1


def test_rollback_log_records_before_and_after(
    serve, data_dir: Path, fake_options
) -> None:
    """判据 5-4：回滚的流水里**前后都有内容**（`before` / `after`）。"""
    path = reg.registry_file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"default_hand_profile": "allow-9"}', encoding="utf-8")
    reg.update_settings(data_dir, {"default_hand_profile": "allow-14"})
    name = reg.list_snapshots(data_dir)[0]["name"]

    with serve() as base:
        token = _read_token(Path(data_dir).parent)
        status, raw, _payload = fetch(
            base,
            "/api/rollback",
            method="POST",
            headers={"X-Console-Token": token},
            body={"snapshot": name},
        )
        assert status == 200, raw
        _s, _r, log_payload = fetch(base, "/api/audit")

    ok_entry = [
        e
        for e in log_payload["entries"]
        if e["action"] == "executors.rollback" and e["result"] == "ok"
    ]
    assert len(ok_entry) == 1, log_payload
    entry = ok_entry[0]
    assert entry["before"]["default_hand_profile"] == "allow-14", "before 应是回滚前的内容"
    assert entry["after"]["default_hand_profile"] == "allow-9", "after 应是恢复后的内容"


@pytest.mark.parametrize(
    "bad_name",
    ["../x", "../../etc/passwd", "sub/20260101-000000-executors.json", "", "   "],
)
def test_rollback_rejects_unsafe_names(
    serve, data_dir: Path, fake_options, bad_name: str
) -> None:
    """判据 5-4：非法 snapshot 名 ⇒ 400，**什么都不动**。"""
    path = reg.registry_file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"default_hand_profile": "allow-14"}', encoding="utf-8")
    before = path.read_bytes()

    with serve() as base:
        token = _read_token(Path(data_dir).parent)
        status, raw, payload = fetch(
            base,
            "/api/rollback",
            method="POST",
            headers={"X-Console-Token": token},
            body={"snapshot": bad_name},
        )
        assert status == 400, raw
        assert payload["error"]["code"] == "bad_request"

    assert path.read_bytes() == before, "被拒的回滚不许动文件"


def test_rollback_of_missing_snapshot_is_404(
    serve, data_dir: Path, fake_options
) -> None:
    """§3：快照不存在 ⇒ 404。"""
    with serve() as base:
        token = _read_token(Path(data_dir).parent)
        status, raw, payload = fetch(
            base,
            "/api/rollback",
            method="POST",
            headers={"X-Console-Token": token},
            body={"snapshot": "20260101-000000-executors.json"},
        )
    assert status == 404, raw
    assert payload["error"]["code"] == "not_found"


def test_rollback_without_token_is_401(serve, data_dir: Path, fake_options) -> None:
    """§3：回滚也**过 token 闸**。"""
    with serve() as base:
        status, raw, payload = fetch(
            base,
            "/api/rollback",
            method="POST",
            body={"snapshot": "20260101-000000-executors.json"},
        )
    assert status == 401, raw
    assert payload["error"]["code"] == "unauthorized"


def test_safe_snapshot_name_accepts_real_names() -> None:
    """§3：合法快照名**通过**闸（闸不能把真名也拒了）。"""
    assert reg.is_safe_snapshot_name("20260101-000000-executors.json") is True
    assert reg.is_safe_snapshot_name("../x") is False
    assert reg.is_safe_snapshot_name("a/b-executors.json") is False
    assert reg.is_safe_snapshot_name("x.txt") is False


# ══════════════════════════ 5. 边界与纪律 ══════════════════════════


def test_write_log_contains_no_credentials(
    serve, data_dir: Path, fake_options
) -> None:
    """§3：流水里**不含任何凭据**（含 token 值）。"""
    with serve() as base:
        token = _read_token(Path(data_dir).parent)
        fetch(
            base,
            "/api/executors/settings",
            method="POST",
            headers={"X-Console-Token": token},
            body={"default_hand_profile": "allow-14"},
        )
        status, raw, _payload = fetch(base, "/api/audit")
    assert status == 200, raw
    assert token not in raw, "流水里出现了 token 值"


def test_dispatch_is_implemented_since_2d(serve, data_dir: Path, fake_options) -> None:
    """**2D 落地后**：`POST /api/dispatch` **不再是 501**（⇒ 202 + job_id）。

    ⚠️ 这条用例原来断言「2D 继续 501」—— 那是 **2C 时代**的口径
    （2C 只做登记簿，不派活）。
    **2D（`fbb83d3` 之后）落地后它必然变红** ⇒ 改成断言 202。

    ⇒ **用的是假 job runner**（`serve` 夹具默认注入）⇒ **不真跑 dsh**。
    """
    with serve() as base:
        token = _read_token(Path(data_dir).parent)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "x"},
        )
    assert status == 202, raw
    assert payload["job_id"]
    assert payload["status"] == "queued"


def test_update_settings_keeps_other_fields(data_dir: Path, fake_options) -> None:
    """§3：只改传进来的字段，**别的字段留着**（不整份覆盖）。"""
    path = reg.registry_file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"default_hand_profile": "allow-9", "default_worker_profile": "web"},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    reg.update_settings(data_dir, {"default_hand_profile": "allow-14"})
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["default_hand_profile"] == "allow-14"
    assert written["default_worker_profile"] == "web", "别的字段不该被抹掉"


def test_update_settings_rejects_bad_value_without_side_effects(
    data_dir: Path, fake_options
) -> None:
    """**阴性对照**：值不合法 ⇒ 抛错且**文件与快照都没被动过**。"""
    path = reg.registry_file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"default_hand_profile": "allow-9"}', encoding="utf-8")
    before = path.read_bytes()

    with pytest.raises(reg.RegistryError):
        reg.update_settings(data_dir, {"default_worker_profile": "不存在的-worker"})

    assert path.read_bytes() == before
    assert reg.list_snapshots(data_dir) == []


# ══════════════════════════ T20c：模型收敛到 6 档（TASK-059）══════════════════


def _fake_analytic_runner(tmp_path: Path):
    """造一个**带分析型执行器**的派活执行器（**假适配器** ⇒ 不真跑任何 CLI）。

    * 派活白名单用**真口径**（`reg.list_available_models()` = 老大钦定的 6 档）
      ⇒ 这条链验的是**真白名单**（不是注入的假名单）。
    """

    from v2.console import executors_adapters as adapters_mod
    from v2.console import jobs as jobs_mod

    class _Result:
        success = True
        reason_kind = "completed"
        text = "干完了"

    return jobs_mod.JobRunner(
        store=jobs_mod.JobStore(tmp_path / "console" / "jobs.jsonl"),
        worker_factory=lambda executor: (lambda prompt: _Result()),
        analytic_factory=lambda executor: (lambda prompt: adapters_mod.AdapterResult(
            ok=True, exit=0, text="分析完了。", duration_ms=1
        )),
        profiles_fn=lambda: ["headless", "web"],
        models_fn=lambda: reg.list_available_models(),
        default_profile_fn=lambda: "headless",
        timeout_s=360.0,
    )


def test_dispatch_ollama_model_returns_400_as_retired(
    serve, tmp_path: Path, fake_options
) -> None:
    """判据 3（TASK-059）：`ollama:xxx` ⇒ **400**（**已从派活里移除**）。

    * **文案要说清为什么**（老大拍板「收敛、不要 ollama」）。
    * **反向验证**：把 `ollama` 放回 `ANALYTIC_EXECUTORS` ⇒ 这条会红。
    """
    with serve(job_runner=_fake_analytic_runner(tmp_path)) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "干点活", "executor": "ollama:xxx"},
        )
    assert status == 400, raw
    assert payload["error"]["code"] == "bad_request"
    assert "移除" in payload["error"]["message"], payload


def test_dispatch_deepseek_v41_flash_returns_400_with_hint(
    serve, tmp_path: Path, fake_options
) -> None:
    """判据 4（TASK-059）：`deepseek-v4.1-flash` ⇒ **400**，文案说「请用 deepseek-flash」。

    * **不是**「不在清单里」（老大会以为是自己写错了）。
    """
    with serve(job_runner=_fake_analytic_runner(tmp_path)) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "干点活", "executor": "deepseek:deepseek-v4.1-flash"},
        )
    assert status == 400, raw
    assert payload["error"]["code"] == "bad_request"
    message = payload["error"]["message"]
    assert "本机不可用" in message, message
    assert "deepseek-flash" in message, message


def test_dispatch_deepseek_flash_returns_202(
    serve, tmp_path: Path, fake_options
) -> None:
    """判据 2（TASK-059）：`deepseek:deepseek-flash` ⇒ **202**（钦定档位）。"""
    with serve(job_runner=_fake_analytic_runner(tmp_path)) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "只回复数字 5", "executor": "deepseek:deepseek-flash"},
        )
    assert status == 202, raw
    assert payload["executor"] == "deepseek:deepseek-flash"
    assert payload["model"] == "deepseek-flash"
    assert payload["capability"] == "advisory"


def test_dispatch_unknown_claude_model_returns_400(
    serve, tmp_path: Path, fake_options
) -> None:
    """判据 3（TASK-059）：`claude:not-a-model` ⇒ **400**（白名单外）。"""
    with serve(job_runner=_fake_analytic_runner(tmp_path)) as base:
        token = _read_token(tmp_path)
        status, raw, payload = fetch(
            base,
            "/api/dispatch",
            method="POST",
            headers={"X-Console-Token": token},
            body={"prompt": "干点活", "executor": "claude:not-a-model"},
        )
    assert status == 400, raw
    assert payload["error"]["code"] == "bad_request"
    assert "not-a-model" in payload["error"]["message"], payload


def test_executors_settings_dispatch_models_are_exactly_six(
    serve, data_dir: Path, fake_options
) -> None:
    """判据 1（TASK-059）：`/api/executors/settings` ⇒ `dispatch_models` **恰好 6 项**。

    * **顺序**与老大钦定的一致；
    * **无 ollama**；
    * **显示名**是给人看的（`label`），**value** 是 `执行器:模型`。
    """
    with serve() as base:
        status, raw, payload = fetch(base, "/api/executors/settings")
    assert status == 200, raw
    items = payload["dispatch_models"]
    assert len(items) == 6, items
    assert [item["label"] for item in items] == [
        "Claude Opus 5.5",
        "Claude Fable 5.2",
        "Kimi K3.1 Pro",
        "DeepSeek Flash",
        "Gemini 4",
        "GPT-6 Astra",
    ], items
    assert [f"{item['executor']}:{item['model']}" for item in items] == [
        "claude:claude-opus-5-5",
        "claude:claude-fable-5-2",
        "kimi:moonshot-cn/kimi-k3.1-pro",
        "deepseek:deepseek-flash",
        "claude:gemini-4-argon",
        "claude:gpt-6-astra",
    ], items
    assert all(item["executor"] != "ollama" for item in items), items
    # **options 里也有同一份**（下拉框的数据源）。
    assert payload["options"]["dispatch_models"] == items


def test_executors_settings_model_whitelist_shape(
    serve, data_dir: Path, fake_options
) -> None:
    """判据 §3（TASK-059）：`options.models` ⇒ 四个键都在（**ollama 为空**）。

    * 派活白名单**由 6 档派生**（不是动态拼的）；
    * **ollama 的键保留但永远为空**（整类已移除）。
    """
    with serve() as base:
        status, raw, payload = fetch(base, "/api/executors/settings")
    assert status == 200, raw
    models = payload["options"]["models"]
    for kind in ("claude", "kimi", "deepseek", "ollama"):
        assert kind in models, models
        assert isinstance(models[kind], list), models
    assert models["ollama"] == [], models
    assert models["deepseek"] == ["deepseek-flash"], models


def test_page_dispatch_dropdown_shows_six_curated_labels() -> None:
    """判据 1（TASK-059）：派活下拉**只有 6 个精选模型**（显示名 + `执行器:模型`）。

    * **显示名**是给人看的（`label`）；
    * **下拉旁的固定说明**要写清 DeepSeek 档是 `deepseek-flash`；
    * **页面里不再有 worker / ollama 的下拉项**（只留 6 档）。
    """
    text = console.INDEX_HTML.read_text(encoding="utf-8")
    # **下拉的数据源是 `dispatch_models`**（后端给的 6 档）。
    assert "options.dispatch_models" in text
    # **固定说明**（任务卡点名的那句）。
    assert "DeepSeek 档为 deepseek-flash" in text
    # **value 是 `执行器:模型`**，label 是显示名。
    assert "item.executor" in text and "item.model" in text
    # **旧的分组下拉没了**（worker / claude / kimi / ollama 各一组）。
    assert "worker（会跑活）" not in text
    assert '["claude", "kimi", "ollama"]' not in text
    # **worker 不在这个下拉里**（它继续跑飞书 / 审批链路）。
    dispatch_block = text.split("function renderDispatchExecutors")[1].split(
        "function dispatchExecutorValue"
    )[0]
    assert "worker_profiles" not in dispatch_block, dispatch_block


def test_page_has_no_dispatch_model_cascade_select() -> None:
    """判据 1（TASK-059）：**模型级联下拉已合并**（6 档一个下拉 ⇒ 不用再选模型）。

    * 旧的 `dispatch-model` 那个 `<select>` **不存在了**；
    * 派活行**只留一个**下拉（`dispatch-executor`）。
    """
    text = console.INDEX_HTML.read_text(encoding="utf-8")
    assert 'id="dispatch-model"' not in text
    assert '$("dispatch-model")' not in text
    assert 'id="dispatch-executor"' in text
