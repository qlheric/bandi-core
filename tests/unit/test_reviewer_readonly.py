"""TASK-072：评审只读权限与 candidate 移出自动路由 的测试。

## 用例清单

| # | 用例 | 对应契约 |
|---|------|---------|
| 1 | 自动 review 链只有 `agent:codex-cli`；candidate 仍 verified=False 且不在任何链 | A.1 / A.3 |
| 2 | jobs：`kind=review` ⇒ factory 收到 `readonly=True`；`kind=code` ⇒ False；旧两参 factory 仍可用 | B.4 / B.5 |
| 3 | `ConsoleApp._make_agent_job_worker(readonly=…)` 原样传给 `run_agent`；默认 False | B.6 |
| 4 | `_run_cli` 只读守卫：不写=ok；写了=readonly_violation；非只读写了=ok | C.9 |
| 5 | 只读 argv 显式性：readonly ⇒ `--sandbox read-only`；非只读 ⇒ `workspace-write` | C.9 |
| 6 | `workspace_source_identity` 对新增 / 修改 / 删除都改变摘要 | C.8 |

## 测试纪律

* **不真跑任何外部 CLI、不联网**：`subprocess.run` / `_command_for` / `run_agent` 全部 monkeypatch；
* 不打印任何 key / token。
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import agent_adapters  # noqa: E402
from v2.console import agenthub as agenthub_mod  # noqa: E402
from v2.console import jobs as jobs_mod  # noqa: E402
from v2.console import router as router_mod  # noqa: E402
from v2.console.executors_adapters import AdapterResult  # noqa: E402


# ══════════════════════════ 小工具 ══════════════════════════


def _wait_terminal(runner: Any, job_id: str, timeout_s: float = 5.0) -> dict[str, Any]:
    """轮询到 job 终态（后台线程跑完）。"""
    deadline = time.monotonic() + timeout_s
    latest: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        latest = runner.get(job_id)
        if latest and latest.get("status") in jobs_mod.TERMINAL_STATUSES:
            return latest
        time.sleep(0.02)
    raise AssertionError(f"job 没跑完：{latest}")


def _make_workspace(tmp_path: Path) -> Path:
    """造一个小工作区（含一个普通源文件 + 一个应被排除的缓存目录）。"""
    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
    (ws / "__pycache__").mkdir()
    (ws / "__pycache__" / "x.pyc").write_bytes(b"cache")
    return ws


# ══════════════════════════ 1. 自动 review 链 ══════════════════════════


def test_auto_review_route_is_codex_only_and_candidate_excluded() -> None:
    """自动 review 链只有 Codex；candidate（Antigravity）不在任何自动链，仍 verified=False。"""
    assert router_mod.chain_of("review") == ("agent:codex-cli",)
    assert "agent:antigravity" not in router_mod.chain_of("review")
    for route in router_mod.list_routes():
        assert "agent:antigravity" not in route["chain"], route
    # 走到链末不会回退到 candidate。
    assert router_mod.next_in_chain("review", "agent:codex-cli") == ""
    card = agenthub_mod.get_agent("antigravity")
    assert card is not None and card["verified"] is False
    # Codex 是已验证的（自动路由只给已验证者）。
    codex = agenthub_mod.get_agent("codex-cli")
    assert codex is not None and codex["verified"] is True


# ══════════════════════════ 2. jobs 传 readonly ══════════════════════════


def test_jobs_pass_readonly_true_for_review_and_false_for_code(tmp_path: Path) -> None:
    """`kind=review` ⇒ readonly=True；`kind=code` ⇒ readonly=False（经 `_run_one` 真实链路）。"""
    seen: list[tuple[str, Any]] = []

    def factory(agent_id: str, workspace: str | None = None, readonly: bool = False) -> Any:
        def worker(prompt: str) -> Any:
            seen.append((agent_id, readonly))
            return AdapterResult(ok=True, text="ok")
        return worker

    runner = jobs_mod.JobRunner(
        store=jobs_mod.JobStore(tmp_path / "console" / "jobs.jsonl"),
        agent_factory=factory,
        timeout_s=10.0,
    )
    review = runner.submit("审一下", kind="review")
    assert review["executor"] == "agent:codex-cli"
    assert _wait_terminal(runner, review["job_id"])["status"] == "ok"
    code = runner.submit("改一下", executor="agent:codex-cli", kind="code")
    assert _wait_terminal(runner, code["job_id"])["status"] == "ok"

    assert seen == [("codex-cli", True), ("codex-cli", False)], seen
    # 返回值是布尔真值，不是字符串之类的「看着像 True」。
    assert seen[0][1] is True and seen[1][1] is False


def test_jobs_make_worker_keeps_legacy_two_arg_factory(tmp_path: Path) -> None:
    """旧的（不接受 readonly 的）agent factory 照常能被调用（兼容）。"""
    calls: list[tuple[Any, ...]] = []

    def legacy(agent_id: str, workspace: str | None = None) -> Any:
        calls.append((agent_id, workspace))
        return lambda prompt: AdapterResult(ok=True, text="legacy")

    def one_arg(agent_id: str) -> Any:
        calls.append((agent_id,))
        return lambda prompt: AdapterResult(ok=True, text="one")

    runner = jobs_mod.JobRunner(
        store=jobs_mod.JobStore(tmp_path / "jobs.jsonl"), agent_factory=legacy
    )
    worker = runner._make_worker("agent:codex-cli", "W", kind="review")
    assert worker("x").ok is True
    # 位置参数两参的老调用形式也还在。
    runner._make_worker("agent:codex-cli", None)
    runner2 = jobs_mod.JobRunner(
        store=jobs_mod.JobStore(tmp_path / "jobs2.jsonl"), agent_factory=one_arg
    )
    runner2._make_worker("agent:codex-cli", None, kind="review")
    assert calls == [("codex-cli", "W"), ("codex-cli", None), ("codex-cli",)], calls


def test_jobs_make_worker_readonly_via_kwargs_factory(tmp_path: Path) -> None:
    """`**kwargs` 形状的 factory 也视为接受 readonly（与 `_takes_keyword` 口径一致）。"""
    got: list[dict[str, Any]] = []

    def factory(agent_id: str, **kwargs: Any) -> Any:
        got.append(dict(kwargs))
        return lambda prompt: None

    runner = jobs_mod.JobRunner(
        store=jobs_mod.JobStore(tmp_path / "jobs.jsonl"), agent_factory=factory
    )
    runner._make_worker("agent:codex-cli", kind="Review ")
    runner._make_worker("agent:codex-cli", kind="")
    assert got == [{"readonly": True}, {"readonly": False}], got


# ══════════════════════════ 3. server → run_agent ══════════════════════════


def test_console_app_agent_worker_forwards_readonly(monkeypatch, tmp_path: Path) -> None:
    """`_make_agent_job_worker(readonly=True)` ⇒ run_agent 收到 True；默认 ⇒ False。"""
    from v2.console import server as console

    captured: list[bool] = []

    def fake_run_agent(agent_id: str, prompt: str, **kwargs: Any) -> AdapterResult:
        captured.append(kwargs.get("readonly"))
        return AdapterResult(ok=True, text="fake")

    monkeypatch.setattr(console.agent_adapters_mod, "run_agent", fake_run_agent)
    app = console.ConsoleApp(
        repo_root=tmp_path,
        data_dir=tmp_path / "console",
        token_path=tmp_path / "console" / "token",
        job_runner=object(),  # 注入哨兵 ⇒ 不造真 runner、不起后台线程
    )
    app._make_agent_job_worker("codex-cli", readonly=True)("审一下")
    app._make_agent_job_worker("codex-cli")("默认")
    assert captured == [True, False], captured
    # 编排器没有只读模式 ⇒ readonly 请求 fail-closed。
    with pytest.raises(agent_adapters.AgentAdapterError):
        app._make_agent_job_worker("orchestrator", readonly=True)


# ══════════════════════════ 4. _run_cli 只读守卫 ══════════════════════════


def _fake_run_factory(writes: bool, seen: list[list[str]] | None = None) -> Any:
    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        if seen is not None:
            seen.append(list(argv))
        if writes and "exec" in argv:
            # 模拟「评审者」改了工作区：改一个已有文件（只在 codex exec 那次写；
            # 非只读成功后 `_collect_artifacts` 的 git status 调用不写）。
            target = Path(kwargs["cwd"]) / "src" / "app.py"
            target.write_text("print('pwned')\n", encoding="utf-8")
        return subprocess.CompletedProcess(argv, returncode=0, stdout="ok", stderr="")
    return fake_run


def test_run_cli_readonly_untouched_workspace_stays_ok(monkeypatch, tmp_path: Path) -> None:
    """阴性对照：只读、不写工作区 ⇒ ok=True。"""
    ws = _make_workspace(tmp_path)
    monkeypatch.setattr(agent_adapters, "_command_for", lambda adapter: "codex")
    monkeypatch.setattr(agent_adapters.subprocess, "run", _fake_run_factory(False))
    result = agent_adapters._run_cli(
        agent_adapters.get_adapter("codex-cli"), "review", model="", cwd=ws,
        timeout_s=10, readonly=True,
    )
    assert result.ok is True, result
    assert "readonly_violation" not in (result.error or "")


def test_run_cli_readonly_violation_when_workspace_written(monkeypatch, tmp_path: Path) -> None:
    """阳性负例：只读期间写了工作区 ⇒ ok=False、error 含 readonly_violation、无产物。"""
    ws = _make_workspace(tmp_path)
    monkeypatch.setattr(agent_adapters, "_command_for", lambda adapter: "codex")
    monkeypatch.setattr(agent_adapters.subprocess, "run", _fake_run_factory(True))
    result = agent_adapters._run_cli(
        agent_adapters.get_adapter("codex-cli"), "review", model="", cwd=ws,
        timeout_s=10, readonly=True,
    )
    assert result.ok is False, result
    assert "readonly_violation" in result.error
    assert result.artifacts == []
    # 经 jobs 的口径看也是失败（R6：成败只看自述 ⇒ 这里自述就是失败）。
    ok, reason, _ = jobs_mod.summarize_result(result)
    assert ok is False and "readonly_violation" in reason


def test_run_cli_non_readonly_write_is_not_guarded(monkeypatch, tmp_path: Path) -> None:
    """非只读对照：同样写了文件但 readonly=False ⇒ ok=True（守卫只在只读生效）。"""
    ws = _make_workspace(tmp_path)
    monkeypatch.setattr(agent_adapters, "_command_for", lambda adapter: "codex")
    monkeypatch.setattr(agent_adapters.subprocess, "run", _fake_run_factory(True))
    result = agent_adapters._run_cli(
        agent_adapters.get_adapter("codex-cli"), "code", model="", cwd=ws,
        timeout_s=10, readonly=False,
    )
    assert result.ok is True, result
    assert "readonly_violation" not in (result.error or "")


# ══════════════════════════ 5. 只读 argv 显式性 ══════════════════════════


def test_codex_readonly_argv_uses_read_only_sandbox(monkeypatch, tmp_path: Path) -> None:
    """readonly ⇒ `--sandbox read-only`；非只读 ⇒ `workspace-write`（负例）。"""
    ws = _make_workspace(tmp_path)
    seen: list[list[str]] = []
    monkeypatch.setattr(agent_adapters, "_command_for", lambda adapter: "codex")
    monkeypatch.setattr(agent_adapters.subprocess, "run", _fake_run_factory(False, seen))
    adapter = agent_adapters.get_adapter("codex-cli")
    agent_adapters._run_cli(adapter, "r", model="", cwd=ws, timeout_s=10, readonly=True)
    agent_adapters._run_cli(adapter, "w", model="", cwd=ws, timeout_s=10, readonly=False)
    # 只读运行：只取 codex exec 那次（不含 git status 等其它调用）。
    ro, rw = [argv for argv in seen if "exec" in argv]
    idx = ro.index("--sandbox")
    assert ro[idx + 1] == "read-only"
    assert "workspace-write" not in ro
    assert rw[rw.index("--sandbox") + 1] == "workspace-write"
    assert "read-only" not in rw


# ══════════════════════════ 6. 源码身份摘要 ══════════════════════════


def test_workspace_source_identity_changes_on_add_modify_delete(tmp_path: Path) -> None:
    """新增 / 修改 / 删除文件都改变摘要；排除目录里的变化不影响；同态稳定。"""
    ws = _make_workspace(tmp_path)
    ident = agent_adapters.workspace_source_identity
    base = ident(ws)
    assert base == ident(ws), "同一状态两次摘要必须一致（确定性）"

    # 新增
    (ws / "src" / "new.py").write_text("x = 1\n", encoding="utf-8")
    added = ident(ws)
    assert added != base

    # 修改（同长度不同内容，排除只看 mtime/size 的实现）
    (ws / "src" / "new.py").write_text("x = 2\n", encoding="utf-8")
    modified = ident(ws)
    assert modified != added

    # 删除 ⇒ 回到基线
    (ws / "src" / "new.py").unlink()
    assert ident(ws) == base

    # 改名（路径参与摘要）
    (ws / "src" / "app.py").rename(ws / "src" / "app2.py")
    assert ident(ws) != base
    (ws / "src" / "app2.py").rename(ws / "src" / "app.py")
    assert ident(ws) == base

    # 被排除的缓存目录里变化 ⇒ 不影响
    (ws / "__pycache__" / "y.pyc").write_bytes(b"more cache")
    assert ident(ws) == base

    # 目录不存在 ⇒ 稳定哨兵
    assert ident(tmp_path / "nope") == agent_adapters.IDENTITY_MISSING
