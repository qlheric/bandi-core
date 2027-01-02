"""v4.5.0 Phase B 17 项地基缺陷清零（B-001 ~ B-017）全量正/阴性回归测试套件。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from typing import Any

import pytest

from v2 import bandi_cli
from v2.fde import (
    ac_worker,
    api as fde_api,
    evidence_fidelity,
    exec_brief,
    gate_branch,
    intake_radar,
    patch_docker_runner,
    patch_sandbox,
    patch_tier0_ast,
    store as fde_store,
    verifier_scaffold,
    writer as fde_writer,
)
from v2.portal import accounts as portal_accounts
from v2.portal import admin as portal_admin
from v2.portal import approvals as portal_approvals
from v2.portal import auth as portal_auth

REPO_ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2027, 1, 2, 10, 0, 0, tzinfo=timezone.utc)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout.strip()


def _signed_receipt(payload: dict[str, Any]) -> dict[str, Any]:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {**payload, "receipt_sha256": hashlib.sha256(raw).hexdigest()}


def _seed_active_engagement(data_dir: Path, eid: str = "eng-v45") -> str:
    fde_writer.create_engagement(
        data_dir,
        tenant_id="t-v45",
        engagement_id=eid,
        customer="测试客户",
        title="v4.5 地基清零验真",
        data_level="L2",
    )
    fde_writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-45",
        sow_ref="SOW-45",
        client_dri="dri@client.local",
        compliance_path="internal",
        actor="fde@local",
    )
    fde_writer.create_ard(
        data_dir,
        eid,
        problem="修复二期 17 项地基缺陷",
        scope="核心闭环",
        non_goals=["不含无关外部系统改造"],
        acceptance=[{"ac_id": "AC-1", "statement": "基础门禁闭环", "verification": "pytest"}],
    )
    fde_writer.lock_ard(data_dir, eid, version=1)
    return eid


# ---------------------------------------------------------------- 1. B-007: --docker fail-closed


def test_b007_cli_deliver_and_takeover_docker_fail_closed_without_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """B-007：未手设 BANDI_PATCH_DOCKER_VERIFIER=1 时，显式传 --docker 必须自动尝试容器验真并在不可用时 fail-closed，绝不静默返回 disabled+completed。"""
    data_dir = tmp_path / "data"
    eid = _seed_active_engagement(data_dir, "eng-b007")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    patch_file = tmp_path / "fix.json"
    patch_file.write_text(
        json.dumps([{"path": "calc.py", "search": "return a - b", "replace": "return a + b"}]),
        encoding="utf-8",
    )

    # 阴性对照：清除 BANDI_PATCH_DOCKER_VERIFIER 且模拟宿主机无 docker 二进制
    monkeypatch.delenv(patch_docker_runner.DOCKER_VERIFIER_ENV, raising=False)
    monkeypatch.setattr(
        patch_docker_runner.runtime_probe,
        "discover_docker_runtime",
        lambda _env=None: {"docker_bin": "", "available": False, "source": "none"},
    )
    capsys.readouterr()
    rc = bandi_cli.main(
        [
            "deliver",
            "--engagement",
            eid,
            "--ac",
            "AC-1",
            "--data-dir",
            str(data_dir),
            "--workspace",
            str(ws),
            "--patch-file",
            str(patch_file),
            "--docker",
            "--docker-runner",
            "pytest",
            "--json",
        ]
    )
    out = json.loads(capsys.readouterr().out)
    assert rc == 2
    assert out["ok"] is False
    run = out["ac_run"]
    assert run["status"] == "failed"
    t1 = run["patch_proposal"]["tier1_report"]
    assert t1["status"] == "docker_unavailable"
    assert t1["status"] != "disabled"

    # takeover --docker 同样不得静默降级为 disabled+completed
    parent_rid = run["run_id"]
    capsys.readouterr()
    rc_tk = bandi_cli.main(
        [
            "takeover",
            "--engagement",
            eid,
            "--run-id",
            parent_rid,
            "--data-dir",
            str(data_dir),
            "--workspace",
            str(ws),
            "--patch-file",
            str(patch_file),
            "--docker",
            "--docker-runner",
            "pytest",
            "--json",
        ]
    )
    out_tk = json.loads(capsys.readouterr().out)
    assert rc_tk == 2
    assert out_tk["ok"] is False
    assert out_tk["ac_run"]["status"] == "failed"
    assert out_tk["ac_run"]["patch_proposal"]["tier1_report"]["status"] == "docker_unavailable"


# ---------------------------------------------------------------- 2. B-015: gate-branch --record-evidence & head_sha/artifact anti-forgery


def test_b015_gate_branch_record_evidence_and_strict_receipt_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """B-015：gate-branch --record-evidence 强制校验 40 位 head_sha 与产物哈希，通过后落盘 verified_by_runner=True 消除门户 HON 假红。"""
    data_dir = tmp_path / "data"
    eid = _seed_active_engagement(data_dir, "eng-b015")

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev")
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "requirements-lock.txt").write_text("fastapi==0.115.0\n", encoding="utf-8")
    (repo / ".bandi").mkdir()
    (repo / ".bandi" / "verify.json").write_text(
        json.dumps(
            {
                "schema_version": "bandi-verify/1.0",
                "runner": "pytest",
                "hooks": {
                    "dep_lock_check": {"lock_file": "requirements-lock.txt", "observed_packages_file": "observed.json"},
                    "cold_browser_smoke": {"receipt_path": "cold.json", "max_ms": 3000},
                    "full_scale_smoke": {"receipt_path": "scale.json", "min_dataset_mb": 1000},
                },
            }
        ),
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    base_sha = _git(repo, "rev-parse", "HEAD")

    (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feature")
    head_sha = _git(repo, "rev-parse", "HEAD")

    receipts = tmp_path / "receipts"
    receipts.mkdir()
    (receipts / "observed.json").write_text(json.dumps({"fastapi": "0.115.0"}), encoding="utf-8")
    raw_log = receipts / "rehearsal.log"
    raw_log.write_text("FULL_36GB_REHEARSAL_PASS=true\n", encoding="utf-8")
    raw_log_sha = hashlib.sha256(raw_log.read_bytes()).hexdigest()

    # 1) 阴性对照：缺少 head_sha 时 --record-evidence 必须拒录
    (receipts / "cold.json").write_text(
        json.dumps(_signed_receipt({"status": "passed", "cache_cleared": True, "first_screen_ms": 484.0, "url_path": "/"})),
        encoding="utf-8",
    )
    (receipts / "scale.json").write_text(
        json.dumps(_signed_receipt({"status": "passed", "data_scale": "full_prod_mirror", "dataset_mb": 3442.5, "failed_checks": 0})),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        patch_docker_runner,
        "verify_patch_tier1_docker",
        lambda *_a, **_kw: {"executed": True, "passed": True, "status": "passed", "tests_executed": 3},
    )
    capsys.readouterr()
    rc_no_head = bandi_cli.main(
        [
            "gate-branch",
            "--repo",
            str(repo),
            "--base-ref",
            base_sha,
            "--head-ref",
            head_sha,
            "--receipts-dir",
            str(receipts),
            "--record-evidence",
            "--engagement",
            eid,
            "--data-dir",
            str(data_dir),
            "--ac",
            "AC-1",
            "--json",
        ]
    )
    out_no_head = json.loads(capsys.readouterr().out)
    assert rc_no_head == 2
    assert out_no_head["ok"] is False
    assert "recorded_evidence" not in out_no_head
    assert fde_api.engagement_detail(data_dir, eid)["evidence"] == []

    # 2) 阴性对照：artifact_sha256 篡改必须拒录
    (receipts / "cold.json").write_text(
        json.dumps(
            _signed_receipt(
                {
                    "head_sha": head_sha,
                    "status": "passed",
                    "cache_cleared": True,
                    "first_screen_ms": 484.0,
                    "url_path": "/",
                }
            )
        ),
        encoding="utf-8",
    )
    (receipts / "scale.json").write_text(
        json.dumps(
            _signed_receipt(
                {
                    "head_sha": head_sha,
                    "status": "passed",
                    "data_scale": "full_prod_mirror",
                    "dataset_mb": 3442.5,
                    "failed_checks": 0,
                    "artifact_path": "rehearsal.log",
                    "artifact_sha256": "0" * 64,
                }
            )
        ),
        encoding="utf-8",
    )
    capsys.readouterr()
    rc_bad_art = bandi_cli.main(
        [
            "gate-branch",
            "--repo",
            str(repo),
            "--base-ref",
            base_sha,
            "--head-ref",
            head_sha,
            "--receipts-dir",
            str(receipts),
            "--record-evidence",
            "--engagement",
            eid,
            "--data-dir",
            str(data_dir),
            "--ac",
            "AC-1",
            "--json",
        ]
    )
    assert rc_bad_art == 2
    assert fde_api.engagement_detail(data_dir, eid)["evidence"] == []

    # 3) 正例：head_sha + receipt_sha256 + artifact_sha256 全部吻合 -> 成功落盘且门户 HON 转绿
    (receipts / "scale.json").write_text(
        json.dumps(
            _signed_receipt(
                {
                    "head_sha": head_sha,
                    "status": "passed",
                    "data_scale": "full_prod_mirror",
                    "dataset_mb": 3442.5,
                    "failed_checks": 0,
                    "artifact_path": "rehearsal.log",
                    "artifact_sha256": raw_log_sha,
                }
            )
        ),
        encoding="utf-8",
    )
    capsys.readouterr()
    rc_ok = bandi_cli.main(
        [
            "gate-branch",
            "--repo",
            str(repo),
            "--base-ref",
            base_sha,
            "--head-ref",
            head_sha,
            "--require-sha",
            "--receipts-dir",
            str(receipts),
            "--record-evidence",
            "--engagement",
            eid,
            "--data-dir",
            str(data_dir),
            "--ac",
            "AC-1",
            "--visibility",
            "client",
            "--evidence-id",
            "ev-gate-prod",
            "--json",
        ]
    )
    out_ok = json.loads(capsys.readouterr().out)
    assert rc_ok == 0
    assert out_ok["ok"] is True
    rec_ev = out_ok["recorded_evidence"]
    assert rec_ev["evidence_id"] == "ev-gate-prod"
    assert len(rec_ev["sha256"]) == 64
    assert rec_ev["fidelity"]["verified_by_runner"] is True
    assert rec_ev["fidelity"]["verification_source"] == "external_probe_receipt"
    assert rec_ev["fidelity"]["data_scale"] == "full_prod_mirror"
    assert rec_ev["fidelity"]["surface"] == "cold_browser"
    assert rec_ev["fidelity"]["dep_lock_verified"] is True

    all_evs = list(fde_api.engagement_detail(data_dir, eid)["evidence"])
    hon = exec_brief.build_client_honesty_disclosure(all_evs)
    assert hon["has_full_prod_mirror"] is True
    assert hon["has_cold_browser"] is True
    assert hon["has_dep_lock_verified"] is True
    assert hon["missing_dimensions"] == []
    assert hon["client_valid_evidence_count"] == 1
    assert hon["internal_valid_evidence_count"] == 0
    assert "external_probe_receipt" in hon["verification_sources"]


# ---------------------------------------------------------------- 3. B-017 & B-010: Pre-issue offline codes & invite URL normalization


def test_b017_preissue_both_offline_codes_enforce_submission_order_and_b010_invite_url(tmp_path: Path) -> None:
    """B-017：允许同快照预签 business + risk 离线码，提交核验仍严格保序；B-010：邀请 URL 剥离多余 /portal。"""
    import importlib.util

    spec = importlib.util.spec_from_file_location("fde_portal_admin_mod", REPO_ROOT / "scripts" / "fde_portal_admin.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod._build_invite_url("http://127.0.0.1:18086/portal", "tok123") == "http://127.0.0.1:18086/portal/?token=tok123"
    assert mod._build_invite_url("http://127.0.0.1:18086/portal/", "tok123") == "http://127.0.0.1:18086/portal/?token=tok123"
    assert mod._build_invite_url("http://127.0.0.1:18086", "tok123") == "http://127.0.0.1:18086/portal/?token=tok123"

    data_dir = tmp_path / "data"
    eid = _seed_active_engagement(data_dir, "eng-b017")
    fde_writer.record_evidence(data_dir, eid, evidence_id="ev-1", ac_ids=["AC-1"], kind="report", ref="ok.md", visibility="client")
    fde_writer.upsert_packet(data_dir, eid, evidence_ids=["ev-1"], status="ready")
    snap = portal_admin.publish_release(data_dir, eid, published_by="fde@local", now=NOW)

    # 业务未签前直接预签 business 与 risk 两步码 -> 两者均成功
    biz_code = portal_admin.issue_offline_go_live_code(
        data_dir, engagement_id=eid, email="boss@client.local", step="business", issued_by="fde@local", now=NOW
    )
    risk_code = portal_admin.issue_offline_go_live_code(
        data_dir, engagement_id=eid, email="tech@client.local", step="risk", issued_by="fde@local", now=NOW
    )
    assert biz_code.step == "business" and risk_code.step == "risk"

    # 同邮箱同时预签两步必须被 same_email 拒绝
    with pytest.raises(portal_approvals.ApprovalError) as same_exc:
        portal_admin.issue_offline_go_live_code(
            data_dir, engagement_id=eid, email="boss@client.local", step="risk", issued_by="fde@local", now=NOW
        )
    assert same_exc.value.code == "same_email"

    # 提交核验顺序仍严格强制先 business 后 risk：提前提交 risk 码必须失败
    with pytest.raises(portal_approvals.ApprovalError) as turn_exc:
        portal_approvals.approve_go_live(
            data_dir,
            engagement_id=eid,
            snapshot_sha256=snap.sha256,
            actor_email="tech@client.local",
            actor_role="client_approver",
            approval_role="risk",
            decision="approved",
            auth_mode="offline_code",
            offline_code_id=risk_code.code_id,
            offline_code=risk_code.code,
            signature_meaning="risk_signoff",
            signer_display_name="技术负责人",
            now=NOW + timedelta(minutes=1),
        )
    assert turn_exc.value.code == "wrong_step"

    # 先提交 business 码 -> 再提交预签的 risk 码一次闭环！
    portal_approvals.approve_go_live(
        data_dir,
        engagement_id=eid,
        snapshot_sha256=snap.sha256,
        actor_email="boss@client.local",
        actor_role="client_approver",
        approval_role="business",
        decision="approved",
        auth_mode="offline_code",
        offline_code_id=biz_code.code_id,
        offline_code=biz_code.code,
        signature_meaning="approval",
        signer_display_name="甲方老板",
        now=NOW + timedelta(minutes=2),
    )
    rec_risk = portal_approvals.approve_go_live(
        data_dir,
        engagement_id=eid,
        snapshot_sha256=snap.sha256,
        actor_email="tech@client.local",
        actor_role="client_approver",
        approval_role="risk",
        decision="approved",
        auth_mode="offline_code",
        offline_code_id=risk_code.code_id,
        offline_code=risk_code.code,
        signature_meaning="risk_signoff",
        signer_display_name="技术负责人",
        now=NOW + timedelta(minutes=3),
    )
    assert rec_risk.step == "risk" and rec_risk.decision == "approved"


# ---------------------------------------------------------------- 4. B-005: >32MB SQLite exempt while >32MB CSV still blocked


def test_b005_large_sqlite_exempt_from_32mb_cap_while_large_csv_blocked(tmp_path: Path) -> None:
    """B-005：超 32 MB SQLite 只读元数据雷达顺利通过且零行抽样；超 32 MB CSV 仍被 file_too_large 阻断。"""
    db_path = tmp_path / "prod_big.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, user_phone TEXT, amount REAL)")
    conn.execute("INSERT INTO orders VALUES (1, '13800138000', 99.5)")
    conn.commit()
    conn.close()
    # 用只读尾部零字节扩展文件逻辑体积至 >33 MiB（SQLite 只读头/页树完全合法且毫秒级落盘）
    with db_path.open("r+b") as fh:
        fh.truncate(33 * 1024 * 1024)
    assert db_path.stat().st_size > intake_radar.MAX_DATA_FILE_BYTES

    card = intake_radar.run_radar_data(db_path)
    assert card["sources_count"] == 1
    src = card["sources"][0]
    assert src["format"] == "sqlite_schema_only"
    assert src["tables_count"] == 1
    assert src["pii_column_hits_count"] == 1
    assert src["file_size_bytes"] == 33 * 1024 * 1024
    assert "13800138000" not in json.dumps(card, ensure_ascii=False)

    big_csv = tmp_path / "huge.csv"
    with big_csv.open("wb") as fh:
        fh.write(b"a,b\n1,2\n")
        fh.truncate(33 * 1024 * 1024)
    with pytest.raises(intake_radar.IntakeRadarError) as csv_exc:
        intake_radar.run_radar_data(big_csv)
    assert csv_exc.value.code == "file_too_large"


# ---------------------------------------------------------------- 5. B-003 & B-009: Polyglot lock binding + gitignored dist receipt


def test_b003_polyglot_lock_binding_and_b009_gitignored_dist_external_receipt(tmp_path: Path) -> None:
    """B-003：混编仓 pytest 绝不误绑 frontend/package-lock.json；B-009：gitignored frontend/dist 走外部受信 build_dist 回执。"""
    repo = tmp_path / "polyglot"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev")
    (repo / ".gitignore").write_text("frontend/dist/\n", encoding="utf-8")
    (repo / "backend" / "tests").mkdir(parents=True)
    (repo / "backend" / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    (repo / "backend" / "tests" / "test_ok.py").write_text("def test_one():\n    assert True\n", encoding="utf-8")
    (repo / "frontend" / "src").mkdir(parents=True)
    (repo / "frontend" / "package.json").write_text('{"name":"fe"}\n', encoding="utf-8")
    (repo / "frontend" / "package-lock.json").write_text('{"lockfileVersion":3,"packages":{}}\n', encoding="utf-8")
    (repo / "frontend" / "src" / "main.tsx").write_text("export const x = 1;\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")

    res = verifier_scaffold.scaffold_verifier_config(repo, write=False)
    assert res["runner"] == "pytest"
    # B-003：Python 无锁文件时绝不可误选 frontend/package-lock.json
    assert res["detected_lock_file"] == ""
    assert "dep_lock_check" not in res["verify_json"]["hooks"]
    # B-009：frontend/dist 未被 Git 跟踪 -> 生成外部受信 build_dist 回执模式而非必挂的 dist_dir 检查
    bd_cfg = res["verify_json"]["hooks"]["build_dist"]
    assert bd_cfg == {"source_dirs": ["frontend/src"], "receipt_path": "build_dist.json"}

    # 用 gate-branch 验证外部 build_dist 回执：源码哈希吻合通过，修改源码后未重算则失败
    (repo / ".bandi").mkdir()
    (repo / ".bandi" / "verify.json").write_text(json.dumps(res["verify_json"]), encoding="utf-8")
    _git(repo, "add", ".bandi/verify.json")
    _git(repo, "commit", "-m", "add verify config")
    base_sha = _git(repo, "rev-parse", "HEAD")

    (repo / "frontend" / "src" / "main.tsx").write_text("export const x = 2;\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "update fe")
    head_sha = _git(repo, "rev-parse", "HEAD")

    src_tree_sha = gate_branch._compute_dirs_tree_sha256(repo, ["frontend/src"])
    rcpts = tmp_path / "rcpts"
    rcpts.mkdir()
    (rcpts / "build_dist.json").write_text(
        json.dumps(
            _signed_receipt(
                {
                    "head_sha": head_sha,
                    "status": "passed",
                    "dist_sha256": "a" * 64,
                    "source_tree_sha256": src_tree_sha,
                }
            )
        ),
        encoding="utf-8",
    )
    rep_ok = gate_branch.run_gate_branch(repo, base_ref=base_sha, head_ref=head_sha, receipts_dir=rcpts, run_docker=False)
    assert rep_ok["hooks"]["build_dist"]["status"] == "passed"
    assert rep_ok["hooks"]["build_dist"]["mode"] == "external_receipt"

    # 阴性对照：source_tree_sha256 过期 -> failed
    (rcpts / "build_dist.json").write_text(
        json.dumps(
            _signed_receipt(
                {
                    "head_sha": head_sha,
                    "status": "passed",
                    "dist_sha256": "a" * 64,
                    "source_tree_sha256": "b" * 64,
                }
            )
        ),
        encoding="utf-8",
    )
    rep_stale = gate_branch.run_gate_branch(repo, base_ref=base_sha, head_ref=head_sha, receipts_dir=rcpts, run_docker=False)
    assert rep_stale["hooks"]["build_dist"]["status"] == "failed"


# ---------------------------------------------------------------- 6. B-012, B-016, B-001, B-002, B-004, B-006, B-008 & Frontend Guards


def test_b012_b016_honesty_counts_dedup_publish_warnings_and_auto_sha(tmp_path: Path) -> None:
    """B-012 / B-016：HON 分列客户/内部证据计数与标点归一化去重、release_preview 过期提醒、evidence-add 自动算本地文件 SHA-256。"""
    data_dir = tmp_path / "data"
    eid = _seed_active_engagement(data_dir, "eng-b012")
    local_report = tmp_path / "report.md"
    local_report.write_text("# Final Report\n", encoding="utf-8")
    expected_sha = hashlib.sha256(local_report.read_bytes()).hexdigest()

    # 通过 fde CLI evidence-add --ref <本地文件> 省略 --sha256 -> 自动算 64 位 SHA-256
    from scripts import fde as fde_cli

    rc_ev = fde_cli.main(
        [
            "--data-dir",
            str(data_dir),
            "evidence-add",
            eid,
            "--id",
            "ev-auto-sha",
            "--ac",
            "AC-1",
            "--kind",
            "report",
            "--ref",
            str(local_report),
            "--fidelity-scale",
            "full_prod_mirror",
            "--unverified-gap",
            "待执行 3.6GB 全量实跑！",
        ]
    )
    assert rc_ev == 0
    ev_loaded = fde_store.load_evidence(data_dir, eid, "ev-auto-sha")
    assert ev_loaded.sha256 == expected_sha

    # 切成 client 可见 + 再加一条仅标点不同的重复 gap 客户证据 + 一条 internal 单元证据
    portal_admin.set_evidence_visibility(data_dir, engagement_id=eid, evidence_id="ev-auto-sha", visibility="client")
    fde_writer.record_evidence(
        data_dir,
        eid,
        evidence_id="ev-client-dup",
        ac_ids=["AC-1"],
        kind="report",
        ref="final.md",
        visibility="client",
        fidelity={"data_scale": "synthetic_demo", "surface": "unit", "unverified_gaps": ["待执行 3.6GB 全量实跑"]},
    )
    fde_writer.record_evidence(
        data_dir,
        eid,
        evidence_id="ev-internal-unit",
        ac_ids=["AC-1"],
        kind="unit",
        ref="unit.log",
        visibility="internal",
        fidelity={"data_scale": "synthetic_demo", "surface": "unit"},
        _runner_verified=True,
    )

    all_evs = list(fde_api.engagement_detail(data_dir, eid)["evidence"])
    hon = exec_brief.build_client_honesty_disclosure(all_evs)
    assert hon["client_valid_evidence_count"] == 2
    assert hon["internal_valid_evidence_count"] == 1
    assert hon["valid_evidence_count"] == 3
    assert "full_prod_mirror" in hon["self_declared_dimensions"]
    assert "尚未经班底运行器或受信探针回执验真" in hon["honesty_statement"]
    # B-016：两条仅标点差异的缺口被归一化去重为 1 条
    assert len(hon["explicit_unverified_gaps"]) == 1

    # B-012：release_preview 返回含待办/过期表述客户证据的 publish_warnings
    prev = portal_admin.release_preview(data_dir, eid)
    assert any("ev-auto-sha" in w for w in prev["publish_warnings"])


def test_b001_b002_b004_b006_b008_and_frontend_structural_guards(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """P3 全家桶：统一版本常量、sqlite:////tmp 白名单、eng create --activate、DP-02-PII 精确行号与双前端源码守卫。"""
    # B-001 & B-006：版本号统一（v4.10.0 与 OpenAPI/CLI 单源同步）
    assert bandi_cli.BANDI_DISPLAY_VERSION == "4.10.0"
    server_entry_src = (REPO_ROOT / "v2" / "fde" / "server_entry.py").read_text(encoding="utf-8")
    assert "v4.3 现代 ASGI 运行时" not in server_entry_src
    assert "BANDI_DISPLAY_VERSION" in server_entry_src
    asgi_src = (REPO_ROOT / "v2" / "fde" / "asgi_app.py").read_text(encoding="utf-8")
    assert f'version="{bandi_cli.BANDI_DISPLAY_VERSION}"' in asgi_src

    # B-002：放行 sqlite:////tmp/...，拒绝宿主机路径与含 ..
    ok_env = patch_docker_runner.validate_container_tmp_env({"TEST_DATABASE_URL": "sqlite:////tmp/app/test.db"})
    assert ok_env == [("TEST_DATABASE_URL", "sqlite:////tmp/app/test.db")]
    for bad_val in ("sqlite:////var/lib/prod.db", "sqlite:////tmp/../etc/passwd", "sqlite:////tmp/a.db?mode=rw"):
        with pytest.raises(ValueError):
            patch_docker_runner.validate_container_tmp_env({"TEST_DATABASE_URL": bad_val})

    # B-004：eng create --activate 一步激活
    from scripts import fde as fde_cli

    data_dir = tmp_path / "data_b004"
    capsys.readouterr()
    rc_act = fde_cli.main(
        [
            "--data-dir",
            str(data_dir),
            "--json",
            "eng",
            "create",
            "--tenant",
            "t1",
            "--engagement",
            "eng-fast",
            "--customer",
            "客户",
            "--title",
            "一步激活",
            "--nda",
            "NDA-1",
            "--sow",
            "SOW-1",
            "--dri",
            "dri@c.local",
            "--compliance",
            "internal",
            "--activate",
        ]
    )
    assert rc_act == 0
    created = json.loads(capsys.readouterr().out)
    assert created["engagement"]["stage"] == "discovery"

    # B-008：DP-02-PII 精确报实际命中行号（第 4 行）而非 :1
    ws = tmp_path / "ws_b008"
    ws.mkdir()
    src_file = ws / "mod.py"
    src_file.write_text("a = 1\nb = 2\nc = 3\nEMAIL = 'leak@example.com'\n", encoding="utf-8")
    t0 = patch_tier0_ast.verify_patch_tier0(
        ws,
        changed_files=["mod.py"],
        added_lines_by_file={"mod.py": [(1, "a = 1"), (2, "b = 2"), (3, "c = 3"), (4, "EMAIL = 'leak@example.com'")]},
    )
    pii_blockers = [b for b in t0["blockers"] if b["rule"] == "DP-02-PII"]
    assert pii_blockers and pii_blockers[0]["line"] == 4

    # B-011 / B-013 / B-014 / B-016 / B-017 双前端源码结构守卫
    admin_view = (REPO_ROOT / "fde-ui" / "src" / "views" / "AdminView.tsx").read_text(encoding="utf-8")
    assert 'data-testid="panel-pre-cutover"' in admin_view and "getPreCutoverChecklist" in admin_view and "savePreCutoverChecklist" in admin_view
    rel_panel = (REPO_ROOT / "fde-ui" / "src" / "components" / "ReleasePanel.tsx").read_text(encoding="utf-8")
    assert "release-stale-client-evidence-warn" in rel_panel
    ui_css = (REPO_ROOT / "fde-ui" / "src" / "styles.css").read_text(encoding="utf-8")
    assert "@media (max-width: 1120px)" in ui_css
    boss_extras = (REPO_ROOT / "fde-portal" / "src" / "PortalBossExtras.tsx").read_text(encoding="utf-8")
    assert "whiteSpace: 'nowrap'" in boss_extras
    assert "portal-honesty-self-declared-note" in boss_extras
    assert "portal-honesty-tech-counts" in boss_extras
    portal_pages = (
        (REPO_ROOT / "fde-portal" / "src" / "portalPages.tsx").read_text(encoding="utf-8")
        + "\n"
        + (REPO_ROOT / "fde-portal" / "src" / "portalRoutePages.tsx").read_text(encoding="utf-8")
    )
    assert "data-full-sha256" in portal_pages
