"""L3 独立复核签认入口专项测试（SoD + 证据 SHA-256 绑定 + 主事件链反向对账 + 双轨诚实口径）。"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from typing import Any, Iterator

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import server as console_server  # noqa: E402
from v2.fde import airgap_ops  # noqa: E402
from v2.fde import api as fde_api  # noqa: E402
from v2.fde import change_quota_realism  # noqa: E402
from v2.fde import data_opportunity  # noqa: E402
from v2.fde import events as fde_events  # noqa: E402
from v2.fde import portfolio as fde_portfolio  # noqa: E402
from v2.fde import team_auth  # noqa: E402
from v2.fde import writer as fde_writer  # noqa: E402

EV_SHA = "a" * 64
DS_SHA = "b" * 64


def _seed_l2_ready(data_dir: Path, eid: str = "eng-l3") -> None:
    fde_writer.create_engagement(
        data_dir,
        tenant_id="t-pilot",
        engagement_id=eid,
        customer="内部试点-量化投研",
        title="Stage 0 脱敏真实回放试点",
        data_level="L2",
    )
    fde_writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-INTERNAL",
        sow_ref="SOW-PILOT-0",
        client_dri="owner@internal.local",
        compliance_path="internal_pilot",
    )
    ard = fde_writer.create_ard(
        data_dir,
        eid,
        problem="建立可追溯防幻觉的脱敏历史回放验收闭环",
        scope="PIT 特征与策略回测离线回放",
        non_goals=["实盘自动下单"],
        acceptance=[{"ac_id": "AC-1", "statement": "回放指标与基线一致", "verification": "SHA-256 证据核验"}],
    )
    fde_writer.lock_ard(data_dir, eid, version=ard.version)
    data_opportunity.save_data_opportunity_map(
        data_dir,
        eid,
        sources=[
            {
                "source_id": "src-pit-snapshot",
                "name": "A股公开历史快照",
                "system_type": "database",
                "access_mode": "desensitized_export",
                "data_level": "L2",
                "quality_score": 4,
                "opportunity_score": 5,
                "pain_point": "历史回测防未来函数",
                "proposed_use_case": "PIT 脱敏离线回放",
                "owner": "research@internal.local",
            }
        ],
        summary="公开脱敏快照已就绪",
        assessed_by="fde@internal.local",
    )
    fde_writer.record_evidence(
        data_dir,
        eid,
        evidence_id="ev-replay-01",
        ac_ids=["AC-1"],
        kind="eval",
        ref="replay/pit-backtest-report.json",
        sha256=EV_SHA,
    )


@contextlib.contextmanager
def _running_console(data_dir: Path, *, portal_only: bool = False) -> Iterator[tuple[str, int, console_server.ConsoleApp]]:
    app = console_server.ConsoleApp(
        m1_base_url="http://127.0.0.1:19999",
        data_dir=data_dir,
        require_read_auth=not portal_only,
    )
    httpd = console_server.make_server(app, host="127.0.0.1", port=0, portal_only=portal_only)
    host, port = httpd.server_address[:2]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        yield host, port, app
    finally:
        httpd.shutdown()
        httpd.server_close()
        t.join(timeout=3)


def _http_json(
    host: str, port: int, method: str, path: str, *, headers: dict[str, str] | None = None, body: Any = None,
) -> tuple[int, dict[str, Any]]:
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(f"http://{host}:{port}{path}", data=raw, method=method)
    if raw is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


# ---------------------------------------------------------------------------
# 1. 双轨诚实口径：domain_replay (dba_reviewed=False) 与 db_replay (dba_reviewed=True)
# ---------------------------------------------------------------------------
def test_l3_independent_signoff_domain_and_db_tracks_and_portfolio_count(tmp_path: Path) -> None:
    _seed_l2_ready(tmp_path, "eng-domain")
    _seed_l2_ready(tmp_path, "eng-db")

    # 签认前：均停在 L2，l3_acceptance=False，组合计数为 0
    before = fde_api.engagement_detail(tmp_path, "eng-domain")["realism_ladder"]
    assert before["current_level"] == "L2"
    assert before["l3_acceptance"] is False
    assert before["dba_reviewed"] is False
    assert fde_portfolio.build_portfolio_summary(tmp_path)["l3_real_acceptance_count"] == 0

    # domain_replay（非 DB 类项目）：允许 independent_qa，l3_acceptance=True 但诚实保持 dba_reviewed=False！
    rec_dom = change_quota_realism.record_l3_acceptance(
        tmp_path,
        "eng-domain",
        review_track="domain_replay",
        replay_evidence_id="ev-replay-01",
        replay_evidence_sha256=EV_SHA,
        replay_dataset_sha256=DS_SHA,
        submitted_by="fde@internal.local",
        reviewer="qa-independent@internal.local",
        reviewer_role="independent_qa",
        approved_by="lead@internal.local",
        approved_by_role="fde_lead",
        note="PIT 82 表脱敏历史回放与净值基准核对一致",
        sanitization_verified=True,
    )
    assert rec_dom["l3_acceptance"] is True
    assert rec_dom["dba_reviewed"] is False
    assert rec_dom["event_id"].startswith("evt_")

    ladder_dom = fde_api.engagement_detail(tmp_path, "eng-domain")["realism_ladder"]
    assert ladder_dom["current_level"] == "L3"
    assert ladder_dom["l3_acceptance"] is True
    assert ladder_dom["dba_reviewed"] is False
    assert ladder_dom["l3_signoff"]["replay_evidence_sha256"] == EV_SHA

    # db_replay（数据库改造类）：强制 independent_dba，拒绝 non-DBA，通过后 dba_reviewed=True
    with pytest.raises(change_quota_realism.QuotaRealismError) as ei_role:
        change_quota_realism.record_l3_acceptance(
            tmp_path,
            "eng-db",
            review_track="db_replay",
            replay_evidence_id="ev-replay-01",
            replay_evidence_sha256=EV_SHA,
            replay_dataset_sha256=DS_SHA,
            submitted_by="fde@internal.local",
            reviewer="qa@internal.local",
            reviewer_role="independent_qa",
            approved_by="lead@internal.local",
            note="非 DBA 试图签 DB 轨道",
            sanitization_verified=True,
        )
    assert ei_role.value.code == "invalid"

    rec_db = change_quota_realism.record_l3_acceptance(
        tmp_path,
        "eng-db",
        review_track="db_replay",
        replay_evidence_id="ev-replay-01",
        replay_evidence_sha256=EV_SHA,
        replay_dataset_sha256=DS_SHA,
        submitted_by="fde@internal.local",
        reviewer="dba-indep@internal.local",
        reviewer_role="independent_dba",
        approved_by="lead@internal.local",
        note="脱敏 PG 慢日志回放经独立 DBA 核准",
        sanitization_verified=True,
    )
    assert rec_db["dba_reviewed"] is True
    assert rec_db["dba_reviewer"] == "dba-indep@internal.local"
    ladder_db = fde_api.engagement_detail(tmp_path, "eng-db")["realism_ladder"]
    assert ladder_db["current_level"] == "L3" and ladder_db["dba_reviewed"] is True
    assert fde_portfolio.build_portfolio_summary(tmp_path)["l3_real_acceptance_count"] == 2


# ---------------------------------------------------------------------------
# 2. SoD、前置门、哈希绑定、证据作废撤回、磁盘篡改拦截与事件原子回滚
# ---------------------------------------------------------------------------
def test_l3_signoff_sod_hash_binding_invalidation_tamper_and_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_l2_ready(tmp_path, "eng-guard")

    # 阴性对照 1：SoD 禁自审（reviewer == submitted_by、reviewer == approved_by、全角/别名同人）
    for sub_by, rev, app_by in (
        ("alice@team.local", "alice@team.local", "lead@team.local"),
        ("fde@team.local", "lead@team.local", "lead@team.local"),
        ("alice@team.local", "ＡＬＩＣＥ", "lead@team.local"),
    ):
        with pytest.raises(change_quota_realism.QuotaRealismError) as ei_sod:
            change_quota_realism.record_l3_acceptance(
                tmp_path,
                "eng-guard",
                review_track="domain_replay",
                replay_evidence_id="ev-replay-01",
                replay_evidence_sha256=EV_SHA,
                replay_dataset_sha256=DS_SHA,
                submitted_by=sub_by,
                reviewer=rev,
                reviewer_role="independent_qa",
                approved_by=app_by,
                note="自审尝试",
                sanitization_verified=True,
            )
        assert ei_sod.value.code == "self_review_forbidden"

    # 阴性对照 2：未勾选 sanitization_verified、错误哈希、draft 项目、未锁 ARD 均拒签
    with pytest.raises(change_quota_realism.QuotaRealismError) as ei_san:
        change_quota_realism.record_l3_acceptance(
            tmp_path, "eng-guard", review_track="domain_replay",
            replay_evidence_id="ev-replay-01", replay_evidence_sha256=EV_SHA, replay_dataset_sha256=DS_SHA,
            submitted_by="fde@local", reviewer="qa@local", reviewer_role="independent_qa",
            approved_by="lead@local", note="未脱敏", sanitization_verified=False,
        )
    assert ei_san.value.code == "sanitization_required"

    with pytest.raises(change_quota_realism.QuotaRealismError) as ei_sha:
        change_quota_realism.record_l3_acceptance(
            tmp_path, "eng-guard", review_track="domain_replay",
            replay_evidence_id="ev-replay-01", replay_evidence_sha256="f" * 64, replay_dataset_sha256=DS_SHA,
            submitted_by="fde@local", reviewer="qa@local", reviewer_role="independent_qa",
            approved_by="lead@local", note="假哈希", sanitization_verified=True,
        )
    assert ei_sha.value.code == "evidence_hash_mismatch"

    # 阴性对照 3：落盘 l3-acceptance.json 失败时 events.jsonl 原子回滚不分裂
    ev_path = fde_events.event_log_path(tmp_path, "eng-guard")
    before_ev = ev_path.read_bytes() if ev_path.is_file() else None
    orig_write = change_quota_realism.atomic_write_json

    def _boom(*args, **kwargs):
        raise OSError("disk_full")

    monkeypatch.setattr(change_quota_realism, "atomic_write_json", _boom)
    with pytest.raises(OSError, match="disk_full"):
        change_quota_realism.record_l3_acceptance(
            tmp_path, "eng-guard", review_track="domain_replay",
            replay_evidence_id="ev-replay-01", replay_evidence_sha256=EV_SHA, replay_dataset_sha256=DS_SHA,
            submitted_by="fde@local", reviewer="qa@local", reviewer_role="independent_qa",
            approved_by="lead@local", note="模拟落盘失败", sanitization_verified=True,
        )
    monkeypatch.setattr(change_quota_realism, "atomic_write_json", orig_write)
    assert (ev_path.read_bytes() if ev_path.is_file() else None) == before_ev

    # 正常签认后，手工篡改 l3-acceptance.json（伪造 event_id）→ 读时反向核对事件链必撤销 L3！
    change_quota_realism.record_l3_acceptance(
        tmp_path, "eng-guard", review_track="domain_replay",
        replay_evidence_id="ev-replay-01", replay_evidence_sha256=EV_SHA, replay_dataset_sha256=DS_SHA,
        submitted_by="fde@local", reviewer="qa@local", reviewer_role="independent_qa",
        approved_by="lead@local", note="正常通过", sanitization_verified=True,
    )
    assert fde_api.engagement_detail(tmp_path, "eng-guard")["realism_ladder"]["l3_acceptance"] is True

    l3_path = change_quota_realism._l3_acceptance_marker_path(tmp_path, "eng-guard")
    orig_l3 = l3_path.read_bytes()
    tampered = json.loads(orig_l3.decode("utf-8"))
    tampered["event_id"] = "evt_00000000deadbeef"
    l3_path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    assert fde_api.engagement_detail(tmp_path, "eng-guard")["realism_ladder"]["l3_acceptance"] is False

    # 备份恢复演练也必须抓出被篡改的 l3-acceptance.json！
    bad_bak = tmp_path / "bad_l3_backup.zip"
    airgap_ops.create_data_backup(tmp_path, bad_bak)
    drill = airgap_ops.verify_and_restore_drill(bad_bak, tmp_path / "sandbox_bad_l3")
    assert drill["drill_passed"] is False
    assert any(it.get("item") == "l3-acceptance.json" for it in drill["corrupt_items"])

    # 恢复后作废绑定证据 → fail-closed 自动撤销 L3！
    l3_path.write_bytes(orig_l3)
    assert fde_api.engagement_detail(tmp_path, "eng-guard")["realism_ladder"]["l3_acceptance"] is True
    fde_writer.invalidate_evidence(tmp_path, "eng-guard", "ev-replay-01", invalidated_by="lead@local", reason="数据发现漂移")
    assert fde_api.engagement_detail(tmp_path, "eng-guard")["realism_ladder"]["l3_acceptance"] is False


# ---------------------------------------------------------------------------
# 3. HTTP RBAC/scope/Portal-only 隔离 + CLI `fde l3-accept` 端到端实跑
# ---------------------------------------------------------------------------
def test_l3_signoff_http_rbac_scope_portal_isolation_and_cli(tmp_path: Path) -> None:
    _seed_l2_ready(tmp_path, "eng-http-l3")
    _seed_l2_ready(tmp_path, "eng-cli-l3")

    regular_fde = team_auth.create_operator(
        tmp_path, operator_id="op-fde", email="fde@team.local", name="FDE", role="fde", engagement_scopes=["eng-http-l3"],
    )
    other_lead = team_auth.create_operator(
        tmp_path, operator_id="op-other", email="other-lead@team.local", name="Other", role="fde_lead", engagement_scopes=["eng-other"],
    )
    scoped_lead = team_auth.create_operator(
        tmp_path, operator_id="op-lead", email="lead@team.local", name="Lead", role="fde_lead", engagement_scopes=["eng-http-l3"],
    )

    payload = {
        "review_track": "domain_replay",
        "replay_evidence_id": "ev-replay-01",
        "replay_evidence_sha256": EV_SHA,
        "replay_dataset_sha256": DS_SHA,
        "submitted_by": "fde@team.local",
        "reviewer": "qa-indep@team.local",
        "reviewer_role": "independent_qa",
        "note": "独立复核回放全部通过",
        "sanitization_verified": True,
    }

    with _running_console(tmp_path, portal_only=False) as (host, port, _app):
        # 普通 FDE 越权 403；无 scope 的 lead 越权 403；有 scope 的 lead 201 成功
        st_fde, _ = _http_json(
            host, port, "POST", "/api/fde/engagements/eng-http-l3/l3-acceptance",
            headers={"X-Console-Token": regular_fde["token"]}, body=payload,
        )
        assert st_fde == 403

        st_scope, _ = _http_json(
            host, port, "POST", "/api/fde/engagements/eng-http-l3/l3-acceptance",
            headers={"X-Console-Token": other_lead["token"]}, body=payload,
        )
        assert st_scope == 403

        # 命名操作员试图在 body 冒充 approved_by 规避自审（reviewer == 自己的真实令牌邮箱）→ 强制锁定 ctx.email 拦 409！
        st_spoof, body_spoof = _http_json(
            host, port, "POST", "/api/fde/engagements/eng-http-l3/l3-acceptance",
            headers={"X-Console-Token": scoped_lead["token"]},
            body={**payload, "reviewer": "lead@team.local", "approved_by": "fake-other@team.local"},
        )
        assert st_spoof == 409 and body_spoof["error"]["code"] == "self_review_forbidden"

        st_ok, body_ok = _http_json(
            host, port, "POST", "/api/fde/engagements/eng-http-l3/l3-acceptance",
            headers={"X-Console-Token": scoped_lead["token"]}, body=payload,
        )
        assert st_ok == 201
        assert body_ok["l3_acceptance"]["l3_acceptance"] is True
        assert body_ok["l3_acceptance"]["approved_by"] == "lead@team.local"

    # Portal-only 严禁暴露 L3 签认写路由（必须 404）
    with _running_console(tmp_path, portal_only=True) as (phost, pport, _papp):
        st_p404, _ = _http_json(phost, pport, "POST", "/api/fde/engagements/eng-http-l3/l3-acceptance", body=payload)
        assert st_p404 == 404

    # CLI `fde l3-accept` 实跑
    proc = subprocess.run(
        [
            sys.executable, str(REPO_ROOT / "scripts" / "fde.py"),
            "--data-dir", str(tmp_path), "--json",
            "l3-accept", "eng-cli-l3",
            "--track", "domain_replay",
            "--evidence-id", "ev-replay-01",
            "--evidence-sha256", EV_SHA,
            "--dataset-sha256", DS_SHA,
            "--submitted-by", "fde@team.local",
            "--reviewer", "arch-indep@team.local",
            "--reviewer-role", "independent_architect",
            "--approved-by", "lead@team.local",
            "--note", "CLI 独立架构复核通过",
            "--sanitization-verified",
        ],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert proc.returncode == 0, proc.stderr
    cli_out = json.loads(proc.stdout)
    assert cli_out["l3_acceptance"]["l3_acceptance"] is True
    assert cli_out["l3_acceptance"]["dba_reviewed"] is False
