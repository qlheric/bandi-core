"""v4.3.0 Wave 2：跨文件 1-Hop 聚焦切片、不可变谱系 HITL 人机接管/模型升级与 Git 分支安全落地测试。"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

from fastapi.testclient import TestClient
import pytest

from v2.fde import (
    ac_worker,
    asgi_app,
    http_app,
    patch_git_apply,
    patch_handoff_pack,
    patch_multifile,
    patch_takeover,
    team_auth,
    writer as fde_writer,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _seed_eng_with_agents(data_dir: Path, eid: str = "eng-v43-w2") -> str:
    fde_writer.create_engagement(
        data_dir,
        engagement_id=eid,
        tenant_id="default",
        customer="V43 Wave2 Test Client",
        title="Multifile HITL & Git Apply",
        data_level="L2",
    )
    fde_writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-43",
        sow_ref="SOW-43",
        client_dri="dri@corp.invalid",
        compliance_path="private_vpc",
        actor="lead@local",
    )
    ard = fde_writer.create_ard(
        data_dir,
        eid,
        problem="Fix cross-file rounding and period boundary bugs",
        scope="Isolated sandbox patch proposal only",
        non_goals=["Never mutate customer repo directly"],
        assumptions=[{"text": "Existing tests are ground truth", "owner": "client_dri", "validate_by": "pre-go-live"}],
        acceptance=[
            {
                "ac_id": "AC-1",
                "statement": "Cross-file ledger rounding",
                "verification": "All ledger tests pass",
                "owner": "fde",
            }
        ],
    )
    fde_writer.lock_ard(data_dir, eid, ard.version)
    return eid


def test_multifile_1hop_focus_fast_path_vs_triggered_and_secret_exclusion(tmp_path: Path) -> None:
    """验证单文件默认 Fast-Path 零开销；跨文件堆栈自动展开 1-Hop 源码切片并严拒 .env 与测试文件。"""
    ws = tmp_path / "repo_mf"
    (ws / "pkg").mkdir(parents=True)
    (ws / "tests").mkdir(parents=True)
    (ws / "pkg" / "rounding.py").write_text("def round_amt(x):\n    return int(x)\n", encoding="utf-8")
    (ws / "pkg" / "ledger.py").write_text(
        "from pkg.rounding import round_amt\n\ndef settle(items):\n    return sum(round_amt(i) for i in items)\n",
        encoding="utf-8",
    )
    (ws / "pkg" / "solo.py").write_text("def ping():\n    return 'pong'\n", encoding="utf-8")
    (ws / "tests" / "test_ledger.py").write_text(
        "from pkg.ledger import settle\ndef test_ok():\n    assert settle([1.6]) == 2\n",
        encoding="utf-8",
    )
    (ws / ".env").write_text("SECRET_TOKEN=must-never-appear-in-focus\n", encoding="utf-8")

    # 1) 单文件无跨模块依赖 -> Fast-Path 0 开销
    fast_res = patch_multifile.build_focused_multifile_context(
        ws,
        traceback_text='File "/workspace/pkg/solo.py", line 2, in ping\nAssertionError',
        strategy="auto",
    )
    assert fast_res["triggered"] is False
    assert fast_res["prompt_section"] == ""

    # 2) 失败测试文件导入 pkg/ledger.py，ledger 又 1-hop 导入 pkg/rounding.py -> 自动触发跨文件聚焦
    mf_res = patch_multifile.build_focused_multifile_context(
        ws,
        traceback_text='File "/workspace/tests/test_ledger.py", line 3, in test_ok\nAssertionError: 1 != 2',
        strategy="auto",
    )
    assert mf_res["triggered"] is True
    assert "pkg/ledger.py" in mf_res["focus_files"]
    assert "pkg/rounding.py" in mf_res["focus_files"]
    assert all("test_ledger.py" != p for p in mf_res["focus_files"])
    assert ".env" not in mf_res["prompt_section"]
    assert "must-never-appear-in-focus" not in mf_res["prompt_section"]
    assert "def round_amt" in mf_res["prompt_section"]


def test_hitl_takeover_immutable_lineage_strict_sod_and_model_escalation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证失败补丁的人工 HITL 接管（不可变子 run + 强制重验 + 接管者禁自批 SoD）与异构本地模型升级（L2 严拒云端）。"""
    data_dir = tmp_path / "data_hitl"
    eid = _seed_eng_with_agents(data_dir)
    ws = tmp_path / "ws_hitl"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "calc.py").write_text("def fee(x):\n    return x * 1\n", encoding="utf-8")

    # 1) 父 run：引入 eval() 触发 Tier-0 阻断 -> status == failed
    parent_res = ac_worker.dispatch_ac_run(
        data_dir,
        eid,
        ac_id="AC-1",
        mode="local_patch_proposal",
        workspace=ws,
        patch_edits=[{"path": "src/calc.py", "search": "return x * 1", "replace": "return eval('x * 2')"}],
        actor="builder.ai@corp.local",
    )
    parent_run = parent_res["ac_run"]
    assert parent_run["status"] == "failed"
    parent_sha_before = parent_run["execution_sha256"]

    # 2) HITL 人工接管（alice@corp.local 提交干净补丁）：派生不可变子 run，父 run 零改动
    tk_res = patch_takeover.takeover_ac_run_patch(
        data_dir,
        eid,
        parent_run["run_id"],
        workspace=ws,
        actor="alice@corp.local",
        raw_patch_text=(
            "FILE: src/calc.py\n"
            "<<<<<<< SEARCH\n"
            "return x * 1\n"
            "=======\n"
            "return x * 2\n"
            ">>>>>>> REPLACE\n"
        ),
    )
    child_run = tk_res["ac_run"]
    assert child_run["run_id"] != parent_run["run_id"]
    assert child_run["parent_run_id"] == parent_run["run_id"]
    assert child_run["takeover_kind"] == "human_patch_edit"
    assert child_run["patch_author_actor"] == "alice@corp.local"
    assert child_run["status"] == "completed"
    assert child_run["patch_proposal"]["passed"] is True
    # 确认父 run 100% 不可变
    assert ac_worker.get_ac_run(data_dir, eid, parent_run["run_id"])["execution_sha256"] == parent_sha_before

    # 3) 铁血 SoD 阴性对照：接管手改补丁的 alice（含邮箱别名大小写/点号）企图自己批复 -> 必须被拒绝 self_review_forbidden！
    with pytest.raises(ac_worker.AcWorkerError) as exc_self:
        ac_worker.review_ac_run(
            data_dir,
            eid,
            child_run["run_id"],
            decision="approved",
            review_note="looks good to myself",
            reviewer_actor="ALICE@corp.local",
        )
    assert exc_self.value.code == "self_review_forbidden"

    # 4) 独立复核人 bob@corp.local 签认通过 -> 可导出离线交接包
    rev = ac_worker.review_ac_run(
        data_dir,
        eid,
        child_run["run_id"],
        decision="approved",
        review_note="Independent review passed",
        reviewer_actor="bob@corp.local",
    )
    assert rev["review"]["decision"] == "approved"
    pack = patch_handoff_pack.build_patch_handoff_pack(data_dir, eid, child_run["run_id"])
    assert pack["patch_sha256"] == child_run["patch_proposal"]["patch_sha256"]

    # 5) 异构模型升级续跑：L2 项目企图升级到云端执行器 -> 必须被 local_executor_required 硬拦！
    with pytest.raises(ac_worker.AcWorkerError) as exc_cloud:
        patch_takeover.escalate_ac_run_patch(
            data_dir,
            eid,
            parent_run["run_id"],
            workspace=ws,
            actor="alice@corp.local",
            target_executor="openai:gpt-5",
        )
    assert exc_cloud.value.code == "local_executor_required"

    # 6) 异构模型升级续跑：升级到本地更强模型 worker:local-mlx-32b（通过 mock opener 捕获注入的父诊断）
    captured_prompts: list[str] = []

    class _FakeResp:
        def __init__(self, body: dict[str, object]) -> None:
            self._raw = json.dumps(body).encode("utf-8")

        def read(self, _n: int = -1) -> bytes:
            return self._raw

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: object) -> bool:
            return False

    def _fake_opener(req: object, timeout: float = 10.0) -> _FakeResp:
        _ = timeout
        body = json.loads(req.data.decode("utf-8"))  # type: ignore[attr-defined]
        captured_prompts.append(str(body["messages"][-1]["content"]))
        return _FakeResp(
            {
                "model": "qwen3-32b-mlx",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "FILE: src/calc.py\n<<<<<<< SEARCH\nreturn x * 1\n=======\nreturn x * 3\n>>>>>>> REPLACE\n",
                        },
                    }
                ],
                "usage": {"prompt_tokens": 120, "completion_tokens": 40, "total_tokens": 160},
            }
        )

    esc_res = patch_takeover.escalate_ac_run_patch(
        data_dir,
        eid,
        parent_run["run_id"],
        workspace=ws,
        actor="alice@corp.local",
        target_executor="worker:local-mlx-32b",
        env={
            "BANDI_LOCAL_LLM_BASE_URL": "http://127.0.0.1:8080/v1",
            "BANDI_LOCAL_LLM_MODEL": "qwen3-32b-mlx",
            "BANDI_LOCAL_LLM_DISABLE_KEEPALIVE": "1",
        },
        opener=_fake_opener,
    )
    esc_run = esc_res["ac_run"]
    assert esc_run["status"] == "completed"
    assert esc_run["parent_run_id"] == parent_run["run_id"]
    assert esc_run["takeover_kind"] == "model_escalation"
    assert esc_run["executor"] == "worker:local-mlx-32b"
    assert parent_run["run_id"] in captured_prompts[0]

    # 7) HTTP ASGI 路由端到端验证 + RBAC 拦截普通写操作员关闭 TEST-FILE-LOCK + portal_only 404 隔离
    monkeypatch.setenv("BANDI_ALLOWED_INTAKE_ROOTS", str(ws))
    app = http_app.FdeApp(data_dir=data_dir, require_read_auth=False)
    master_tok = app.get_token()
    op_rec = team_auth.create_operator(
        data_dir,
        operator_id="op_fde",
        email="fde.member@corp.local",
        name="FDE Member",
        role="fde",
        engagement_scopes=[eid],
    )
    client = TestClient(asgi_app.create_asgi_app(app))

    # 普通 fde_member 企图通过 takeover 关掉 TEST-FILE-LOCK -> 403 forbidden
    r_forbid = client.post(
        f"/api/fde/engagements/{eid}/ac-runs/{parent_run['run_id']}/patch/takeover",
        headers={"X-Console-Token": op_rec["token"]},
        json={
            "workspace": str(ws),
            "allow_test_file_edits": True,
            "patch_edits": [{"path": "src/calc.py", "search": "return x * 1", "replace": "return x * 5"}],
        },
    )
    assert r_forbid.status_code == 403

    # 合法 HITL takeover -> 201
    r_ok = client.post(
        f"/api/fde/engagements/{eid}/ac-runs/{parent_run['run_id']}/patch/takeover",
        headers={"X-Console-Token": op_rec["token"]},
        json={
            "workspace": str(ws),
            "patch_edits": [{"path": "src/calc.py", "search": "return x * 1", "replace": "return x * 4"}],
        },
    )
    assert r_ok.status_code == 201
    assert r_ok.json()["ac_run"]["patch_author_actor"] == "fde.member@corp.local"

    # portal_only=True 物理 404 隔离
    portal_client = TestClient(asgi_app.create_asgi_app(app, portal_only=True))
    assert (
        portal_client.post(
            f"/api/fde/engagements/{eid}/ac-runs/{parent_run['run_id']}/patch/takeover",
            headers={"X-Console-Token": master_tok},
            json={"workspace": str(ws)},
        ).status_code
        == 404
    )


def test_bandi_apply_pack_git_branch_worktree_hooks_guard_and_rollback(tmp_path: Path) -> None:
    """验证 bandi apply-pack --git-branch / --worktree：验签前置、防脏仓、防 .git/hooks RCE、防分支覆盖与篡改自动回滚。"""
    if not shutil.which("git"):
        pytest.skip("git not available")

    # 1) 构造真实本地 Git 仓库 + 埋入恶意 post-checkout 钩子（必须被 core.hooksPath=/dev/null 彻底免疫！）
    repo = tmp_path / "real_target_repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "rates.py").write_bytes(b"def rate():\n    return 10\n")
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "core.autocrlf", "false"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@corp.local"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

    pwn_marker = tmp_path / "hook_pwned.txt"
    hook_file = repo / ".git" / "hooks" / "post-checkout"
    hook_file.write_text(f"#!/bin/sh\necho PWNED > '{pwn_marker.as_posix()}'\n", encoding="utf-8")
    try:
        hook_file.chmod(0o755)
    except OSError:
        pass

    # 2) 生成经独立四眼审批的正式 patch-handoff-pack ZIP
    data_dir = tmp_path / "data_git"
    eid = _seed_eng_with_agents(data_dir, eid="eng-git-apply")
    run_res = ac_worker.dispatch_ac_run(
        data_dir,
        eid,
        ac_id="AC-1",
        mode="local_patch_proposal",
        workspace=repo,
        patch_edits=[{"path": "src/rates.py", "search": "return 10", "replace": "return 25"}],
        actor="builder@corp.local",
    )
    rid = run_res["ac_run"]["run_id"]
    ac_worker.review_ac_run(
        data_dir,
        eid,
        rid,
        decision="approved",
        review_note="Approved for git branch apply",
        reviewer_actor="reviewer@corp.local",
    )
    pack_zip = tmp_path / "approved-pack.zip"
    patch_handoff_pack.build_patch_handoff_pack(data_dir, eid, rid, out_zip=pack_zip)

    # 3) 非法分支名拒绝
    for bad_br in ("-evil", "feat..bad", "a//b", "branch.lock", ""):
        with pytest.raises(patch_git_apply.PatchGitApplyError) as exc_br:
            patch_git_apply.apply_patch_handoff_pack_to_git(pack_zip, repo, git_branch=bad_br)
        assert exc_br.value.code == "invalid_branch"

    # 4) 隔离 --worktree 模式：主工作区 0 字节改动，worktree 内精准落地，且恶意 git hook 0 触发
    wt_dir = tmp_path / "isolated_wt"
    cli_proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "bandi.py"),
            "apply-pack",
            str(pack_zip),
            "--target-repo",
            str(repo),
            "--git-branch",
            "bandi/ac-1-wt",
            "--worktree",
            str(wt_dir),
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert cli_proc.returncode == 0, cli_proc.stdout + cli_proc.stderr
    wt_receipt = json.loads(cli_proc.stdout)
    assert wt_receipt["ok"] is True
    assert wt_receipt["isolated_worktree"] is True
    assert wt_receipt["auto_pushed"] is False
    assert (wt_dir / "src" / "rates.py").read_text(encoding="utf-8") == "def rate():\n    return 25\n"
    assert (repo / "src" / "rates.py").read_text(encoding="utf-8") == "def rate():\n    return 10\n"
    assert not pwn_marker.exists(), "恶意 .git/hooks/post-checkout 必须被 core.hooksPath=/dev/null 彻底阻断"

    # 5) 重复分支名拒绝覆盖
    with pytest.raises(patch_git_apply.PatchGitApplyError) as exc_dup:
        patch_git_apply.apply_patch_handoff_pack_to_git(pack_zip, repo, git_branch="bandi/ac-1-wt")
    assert exc_dup.value.code == "branch_exists"

    # 6) 脏仓拒绝原地应用
    (repo / "untracked_dirty.txt").write_text("dirty\n", encoding="utf-8")
    with pytest.raises(patch_git_apply.PatchGitApplyError) as exc_dirty:
        patch_git_apply.apply_patch_handoff_pack_to_git(pack_zip, repo, git_branch="bandi/ac-1-inplace")
    assert exc_dirty.value.code == "dirty_worktree"
    (repo / "untracked_dirty.txt").unlink()

    # 7) 篡改交接包 -> 验签失败硬阻断且不建分支
    tampered_zip = tmp_path / "tampered-pack.zip"
    with zipfile.ZipFile(pack_zip, "r") as zin, zipfile.ZipFile(tampered_zip, "w") as zout:
        for item in zin.infolist():
            raw = zin.read(item.filename)
            if item.filename == "patch.diff":
                raw = raw.replace(b"25", b"99")
            zout.writestr(item, raw)
    with pytest.raises(patch_git_apply.PatchGitApplyError) as exc_tamp:
        patch_git_apply.apply_patch_handoff_pack_to_git(tampered_zip, repo, git_branch="bandi/ac-1-tampered")
    assert exc_tamp.value.code == "verification_failed"
    chk_br = subprocess.run(["git", "show-ref", "--verify", "--quiet", "refs/heads/bandi/ac-1-tampered"], cwd=str(repo))
    assert chk_br.returncode != 0

    # 8) 干净仓原地建分支成功应用 + 清理 worktree
    in_res = patch_git_apply.apply_patch_handoff_pack_to_git(pack_zip, repo, git_branch="bandi/ac-1-inplace")
    assert in_res["ok"] is True
    assert (repo / "src" / "rates.py").read_text(encoding="utf-8") == "def rate():\n    return 25\n"
    cur_br = subprocess.run(["git", "symbolic-ref", "--short", "HEAD"], cwd=str(repo), capture_output=True, text=True, check=True).stdout.strip()
    assert cur_br == "bandi/ac-1-inplace"
    assert not pwn_marker.exists()
