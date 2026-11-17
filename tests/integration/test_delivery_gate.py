"""交付门禁的集成测试（TASK-009 建，TASK-010 改封闭）。

## 为什么要这么测

门禁本身是「判定真假」的东西 ⇒ 它自己必须有**能红的**测试。
本文件按 TASK-009 §4 的六条判据逐条落地，另加一条 `--resume` 的语义用例：

1. 全过场景 —— `--only scope,contract,secrets,docs` 在**临时 git 仓**上 exit 0；
2. `scope` 越界 —— 造一个越界文件 ⇒ 该步 fail、exit 2、detail 含文件名；
3. `secrets` 命中 —— 造一个假 token ⇒ fail，detail 只含路径不含内容；
4. `contract` 漂移 —— monkeypatch 让 drift 返回 exit 2 ⇒ fail；
5. **幂等** —— 同一 HEAD 连跑两次，`steps[].ok` 与 `status` 一致；
6. **fail-fast** —— 前一步失败 ⇒ 后面的步**未被记录**；
7. **可续** —— `--resume` 从上次 verdict 的失败步继续。

## TASK-010 改了什么（为什么要改）

**用例必须封闭**：门禁在脏树上红是**正确行为**，坏的是**用例依赖真仓当前状态**。
原先第 1、5 条直接在**真仓**上跑 ⇒ 真仓 HEAD 一变（脑侧提交了 `.gitignore` 等
超出单据 `_Boundary:_` 的文件），`scope` 步就红 ⇒ 用例跟着红 —— 用例把
「真仓现在的样子」当成了假设。

现在这两条改成：**在 pytest 的 `tmp_path` 里建一个最小可跑的临时 git 仓**
（`git init` + 初始提交 + 业务提交 + 最小 TASK 卡 + 自带 vendor 冻结件），
用 `--root` 指过去跑 ⇒ 断言与真仓状态**无关**。

## 纪律

* **不许改真仓的 TASK 卡**（那是脑的单据）⇒ 越界用**临时 git 仓**造。
* **不许动真 vendor**（冻结件）⇒ 漂移用 monkeypatch 模拟；
  临时仓里的 vendor 副本由**临时仓自己**生成 FREEZE 指纹，不借真仓的。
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
DRIFT_SCRIPT = REPO_ROOT / "scripts" / "check_contract_drift.py"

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


# ─────────────────────── 临时仓夹具（TASK-010 引入） ───────────────────────


def _git(repo: Path, *args: str) -> None:
    """在临时仓里跑一条 git 命令（失败即抛 ⇒ 测试立刻红，不吞错误）。"""
    subprocess.run(
        ["git", *args],
        cwd=str(repo),
        check=True,
        capture_output=True,
        env=_child_env(),
    )


def make_temp_repo(tmp_path: Path) -> Path:
    """在 `tmp_path` 里造一个**最小可跑门禁**的临时 git 仓。

    这个仓**自带全部依赖**，与真仓状态无关：

    * `.gitignore`（内容只有 `var/`）—— verdict 落盘目录不入库，
      否则第二次跑会被 `scope` 当成越界文件（幂等用例就废了）；
    * `scripts/check_contract_drift.py`（从真仓拷一份）+ 一份自造的 vendor 冻结件，
      FREEZE 指纹由**临时仓自己**生成 ⇒ 不借真 vendor、真仓也不用动；
    * 两张 TASK 卡：`TASK-899`（已完成）+ `TASK-900`（待执行，边界 `allowed/**`），
      以及对应回执 ⇒ `docs` 步有硬判可过；
    * 两次提交：初始提交 + 一个**落在边界内**的业务提交
      ⇒ `scope` 步有真实的正例可判（base = `HEAD~1`）。

    返回临时仓根。
    """
    repo = tmp_path / "repo"
    (repo / ".handoff" / "inbox").mkdir(parents=True)
    (repo / ".handoff" / "outbox").mkdir(parents=True)
    (repo / "scripts").mkdir(parents=True)
    (repo / "allowed").mkdir(parents=True)
    (repo / "vendor" / "demo-contract").mkdir(parents=True)

    (repo / ".gitignore").write_text("var/\n", encoding="utf-8", newline="\n")

    # 漂移脚本 + 一份自造的冻结契约（FREEZE 在临时仓里生成，不借真 vendor）。
    shutil.copy2(DRIFT_SCRIPT, repo / "scripts" / "check_contract_drift.py")
    (repo / "vendor" / "demo-contract" / "a.json").write_text(
        '{"contract": "demo"}\n', encoding="utf-8", newline="\n"
    )
    freeze = subprocess.run(
        [sys.executable, str(repo / "scripts" / "check_contract_drift.py"), "--write"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_child_env(),
        timeout=300,
    )
    assert freeze.returncode == 0, f"临时仓 FREEZE 生成失败：{freeze.stdout}\n{freeze.stderr}"

    # 两张卡 + 两份回执（docs 步要「已完成卡 + 其回执」才过硬判）。
    (repo / ".handoff" / "inbox" / "TASK-899.md").write_text(
        "| 项 | 值 |\n|---|---|\n"
        "| 状态 | **已完成** |\n"
        "| _Boundary:_ | 只许改：`allowed/**` |\n",
        encoding="utf-8",
        newline="\n",
    )
    (repo / ".handoff" / "inbox" / "TASK-900.md").write_text(
        "| 项 | 值 |\n|---|---|\n"
        "| 状态 | 待执行 |\n"
        "| _Boundary:_ | 只许改：`allowed/**` |\n",
        encoding="utf-8",
        newline="\n",
    )
    (repo / ".handoff" / "outbox" / "RESULT-899.md").write_text("占位\n", encoding="utf-8", newline="\n")
    (repo / ".handoff" / "outbox" / "RESULT-900.md").write_text("占位\n", encoding="utf-8", newline="\n")

    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "gate@test.local")
    _git(repo, "config", "user.name", "gate")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")

    # 第二个提交：一个**落在边界内**的业务文件 ⇒ scope 步有真实正例。
    (repo / "allowed" / "app.py").write_text("VALUE = 1\n", encoding="utf-8", newline="\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "feature")

    return repo


# ────────────────────────────── 1. 全过场景 ──────────────────────────────


def test_all_pass_subset_exits_zero_and_writes_verdict(tmp_path):
    """判据 1：全过子集 ⇒ exit 0，verdict 生成且 status=success。

    **跑在临时 git 仓里**（TASK-010 改封闭）：断言与真仓当前状态无关。
    """
    repo = make_temp_repo(tmp_path)

    proc = run_gate(
        ["--only", "scope,contract,secrets,docs", "--root", str(repo), "--base", "HEAD~1"],
        cwd=repo,
    )
    assert proc.returncode == 0, f"期望 exit 0，实际 {proc.returncode}\n{proc.stdout}\n{proc.stderr}"

    verdict = read_verdict(repo)
    assert verdict["status"] == "success"
    assert verdict["sha"], "verdict 必须记下 sha"
    assert verdict["when"], "verdict 必须记下时间"

    ids = [step["id"] for step in verdict["steps"]]
    for expected in ("scope", "contract", "secrets", "docs", "verdict"):
        assert expected in ids, f"verdict 少了 {expected} 步：{ids}"
    for step_id in ("scope", "contract", "secrets", "docs"):
        assert step_of(verdict, step_id)["ok"] is True

    # 证据：判的是**临时仓**（卡号来自临时仓的 TASK-900，不是真仓的最新卡）。
    scope_detail = step_of(verdict, "scope")["detail"]
    assert "TASK-900" in scope_detail, f"scope 判的不是临时仓的卡：{scope_detail}"
    assert "1 个变更文件" in scope_detail, f"scope 没看到临时仓的业务变更：{scope_detail}"


# ────────────────────────────── 2. scope 越界 ──────────────────────────────


def test_scope_empty_boundary_fails_closed(tmp_path: Path, monkeypatch) -> None:
    """没有 _Boundary:_ 不能跳过范围判定，必须红（fail-closed）。"""
    gate = _gate_module()
    monkeypatch.setattr(gate, "read_changed", lambda root, base: ["rogue.py"])
    ctx = make_ctx(gate, tmp_path, ["scope"])
    ok, detail = gate.step_scope(ctx)
    assert ok is False
    assert "fail-closed" in detail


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


def test_is_exempt_covers_institution_files_and_ledger():
    """判据 2（补 · 单元层）：`is_exempt` 认得**制度文件**与**单据**。

    * 豁免：`.gitignore`、`.gitattributes`（制度文件）、`vendor/**`（漂移步管）、
      `.handoff/**`（脑的单据）；
    * **不豁免**：普通业务文件（`rogue.py`、落在边界内的 `allowed/app.py`）。

    这条把「豁免表」钉死：谁往 `EXEMPT_*` 里加/减都立刻被这条抓住。
    """
    gate = _gate_module()
    for rel in (
        ".gitignore",
        ".gitattributes",
        "sub/dir/.gitignore",  # 子目录里的制度文件同样豁免
        "vendor/demo/a.json",
        ".handoff/inbox/TASK-900.md",
        ".handoff/outbox/RESULT-900.md",
    ):
        assert gate.is_exempt(rel) is True, f"应豁免：{rel}"
    for rel in ("rogue.py", "allowed/app.py", "scripts/delivery_gate.py", "docs/x.md"):
        assert gate.is_exempt(rel) is False, f"不该豁免：{rel}"


def test_scope_exempts_institution_files_but_still_flags_business_files(tmp_path):
    """判据 2（补 · 集成层）：**制度文件 / 单据**不判越界，但**业务文件**照判。

    三个变更同时在场：
    * `.gitignore`（改）、`.gitattributes`（新建）—— 制度文件 ⇒ 放行，且 detail 里**列出来**；
    * `.handoff/outbox/RESULT-900.md`（改）—— 脑的单据 ⇒ 放行，且 detail 里**列出来**；
    * `rogue.py`（新建）—— 越界业务文件 ⇒ **判红**（豁免不是"什么都放行"）。
    """
    repo = make_temp_repo(tmp_path)

    # 制造变更：两个制度文件 + 一个单据 + 一个越界业务文件。
    (repo / ".gitignore").write_text("var/\n*.tmp\n", encoding="utf-8", newline="\n")
    (repo / ".gitattributes").write_text("* text=auto eol=lf\n", encoding="utf-8", newline="\n")
    (repo / ".handoff" / "outbox" / "RESULT-900.md").write_text("改过了\n", encoding="utf-8", newline="\n")
    (repo / "rogue.py").write_text("VALUE = 2\n", encoding="utf-8", newline="\n")

    proc = run_gate(
        ["--only", "scope", "--root", str(repo), "--base", "HEAD~1"],
        cwd=repo,
    )
    assert proc.returncode == 2, f"越界业务文件必须判红，实际 exit {proc.returncode}\n{proc.stdout}\n{proc.stderr}"

    verdict = read_verdict(repo)
    scope = step_of(verdict, "scope")
    assert scope["ok"] is False
    detail = scope["detail"]
    assert "rogue.py" in detail, f"detail 缺越界文件名：{detail}"

    # 豁免项**要在 detail 里列出来**（不静默吞）：标签之后能找到这三个文件。
    label = "已豁免"
    assert label in detail, f"缺豁免标签：{detail}"
    head, _, tail = detail.partition(label)
    for rel in (".gitignore", ".gitattributes", ".handoff/outbox/RESULT-900.md"):
        assert rel in tail, f"豁免的文件没列出来：{rel}（detail={detail}）"
        assert rel not in head, f"豁免的文件却进了越界列表：{rel}（detail={detail}）"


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


def test_same_head_twice_is_idempotent(tmp_path):
    """判据 5：同一 HEAD 连跑两次 ⇒ `steps[].ok` 与 `status` 一致。

    **跑在临时 git 仓里**（TASK-010 改封闭）：真仓变脏/变干净都不影响本用例。
    """
    repo = make_temp_repo(tmp_path)

    proc1 = run_gate(["--only", "scope,docs", "--root", str(repo), "--base", "HEAD~1"], cwd=repo)
    assert proc1.returncode == 0, f"第一次 exit {proc1.returncode}\n{proc1.stdout}\n{proc1.stderr}"
    first = read_verdict(repo)

    proc2 = run_gate(["--only", "scope,docs", "--root", str(repo), "--base", "HEAD~1"], cwd=repo)
    assert proc2.returncode == 0, f"第二次 exit {proc2.returncode}\n{proc2.stdout}\n{proc2.stderr}"
    second = read_verdict(repo)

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
