"""TASK-074：Engagement 数据分级成为派单权威（真起 ConsoleApp 本地服务器）。

口径：
* Engagement 的 ``data_level``（``v2.fde.store.load_engagement``）是唯一权威；
* 任务/请求体等级只能更严，不能降级；
* ``/api/dispatch`` 与 ``/api/tasks/{id}/orca`` 都过同一 ``cloud_dispatch_blocker``；
* L2/L3/未知/读不到 Engagement ⇒ 403 ``data_level_blocked``，L1 才放行；
* 无 engagement_id 的旧内部任务保持原兼容行为。

不真派云模型：dispatch 用假 runner（只记 submit 调用），orca 用 monkeypatch 的 spy。
"""
from __future__ import annotations

import contextlib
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

from v2.console import server as console  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.fde.models import Engagement  # noqa: E402


# ══════════════════════════ 假对象 ══════════════════════════


class _FakeM1:
    """假 M1 客户端（派单路径不会用到，给个空壳即可）。"""

    def list_runs(self, *, limit: int = 50) -> None:
        return None


class _SpyRunner:
    """假派活执行器：只记录 submit 调用，**不真跑任何模型**。"""

    def __init__(self) -> None:
        self.submitted: list[dict[str, Any]] = []

    def submit(self, prompt: str, executor: Any = None, **kwargs: Any) -> dict[str, Any]:
        self.submitted.append({"prompt": prompt, "executor": executor, **kwargs})
        return {
            "job_id": f"job-{len(self.submitted)}",
            "status": "queued",
            "executor": executor or "worker:headless",
            "position": 0,
        }

    def list(self, limit: int = 100) -> list[dict[str, Any]]:
        return []


# ══════════════════════════ 夹具 ══════════════════════════


@pytest.fixture
def env(tmp_path: Path):
    """起控制台（真 HTTP，回环随机端口）⇒ 返回 (base, headers, runner, data_dir)。"""
    data_dir = tmp_path / "var"
    chain = tmp_path / "chain.jsonl"
    chain.write_text("", encoding="utf-8")
    runner = _SpyRunner()
    token_path = tmp_path / "console" / "token"
    app = console.ConsoleApp(
        client=_FakeM1(),
        chain_log=chain,
        index_html=console.INDEX_HTML,
        repo_root=tmp_path,
        token_path=token_path,
        data_dir=data_dir,
        job_runner=runner,
    )
    httpd = console.make_server(app, host="127.0.0.1", port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    from v2.console import auth

    token = auth.load_or_create_token(token_path)
    headers = {"X-Console-Token": token, "Content-Type": "application/json"}
    base = f"http://{httpd.server_address[0]}:{httpd.server_address[1]}"
    try:
        yield base, headers, runner, data_dir
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def _fetch(base: str, path: str, method: str = "GET", *, headers=None, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, method=method, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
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


def _seed_engagement(data_dir: Path, eid: str, level: str) -> None:
    """直接落盘一个 Engagement（权威等级来源）。"""
    fde_store.save_engagement(
        data_dir,
        Engagement(tenant_id="t1", engagement_id=eid, customer="客户甲",
                   title=f"项目 {eid}", data_level=level),
    )


def _create_task(base: str, headers: dict, **fields: Any) -> str:
    status, raw, created = _fetch(
        base, "/api/tasks", "POST", headers=headers, body={"title": "数据分级任务", **fields}
    )
    assert status == 201, raw
    return created["task"]["id"]


def _dispatch(base: str, headers: dict, **body: Any):
    return _fetch(base, "/api/dispatch", "POST", headers=headers,
                  body={"prompt": "处理客户数据", **body})


def _assert_blocked(status: int, raw: str, payload: Any, code: str = "data_level_blocked") -> None:
    assert status == 403, raw
    assert payload["error"]["code"] == code, raw


def _task_run_id(base: str, headers: dict, task_id: str) -> str:
    status, raw, payload = _fetch(base, f"/api/tasks/{task_id}", headers=headers)
    assert status == 200, raw
    return str(payload.get("run_id") or "")


# ══════════════════════════ a. Engagement L3 压任务 L1 ══════════════════════════


@pytest.mark.parametrize("body_level", [None, "L1", "L2", " l1 "])
def test_a_engagement_l3_blocks_task_claiming_l1(env, body_level) -> None:
    base, headers, runner, data_dir = env
    _seed_engagement(data_dir, "e1", "L3")
    task_id = _create_task(base, headers, engagement_id="e1", data_level="L1")
    extra = {} if body_level is None else {"data_level": body_level}
    status, raw, payload = _dispatch(base, headers, task_id=task_id, **extra)
    _assert_blocked(status, raw, payload)
    assert runner.submitted == []
    assert _task_run_id(base, headers, task_id) == ""


# ══════════════════════════ b. 任务 L2 + Engagement L3 ══════════════════════════


@pytest.mark.parametrize("body_level", ["L1", "L3"])
def test_b_task_l2_engagement_l3_always_blocked(env, body_level) -> None:
    base, headers, runner, data_dir = env
    _seed_engagement(data_dir, "e1", "L3")
    task_id = _create_task(base, headers, engagement_id="e1", data_level="L2")
    status, raw, payload = _dispatch(base, headers, task_id=task_id, data_level=body_level)
    _assert_blocked(status, raw, payload)
    assert runner.submitted == []


# ══════════════════════════ c. Engagement L1 ══════════════════════════


def test_c_engagement_l1_task_l1_passes_gate(env) -> None:
    base, headers, runner, data_dir = env
    _seed_engagement(data_dir, "e1", "L1")
    task_id = _create_task(base, headers, engagement_id="e1", data_level="L1")
    status, raw, payload = _dispatch(base, headers, task_id=task_id)
    assert status == 202, raw
    assert len(runner.submitted) == 1
    assert runner.submitted[0]["fields"]["task_id"] == task_id
    # TASK-079：job 自身保留 Engagement 绑定（执行前据此复核权威密级）
    assert runner.submitted[0]["fields"]["engagement_id"] == "e1"


@pytest.mark.parametrize("task_level", ["L2", "L3"])
def test_c_engagement_l1_task_stricter_is_blocked(env, task_level) -> None:
    base, headers, runner, data_dir = env
    _seed_engagement(data_dir, "e1", "L1")
    task_id = _create_task(base, headers, engagement_id="e1", data_level=task_level)
    status, raw, payload = _dispatch(base, headers, task_id=task_id)
    _assert_blocked(status, raw, payload)
    assert task_level in payload["error"]["message"], raw
    assert runner.submitted == []


def test_c_body_l3_tightens_l1_engagement(env) -> None:
    """请求体写 L3 只能让 L1 Engagement 任务更严。"""
    base, headers, runner, data_dir = env
    _seed_engagement(data_dir, "e1", "L1")
    task_id = _create_task(base, headers, engagement_id="e1", data_level="L1")
    status, raw, payload = _dispatch(base, headers, task_id=task_id, data_level="L3")
    _assert_blocked(status, raw, payload)
    assert runner.submitted == []


# ══════════════════════════ d. 不能换项目降级 ══════════════════════════


def test_d_body_cannot_switch_engagement_to_downgrade(env) -> None:
    base, headers, runner, data_dir = env
    _seed_engagement(data_dir, "e1", "L3")
    _seed_engagement(data_dir, "e2", "L1")
    task_id = _create_task(base, headers, engagement_id="e1", data_level="L1")
    status, raw, payload = _dispatch(
        base, headers, task_id=task_id, engagement_id="e2", data_level="L1"
    )
    assert status == 403, raw
    assert payload["error"]["code"] in ("engagement_mismatch", "data_level_blocked"), raw
    assert runner.submitted == []
    assert _task_run_id(base, headers, task_id) == ""


# ══════════════════════════ e. Engagement 不存在 / 非法 ⇒ fail-closed ══════════════════════════


def test_e_missing_engagement_fails_closed(env) -> None:
    base, headers, runner, data_dir = env
    task_id = _create_task(base, headers, engagement_id="ghost", data_level="L1")
    status, raw, payload = _dispatch(base, headers, task_id=task_id)
    _assert_blocked(status, raw, payload)
    assert runner.submitted == []


@pytest.mark.parametrize("eid", ["ghost", "../e1", "..\\e1", "a/b"])
def test_e_unbound_body_engagement_missing_or_traversal_fails_closed(env, eid) -> None:
    base, headers, runner, data_dir = env
    _seed_engagement(data_dir, "e1", "L1")
    status, raw, payload = _dispatch(base, headers, engagement_id=eid, data_level="L1")
    _assert_blocked(status, raw, payload)
    assert runner.submitted == []


def test_e_unbound_body_engagement_uses_authority(env) -> None:
    """无绑定任务时 engagement_id 取请求体，但等级仍以 Engagement 为准。"""
    base, headers, runner, data_dir = env
    _seed_engagement(data_dir, "e3", "L3")
    status, raw, payload = _dispatch(base, headers, engagement_id="e3", data_level="L1")
    _assert_blocked(status, raw, payload)
    _seed_engagement(data_dir, "e4", "L1")
    status, raw, payload = _dispatch(base, headers, engagement_id="e4")
    assert status == 202, raw
    assert len(runner.submitted) == 1
    assert runner.submitted[0]["fields"]["engagement_id"] == "e4"   # TASK-079：请求体绑定也带进 job


# ══════════════════════════ f. Orca 派单同闸 ══════════════════════════


@pytest.fixture
def orca_spy(monkeypatch):
    """替换 Orca 桥：记录 start_task 调用，不碰真 Orca CLI。"""
    from v2.console import orca as orca_bridge

    calls: list[str] = []

    def _fake_start(task_id: str, **kwargs: Any) -> dict[str, Any]:
        calls.append(task_id)
        return {"task_id": task_id, "workspace": {"id": "ws-fake"}}

    monkeypatch.setattr(orca_bridge, "start_task", _fake_start)
    monkeypatch.setattr(orca_bridge, "resolve_orca_cli", lambda explicit=None: "orca-fake")
    return calls


@pytest.mark.parametrize("seed_level", ["L3", "L2", None])
def test_f_orca_blocks_by_engagement_authority(env, orca_spy, seed_level) -> None:
    base, headers, runner, data_dir = env
    if seed_level is not None:
        _seed_engagement(data_dir, "e1", seed_level)
    task_id = _create_task(base, headers, engagement_id="e1", data_level="L1")
    status, raw, payload = _fetch(base, f"/api/tasks/{task_id}/orca", "POST",
                                  headers=headers, body={})
    _assert_blocked(status, raw, payload)
    assert orca_spy == []


def test_f_orca_allows_l1_engagement(env, orca_spy) -> None:
    base, headers, runner, data_dir = env
    _seed_engagement(data_dir, "e1", "L1")
    task_id = _create_task(base, headers, engagement_id="e1", data_level="L1")
    status, raw, payload = _fetch(base, f"/api/tasks/{task_id}/orca", "POST",
                                  headers=headers, body={})
    assert status == 202, raw
    assert orca_spy == [task_id]


def test_f_orca_legacy_task_keeps_orca_gate(env, orca_spy) -> None:
    """旧内部任务（无 engagement_id）：不走分级闸，仍保留原 orca gate。"""
    base, headers, runner, data_dir = env
    legacy = _create_task(base, headers)
    status, raw, payload = _fetch(base, f"/api/tasks/{legacy}/orca", "POST",
                                  headers=headers, body={})
    assert status == 202, raw
    assert orca_spy == [legacy]
    # 高风险未批准 ⇒ 原 orca gate 仍拦（409 approval_required）
    risky = _create_task(base, headers, risk="high")
    status, raw, payload = _fetch(base, f"/api/tasks/{risky}/orca", "POST",
                                  headers=headers, body={})
    assert status == 409, raw
    assert payload["error"]["code"] == "approval_required", raw
    assert orca_spy == [legacy]


# ══════════════════════════ g. 旧内部任务兼容 ══════════════════════════


def test_g_legacy_dispatch_without_engagement_still_allowed(env) -> None:
    base, headers, runner, data_dir = env
    task_id = _create_task(base, headers, data_level="L1")
    status, raw, payload = _dispatch(base, headers, task_id=task_id)
    assert status == 202, raw
    status, raw, payload = _dispatch(base, headers, data_level="L1")
    assert status == 202, raw
    assert len(runner.submitted) == 2
    # TASK-079：旧内部任务无 engagement_id ⇒ job 字段里也不凭空出现
    assert all("engagement_id" not in item["fields"] for item in runner.submitted)


def test_g_legacy_body_l2_still_blocked(env) -> None:
    """旧路径原行为：请求体自报 L2 照旧阻断（不放宽）。"""
    base, headers, runner, data_dir = env
    status, raw, payload = _dispatch(base, headers, data_level="L2")
    _assert_blocked(status, raw, payload)
    assert runner.submitted == []
