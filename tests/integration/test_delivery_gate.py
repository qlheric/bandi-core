"""交付门禁的集成测试（TASK-009）。

## 为什么要这么测

门禁本身是「判定真假」的东西 ⇒ 它自己必须有**能红的**测试。
本文件按 TASK-009 §4 的六条判据逐条落地，另加一条 `--resume` 的语义用例：

1. 全过场景 —— `--only scope,contract,secrets,docs` 在当前仓上 exit 0；
2. `scope` 越界 —— 造一个越界文件 ⇒ 该步 fail、exit 2、detail 含文件名；
3. `secrets` 命中 —— 造一个假 token ⇒ fail，detail 只含路径不含内容；
4. `contract` 漂移 —— monkeypatch 让 drift 返回 exit 2 ⇒ fail；
5. **幂等** —— 同一 HEAD 连跑两次，`steps[].ok` 与 `status` 一致；
6. **fail-fast** —— 前一步失败 ⇒ 后面的步**未被记录**；
7. **可续** —— `--resume` 从上次 verdict 的失败步继续。

## 纪律

* **不许改真仓的 TASK 卡**（那是脑的单据）⇒ 越界用**临时 git 仓**造。
* **不许动真 vendor**（冻结件）⇒ 漂移用 monkeypatch 模拟。
* 假 token 必须是**明显的假**（`sk-` + 30 个 `0`），且断言 detail **不含内容**。
* 本文件只跑 `--only` 的便宜步 ⇒ 门禁内部再跑 `pytest tests` 时不会无限套娃。
  （`tests` 步本身的幂等由 `test_pytest_summary_strips_timing` 单独锁住。）
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
from pathlib import Path

import pytest

#: 仓根（脚本的上上级）。
REPO_ROOT = Path(__file__).resolve().parents[2]
GATE_SCRIPT = REPO_ROOT / "scripts" / "delivery_gate.py"

#: 门禁脚本可以被直接 import：`scripts/` 没有 `__init__.py`，
#: 但 pyproject 的 `pythonpath = ["."]` 让仓根在 sys.path 上 ⇒ 命名空间包照常可 import。
sys.path.insert(0, str(REPO_ROOT))


def _gate_module():
    """import 门禁脚本（每次拿同一个模块对象，monkeypatch 才能生效）。"""
    import importlib

    return importlib.import_module("scripts.delivery_gate")


def _child_env() -> dict[str, str]:
    """子进程环境：强制 UTF-8（Windows 管道默认 GBK ⇒ 中文会变乱码）。"""
    return {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}


def run_gate(args: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """跑一次门禁（真子进程，拿**真实 exit code**）。"""
    return subprocess.run(
        [sys.executable, str(GATE_SCRIPT), *args],
        cwd=str(cwd or REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_child_env(),
        timeout=600,
    )


def read_verdict(root: Path) -> dict:
    """读回 `var/delivery/latest.json`（机器可读的真状态）。"""
    latest = root / "var" / "delivery" / "latest.json"
    assert latest.is_file(), f"verdict 没生成：{latest}"
    return json.loads(latest.read_text(encoding="utf-8"))


def step_of(verdict: dict, step_id: str) -> dict:
    """从 verdict 里挑出某一步。"""
    for step in verdict["steps"]:
        if step["id"] == step_id:
            return step
    raise AssertionError(f"verdict 里没有 {step_id} 步：{[s['id'] for s in verdict['steps']]}")


def make_ctx(gate, root: Path, selected: list[str]):
    """造一个最小的 `Ctx`（给单步直接调用用）。"""
    return gate.Ctx(
        root=root,
        base="HEAD~1",
        sha="0" * 40,
        selected=selected,
        card_path=None,
        card_id=None,
        card_no=None,
        boundary=[],
        strict_docs=False,
        m1_repo=root,
        maven_cmd="",
        notes=[],
    )


# ────────────────────────────── 1. 全过场景 ──────────────────────────────


def test_all_pass_subset_exits_zero_and_writes_verdict():
    """判据 1：全过子集 ⇒ exit 0，verdict 生成且 status=success。"""
    proc = run_gate(["--only", "scope,contract,secrets,docs"])
    assert proc.returncode == 0, f"期望 exit 0，实际 {proc.returncode}\n{proc.stdout}\n{proc.stderr}"

    verdict = read_verdict(REPO_ROOT)
    assert verdict["status"] == "success"
    assert verdict["sha"], "verdict 必须记下 sha"
    assert verdict["when"], "verdict 必须记下时间"

    ids = [step["id"] for step in verdict["steps"]]
    for expected in ("scope", "contract", "secrets", "docs", "verdict"):
        assert expected in ids, f"verdict 少了 {expected} 步：{ids}"
    for step_id in ("scope", "contract", "secrets", "docs"):
        assert step_of(verdict, step_id)["ok"] is True


# ────────────────────────────── 2. scope 越界 ──────────────────────────────


def test_scope_fails_on_untracked_file_outside_boundary():
    """判据 2：越界文件 ⇒ scope 步 fail、exit 2、detail 含文件名。

    **用临时 git 仓**造场景，不碰真仓（真仓的 TASK 卡是脑的单据，不许改）。
    """
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "repo"
        (repo / ".handoff" / "inbox").mkdir(parents=True)
        (repo / ".handoff" / "outbox").mkdir(parents=True)
        (repo / "scripts").mkdir(parents=True)
        (repo / "allowed").mkdir(parents=True)

        # 门禁脚本本身复制过去（临时仓里也能跑）。
        shutil.copy2(GATE_SCRIPT, repo / "scripts" / "delivery_gate.py")
        # verdict 目录不入库（否则第二次跑会被 scope 当成越界文件）。
        (repo / ".gitignore").write_text("var/\n", encoding="utf-8")

        # TASK 卡：边界只允许 allowed/**（注意：``**`` 只在末尾时当「整棵子树」）。
        (repo / ".handoff" / "inbox" / "TASK-900.md").write_text(
            "| 项 | 值 |\n|---|---|\n"
            "| 状态 | 待执行 |\n"
            "| _Boundary:_ | 只许**新建**：`allowed/**`、`.handoff/outbox/RESULT-900.md` |\n",
            encoding="utf-8",
        )
        # 一张「已完成」的卡 + 其回执（docs 步需要；本测试不跑 docs）。
        (repo / ".handoff" / "inbox" / "TASK-899.md").write_text(
            "| 项 | 值 |\n|---|---|\n| 状态 | **已完成** |\n| _Boundary:_ | `allowed/**` |\n",
            encoding="utf-8",
        )
        (repo / ".handoff" / "outbox" / "RESULT-899.md").write_text("占位\n", encoding="utf-8")

        # git init + 一次提交（门禁要读 HEAD；base 用 HEAD ⇒ 单提交仓也能跑）。
        env = _child_env()
        for cmd in (
            ["git", "init", "-q"],
            ["git", "config", "user.email", "gate@test.local"],
            ["git", "config", "user.name", "gate"],
            ["git", "add", "-A"],
            ["git", "commit", "-q", "-m", "init"],
        ):
            subprocess.run(cmd, cwd=str(repo), check=True, capture_output=True, env=env)

        # 越界文件：未跟踪，且不在 allowed/** 内。
        (repo / "rogue.txt").write_text("越界\n", encoding="utf-8")

        proc = subprocess.run(
            [
                sys.executable,
                str(repo / "scripts" / "delivery_gate.py"),
                "--only",
                "scope",
                "--base",
                "HEAD",
            ],
            cwd=str(repo),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=300,
        )
        assert proc.returncode == 2, f"期望 exit 2，实际 {proc.returncode}\n{proc.stdout}\n{proc.stderr}"

        verdict = json.loads((repo / "var" / "delivery" / "latest.json").read_text(encoding="utf-8"))
        assert verdict["status"] == "failure"
        scope_step = step_of(verdict, "scope")
        assert scope_step["ok"] is False
        assert "rogue.txt" in scope_step["detail"], f"detail 缺文件名：{scope_step['detail']}"


# ────────────────────────────── 3. secrets 命中 ──────────────────────────────


def test_secrets_flags_fake_token_without_echoing_content(tmp_path, monkeypatch):
    """判据 3：假 token 命中 ⇒ fail；detail 只含路径，**不含内容**。"""
    fake = "sk-" + "0" * 30
    (tmp_path / "leak.py").write_text(f'KEY = "{fake}"\n', encoding="utf-8")

    gate = _gate_module()
    # 让「变更文件集合」就是那一个临时文件（monkeypatch 掉 git 询问，不碰真仓）。
    monkeypatch.setattr(gate, "read_changed", lambda root, base: ["leak.py"])

    ok, detail = gate.step_secrets(make_ctx(gate, tmp_path, ["secrets"]))
    assert ok is False, f"应该命中敏感信息：{detail}"
    assert "leak.py" in detail, f"detail 缺路径：{detail}"
    assert fake not in detail, f"detail 泄露了内容：{detail}"
    assert "sk-" not in detail, f"detail 泄露了内容前缀：{detail}"


# ────────────────────────────── 4. contract 漂移 ──────────────────────────────


def test_contract_step_fails_when_drift_returns_exit_2(monkeypatch):
    """判据 4：漂移脚本返回 exit 2 ⇒ contract 步 fail（**不动真 vendor**）。"""
    gate = _gate_module()

    class FakeProc:
        returncode = 2
        stdout = "DRIFT: 1 个文件与 FREEZE.sha256 不一致\n"
        stderr = ""

    # 只换掉门禁自己的 subprocess 句柄（不动全局 subprocess 模块）。
    monkeypatch.setattr(
        gate,
        "subprocess",
        types.SimpleNamespace(run=lambda *a, **k: FakeProc()),
    )

    ok, detail = gate.step_contract(make_ctx(gate, REPO_ROOT, ["contract"]))
    assert ok is False, f"漂移 exit 2 应当判红：{detail}"
    assert "exit 2" in detail, f"detail 应含真实 exit code：{detail}"


# ────────────────────────────── 5. 幂等 ──────────────────────────────


def test_same_head_twice_is_idempotent():
    """判据 5：同一 HEAD 连跑两次 ⇒ `steps[].ok` 与 `status` 一致。"""
    proc1 = run_gate(["--only", "scope,docs"])
    assert proc1.returncode == 0, f"第一次 exit {proc1.returncode}\n{proc1.stdout}"
    first = read_verdict(REPO_ROOT)

    proc2 = run_gate(["--only", "scope,docs"])
    assert proc2.returncode == 0, f"第二次 exit {proc2.returncode}\n{proc2.stdout}"
    second = read_verdict(REPO_ROOT)

    assert first["sha"] == second["sha"], "两次跑的不是同一个 HEAD"
    assert first["status"] == second["status"] == "success"
    assert [s["id"] for s in first["steps"]] == [s["id"] for s in second["steps"]]
    assert [s["ok"] for s in first["steps"]] == [s["ok"] for s in second["steps"]]
    # 除 when / ms 外内容一致 ⇒ detail 也必须一致。
    assert [s["detail"] for s in first["steps"]] == [s["detail"] for s in second["steps"]]


def test_pytest_summary_strips_timing():
    """判据 5（细节）：pytest 摘要里的**耗时必须被剔掉**，否则 detail 每次都变。

    ``220 passed in 162.31s (0:02:42)`` ⇒ 同一 HEAD 重跑两次 detail 不一致 ⇒ 幂等废。
    """
    gate = _gate_module()
    a = gate._pytest_summary("....\n220 passed in 162.31s (0:02:42)\n")
    b = gate._pytest_summary("....\n220 passed in 158.07s (0:02:38)\n")
    assert a == b, f"耗时没剔干净：{a!r} != {b!r}"
    assert "162.31" not in a and "s)" not in a, f"耗时还在摘要里：{a!r}"
    assert "220 passed" in a, f"摘要丢了测试数：{a!r}"


# ────────────────────────────── 6. fail-fast ──────────────────────────────


def test_fail_fast_stops_after_failing_step(monkeypatch):
    """判据 6：`secrets` 失败 ⇒ `tests` **未被记录**（失败即停）。"""
    gate = _gate_module()

    calls: list[str] = []

    def fake_secrets(ctx):
        calls.append("secrets")
        return False, "构造的失败"

    def fake_tests(ctx):
        calls.append("tests")
        return True, "不该被调用"

    monkeypatch.setitem(gate.STEP_FUNCS, "secrets", fake_secrets)
    monkeypatch.setitem(gate.STEP_FUNCS, "tests", fake_tests)

    ctx = make_ctx(gate, REPO_ROOT, ["secrets", "tests"])
    verdict, exit_code = gate.run_gate(ctx, resume=False)

    assert exit_code == 2, f"期望 exit 2，实际 {exit_code}"
    assert verdict["status"] == "failure"
    ids = [s["id"] for s in verdict["steps"]]
    assert ids == ["secrets"], f"失败即停：后面的步不该被记录，实际 {ids}"
    assert "tests" not in calls, f"tests 步不该被执行，实际调用了 {calls}"
    assert step_of(verdict, "secrets")["ok"] is False


# ────────────────────────────── 7. 可续（--resume） ──────────────────────────────


def test_resume_continues_from_failed_step(monkeypatch):
    """判据 7：`--resume` 从上次 verdict 的**失败步**继续。

    上次 verdict：`scope` 通过、`contract` 失败。
    本次 `--resume` ⇒
    * `scope` 在失败步之前 ⇒ **重新确认**（真重跑，不抄上次结论）；
    * `contract` 是失败步 ⇒ 重跑，仍失败 ⇒ 失败即停；
    * `tests` 在失败步之后 ⇒ **不跑、不记录**。
    """
    gate = _gate_module()

    previous = {
        "sha": "0" * 40,
        "steps": [
            {"id": "scope", "ok": True, "detail": "上次通过", "ms": 1},
            {"id": "contract", "ok": False, "detail": "上次失败", "ms": 1},
        ],
        "status": "failure",
    }
    monkeypatch.setattr(gate, "load_latest_verdict", lambda root: previous)

    calls: list[str] = []

    def fake_scope(ctx):
        calls.append("scope")
        return True, "重新确认：这次通过"

    def fake_contract(ctx):
        calls.append("contract")
        return False, "仍然失败"

    def fake_tests(ctx):
        calls.append("tests")
        return True, "不该被调用"

    monkeypatch.setitem(gate.STEP_FUNCS, "scope", fake_scope)
    monkeypatch.setitem(gate.STEP_FUNCS, "contract", fake_contract)
    monkeypatch.setitem(gate.STEP_FUNCS, "tests", fake_tests)

    ctx = make_ctx(gate, REPO_ROOT, ["scope", "contract", "tests"])
    verdict, exit_code = gate.run_gate(ctx, resume=True)

    assert exit_code == 2
    assert verdict["status"] == "failure"
    # scope 被重新确认（真重跑），contract 重跑仍失败 ⇒ tests 没跑。
    assert calls == ["scope", "contract"], f"实际调用：{calls}"
    ids = [s["id"] for s in verdict["steps"]]
    assert ids == ["scope", "contract"], f"失败即停：不该记录 tests，实际 {ids}"
    # scope 的 detail 是**这次**跑出来的，不是上次那句「上次通过」。
    assert step_of(verdict, "scope")["detail"] == "重新确认：这次通过"
    assert step_of(verdict, "contract")["detail"] == "仍然失败"
