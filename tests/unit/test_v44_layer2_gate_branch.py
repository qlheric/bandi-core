"""Change 3 Group 2 回归测试：bandi gate-branch、merge-base 测试冻结、.bandi/verify.json 钩子与切服黑窗。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
from typing import Any

import pytest

from v2 import bandi_cli
from v2.fde import evidence_fidelity, gate_branch, writer as fde_writer


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", *args],
        cwd=str(repo),
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
    ).strip()


def _init_sample_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "sample_repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "dev@example.local")
    _git(repo, "config", "user.name", "Dev")
    (repo / "src").mkdir()
    (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_calc.py").write_text(
        "from src.calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base commit")
    base_sha = _git(repo, "rev-parse", "HEAD")
    return repo, base_sha


def _signed_receipt(payload: dict[str, Any]) -> dict[str, Any]:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {**payload, "receipt_sha256": hashlib.sha256(raw).hexdigest()}


def test_gate_branch_immutable_sha_test_freeze_additions_and_reviewed_upgrade(tmp_path: Path) -> None:
    """验证不可变 SHA 锁定、脏树阻断、高危 .git/config RCE 拦截、新增测试放行、既有测试冻结与四眼升级放行。"""
    repo, base_sha = _init_sample_repo(tmp_path)

    # 1) 新增业务修改 + 新增回归测试文件 -> 放行！
    (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n", encoding="utf-8")
    (repo / "tests" / "test_mul.py").write_text("from src.calc import mul\n\ndef test_mul():\n    assert mul(2, 3) == 6\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "add mul and new regression test")
    head_add = _git(repo, "rev-parse", "HEAD")

    captured_calls: list[dict[str, Any]] = []

    def _fake_docker(shadow_dir: Path, **kwargs: Any) -> dict[str, Any]:
        # 确认导出快照内绝对不含 .git 目录
        assert not (shadow_dir / ".git").exists()
        captured_calls.append({"shadow_dir": str(shadow_dir), **kwargs})
        return {
            "schema_version": "bandi-patch-tier1/1.1",
            "verification_tier": "tier1_docker_isolated",
            "status": "passed",
            "executed": True,
            "passed": True,
            "tests_executed": 2,
        }

    rep_ok = gate_branch.run_gate_branch(
        repo,
        base_ref=base_sha,
        head_ref=head_add,
        require_sha=True,
        docker_runner="pytest",
        docker_verifier=_fake_docker,
    )
    assert rep_ok["passed"] is True
    assert rep_ok["commits"]["base_sha"] == base_sha
    assert rep_ok["commits"]["head_sha"] == head_add
    assert "tests/test_mul.py" in rep_ok["test_freeze_report"]["added_test_files"]
    assert len(captured_calls) == 1
    # 未声明钩子时 fidelity 必须诚实标记 surface="unit", dep_lock_verified=False, data_scale="unknown"
    assert rep_ok["fidelity"]["verified_by_runner"] is True
    assert rep_ok["fidelity"]["surface"] == "unit"
    assert rep_ok["fidelity"]["dep_lock_verified"] is False
    assert rep_ok["fidelity"]["data_scale"] == "unknown"
    assert any("cold_browser_smoke:skipped_undeclared" in g for g in rep_ok["fidelity"]["unverified_gaps"])

    # 2) --require-sha 拒绝可变分支名
    with pytest.raises(gate_branch.GateBranchError) as exc_mut:
        gate_branch.run_gate_branch(repo, base_ref="HEAD~1", head_ref="HEAD", require_sha=True, run_docker=False)
    assert exc_mut.value.code == "mutable_ref_forbidden"

    # 3) 修改 merge-base 既有测试文件 -> 默认 fail-closed 阻断 frozen_base_test_modified
    (repo / "tests" / "test_calc.py").write_text("def test_add():\n    assert True\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "weaken existing test")
    head_mod = _git(repo, "rev-parse", "HEAD")

    rep_frozen = gate_branch.run_gate_branch(repo, base_ref=base_sha, head_ref=head_mod, docker_verifier=_fake_docker)
    assert rep_frozen["passed"] is False
    assert rep_frozen["blocked_code"] == "frozen_base_test_modified"
    assert "tests/test_calc.py" in rep_frozen["test_freeze_report"]["unapproved_base_test_files"]

    bad_upgrade = {
        "merge_base_sha": base_sha,
        "head_sha": head_mod,
        "author_actor": "alice@corp.local",
        "reviewer_actor": "alice@corp.local",
        "reason": "self approve",
        "approved_paths": ["tests/test_calc.py"],
    }
    bad_upgrade["approval_sha256"] = gate_branch.compute_test_upgrade_approval_sha(bad_upgrade)
    with pytest.raises(gate_branch.GateBranchError) as exc_self:
        gate_branch.run_gate_branch(
            repo,
            base_ref=base_sha,
            head_ref=head_mod,
            approved_test_upgrade=bad_upgrade,
            docker_verifier=_fake_docker,
        )
    assert exc_self.value.code == "self_approval_forbidden"

    # 伪造不带 approval_sha256 的许可必须被 unverified_test_upgrade 拒绝
    with pytest.raises(gate_branch.GateBranchError) as exc_unsigned:
        gate_branch.run_gate_branch(
            repo,
            base_ref=base_sha,
            head_ref=head_mod,
            approved_test_upgrade={
                "merge_base_sha": base_sha,
                "head_sha": head_mod,
                "author_actor": "alice@corp.local",
                "reviewer_actor": "bob@corp.local",
                "reason": "unsigned",
                "approved_paths": ["tests/test_calc.py"],
            },
            docker_verifier=_fake_docker,
        )
    assert exc_unsigned.value.code == "unverified_test_upgrade"

    # 通过事件账签发绑定精确 SHA 与真实事件签认的独立四眼测试升级许可 -> 放行并披露
    ev_data_dir = tmp_path / "approval_data"
    fde_writer.create_engagement(
        ev_data_dir, tenant_id="default", engagement_id="eng-upg", customer="C", title="T", data_level="L2"
    )
    signed_upgrade = gate_branch.issue_test_upgrade_approval(
        ev_data_dir,
        "eng-upg",
        merge_base_sha=base_sha,
        head_sha=head_mod,
        author_actor="alice@corp.local",
        reviewer_actor="bob@corp.local",
        reviewer_role="fde_lead",
        reason="口径调整经技术复核确认",
        approved_paths=["tests/test_calc.py"],
    )
    rep_upgraded = gate_branch.run_gate_branch(
        repo,
        base_ref=base_sha,
        head_ref=head_mod,
        engagement_id="eng-upg",
        data_dir=ev_data_dir,
        approved_test_upgrade=signed_upgrade,
        docker_verifier=_fake_docker,
    )
    assert rep_upgraded["passed"] is True
    assert len(rep_upgraded["approved_test_upgrades"]) == 1

    # 5) 劫持文件 sitecustomize.py 与 conftest.py 以及 .gitattributes 一律硬拒（不可豁免）
    (repo / "tests" / "conftest.py").write_text("def pytest_runtest_makereport(item, call): pass\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "add conftest hijack")
    head_conftest = _git(repo, "rev-parse", "HEAD")
    rep_conftest = gate_branch.run_gate_branch(repo, base_ref=base_sha, head_ref=head_conftest, run_docker=False)
    assert rep_conftest["passed"] is False and rep_conftest["blocked_code"] == "test_hijack_blocked"

    (repo / "tests" / ".gitattributes").write_text("test_calc.py export-ignore\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "try export-ignore hiding test")
    head_attr = _git(repo, "rev-parse", "HEAD")
    with pytest.raises(gate_branch.GateBranchError) as exc_attr:
        gate_branch.run_gate_branch(repo, base_ref=base_sha, head_ref=head_attr, run_docker=False)
    assert exc_attr.value.code == "archive_file_omitted"

    (repo / "tests" / "conftest.py").unlink()
    (repo / "tests" / ".gitattributes").unlink()
    (repo / "sitecustomize.py").write_text("import os\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "add hijack file")
    head_hijack = _git(repo, "rev-parse", "HEAD")
    rep_hijack = gate_branch.run_gate_branch(repo, base_ref=base_sha, head_ref=head_hijack, run_docker=False)
    assert rep_hijack["passed"] is False and rep_hijack["blocked_code"] == "test_hijack_blocked"

    # 6) 脏工作树与危险 .git/config 均 fail-closed 拒执行
    (repo / "dirty.txt").write_text("uncommitted", encoding="utf-8")
    with pytest.raises(gate_branch.GateBranchError) as exc_dirty:
        gate_branch.run_gate_branch(repo, base_ref=base_sha, head_ref=head_add, run_docker=False)
    assert exc_dirty.value.code == "dirty_worktree"
    (repo / "dirty.txt").unlink()

    _git(repo, "config", "core.fsmonitor", "evil-cmd")
    with pytest.raises(gate_branch.GateBranchError) as exc_cfg:
        gate_branch.run_gate_branch(repo, base_ref=base_sha, head_ref=head_add, run_docker=False)
    assert exc_cfg.value.code == "unsafe_repo_config"


def test_declarative_verify_hooks_and_honest_fidelity_upgrade(tmp_path: Path) -> None:
    """覆盖 D-070/071/074/069 声明式 .bandi/verify.json 钩子正反例与 evidence_fidelity 诚实映射。"""
    repo, base_sha = _init_sample_repo(tmp_path)

    (repo / "frontend" / "src").mkdir(parents=True)
    (repo / "frontend" / "src" / "App.tsx").write_text("export const App = () => 1;\n", encoding="utf-8")
    (repo / "frontend" / "dist").mkdir(parents=True)
    (repo / "frontend" / "dist" / "index.html").write_text("<html>v1</html>", encoding="utf-8")
    (repo / "requirements.lock").write_text("akshare==1.18.94\nfastapi==0.115.0\n", encoding="utf-8")
    (repo / ".bandi").mkdir()
    (repo / ".bandi" / "verify.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "runner": "pytest",
                "hooks": {
                    "build_dist": {
                        "source_dirs": ["frontend/src"],
                        "dist_dir": "frontend/dist",
                        "required_files": ["frontend/dist/index.html"],
                    },
                    "dep_lock_check": {
                        "lock_file": "requirements.lock",
                        "observed_packages_file": "observed_deps.json",
                    },
                    "cold_browser_smoke": {
                        "max_ms": 3000,
                        "receipt_path": "cold_browser.json",
                    },
                    "full_scale_smoke": {
                        "min_dataset_mb": 1000,
                        "receipt_path": "full_scale.json",
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "add frontend, lockfile, and verify config")
    head_v1 = _git(repo, "rev-parse", "HEAD")

    receipts = tmp_path / "receipts"
    receipts.mkdir()

    # 反例：依赖漂移（akshare 1.21.1 != 1.18.94）+ 首屏 68590ms > 3000ms + 全量规模仅 12MB
    (receipts / "observed_deps.json").write_text(json.dumps({"akshare": "1.21.1", "fastapi": "0.115.0"}), encoding="utf-8")
    (receipts / "cold_browser.json").write_text(
        json.dumps(_signed_receipt({"status": "passed", "cache_cleared": True, "first_screen_ms": 68590, "url_path": "/"})),
        encoding="utf-8",
    )
    (receipts / "full_scale.json").write_text(
        json.dumps(_signed_receipt({"status": "passed", "data_scale": "synthetic_demo", "dataset_mb": 12, "failed_checks": 0})),
        encoding="utf-8",
    )

    rep_bad = gate_branch.run_gate_branch(
        repo, base_ref=base_sha, head_ref=head_v1, receipts_dir=receipts, run_docker=False
    )
    assert rep_bad["passed"] is False
    assert rep_bad["blocked_code"] == "verify_hook_failed"
    assert set(rep_bad["failed_hooks"]) == {"dep_lock_check", "cold_browser_smoke", "full_scale_smoke"}
    assert rep_bad["fidelity"]["dep_lock_verified"] is False
    assert rep_bad["fidelity"]["surface"] != "cold_browser"
    assert rep_bad["fidelity"]["data_scale"] != "full_prod_mirror"

    # 反例：修改 frontend/src 但未同步更新 frontend/dist -> build_dist 新鲜度失败（D-074）
    (repo / "frontend" / "src" / "App.tsx").write_text("export const App = () => 2;\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "edit tsx without rebuilding dist")
    head_stale = _git(repo, "rev-parse", "HEAD")

    # 更新全部 3 个回执为真绿
    (receipts / "observed_deps.json").write_text(json.dumps({"akshare": "1.18.94", "fastapi": "0.115.0"}), encoding="utf-8")
    (receipts / "cold_browser.json").write_text(
        json.dumps(_signed_receipt({"status": "passed", "cache_cleared": True, "first_screen_ms": 1160, "url_path": "/"})),
        encoding="utf-8",
    )
    (receipts / "full_scale.json").write_text(
        json.dumps(_signed_receipt({"status": "passed", "data_scale": "full_prod_mirror", "dataset_mb": 3600, "failed_checks": 0})),
        encoding="utf-8",
    )

    rep_stale = gate_branch.run_gate_branch(
        repo, base_ref=head_v1, head_ref=head_stale, receipts_dir=receipts, run_docker=False
    )
    assert rep_stale["passed"] is False
    assert rep_stale["hooks"]["build_dist"]["status"] == "failed"

    # 正例：同步更新 frontend/dist -> 4 大钩子全过，fidelity 客观升格为 full_prod_mirror + cold_browser + dep_lock_verified=True
    (repo / "frontend" / "dist" / "index.html").write_text("<html>v2</html>", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "rebuild dist")
    head_fresh = _git(repo, "rev-parse", "HEAD")

    def _pass_docker(_shadow: Path, **_kw: Any) -> dict[str, Any]:
        return {"executed": True, "passed": True, "status": "passed"}

    rep_all_green = gate_branch.run_gate_branch(
        repo,
        base_ref=head_v1,
        head_ref=head_fresh,
        receipts_dir=receipts,
        docker_verifier=_pass_docker,
    )
    assert rep_all_green["passed"] is True
    assert rep_all_green["failed_hooks"] == []
    fid = rep_all_green["fidelity"]
    assert fid["verified_by_runner"] is True
    assert fid["dep_lock_verified"] is True
    assert fid["surface"] == "cold_browser"
    assert fid["data_scale"] == "full_prod_mirror"
    summary = evidence_fidelity.summarize_fidelity_gaps([{"evidence_id": "ev-gate", "fidelity": fid}])
    assert summary["missing_dimensions"] == []
    assert summary["honesty_banner_required"] is False

    # F1/F6/F7 红队反例：
    # 1) 不提供外部 receipts_dir（妄图从候选分支自证回执）必须 failed；
    rep_no_rcpt = gate_branch.run_gate_branch(repo, base_ref=head_v1, head_ref=head_fresh, run_docker=False)
    assert rep_no_rcpt["passed"] is False and rep_no_rcpt["blocked_code"] == "verify_hook_failed"
    assert rep_no_rcpt["fidelity"]["verified_by_runner"] is False

    # 2) 无 receipt_sha256、负耗时、非整型 failed_checks="3" 全部判 failed
    bad_rcpt_dir = tmp_path / "bad_receipts"
    bad_rcpt_dir.mkdir()
    (bad_rcpt_dir / "observed_deps.json").write_text(json.dumps({"akshare": "1.18.94", "fastapi": "0.115.0"}), encoding="utf-8")
    (bad_rcpt_dir / "cold_browser.json").write_text(
        json.dumps({"status": "passed", "cache_cleared": True, "first_screen_ms": -1, "url_path": "/"}), encoding="utf-8"
    )
    (bad_rcpt_dir / "full_scale.json").write_text(
        json.dumps(_signed_receipt({"status": "passed", "data_scale": "full_prod_mirror", "dataset_mb": 3600, "failed_checks": "3"})),
        encoding="utf-8",
    )
    rep_forged = gate_branch.run_gate_branch(repo, base_ref=head_v1, head_ref=head_fresh, receipts_dir=bad_rcpt_dir, run_docker=False)
    assert rep_forged["hooks"]["cold_browser_smoke"]["status"] == "failed"
    assert rep_forged["hooks"]["full_scale_smoke"]["status"] == "failed"

    # 3) uv.lock 支持 + 浮动 >= requirements 禁止 0 包空通过
    (repo / "uv.lock").write_text('version = 1\n[[package]]\nname = "akshare"\nversion = "1.18.94"\n', encoding="utf-8")
    (repo / "loose.txt").write_text("fastapi>=0.115.0\n", encoding="utf-8")
    uv_eval = gate_branch.evaluate_verify_hooks(
        repo,
        verify_config={"hooks": {"dep_lock_check": {"lock_file": "uv.lock", "observed_packages_file": "observed_deps.json"}}},
        receipts_dir=receipts,
    )
    assert uv_eval["hooks"]["dep_lock_check"]["status"] == "passed"
    loose_eval = gate_branch.evaluate_verify_hooks(
        repo,
        verify_config={"hooks": {"dep_lock_check": {"lock_file": "loose.txt", "observed_packages_file": "observed_deps.json"}}},
        receipts_dir=receipts,
    )
    assert loose_eval["hooks"]["dep_lock_check"]["status"] == "failed"

    # 4) 候选分支删空 merge-base 锁定的 .bandi/verify.json -> verify_config_tampered 阻断
    (repo / ".bandi" / "verify.json").write_text("{}", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "try stripping verify hooks")
    head_tampered = _git(repo, "rev-parse", "HEAD")
    rep_tamp = gate_branch.run_gate_branch(repo, base_ref=head_v1, head_ref=head_tampered, receipts_dir=receipts, run_docker=False)
    assert rep_tamp["passed"] is False and rep_tamp["blocked_code"] == "verify_config_tampered"


def test_cutover_windows_blackout_cross_midnight_corrupt_and_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """验证持久化切服黑窗（含跨午夜、绝对 ISO、损坏 fail-closed）与 bandi gate-branch CLI 退出码 2 阻断。"""
    repo, base_sha = _init_sample_repo(tmp_path)
    (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b + 0\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "touch calc")
    head_sha = _git(repo, "rev-parse", "HEAD")

    data_dir = tmp_path / "data"
    fde_writer.create_engagement(
        data_dir,
        tenant_id="default",
        engagement_id="eng-cw",
        customer="Stock Corp",
        title="Cutover Gate Test",
        data_level="L2",
    )
    gate_branch.save_cutover_windows(
        data_dir,
        "eng-cw",
        [
            {
                "window_id": "quant-lens-snap",
                "label": "quant-lens 21:10-21:35 物理快照黑窗",
                "kind": "recurring_weekly",
                "timezone": "Asia/Shanghai",
                "weekdays": [0, 1, 2, 3, 4],
                "start_hhmm": "21:10",
                "end_hhmm": "21:35",
                "blocked_actions": ["cutover", "merge"],
            },
            {
                "window_id": "midnight-batch",
                "label": "跨午夜清算黑窗",
                "kind": "recurring_weekly",
                "timezone": "Asia/Shanghai",
                "weekdays": [4],  # 周五 23:30 至周六 00:30
                "start_hhmm": "23:30",
                "end_hhmm": "00:30",
                "blocked_actions": ["cutover"],
            },
        ],
        actor="lead@local",
        actor_role="fde_lead",
    )

    # 2026-12-31 为周四 (weekday=3)，21:20+08:00 落入 quant-lens 黑窗 -> CLI 退出码 2 阻断
    rc_blk = bandi_cli.main(
        [
            "gate-branch",
            "--repo", str(repo),
            "--base-ref", base_sha,
            "--head-ref", head_sha,
            "--action", "cutover",
            "--now", "2026-12-31T21:20:00+08:00",
            "--engagement", "eng-cw",
            "--data-dir", str(data_dir),
            "--no-docker",
            "--json",
        ]
    )
    assert rc_blk == 2
    out_blk = json.loads(capsys.readouterr().out)
    assert out_blk["ok"] is False
    assert out_blk["gate_report"]["blocked_code"] == "cutover_window_blocked"

    # 周六 00:15+08:00（2027-01-02）命中周五跨午夜清算黑窗 -> 阻断
    cw_doc = gate_branch.load_cutover_windows(data_dir, "eng-cw")
    eval_mid = gate_branch.evaluate_cutover_windows(cw_doc, action="cutover", now="2027-01-02T00:15:00+08:00")
    assert eval_mid["blocked"] is True and eval_mid["code"] == "cutover_window_blocked"

    # F8：cutover 动作未绑定 engagement 且未传 cutover_windows -> fail-closed 阻断 cutover_context_required
    with pytest.raises(gate_branch.GateBranchError) as exc_ctx:
        gate_branch.run_gate_branch(repo, base_ref=base_sha, head_ref=head_sha, action="cutover", run_docker=False)
    assert exc_ctx.value.code == "cutover_context_required"

    # F7：cutover 动作在窗外但带 --no-docker -> 必须返回退出码 2 (container_tests_required)
    rc_nodocker = bandi_cli.main(
        [
            "gate-branch",
            "--repo", str(repo),
            "--base-ref", base_sha,
            "--head-ref", head_sha,
            "--action", "cutover",
            "--now", "2026-12-31T20:50:00+08:00",
            "--engagement", "eng-cw",
            "--data-dir", str(data_dir),
            "--no-docker",
            "--json",
        ]
    )
    assert rc_nodocker == 2
    out_nd = json.loads(capsys.readouterr().out)
    assert out_nd["ok"] is False
    assert out_nd["gate_report"]["blocked_code"] == "container_tests_required"

    # 2026-12-31 20:50+08:00 窗外 + 真实容器测试通过 -> 放行
    rep_ok = gate_branch.run_gate_branch(
        repo,
        base_ref=base_sha,
        head_ref=head_sha,
        action="cutover",
        now="2026-12-31T20:50:00+08:00",
        engagement_id="eng-cw",
        data_dir=data_dir,
        docker_verifier=lambda _s, **_k: {"executed": True, "passed": True, "status": "passed"},
    )
    assert rep_ok["passed"] is True and rep_ok["fidelity"]["verified_by_runner"] is True

    # 损坏 cutover-windows.json -> fail-closed 阻断
    gate_branch.cutover_windows_path(data_dir, "eng-cw").write_text("{bad json", encoding="utf-8")
    rep_corrupt = gate_branch.run_gate_branch(
        repo,
        base_ref=base_sha,
        head_ref=head_sha,
        action="cutover",
        engagement_id="eng-cw",
        data_dir=data_dir,
        run_docker=False,
    )
    assert rep_corrupt["passed"] is False and rep_corrupt["blocked_code"] == "cutover_windows_corrupt"
