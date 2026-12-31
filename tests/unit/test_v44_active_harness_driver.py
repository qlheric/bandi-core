"""v4.4 Change 1（v44-active-harness-driver）主动式交付驱动器、原生 CLI 收编与证据真伪标签回归测试。"""

from __future__ import annotations

import http.client
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import api as fde_api  # noqa: E402
from v2.fde import evidence_fidelity as fde_fidelity  # noqa: E402
from v2.fde import harness_driver as fde_harness  # noqa: E402
from v2.fde import http_app  # noqa: E402
from v2.fde import models as fde_models  # noqa: E402
from v2.fde import pg_repository as fde_pg_repo  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.fde import team_auth as fde_team_auth  # noqa: E402
from v2.fde import writer as fde_writer  # noqa: E402
from v2.portal import approvals as portal_approvals, snapshots as portal_snapshots  # noqa: E402


def _seed_active_engagement(data_dir: Path, eid: str = "e-v44") -> None:
    fde_writer.create_engagement(
        data_dir,
        tenant_id="t1",
        engagement_id=eid,
        customer="测试企业",
        title="v4.4 主动式 Harness 试炼",
        data_level="L2",
    )
    fde_writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-1",
        sow_ref="SOW-1",
        client_dri="boss@client.local",
        compliance_path="internal-private",
        actor="fde@local",
    )
    fde_writer.create_ard(
        data_dir,
        eid,
        problem="消除临时脚本并诚实披露验证环境",
        scope="核心交付闭环",
        non_goals=["不改外部生产库"],
        acceptance=[
            {"ac_id": "AC-1", "statement": "功能与性能达标", "verification": "pytest + cold browser"},
        ],
    )
    fde_writer.lock_ard(data_dir, eid)


# ---------------------------------------------------------------- Group 1: Evidence Fidelity

def test_fidelity_validation_blocks_bad_enums_scrubs_pii_and_prevents_runner_spoofing() -> None:
    # 阴性 1：非法枚举 fail-closed 拦截
    with pytest.raises(ValueError, match="data_scale"):
        fde_fidelity.normalize_fidelity({"data_scale": "production_ish"})
    with pytest.raises(ValueError, match="surface"):
        fde_fidelity.normalize_fidelity({"surface": "magic"})
    with pytest.raises(ValueError, match="未定义字段"):
        fde_fidelity.normalize_fidelity({"unknown_field": 1})

    # 阴性 2：人工自填 verified_by_runner=True 必须被服务端忽略并强制压回 False
    manual = fde_fidelity.normalize_fidelity(
        {
            "data_scale": "full_prod_mirror",
            "surface": "cold_browser",
            "time_regime": "cross_regime",
            "dep_lock_verified": True,
            "verified_by_runner": True,
            "unverified_gaps": [
                "联系 boss@secret.com 或 13812345678 检查 C:\\Users\\admin\\prod.db 权限",
            ],
        },
        verified_by_runner=False,
    )
    assert manual["verified_by_runner"] is False
    assert manual["data_scale"] == "full_prod_mirror"
    assert manual["dep_lock_verified"] is True
    gap_text = manual["unverified_gaps"][0]
    assert "boss@secret.com" not in gap_text
    assert "13812345678" not in gap_text
    assert "C:\\Users\\admin\\prod.db" not in gap_text

    # 阳性：服务端显式 verified_by_runner=True 才可置真
    runner = fde_fidelity.normalize_fidelity({"surface": "unit"}, verified_by_runner=True)
    assert runner["verified_by_runner"] is True
    assert runner["surface"] == "unit"
    assert runner["data_scale"] == "unknown"


def test_fidelity_gap_summary_distinguishes_demo_only_vs_full_verified() -> None:
    # 演示小库 + 单测 + 无依赖锁 → 必须亮诚实披露红/黄旗
    demo_summary = fde_fidelity.summarize_fidelity_gaps(
        [
            {
                "evidence_id": "ev-demo",
                "invalidated_by": "",
                "stale_after_ard_revision": False,
                "fidelity": {
                    "data_scale": "synthetic_demo",
                    "surface": "unit",
                    "time_regime": "intraday",
                    "dep_lock_verified": False,
                    "verified_by_runner": False,
                    "unverified_gaps": ["未在 3.6GB 全量库冷重算"],
                },
            }
        ]
    )
    assert demo_summary["honesty_banner_required"] is True
    assert "missing_full_scale" in demo_summary["missing_dimensions"]
    assert "missing_cold_browser" in demo_summary["missing_dimensions"]
    assert "missing_dep_lock" in demo_summary["missing_dimensions"]
    assert "self_declared_only" in demo_summary["missing_dimensions"]
    assert demo_summary["demo_only_evidence_ids"] == ["ev-demo"]
    assert demo_summary["explicit_unverified_gaps"] == ["未在 3.6GB 全量库冷重算"]

    # 全量镜像 + 冷开首屏 + 依赖锁 + 运行器实证 + 无显式缺口 → 缺口清零
    full_summary = fde_fidelity.summarize_fidelity_gaps(
        [
            {
                "evidence_id": "ev-full",
                "invalidated_by": "",
                "stale_after_ard_revision": False,
                "fidelity": {
                    "data_scale": "full_prod_mirror",
                    "surface": "cold_browser",
                    "time_regime": "cross_regime",
                    "dep_lock_verified": True,
                    "verified_by_runner": True,
                    "unverified_gaps": [],
                },
            }
        ]
    )
    assert full_summary["missing_dimensions"] == []
    assert full_summary["honesty_banner_required"] is False
    assert full_summary["self_declared_only"] is False


def test_evidence_fidelity_file_and_sqlite_ha_legacy_compat_and_writer_guard(tmp_path: Path) -> None:
    _seed_active_engagement(tmp_path, "e-compat")

    # 1) 历史老 JSON 缺失 fidelity 键 → File-First 读取零异常
    legacy_path = fde_store.engagement_dir(tmp_path, "e-compat") / "evidence" / "ev-legacy.json"
    legacy_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_path.write_text(
        json.dumps(
            {
                "evidence_id": "ev-legacy",
                "engagement_id": "e-compat",
                "ac_ids": ["AC-1"],
                "kind": "report",
                "ref": "reports/legacy.md",
                "sha256": "a" * 64,
                "visibility": "internal",
            }
        ),
        encoding="utf-8",
    )
    loaded_legacy = fde_store.load_evidence(tmp_path, "e-compat", "ev-legacy")
    assert loaded_legacy.fidelity == {}

    # 2) writer.record_evidence 阻断外部自伪造 verified_by_runner=True，并持久化合法 fidelity
    ev = fde_writer.record_evidence(
        tmp_path,
        "e-compat",
        evidence_id="ev-manual",
        ac_ids=["AC-1"],
        kind="report",
        ref="reports/manual.md",
        sha256="b" * 64,
        fidelity={
            "data_scale": "synthetic_demo",
            "surface": "api",
            "verified_by_runner": True,  # 必须被压回 False
            "unverified_gaps": ["未跑真机冷开浏览器"],
        },
    )
    assert ev.fidelity["verified_by_runner"] is False
    reloaded = fde_store.load_evidence(tmp_path, "e-compat", "ev-manual")
    assert reloaded.fidelity["data_scale"] == "synthetic_demo"
    assert reloaded.fidelity["verified_by_runner"] is False

    # 3) engagement_detail 只读派生 fidelity_summary
    detail = fde_api.engagement_detail(tmp_path, "e-compat")
    assert detail["fidelity_summary"]["honesty_banner_required"] is True
    assert "missing_full_scale" in detail["fidelity_summary"]["missing_dimensions"]

    # 4) SQLite-HA 仓储读写新旧记录均兼容
    ha_repo = fde_pg_repo.PostgresStateRepository(dialect="sqlite", sqlite_path=tmp_path / "ha.sqlite")
    ha_repo.ensure_schema()
    try:
        ha_repo.save_evidence(ev)
        ha_loaded = ha_repo.load_evidence("e-compat", "ev-manual")
        assert ha_loaded.fidelity["data_scale"] == "synthetic_demo"
        assert ha_loaded.fidelity["verified_by_runner"] is False
    finally:
        ha_repo.close()


# ---------------------------------------------------------------- Group 2: Active Harness State Driver & HTTP /next

def _http_get_json(
    host: str, port: int, path: str, headers: dict[str, str] | None = None
) -> tuple[int, dict[str, Any]]:
    conn = http.client.HTTPConnection(host, port, timeout=5)
    try:
        conn.request("GET", path, headers=headers or {})
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        return resp.status, json.loads(raw) if raw else {}
    finally:
        conn.close()


def test_harness_next_state_transitions_and_client_rework_precedence(tmp_path: Path) -> None:
    eid = "e-flow"
    # 1) draft → intake_gate
    fde_writer.create_engagement(
        tmp_path, tenant_id="t1", engagement_id=eid, customer="客户甲", title="主流程验证", data_level="L2"
    )
    p1 = fde_harness.derive_next_action(tmp_path, eid)
    assert p1["phase"] == "intake_gate" and p1["priority"] == "blocker"
    assert p1["read_only_derived"] is True

    # 2) activate 后无 ARD → discovery_and_ard
    fde_writer.activate_engagement(
        tmp_path, eid, nda_ref="N1", sow_ref="S1", client_dri="boss@c.local", compliance_path="priv"
    )
    p2 = fde_harness.derive_next_action(tmp_path, eid, workspace="/repo/demo")
    assert p2["phase"] == "discovery_and_ard"
    assert any("bandi discover" in cmd for cmd in p2["recommended_commands"])

    # 3) 建并锁 ARD 后未覆盖 AC → ac_delivery
    fde_writer.create_ard(
        tmp_path,
        eid,
        problem="核心交付",
        scope="范围",
        non_goals=["不改外部"],
        acceptance=[{"ac_id": "AC-1", "statement": "首屏 < 3s", "verification": "cold browser"}],
    )
    fde_writer.lock_ard(tmp_path, eid)
    p3 = fde_harness.derive_next_action(tmp_path, eid, workspace="/repo/demo")
    assert p3["phase"] == "ac_delivery" and p3["target_ac_ids"] == ["AC-1"]
    assert any("bandi deliver" in cmd for cmd in p3["recommended_commands"])

    # 4) 仅用演示库证据覆盖 AC 并组装 packet → 仍显式暴露 fidelity_gaps & honesty_banner_required=True
    fde_writer.record_evidence(
        tmp_path,
        eid,
        evidence_id="ev-demo-1",
        ac_ids=["AC-1"],
        kind="report",
        ref="reports/demo.md",
        sha256="c" * 64,
        visibility="client",
        fidelity={"data_scale": "synthetic_demo", "surface": "unit"},
    )
    fde_store.save_packet(
        tmp_path, fde_models.GoLivePacket(engagement_id=eid, status="ready", evidence_ids=("ev-demo-1",))
    )
    p4 = fde_harness.derive_next_action(tmp_path, eid)
    assert p4["phase"] == "fidelity_and_packet"
    assert p4["honesty_banner_required"] is True
    assert p4["ready_for_full_production"] is False
    assert "missing_full_scale" in p4["fidelity_gaps"]["missing_dimensions"]

    # 5) 发布快照并由客户驳回 AC-1 → client_rework 必须压倒所有正常阶段，且 prepare_ac_rework 作废旧证据
    snap = portal_snapshots.publish_release(tmp_path, eid, published_by="fde@local")
    portal_approvals.approve_ac(
        tmp_path,
        engagement_id=eid,
        ac_id="AC-1",
        actor_email="boss@c.local",
        actor_role="client_approver",
        snapshot_sha256=snap.sha256,
        decision="rejected",
        comment="冷开首屏耗时 68 秒不可接受",
        now=datetime(2026, 12, 31, 9, 0, tzinfo=timezone.utc),
    )
    p5 = fde_harness.derive_next_action(tmp_path, eid)
    assert p5["phase"] == "client_rework" and p5["priority"] == "critical"
    assert p5["target_ac_ids"] == ["AC-1"]
    assert any("bandi rework" in cmd for cmd in p5["recommended_commands"])
    assert "68 秒" in p5["why"]

    rework_res = fde_harness.prepare_ac_rework(tmp_path, eid, "AC-1", actor="fde@local")
    assert rework_res["invalidated_evidence_ids"] == ["ev-demo-1"]
    assert "冷开首屏耗时 68 秒不可接受" in rework_res["suggested_instruction"]


def test_http_harness_next_endpoint_auth_scope_and_portal_only_isolation(tmp_path: Path) -> None:
    import threading

    _seed_active_engagement(tmp_path, "e-http-next")
    _seed_active_engagement(tmp_path, "e-other")

    # 1) 内部 Console 正常 200 + 越权 Scope 403
    app = http_app.FdeApp(data_dir=tmp_path, require_read_auth=True)
    scoped_op = fde_team_auth.create_operator(
        tmp_path,
        operator_id="op-limited",
        email="limited@local",
        name="受限顾问",
        role="fde",
        engagement_scopes=["e-other"],
    )
    srv = http_app.make_fde_server(app, host="127.0.0.1", port=0, portal_only=False)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        host, port = srv.server_address[0], srv.server_address[1]
        st_ok, body_ok = _http_get_json(
            host, port, "/api/fde/engagements/e-http-next/next", headers={"X-Console-Token": app.get_token()}
        )
        assert st_ok == 200
        assert body_ok["next"]["phase"] == "ac_delivery"
        assert body_ok["next"]["engagement_id"] == "e-http-next"

        st_forbid, body_forbid = _http_get_json(
            host, port, "/api/fde/engagements/e-http-next/next", headers={"X-Console-Token": scoped_op["token"]}
        )
        assert st_forbid == 403 and body_forbid["error"]["code"] == "engagement_scope_forbidden"
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=3)

    # 2) portal_only=True 必须严格 404
    srv_p = http_app.make_fde_server(app, host="127.0.0.1", port=0, portal_only=True)
    tp = threading.Thread(target=srv_p.serve_forever, daemon=True)
    tp.start()
    try:
        host, port = srv_p.server_address[0], srv_p.server_address[1]
        st_404, _ = _http_get_json(
            host, port, "/api/fde/engagements/e-http-next/next", headers={"X-Console-Token": app.get_token()}
        )
        assert st_404 == 404
    finally:
        srv_p.shutdown()
        srv_p.server_close()
        tp.join(timeout=3)


# ---------------------------------------------------------------- Group 3: Native CLI Consolidation & apply-pack --dry-run

def _init_temp_git_repo(repo_dir: Path) -> Path:
    import subprocess

    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "app.py").write_text("def greet() -> str:\n    return 'hello'\n", encoding="utf-8")
    env = {
        "PATH": __import__("os").environ.get("PATH", ""),
        "SystemRoot": __import__("os").environ.get("SystemRoot", ""),
        "GIT_AUTHOR_NAME": "Bandi Test",
        "GIT_AUTHOR_EMAIL": "test@bandi.local",
        "GIT_COMMITTER_NAME": "Bandi Test",
        "GIT_COMMITTER_EMAIL": "test@bandi.local",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "add", "app.py"],
        ["git", "commit", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo_dir, env=env, check=True, capture_output=True)
    return repo_dir


def test_native_cli_deliver_takeover_pack_export_dry_run_rework_and_next(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import subprocess
    from v2 import bandi_cli
    from v2.fde import ac_worker

    data_dir = tmp_path / "data"
    repo_dir = _init_temp_git_repo(tmp_path / "target-repo")
    eid = "e-cli-v44"
    _seed_active_engagement(data_dir, eid)

    # 1) bandi next --json
    rc_next = bandi_cli.main(["next", "--engagement", eid, "--data-dir", str(data_dir), "--workspace", str(repo_dir), "--json"])
    assert rc_next == 0
    out_next = json.loads(capsys.readouterr().out)
    assert out_next["ok"] is True and out_next["next"]["phase"] == "ac_delivery"

    # 2) bandi deliver（JSON 数组补丁文件）
    patch_json = tmp_path / "patch.json"
    patch_json.write_text(
        json.dumps([{"path": "app.py", "search": "return 'hello'", "replace": "return 'hello-v44'"}]),
        encoding="utf-8",
    )
    rc_del = bandi_cli.main(
        [
            "deliver",
            "--engagement", eid,
            "--ac", "AC-1",
            "--data-dir", str(data_dir),
            "--mode", "local_patch_proposal",
            "--workspace", str(repo_dir),
            "--patch-file", str(patch_json),
            "--actor", "builder@local",
            "--json",
        ]
    )
    assert rc_del == 0
    out_del = json.loads(capsys.readouterr().out)
    assert out_del["ok"] is True
    parent_rid = out_del["ac_run"]["run_id"]
    # 严守隔离：目标仓保持 0 字节改动
    assert "hello-v44" not in (repo_dir / "app.py").read_text(encoding="utf-8")

    # 3) bandi takeover（SEARCH/REPLACE 文本补丁文件，派生子 run 并绑定 patch_author_actor）
    patch_sr = tmp_path / "patch_sr.txt"
    patch_sr.write_text(
        "FILE: app.py\n<<<<<<< SEARCH\nreturn 'hello'\n=======\nreturn 'hello-takeover'\n>>>>>>> REPLACE\n",
        encoding="utf-8",
    )
    rc_tk = bandi_cli.main(
        [
            "takeover",
            "--engagement", eid,
            "--run-id", parent_rid,
            "--workspace", str(repo_dir),
            "--data-dir", str(data_dir),
            "--patch-file", str(patch_sr),
            "--actor", "takeover-eng@local",
            "--json",
        ]
    )
    assert rc_tk == 0
    out_tk = json.loads(capsys.readouterr().out)
    child_rid = out_tk["ac_run"]["run_id"]
    assert child_rid != parent_rid
    assert out_tk["ac_run"]["parent_run_id"] == parent_rid
    assert out_tk["ac_run"]["patch_author_actor"] == "takeover-eng@local"

    # 4) 阴性：未通过独立四眼复核的 run 导出补丁包必须失败（退出码 2）
    pack_zip = tmp_path / "out" / f"{child_rid}.zip"
    rc_pe_bad = bandi_cli.main(
        [
            "pack-export",
            "--engagement", eid,
            "--run-id", child_rid,
            "--data-dir", str(data_dir),
            "--out", str(pack_zip),
            "--json",
        ]
    )
    assert rc_pe_bad == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert not pack_zip.exists()

    # 5) 独立四眼复核通过后，bandi pack-export --verify 成功
    ac_worker.review_ac_run(
        data_dir,
        eid,
        child_rid,
        decision="approved",
        review_note="独立四眼核验通过",
        reviewer_actor="independent-qa@local",
    )
    rc_pe_ok = bandi_cli.main(
        [
            "pack-export",
            "--engagement", eid,
            "--run-id", child_rid,
            "--data-dir", str(data_dir),
            "--out", str(pack_zip),
            "--verify",
            "--json",
        ]
    )
    assert rc_pe_ok == 0
    out_pe = json.loads(capsys.readouterr().out)
    assert out_pe["ok"] is True and out_pe["verification"]["ok"] is True
    assert pack_zip.is_file()

    # 6) bandi apply-pack --dry-run 预检通过且对目标仓库零字节修改、零分支创建
    branches_before = subprocess.check_output(["git", "branch", "--list"], cwd=repo_dir, text=True)
    rc_dry = bandi_cli.main(
        [
            "apply-pack",
            str(pack_zip),
            "--target-repo", str(repo_dir),
            "--git-branch", "feat/v44-dry-check",
            "--dry-run",
            "--json",
        ]
    )
    assert rc_dry == 0
    out_dry = json.loads(capsys.readouterr().out)
    assert out_dry["ok"] is True and out_dry["dry_run"] is True and out_dry["mutated_target_repo"] is False
    assert out_dry["planned_files"] == ["app.py"]
    assert subprocess.check_output(["git", "branch", "--list"], cwd=repo_dir, text=True) == branches_before
    assert subprocess.check_output(["git", "status", "--porcelain"], cwd=repo_dir, text=True) == ""
    assert "hello-takeover" not in (repo_dir / "app.py").read_text(encoding="utf-8")

    # 7) 阴性：目标仓 .git/config 注入高危 fsmonitor → --dry-run 必须 fail-closed 拦截
    git_cfg = repo_dir / ".git" / "config"
    orig_cfg = git_cfg.read_text(encoding="utf-8")
    git_cfg.write_text(orig_cfg + "\n[core]\n\tfsmonitor = evil.sh\n", encoding="utf-8")
    try:
        rc_dry_bad = bandi_cli.main(
            [
                "apply-pack",
                str(pack_zip),
                "--target-repo", str(repo_dir),
                "--git-branch", "feat/v44-dry-bad",
                "--dry-run",
                "--json",
            ]
        )
        assert rc_dry_bad == 2
        assert json.loads(capsys.readouterr().out)["ok"] is False
    finally:
        git_cfg.write_text(orig_cfg, encoding="utf-8")

    # 8) bandi rework 命令行作废旧证据并返回整改指令
    fde_writer.record_evidence(
        data_dir, eid, evidence_id="ev-for-rework", ac_ids=["AC-1"], kind="report", ref="r.md", sha256="d" * 64
    )
    rc_rw = bandi_cli.main(
        [
            "rework",
            "--engagement", eid,
            "--ac", "AC-1",
            "--data-dir", str(data_dir),
            "--reason", "客户指出首屏超时",
            "--actor", "fde-cli@local",
            "--json",
        ]
    )
    assert rc_rw == 0
    out_rw = json.loads(capsys.readouterr().out)
    assert out_rw["ok"] is True
    assert out_rw["rework"]["invalidated_evidence_ids"] == ["ev-for-rework"]
    assert "客户指出首屏超时" in out_rw["rework"]["suggested_instruction"]

    # 9) D-032：scripts/fde.py ac-dispatch 也支持 local_patch_proposal 与 --patch-file
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import fde as fde_cli_mod

    rc_fde = fde_cli_mod.main(
        [
            "ac-dispatch",
            "--data-dir", str(data_dir),
            "--json",
            eid,
            "--ac", "AC-1",
            "--mode", "local_patch_proposal",
            "--workspace", str(repo_dir),
            "--patch-file", str(patch_json),
        ]
    )
    assert rc_fde == 0
    out_fde = json.loads(capsys.readouterr().out)
    assert out_fde["ac_run"]["mode"] == "local_patch_proposal"
    assert out_fde["ac_run"]["status"] == "completed"


# ---------------------------------------------------------------- Group 4: MCP bandi_next_action & Portable Skill

def test_mcp_bandi_next_action_readonly_scope_and_portable_skill(tmp_path: Path) -> None:
    from v2.fde import mcp_streamable_http as mcp_srv

    _seed_active_engagement(tmp_path, "e-mcp-next")
    _seed_active_engagement(tmp_path, "e-mcp-other")

    # 1) tools/list 暴露只读 bandi_next_action，且 A2A Agent Card 同步声明
    tools = mcp_srv.build_mcp_tool_definitions()
    next_tool = next((t for t in tools if t["name"] == "bandi_next_action"), None)
    assert next_tool is not None
    assert next_tool["annotations"]["readOnlyHint"] is True
    assert next_tool["annotations"]["destructiveHint"] is False
    card = mcp_srv.build_a2a_agent_card("http://127.0.0.1:18086")
    assert any(s["id"] == "active_harness_next_action" for s in card["skills"])
    assert card["honestBoundaries"]["mutatesCoreDeliveryState"] is False
    assert card["honestBoundaries"]["secondStateMachine"] is False

    # 2) 授权操作员无状态调用 tools/call bandi_next_action 返回与 derive_next_action 同构载荷且零写盘
    reg = mcp_srv.McpSessionRegistry(tmp_path)
    full_actor = fde_team_auth.ActorContext(
        operator_id="op-full",
        email="fde@local",
        role="fde_lead",
        auth_kind="operator_token",
        engagement_scopes=(),
    )
    before_files = sorted(
        str(p.relative_to(tmp_path))
        for p in tmp_path.rglob("*")
        if p.is_file() and ".mcp-invocations" not in p.name
    )
    st, body, _hdrs = mcp_srv.handle_mcp_jsonrpc(
        tmp_path,
        {
            "jsonrpc": "2.0",
            "id": 101,
            "method": "tools/call",
            "params": {"name": "bandi_next_action", "arguments": {"engagement_id": "e-mcp-next", "workspace": "/ws"}},
        },
        actor=full_actor,
        session_registry=reg,
    )
    assert st == 200 and body is not None and "result" in body
    structured = body["result"]["structuredContent"]
    assert structured["phase"] == "ac_delivery"
    assert structured["engagement_id"] == "e-mcp-next"
    assert structured["read_only_derived"] is True
    assert structured["honesty_banner_required"] is True
    after_files = sorted(
        str(p.relative_to(tmp_path))
        for p in tmp_path.rglob("*")
        if p.is_file() and ".mcp-invocations" not in p.name
    )
    assert after_files == before_files

    # 3) 阴性：越权 engagement_scopes 操作员必须被 403 拒绝
    scoped_actor = fde_team_auth.ActorContext(
        operator_id="op-scoped",
        email="scoped@local",
        role="fde",
        auth_kind="operator_token",
        engagement_scopes=("e-mcp-other",),
    )
    st_403, body_403, _ = mcp_srv.handle_mcp_jsonrpc(
        tmp_path,
        {
            "jsonrpc": "2.0",
            "id": 102,
            "method": "tools/call",
            "params": {"name": "bandi_next_action", "arguments": {"engagement_id": "e-mcp-next"}},
        },
        actor=scoped_actor,
        session_registry=reg,
    )
    assert st_403 == 403 and body_403 is not None and "error" in body_403

    # 4) 便携 Skill 协议文档存在且覆盖全部必需命令与红线锚点
    skill_path = REPO_ROOT / "skills" / "bandi-harness-driver" / "SKILL.md"
    assert skill_path.is_file()
    skill_txt = skill_path.read_text(encoding="utf-8")
    for token in (
        "bandi next",
        "bandi deliver",
        "bandi takeover",
        "bandi pack-export",
        "bandi apply-pack",
        "bandi rework",
        "bandi_next_action",
        "verified_by_runner",
        "fidelity_gaps",
    ):
        assert token in skill_txt, f"SKILL.md 缺少关键协议项：{token}"


# ---------------------------------------------------------------- Group 5: HTTP raw_patch_text, Promote Fidelity & UI Guards

def test_http_dispatch_raw_patch_text_promote_fidelity_and_line_caps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    from v2.fde import ac_worker

    data_dir = tmp_path / "data"
    repo_dir = _init_temp_git_repo(tmp_path / "ws-repo")
    eid = "e-ui-patch"
    _seed_active_engagement(data_dir, eid)
    monkeypatch.setenv("BANDI_ALLOWED_INTAKE_ROOTS", str(repo_dir))

    app = http_app.FdeApp(data_dir=data_dir, require_read_auth=True)
    srv = http_app.make_fde_server(app, host="127.0.0.1", port=0, portal_only=False)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        host, port = srv.server_address[0], srv.server_address[1]
        # 1) 获取允许工作区 token（脱敏不泄露绝对路径）
        st_ws, ws_body = _http_get_json(
            host,
            port,
            f"/api/fde/allowed-workspaces?engagement_id={eid}",
            headers={"X-Console-Token": app.get_token()},
        )
        assert st_ws == 200
        ext_ws = next(w["workspace_id"] for w in ws_body["workspaces"] if w["workspace_id"] != ".")

        # 2) POST .../ac-runs/dispatch 传入 raw_patch_text（SEARCH/REPLACE）
        payload = json.dumps(
            {
                "ac_id": "AC-1",
                "mode": "local_patch_proposal",
                "workspace": ext_ws,
                "raw_patch_text": "FILE: app.py\n<<<<<<< SEARCH\nreturn 'hello'\n=======\nreturn 'hello-ui-import'\n>>>>>>> REPLACE\n",
            }
        ).encode("utf-8")
        conn = http.client.HTTPConnection(host, port, timeout=10)
        try:
            conn.request(
                "POST",
                f"/api/fde/engagements/{eid}/ac-runs/dispatch",
                body=payload,
                headers={
                    "X-Console-Token": app.get_token(),
                    "Content-Type": "application/json",
                    "Content-Length": str(len(payload)),
                },
            )
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()
        assert resp.status == 201
        rid = body["ac_run"]["run_id"]
        assert body["ac_run"]["status"] == "completed"
        # 原工作区 0 改动
        assert "hello-ui-import" not in (repo_dir / "app.py").read_text(encoding="utf-8")

        # 3) 独立四眼批准并晋升证据（无 Tier-1 Docker 实跑时服务端强制 verified_by_runner=False）
        ac_worker.review_ac_run(
            data_dir,
            eid,
            rid,
            decision="approved",
            review_note="四眼核验通过",
            reviewer_actor="qa-reviewer@local",
        )
        promoted = ac_worker.promote_ac_run_to_evidence(
            data_dir,
            eid,
            rid,
            actor="fde@local",
            fidelity={"data_scale": "partial_sample", "verified_by_runner": True},
        )
        assert promoted["evidence"]["fidelity"]["data_scale"] == "partial_sample"
        assert promoted["evidence"]["fidelity"]["verified_by_runner"] is False

        # 4) 确定性只读枚举（deterministic_workspace_check）绝不冒充运行器测试实证；
        #    仅 Tier-1 隔离测试实跑通过且未越界声明高规格生产维度时，服务端才置 verified_by_runner=True
        det = ac_worker.dispatch_ac_run(
            data_dir, eid, ac_id="AC-1", mode="deterministic_workspace_check", workspace=repo_dir, actor="builder@local"
        )
        det_rid = det["ac_run"]["run_id"]
        ac_worker.review_ac_run(
            data_dir, eid, det_rid, decision="approved", review_note="确定性检查核验通过", reviewer_actor="qa-reviewer@local"
        )
        det_prom = ac_worker.promote_ac_run_to_evidence(data_dir, eid, det_rid, actor="fde@local")
        assert det_prom["evidence"]["fidelity"] == {}

        # 4b) 构造已通过 Tier-1 隔离测试的补丁执行，验证合法 unit 晋升置 True，而夹带 full_prod_mirror 强制降级 False
        from v2.fde import ac_worker_review

        def _seed_tier1_passed_run(tag: str, search_val: str) -> str:
            res = ac_worker.dispatch_ac_run(
                data_dir,
                eid,
                ac_id="AC-1",
                mode="local_patch_proposal",
                workspace=repo_dir,
                patch_edits=[{"path": "app.py", "search": "return 'hello'", "replace": f"return '{search_val}'"}],
                actor="builder@local",
            )
            rrid = res["ac_run"]["run_id"]
            run_file = ac_worker._run_path(data_dir, eid, rrid)
            rec = json.loads(run_file.read_text(encoding="utf-8"))
            rec["patch_proposal"]["tier1_report"] = {"executed": True, "passed": True, "status": "passed", "runner": "pytest"}
            rec["execution_sha256"] = ac_worker._canonical_sha256(ac_worker._execution_core(rec))
            run_file.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
            ac_worker.review_ac_run(
                data_dir, eid, rrid, decision="approved", review_note=f"T1 核验 {tag}", reviewer_actor="qa-reviewer@local"
            )
            return rrid

        t1_ok_rid = _seed_tier1_passed_run("ok", "hello-t1-ok")
        t1_prom_ok = ac_worker_review.promote_ac_run_to_evidence(data_dir, eid, t1_ok_rid, actor="fde@local")
        assert t1_prom_ok["evidence"]["fidelity"]["verified_by_runner"] is True
        assert t1_prom_ok["evidence"]["fidelity"]["surface"] == "unit"

        t1_spoof_rid = _seed_tier1_passed_run("spoof", "hello-t1-spoof")
        t1_prom_spoof = ac_worker_review.promote_ac_run_to_evidence(
            data_dir,
            eid,
            t1_spoof_rid,
            actor="fde@local",
            fidelity={"data_scale": "full_prod_mirror", "surface": "cold_browser", "dep_lock_verified": True},
        )
        assert t1_prom_spoof["evidence"]["fidelity"]["verified_by_runner"] is False
        assert t1_prom_spoof["evidence"]["fidelity"]["data_scale"] == "full_prod_mirror"
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=3)

    # 5) 核心文件行数红线与前端懒加载/Portal 隔离守卫
    caps = {
        "v2/fde/ac_worker.py": 700,
        "v2/fde/patch_sandbox.py": 650,
        "v2/fde/worker_runtime.py": 1350,
        "v2/portal/http_api.py": 840,
        "v2/console/fde_routes.py": 760,
        "fde-ui/src/components/AcWorkerPanel.tsx": 450,
    }
    for rel, limit in caps.items():
        n = len((REPO_ROOT / rel).read_text(encoding="utf-8").splitlines())
        assert n <= limit, f"{rel} 超过上限 {limit}：{n} 行"
    assert (REPO_ROOT / "fde-ui" / "src" / "components" / "PatchImportModal.tsx").is_file()
    portal_types = (REPO_ROOT / "fde-portal" / "src" / "types.ts").read_text(encoding="utf-8")
    assert "fidelity_summary" not in portal_types


# ---------------------------------------------------------------- Group 6: 三方会审专项防回归测试（F1-F8）

def test_review_hardening_reconcile_visibility_invalidation_and_puzzle_piece_defense(tmp_path: Path) -> None:
    from v2.fde import event_reconcile
    from v2.portal import admin as portal_admin

    eid = "e-rev-f123"
    _seed_active_engagement(tmp_path, eid)
    fid_in = {
        "data_scale": "partial_sample",
        "surface": "api",
        "time_regime": "intraday",
        "dep_lock_verified": False,
        "unverified_gaps": [
            r"路径含空格 C:\Program Files\Client App\prod.db 与 ~/secret/token.pem 以及 /data/prod/dump.sql 待补验",
        ],
    }
    ev = fde_writer.record_evidence(
        tmp_path, eid, evidence_id="ev-f2", ac_ids=["AC-1"], kind="report", ref="r.md", sha256="1" * 64, fidelity=fid_in
    )
    # F8：增强路径脱敏（Windows 带空格路径 + ~/ + /data/）
    scrubbed = ev.fidelity["unverified_gaps"][0]
    assert "Program Files" not in scrubbed
    assert "~/secret/token.pem" not in scrubbed
    assert "/data/prod/dump.sql" not in scrubbed

    # F1：event_reconcile 对带 fidelity 字段的新证据零报错且一致
    rec_report = event_reconcile.reconcile_engagement(tmp_path, eid)
    assert rec_report["clean"] is True
    assert rec_report["legacy_errors"] == []

    # F2：切换 visibility（internal→client）与作废证据均完整保留 fidelity
    ev_client = portal_admin.set_evidence_visibility(
        tmp_path, engagement_id=eid, evidence_id="ev-f2", visibility="client", actor_email="fde@local"
    )
    assert ev_client.fidelity["data_scale"] == "partial_sample"
    assert ev_client.fidelity["surface"] == "api"
    ev_inv = fde_writer.invalidate_evidence(tmp_path, eid, "ev-f2", invalidated_by="fde@local", reason="rework")
    assert ev_inv.fidelity["data_scale"] == "partial_sample"
    assert ev_inv.fidelity["surface"] == "api"

    # F3：防跨证据“拼图漂绿”—— 人工自述 full_prod_mirror + 运行器实证 synthetic_demo 绝不可清零缺口
    puzzle = fde_fidelity.summarize_fidelity_gaps(
        [
            {
                "evidence_id": "ev-self-claimed",
                "invalidated_by": "",
                "stale_after_ard_revision": False,
                "fidelity": {
                    "data_scale": "full_prod_mirror",
                    "surface": "cold_browser",
                    "dep_lock_verified": True,
                    "verified_by_runner": False,
                    "unverified_gaps": [],
                },
            },
            {
                "evidence_id": "ev-runner-demo",
                "invalidated_by": "",
                "stale_after_ard_revision": False,
                "fidelity": {
                    "data_scale": "synthetic_demo",
                    "surface": "cold_browser",
                    "dep_lock_verified": False,
                    "verified_by_runner": True,
                    "unverified_gaps": [],
                },
            },
        ]
    )
    assert puzzle["honesty_banner_required"] is True
    assert puzzle["has_full_prod_mirror"] is False
    assert puzzle["has_cold_browser"] is False  # synthetic_demo 上的 cold_browser 不算生产冷开
    assert puzzle["has_dep_lock_verified"] is False
    assert set(puzzle["missing_dimensions"]) == {"missing_full_scale", "missing_cold_browser", "missing_dep_lock"}
    assert puzzle["self_declared_dimensions"] == ["cold_browser", "dep_lock_verified", "full_prod_mirror"]

    # F8：load_fidelity_compat 对字符串 "false" 绝不误判为 True
    compat = fde_fidelity.load_fidelity_compat({"verified_by_runner": "false", "data_scale": "full_prod_mirror"})
    assert compat["verified_by_runner"] is False

    # F8：SQLite-HA 仓储中无 fidelity 键的历史 JSON 直接读取仍兼容返回 {}
    ha_repo = fde_pg_repo.PostgresStateRepository(dialect="sqlite", sqlite_path=tmp_path / "ha-legacy.sqlite")
    ha_repo.ensure_schema()
    try:
        ha_repo.put_document(
            "evidence",
            f"{eid}:ev-ha-old",
            eid,
            {
                "evidence_id": "ev-ha-old",
                "engagement_id": eid,
                "ac_ids": ["AC-1"],
                "kind": "report",
                "ref": "old.md",
                "sha256": "e" * 64,
                "visibility": "internal",
            },
        )
        loaded_old = ha_repo.load_evidence(eid, "ev-ha-old")
        assert loaded_old.fidelity == {}
    finally:
        ha_repo.close()


def test_review_hardening_rework_progression_rejected_runs_shell_safety_and_explicit_gaps(tmp_path: Path) -> None:
    from v2.fde import ac_worker

    eid = "e-rev-f456"
    repo_dir = _init_temp_git_repo(tmp_path / "repo")
    _seed_active_engagement(tmp_path, eid)

    # 1) 客户驳回 → client_rework → rework 后推进 ac_delivery → deliver → independent_review → review → pack_and_apply → promote → portal_publish_and_signoff
    fde_writer.record_evidence(
        tmp_path, eid, evidence_id="ev-v1", ac_ids=["AC-1"], kind="report", ref="v1.md", sha256="2" * 64, visibility="client"
    )
    fde_store.save_packet(tmp_path, fde_models.GoLivePacket(engagement_id=eid, status="ready", evidence_ids=("ev-v1",)))
    snap = portal_snapshots.publish_release(tmp_path, eid, published_by="fde@local")
    portal_approvals.approve_ac(
        tmp_path,
        engagement_id=eid,
        ac_id="AC-1",
        actor_email="boss@client.local",
        actor_role="client_approver",
        snapshot_sha256=snap.sha256,
        decision="rejected",
        comment="需要修复边界条件",
        now=datetime(2026, 12, 31, 9, 0, tzinfo=timezone.utc),
    )
    assert fde_harness.derive_next_action(tmp_path, eid)["phase"] == "client_rework"

    # 执行 rework 后绝不再卡死在 client_rework，应流转至 ac_delivery（critical）
    fde_harness.prepare_ac_rework(tmp_path, eid, "AC-1", actor="fde@local")
    after_rework = fde_harness.derive_next_action(tmp_path, eid, workspace="; rm -rf /")
    assert after_rework["phase"] == "ac_delivery"
    assert after_rework["priority"] == "critical"
    assert after_rework["target_ac_ids"] == ["AC-1"]
    # F5：危险 shell 元字符被兜底为 <workspace> 且显式附带 --data-dir
    assert all("; rm -rf" not in c for c in after_rework["recommended_commands"])
    assert any("<workspace>" in c and "--data-dir" in c for c in after_rework["recommended_commands"])

    # F6：被人类四眼驳回的 run 绝不卡死在 independent_review
    bad_run = ac_worker.dispatch_ac_run(
        tmp_path,
        eid,
        ac_id="AC-1",
        mode="local_patch_proposal",
        workspace=repo_dir,
        patch_edits=[{"path": "app.py", "search": "return 'hello'", "replace": "return 'hello-bad'"}],
        actor="builder@local",
    )
    ac_worker.review_ac_run(
        tmp_path,
        eid,
        bad_run["ac_run"]["run_id"],
        decision="rejected",
        review_note="未处理空输入",
        reviewer_actor="qa-reviewer@local",
    )
    assert fde_harness.derive_next_action(tmp_path, eid)["phase"] == "ac_delivery"

    # 投递修复 → independent_review → 批准 → pack_and_apply → 晋升新证据 + 更新 packet → portal_publish_and_signoff
    good_run = ac_worker.dispatch_ac_run(
        tmp_path,
        eid,
        ac_id="AC-1",
        mode="local_patch_proposal",
        workspace=repo_dir,
        patch_edits=[{"path": "app.py", "search": "return 'hello'", "replace": "return 'hello-fixed'"}],
        actor="builder@local",
    )
    good_rid = good_run["ac_run"]["run_id"]
    assert fde_harness.derive_next_action(tmp_path, eid)["phase"] == "independent_review"
    ac_worker.review_ac_run(
        tmp_path, eid, good_rid, decision="approved", review_note="修复核验通过", reviewer_actor="qa-reviewer@local"
    )
    assert fde_harness.derive_next_action(tmp_path, eid)["phase"] == "pack_and_apply"
    prom = ac_worker.promote_ac_run_to_evidence(tmp_path, eid, good_rid, actor="fde@local")
    new_ev_id = prom["evidence"]["evidence_id"]
    # packet 仍指向旧作废证据 → 提示 packet-save 更新
    p_pkt = fde_harness.derive_next_action(tmp_path, eid)
    assert p_pkt["phase"] == "fidelity_and_packet"
    assert any("packet-save" in c for c in p_pkt["recommended_commands"])
    fde_store.save_packet(tmp_path, fde_models.GoLivePacket(engagement_id=eid, status="ready", evidence_ids=(new_ev_id,)))
    p_pub = fde_harness.derive_next_action(tmp_path, eid)
    assert p_pub["phase"] == "portal_publish_and_signoff"
    assert any("evidence set-visibility" in c for c in p_pub["recommended_commands"])
    assert any("release publish" in c for c in p_pub["recommended_commands"])

    # F8：prepare_ac_rework 非法 ac_id 抛出 FdeWriteError("invalid") 而非未捕获 ValueError
    with pytest.raises(fde_writer.FdeWriteError) as exc_info:
        fde_harness.prepare_ac_rework(tmp_path, eid, "../bad")
    assert exc_info.value.code == "invalid"

    # F6：missing_dims=[] 但 explicit_unverified_gaps 非空时不输出“尚有 0 项”且给出可执行命令
    eid_exp = "e-rev-explicit-gap"
    _seed_active_engagement(tmp_path, eid_exp)
    fde_store.save_evidence(
        tmp_path,
        fde_models.Evidence(
            evidence_id="ev-full-gap",
            engagement_id=eid_exp,
            ac_ids=("AC-1",),
            kind="report",
            ref="full.md",
            sha256="3" * 64,
            visibility="client",
            fidelity={
                "data_scale": "full_prod_mirror",
                "surface": "cold_browser",
                "time_regime": "cross_regime",
                "dep_lock_verified": True,
                "verified_by_runner": True,
                "unverified_gaps": ["月末结转批处理待下次窗口验证"],
            },
        ),
    )
    fde_store.save_packet(tmp_path, fde_models.GoLivePacket(engagement_id=eid_exp, status="ready", evidence_ids=("ev-full-gap",)))
    p_exp = fde_harness.derive_next_action(tmp_path, eid_exp)
    assert p_exp["phase"] == "fidelity_and_packet"
    assert "尚有 0 项" not in p_exp["headline"]
    assert len(p_exp["recommended_commands"]) >= 1


def test_review_hardening_worktree_dry_run_parity_atomic_pack_export_and_cli_subprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import hashlib
    import subprocess
    from v2 import bandi_cli, bandi_cli_harness
    from v2.fde import ac_worker, patch_git_apply, patch_handoff_pack

    # F8：严格 JSON 解析支持 {"patch_edits": [...]} 与 {"edits": [...]} 并拒绝尾随垃圾
    assert len(bandi_cli_harness.parse_patch_edits_input('{"patch_edits": [{"path": "a.py", "search": "x", "replace": "y"}]}')) == 1
    assert len(bandi_cli_harness.parse_patch_edits_input('{"edits": [{"path": "a.py", "search": "x", "replace": "y"}]}')) == 1
    with pytest.raises(ValueError):
        bandi_cli_harness.parse_patch_edits_input('[{"path": "a.py", "search": "x", "replace": "y"}]\ntrailing-junk')

    data_dir = tmp_path / "data"
    repo_dir = _init_temp_git_repo(tmp_path / "dirty-repo")
    eid = "e-rev-f78"
    _seed_active_engagement(data_dir, eid)

    # 产出四眼批准的补丁包
    run_res = ac_worker.dispatch_ac_run(
        data_dir,
        eid,
        ac_id="AC-1",
        mode="local_patch_proposal",
        workspace=repo_dir,
        patch_edits=[{"path": "app.py", "search": "return 'hello'", "replace": "return 'hello-wt'"}],
        actor="builder@local",
    )
    rid = run_res["ac_run"]["run_id"]
    ac_worker.review_ac_run(data_dir, eid, rid, decision="approved", review_note="OK", reviewer_actor="qa@local")

    # F8：pack-export --verify 验签失败时绝不残留任何 ZIP / tmp 文件
    out_dir = tmp_path / "atomic-out"
    bad_zip = out_dir / "should-not-exist.zip"
    monkeypatch.setattr(
        patch_handoff_pack,
        "verify_patch_handoff_pack",
        lambda *_a, **_kw: {"ok": False, "error": "simulated_verify_fail"},
    )
    rc_fail = bandi_cli.main(
        ["pack-export", "--engagement", eid, "--run-id", rid, "--data-dir", str(data_dir), "--out", str(bad_zip), "--verify", "--json"]
    )
    assert rc_fail == 2
    capsys.readouterr()
    assert not bad_zip.exists()
    assert list(out_dir.glob("*")) == []
    monkeypatch.undo()

    # 正常导出补丁包
    good_zip = out_dir / "good.zip"
    assert (
        bandi_cli.main(
            ["pack-export", "--engagement", eid, "--run-id", rid, "--data-dir", str(data_dir), "--out", str(good_zip), "--verify", "--json"]
        )
        == 0
    )
    capsys.readouterr()

    # F7：主工作区存在未提交脏改动（修改 app.py）时，--worktree --dry-run 仍针对 HEAD 对象验真通过，
    # 且不改主工作区、不建 worktree、不改 .git/index 字节！
    (repo_dir / "app.py").write_text("def greet() -> str:\n    return 'dirty-uncommitted'\n", encoding="utf-8")
    idx_file = repo_dir / ".git" / "index"
    idx_sha_before = hashlib.sha256(idx_file.read_bytes()).hexdigest()
    wt_dir = tmp_path / "wt-never-created"
    dry_res = patch_git_apply.dry_run_apply_patch_handoff_pack(
        good_zip, repo_dir, git_branch="feat/wt-dry-parity", worktree_dir=wt_dir
    )
    assert dry_res["ok"] is True
    assert dry_res["isolated_worktree"] is True
    assert not wt_dir.exists()
    assert "dirty-uncommitted" in (repo_dir / "app.py").read_text(encoding="utf-8")
    assert hashlib.sha256(idx_file.read_bytes()).hexdigest() == idx_sha_before

    # F8：真实子进程 CLI 验真（bandi --help / bandi next / fde evidence-add --fidelity-* / fde ac-dispatch 失败退出码 2）
    proc_help = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "bandi.py"), "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert proc_help.returncode == 0
    for cmd_name in ("next", "deliver", "takeover", "pack-export", "apply-pack", "rework"):
        assert cmd_name in proc_help.stdout

    proc_ev = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "fde.py"),
            "evidence-add",
            eid,
            "--data-dir",
            str(data_dir),
            "--id",
            "ev-cli-fid",
            "--ac",
            "AC-1",
            "--kind",
            "report",
            "--ref",
            "reports/cli.md",
            "--fidelity-scale",
            "partial_sample",
            "--fidelity-surface",
            "api",
            "--unverified-gap",
            "未覆盖盘后批处理",
            "--json",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert proc_ev.returncode == 0
    ev_json = json.loads(proc_ev.stdout)["evidence"]
    assert ev_json["fidelity"]["data_scale"] == "partial_sample"
    assert ev_json["fidelity"]["verified_by_runner"] is False

    # ac-dispatch 传入触发 Tier-0 语法失败的补丁 → 返回退出码 2 且 JSON 中 status=failed（与 bandi deliver 一致）
    bad_patch_file = tmp_path / "bad_patch.json"
    bad_patch_file.write_text(
        json.dumps([{"path": "app.py", "search": "return 'dirty-uncommitted'", "replace": "def broken(:"}]),
        encoding="utf-8",
    )
    proc_bad_disp = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "fde.py"),
            "ac-dispatch",
            eid,
            "--data-dir",
            str(data_dir),
            "--ac",
            "AC-1",
            "--mode",
            "local_patch_proposal",
            "--workspace",
            str(repo_dir),
            "--patch-file",
            str(bad_patch_file),
            "--json",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert proc_bad_disp.returncode == 2
    assert json.loads(proc_bad_disp.stdout)["ac_run"]["status"] == "failed"

    # F8：MCP bandi_next_action 全目录文件 SHA-256 严格只读验证
    from v2.fde import mcp_streamable_http as mcp_srv

    def _dir_digests(base: Path) -> dict[str, str]:
        return {
            str(p.relative_to(base)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(base.rglob("*"))
            if p.is_file() and ".mcp-invocations" not in p.name
        }

    digests_before = _dir_digests(data_dir)
    reg = mcp_srv.McpSessionRegistry(data_dir)
    actor = fde_team_auth.ActorContext(
        operator_id="op-ro", email="fde@local", role="fde_lead", auth_kind="operator_token", engagement_scopes=()
    )
    st_mcp, body_mcp, _ = mcp_srv.handle_mcp_jsonrpc(
        data_dir,
        {"jsonrpc": "2.0", "id": 999, "method": "tools/call", "params": {"name": "bandi_next_action", "arguments": {"engagement_id": eid}}},
        actor=actor,
        session_registry=reg,
    )
    assert st_mcp == 200 and body_mcp is not None and "result" in body_mcp
    assert _dir_digests(data_dir) == digests_before
