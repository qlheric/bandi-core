"""v0.2：FDE 生产级写入内核（writer.py）与统一 CLI（scripts/fde.py）测试。"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import api as fde_api  # noqa: E402
from v2.fde import events as fde_events  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.fde import writer as fde_writer  # noqa: E402


def _sample_ac(ac_id: str = "AC-1") -> dict:
    return {
        "ac_id": ac_id,
        "statement": "慢查询索引建议不执行 DDL",
        "verification": "pytest tests/unit/test_fde_index_review.py",
    }


def test_create_engagement_defaults_to_draft_l3_and_blocks_duplicate(tmp_path: Path) -> None:
    res = fde_writer.create_engagement(
        tmp_path,
        tenant_id="t1",
        engagement_id="e1",
        customer="ACME",
        title="索引优化顾问",
    )
    assert res["engagement"]["stage"] == "draft"
    assert res["engagement"]["data_level"] == "L3"
    with pytest.raises(fde_writer.FdeWriteError) as exc:
        fde_writer.create_engagement(
            tmp_path, tenant_id="t1", engagement_id="e1", customer="ACME", title="重复",
        )
    assert exc.value.code == "already_exists"


def test_activate_engagement_enforces_d003_intake_gate(tmp_path: Path) -> None:
    fde_writer.create_engagement(
        tmp_path, tenant_id="t1", engagement_id="e1", customer="ACME", title="索引顾问",
        nda_ref="NDA-2026-01",
    )
    # 缺 sow_ref / client_dri / compliance_path → 拒绝激活，stage 保持 draft
    with pytest.raises(fde_writer.FdeWriteError) as exc:
        fde_writer.activate_engagement(tmp_path, "e1", sow_ref="SOW-01")
    assert exc.value.code == "intake_incomplete"
    assert fde_store.load_engagement(tmp_path, "e1").stage == "draft"

    # 补齐四项准入 → 激活进入 discovery
    res = fde_writer.activate_engagement(
        tmp_path,
        "e1",
        sow_ref="SOW-01",
        client_dri="zhang@acme.invalid",
        compliance_path="离线脱敏样本",
        actor="lead@fde",
    )
    assert res["engagement"]["stage"] == "discovery"
    assert res["intake"]["activated_by"] == "lead@fde"
    assert res["intake"]["activated_at"]

    # 再次激活 → invalid_state
    with pytest.raises(fde_writer.FdeWriteError) as exc2:
        fde_writer.activate_engagement(tmp_path, "e1")
    assert exc2.value.code == "invalid_state"


def test_ard_create_increments_version_and_lock_supersedes_previous(tmp_path: Path) -> None:
    fde_writer.create_engagement(
        tmp_path, tenant_id="t1", engagement_id="e1", customer="ACME", title="Demo",
    )
    v1 = fde_writer.create_ard(
        tmp_path, "e1",
        problem="慢查询排查慢",
        scope="只读索引建议",
        non_goals=["自动执行 DDL"],
        acceptance=[_sample_ac("AC-1")],
    )
    assert v1.version == 1 and v1.status == "draft"
    locked_v1 = fde_writer.lock_ard(tmp_path, "e1", version=1)
    assert locked_v1.status == "locked"

    v2 = fde_writer.create_ard(
        tmp_path, "e1",
        problem="慢查询排查慢 v2",
        scope="只读索引建议 + 负例控制",
        non_goals=["自动执行 DDL"],
        acceptance=[_sample_ac("AC-1"), _sample_ac("AC-2")],
    )
    assert v2.version == 2
    locked_v2 = fde_writer.lock_ard(tmp_path, "e1")
    assert locked_v2.version == 2 and locked_v2.status == "locked"
    # 旧版 v1 已被置为 superseded
    assert fde_store.load_ard(tmp_path, "e1", 1).status == "superseded"


def test_evidence_record_invalidate_and_packet_rules(tmp_path: Path) -> None:
    fde_writer.create_engagement(
        tmp_path, tenant_id="t1", engagement_id="e1", customer="ACME", title="Demo",
    )
    fde_writer.create_ard(
        tmp_path, "e1",
        problem="P", scope="S", non_goals=["NG"], acceptance=[_sample_ac("AC-1")],
    )
    # 未知 AC 被拒
    with pytest.raises(fde_writer.FdeWriteError) as bad_ac:
        fde_writer.record_evidence(
            tmp_path, "e1", evidence_id="ev-bad", ac_ids=["AC-999"], kind="eval", ref="r1",
        )
    assert bad_ac.value.code == "invalid"

    ev = fde_writer.record_evidence(
        tmp_path, "e1", evidence_id="ev-1", ac_ids=["AC-1"], kind="eval", ref="reports/ev1.md",
    )
    assert ev.visibility == "internal" and ev.valid

    # FDE 不允许自签 signed packet
    with pytest.raises(fde_writer.FdeWriteError) as bad_pkt:
        fde_writer.upsert_packet(tmp_path, "e1", evidence_ids=["ev-1"], status="signed")
    assert bad_pkt.value.code == "invalid"

    pkt = fde_writer.upsert_packet(tmp_path, "e1", evidence_ids=["ev-1"], status="ready")
    assert pkt.status == "ready" and pkt.evidence_ids == ("ev-1",)

    # 作废证据保留文件但不可重复作废，也不可再放进新 packet
    inv = fde_writer.invalidate_evidence(tmp_path, "e1", "ev-1", invalidated_by="fde@local")
    assert not inv.valid
    with pytest.raises(fde_writer.FdeWriteError) as dup_inv:
        fde_writer.invalidate_evidence(tmp_path, "e1", "ev-1", invalidated_by="fde@local")
    assert dup_inv.value.code == "invalid_state"
    with pytest.raises(fde_writer.FdeWriteError) as inv_pkt:
        fde_writer.upsert_packet(tmp_path, "e1", evidence_ids=["ev-1"], status="ready")
    assert inv_pkt.value.code == "invalid"


def test_unified_fde_cli_end_to_end(tmp_path: Path) -> None:
    cli = str(REPO_ROOT / "scripts" / "fde.py")
    data = str(tmp_path)

    def _run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, cli, "--data-dir", data, "--json", *args],
            capture_output=True, text=True, encoding="utf-8", check=False,
        )

    r1 = _run("create", "--tenant", "t1", "--engagement", "e-cli", "--customer", "ACME", "--title", "CLI演示")
    assert r1.returncode == 0, r1.stderr

    # 缺 D-003 准入项 → exit 2，无 traceback
    r_bad = _run("activate", "e-cli", "--nda", "NDA-1")
    assert r_bad.returncode == 2
    assert "Traceback" not in r_bad.stderr

    r2 = _run("activate", "e-cli", "--nda", "NDA-1", "--sow", "SOW-1", "--dri", "dri@acme", "--compliance", "脱敏")
    assert r2.returncode == 0, r2.stderr

    ard_file = tmp_path / "ard.json"
    ard_file.write_text(json.dumps({
        "problem": "P", "scope": "S", "non_goals": ["NG"], "acceptance": [_sample_ac("AC-1")],
    }, ensure_ascii=False), encoding="utf-8")
    r3 = _run("ard-create", "e-cli", "--input", str(ard_file))
    assert r3.returncode == 0, r3.stderr
    r4 = _run("ard-lock", "e-cli")
    assert r4.returncode == 0, r4.stderr
    r5 = _run("evidence-add", "e-cli", "--id", "ev-cli", "--ac", "AC-1", "--kind", "eval", "--ref", "r/cli.md")
    assert r5.returncode == 0, r5.stderr
    r6 = _run("packet-save", "e-cli", "--evidence", "ev-cli", "--status", "ready")
    assert r6.returncode == 0, r6.stderr
    r7 = _run("trace", "e-cli")
    assert r7.returncode == 0, r7.stderr
    payload = json.loads(r7.stdout)
    assert payload["engagement_id"] == "e-cli"
    assert payload["ac_trace"][0]["covered"] is True


def test_writer_syncs_phase1_and_evidence_events_and_fails_closed_on_corrupt_log(tmp_path: Path) -> None:
    fde_writer.create_engagement(
        tmp_path, tenant_id="t1", engagement_id="e-ev", customer="ACME", title="事件账联动",
    )
    fde_writer.activate_engagement(
        tmp_path,
        "e-ev",
        nda_ref="NDA-1",
        sow_ref="SOW-1",
        client_dri="dri@acme",
        compliance_path="离线脱敏",
        actor="lead@fde",
    )
    # 激活后 phase1 签认入账，双投影自动选中 event_log
    detail = fde_api.engagement_detail(tmp_path, "e-ev")
    assert detail["lifecycle"]["source"] == "event_log"
    assert detail["lifecycle"]["internal_phase"]["key"] == "phase1"
    assert detail["lifecycle_shadow"]["status"] == "event_log_selected"

    fde_writer.create_ard(
        tmp_path, "e-ev",
        problem="P", scope="S", non_goals=["NG"], acceptance=[_sample_ac("AC-1")],
    )
    fde_writer.record_evidence(
        tmp_path, "e-ev", evidence_id="ev-1", ac_ids=["AC-1"], kind="eval", ref="r/1.md",
    )
    fde_writer.invalidate_evidence(
        tmp_path, "e-ev", "ev-1", invalidated_by="fde@local", reason="scope_changed",
    )

    records = fde_events.load_events(tmp_path, "e-ev")
    assert fde_events.verify_events(records, "e-ev") is True
    types = [r["event_type"] for r in records]
    assert types == ["signoff.recorded", "evidence.recorded", "evidence.invalidated"]
    proj = fde_events.project_events("e-ev", records)
    assert proj["evidence"]["ev-1"]["valid"] is False
    assert proj["evidence"]["ev-1"]["invalidation_reason"] == "scope_changed"

    # 阴性对照：events.jsonl 损坏时，写操作 fail-closed 拒绝且不新增证据文件
    log_path = fde_events.event_log_path(tmp_path, "e-ev")
    log_path.write_text("{corrupt\n", encoding="utf-8")
    with pytest.raises(fde_writer.FdeWriteError) as exc:
        fde_writer.record_evidence(
            tmp_path, "e-ev", evidence_id="ev-2", ac_ids=["AC-1"], kind="eval", ref="r/2.md",
        )
    assert exc.value.code == "event_log_corrupt"
    assert not (fde_store.engagement_dir(tmp_path, "e-ev") / "evidence" / "ev-2.json").exists()
