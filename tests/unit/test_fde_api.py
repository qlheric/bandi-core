"""Read-only FDE API projection tests.

TASK-073：readiness（Portal 双签派生）是内部“可进运营”的唯一权威；
raw GoLivePacket.status == "signed" 不得冒充客户已签。
TASK-094/TASK-118：双投影安全选源（legacy stage 映射 vs 事件账投影）：仅当事件账合法非空
且事件阶段与 legacy 阶段一致时 lifecycle 才选 event_log；无账/空账/损坏/不一致回退 legacy，
损坏经 detail 顶层 lifecycle_shadow（status=corrupt）显式暴露，不再 500。
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import api, events, models, store  # noqa: E402
from v2.portal import approvals, http_api, otp, snapshots  # noqa: E402

NOW = datetime(2026, 12, 16, 1, 0, 0, tzinfo=timezone.utc)
APPROVER = "client_approver"
FAKE_CODE = "135790"   # 测试假码（monkeypatch 注入），非真实 OTP
APP_TSX = REPO_ROOT / "fde-ui" / "src" / "App.tsx"
TYPES_TS = REPO_ROOT / "fde-ui" / "src" / "types.ts"
EV_T0 = "2026-12-17T08:00:00+00:00"


def _seed(tmp_path: Path) -> None:
    store.save_engagement(tmp_path, models.Engagement(
        tenant_id="t", engagement_id="e1", customer="客户", title="试点", stage="design", data_level="L2",
    ))
    store.save_ard(tmp_path, models.ARD(
        engagement_id="e1", version=1, problem="p", scope="s", non_goals=(),
        acceptance=(models.AcceptanceCriterion("AC-1", "s", "v"),), status="locked",
    ))
    store.save_evidence(tmp_path, models.Evidence(
        evidence_id="ev1", engagement_id="e1", ac_ids=("AC-1",), kind="eval", ref="eval/1.json",
    ))


def _packet_path(tmp_path: Path) -> Path:
    return store.engagement_dir(tmp_path, "e1") / "go-live-packet.json"


def _phase_signoff(tmp_path: Path, target: str) -> None:
    events.append_event(
        tmp_path, "e1", "signoff.recorded",
        {"scope": "phase", "target": target, "decision": "approved"},
        occurred_at=EV_T0,
    )


def test_list_and_detail_cover_acceptance(tmp_path: Path) -> None:
    _seed(tmp_path)
    items = api.list_engagements(tmp_path)
    assert len(items) == 1
    assert items[0]["ac_total"] == 1
    assert items[0]["ac_covered"] == 1
    detail = api.engagement_detail(tmp_path, "e1")
    assert detail["acceptance"][0]["covered"] is True
    assert detail["acceptance"][0]["evidence_ids"] == ["ev1"]
    # TASK-073：列表 / 详情都带 readiness 且一致
    assert items[0]["readiness"] == detail["readiness"]
    assert items[0]["packet_status"] == "missing"
    assert items[0]["next_action"] == "生成 GoLivePacket"


def test_missing_engagement_raises_key_error(tmp_path: Path) -> None:
    with pytest.raises(KeyError):
        api.engagement_detail(tmp_path, "nope")


def test_manual_signed_packet_is_not_client_signed(tmp_path: Path) -> None:
    """packet 手工写 signed + signoffs，但无 Portal 批准 → 不 ready、不进运营、列表不显示 signed。"""
    _seed(tmp_path)
    store.save_packet(tmp_path, models.GoLivePacket(
        engagement_id="e1", status="signed", evidence_ids=("ev1",),
        signoffs=({"name": "内部人员", "role": "fde"},),
    ))
    # 未发布
    detail = api.engagement_detail(tmp_path, "e1")
    item = api.list_engagements(tmp_path)[0]
    assert detail["packet"]["status"] == "signed"          # raw 材料原样保留
    assert detail["readiness"]["ready"] is False
    assert detail["readiness"]["go_live_state"] == "unpublished"
    assert item["next_action"] == "发布客户版本"
    assert item["packet_status"] == "ready"                 # 手工签降级
    assert item["readiness"] == detail["readiness"]

    # 已发布但客户未批准
    snapshots.publish_release(tmp_path, "e1", published_by="fde@corp.com", now=NOW)
    detail = api.engagement_detail(tmp_path, "e1")
    item = api.list_engagements(tmp_path)[0]
    assert detail["readiness"]["published"] is True
    assert detail["readiness"]["ready"] is False
    assert item["next_action"] == "等待客户验收签字"
    assert item["next_action"] != "进入运营复查"
    assert item["packet_status"] != "signed"
    assert item["readiness"] == detail["readiness"]


def test_portal_dual_signoff_is_the_only_authority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """packet 文件保持 ready，但当前发布上 AC 全批 + Go-Live 双签 → ready / 进入运营复查 / signed；
    raw packet 文件、发布 SHA 均未被改动。"""
    monkeypatch.setattr(otp, "_generate_code", lambda: FAKE_CODE)
    _seed(tmp_path)
    store.save_packet(tmp_path, models.GoLivePacket(
        engagement_id="e1", status="ready", evidence_ids=("ev1",),
    ))
    sha = snapshots.publish_release(tmp_path, "e1", published_by="fde@corp.com", now=NOW).sha256
    packet_before = _packet_path(tmp_path).read_bytes()

    approvals.approve_ac(tmp_path, engagement_id="e1", ac_id="AC-1", actor_email="biz@client.com",
                         actor_role=APPROVER, snapshot_sha256=sha, now=NOW)
    item = api.list_engagements(tmp_path)[0]
    assert item["readiness"]["ac_ready"] is True
    assert item["next_action"] == "等待客户验收签字"       # AC 全批但未双签
    assert item["packet_status"] == "ready"

    for email, step in (("biz@client.com", "business"), ("risk@client.com", "risk")):
        issued = approvals.request_go_live_otp(tmp_path, engagement_id="e1", email=email,
                                               snapshot_sha256=sha, step=step, now=NOW)
        approvals.approve_go_live(
            tmp_path, engagement_id="e1", actor_email=email, actor_role=APPROVER,
            approval_role=step, snapshot_sha256=sha,
            otp_challenge_id=issued.challenge_id, otp_code=issued.code, now=NOW,
        )

    detail = api.engagement_detail(tmp_path, "e1")
    item = api.list_engagements(tmp_path)[0]
    assert detail["readiness"]["ready"] is True
    assert detail["readiness"]["go_live_state"] == "approved"
    assert detail["readiness"]["snapshot_sha256"] == sha
    assert item["next_action"] == "进入运营复查"
    assert item["packet_status"] == "signed"
    assert item["readiness"] == detail["readiness"]
    assert item["ac_total"] == 1 and item["ac_covered"] == 1       # coverage 断言不放松
    # 不回写 packet、不改发布
    assert _packet_path(tmp_path).read_bytes() == packet_before
    assert json.loads(packet_before)["status"] == "ready"
    assert detail["packet"]["status"] == "ready"
    assert snapshots.current_snapshot_sha(tmp_path, "e1") == sha


def test_list_and_detail_include_lifecycle_projection(tmp_path: Path) -> None:
    """TASK-089：列表 / 详情带 lifecycle（design → phase1 / requirements），旧字段与 raw engagement 不变。"""
    _seed(tmp_path)
    item = api.list_engagements(tmp_path)[0]
    detail = api.engagement_detail(tmp_path, "e1")
    for proj in (item["lifecycle"], detail["lifecycle"]):
        assert proj["source"] == "legacy_stage_mapping"
        assert proj["legacy_stage"] == "design"
        assert proj["internal_phase"]["key"] == "phase1"
        assert proj["customer_step"]["key"] == "requirements"
        assert proj["internal_index"] == 1 and proj["customer_index"] == 0
        assert len(proj["internal_phases"]) == 5 and len(proj["customer_steps"]) == 4
    assert set(detail["engagement"]) == {"tenant_id", "engagement_id", "customer", "title", "stage", "data_level", "created_at"}
    assert "lifecycle" not in detail["engagement"]
    assert item["stage"] == detail["engagement"]["stage"] == "design"


def _all_fde_ui_tsx() -> str:
    src_root = APP_TSX.parent
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(src_root.rglob("*.tsx")))


def test_fde_ui_consumes_lifecycle_static_guard() -> None:
    """TASK-089：fde-ui 消费 lifecycle 投影；旧七段 STAGES 标签数组已移除。"""
    app = _all_fde_ui_tsx()
    types = TYPES_TS.read_text(encoding="utf-8")
    assert "interface LifecycleStep" in types and "interface LifecycleProjection" in types
    assert "lifecycle: LifecycleProjection" in types
    for needle in ("lifecycle.internal_phases", "lifecycle.internal_index",
                   "lifecycle.customer_step"):
        assert needle in app, needle
    assert "const STAGES" not in app
    assert "STAGE_LABELS" not in app
    # 旧七段硬编码阶段标签（发现/构建/验证/上线/运营）不得残留为前端自维护阶段表
    for legacy in ("'发现'", "'构建'", "'验证'", "'上线'", "'运营'"):
        assert legacy not in app, legacy


def test_fde_ui_consumes_readiness_static_guard() -> None:
    """前端静态守护：sign-off 不再看 raw packet.status；eval/shadow 存在不显示 PASS；types 有 Readiness。"""
    app = _all_fde_ui_tsx()
    types = TYPES_TS.read_text(encoding="utf-8")
    assert "packet?.status === 'signed'" not in app
    assert "packet.status === 'signed'" not in app
    assert "signoffs.length" not in app
    assert "'PASS'" not in app
    assert "readiness.ready" in app
    assert "interface Readiness" in types
    assert "readiness: Readiness" in types


# ================================================================ TASK-094：事件账投影接入 lifecycle

def test_lifecycle_no_event_log_falls_back_to_legacy_without_side_effect(tmp_path: Path) -> None:
    """无 events.jsonl：lifecycle 仍走 legacy stage 映射（discovery → phase1 / requirements），
    且 list / detail 只读不创建 events.jsonl / events.lock。"""
    _seed(tmp_path)
    store.save_engagement(tmp_path, models.Engagement(
        tenant_id="t", engagement_id="e2", customer="客户2", title="试点2", stage="discovery", data_level="L1",
    ))
    items = {item["engagement_id"]: item for item in api.list_engagements(tmp_path)}
    detail = api.engagement_detail(tmp_path, "e1")
    assert items["e1"]["lifecycle"]["source"] == "legacy_stage_mapping"
    assert items["e1"]["lifecycle"]["legacy_stage"] == "design"
    assert items["e1"]["lifecycle"]["internal_phase"]["key"] == "phase1"
    assert items["e2"]["lifecycle"]["source"] == "legacy_stage_mapping"
    assert items["e2"]["lifecycle"]["internal_phase"]["key"] == "phase1"
    assert items["e2"]["lifecycle"]["customer_step"]["key"] == "requirements"
    assert detail["lifecycle"]["source"] == "legacy_stage_mapping"
    # 只读：没有 events.jsonl / events.lock 被创建
    for eid in ("e1", "e2"):
        edir = store.engagement_dir(tmp_path, eid)
        assert not (edir / "events.jsonl").exists()
        assert not (edir / "events.lock").exists()


def test_lifecycle_uses_event_log_after_phase_signoff(tmp_path: Path) -> None:
    """追加合法 phase 签认（phase0→phase1）后：API lifecycle 改走事件账投影，
    source=event_log、旧 engagement.stage 字段保持原值。"""
    _seed(tmp_path)   # legacy stage=design → phase1
    _phase_signoff(tmp_path, "phase1")
    item = api.list_engagements(tmp_path)[0]
    detail = api.engagement_detail(tmp_path, "e1")
    for proj in (item["lifecycle"], detail["lifecycle"]):
        assert proj["source"] == "event_log"
        assert proj["legacy_stage"] == ""
        assert proj["internal_phase"]["key"] == "phase1"
        assert proj["customer_step"]["key"] == "requirements"
        assert proj["internal_index"] == 1 and proj["customer_index"] == 0
        assert len(proj["internal_phases"]) == 5 and len(proj["customer_steps"]) == 4
    # 旧字段 / raw engagement 不动
    assert item["stage"] == detail["engagement"]["stage"] == "design"
    assert set(detail["engagement"]) == {"tenant_id", "engagement_id", "customer", "title", "stage", "data_level", "created_at"}
    assert "lifecycle" not in detail["engagement"]


def test_lifecycle_event_log_progresses_and_overrides_legacy_stage(tmp_path: Path) -> None:
    """TASK-118 新口径：事件阶段与 legacy 阶段不一致时 legacy 兜底（shadow.status=mismatch），
    一致时才选 event_log。legacy stage=design → phase1。"""
    _seed(tmp_path)   # legacy stage=design → phase1
    events.append_event(
        tmp_path, "e1", "evidence.recorded",
        {"evidence_id": "ev-log", "ac_ids": ["AC-1"], "kind": "report", "ref": "r/ev-log.md"},
        occurred_at=EV_T0,
    )
    detail0 = api.engagement_detail(tmp_path, "e1")
    # event phase0 != legacy phase1 → mismatch → legacy 兜底（不跳段），shadow 保留 event 投影
    assert detail0["lifecycle"]["source"] == "legacy_stage_mapping"
    assert detail0["lifecycle"]["internal_phase"]["key"] == "phase1"
    assert detail0["lifecycle_shadow"]["status"] == "mismatch"
    assert detail0["lifecycle_shadow"]["event_phase"] == "phase0"
    assert detail0["lifecycle_shadow"]["legacy_phase"] == "phase1"
    assert detail0["lifecycle_shadow"]["event_log"]["internal_phase"]["key"] == "phase0"

    _phase_signoff(tmp_path, "phase1")
    item = api.list_engagements(tmp_path)[0]
    detail = api.engagement_detail(tmp_path, "e1")
    for proj in (item["lifecycle"], detail["lifecycle"]):
        assert proj["source"] == "event_log"
        assert proj["legacy_stage"] == ""
        assert proj["internal_phase"]["key"] == "phase1"
        assert proj["customer_step"]["key"] == "requirements"
        assert proj["internal_index"] == 1 and proj["customer_index"] == 0
    assert detail["lifecycle_shadow"]["status"] == "event_log_selected"
    assert detail["lifecycle_shadow"]["phase_match"] is True

    # 事件继续推进到 phase2（legacy 仍 design→phase1）→ 不一致，legacy 兜底且 shadow 暴露
    _phase_signoff(tmp_path, "phase2")
    detail2 = api.engagement_detail(tmp_path, "e1")
    assert detail2["lifecycle"]["source"] == "legacy_stage_mapping"
    assert detail2["lifecycle"]["internal_phase"]["key"] == "phase1"
    assert detail2["lifecycle_shadow"]["status"] == "mismatch"
    assert detail2["lifecycle_shadow"]["event_phase"] == "phase2"
    assert detail2["lifecycle_shadow"]["event_log"]["internal_phase"]["key"] == "phase2"
    assert detail2["engagement"]["stage"] == "design"
    assert item["stage"] == "design"


def test_lifecycle_empty_event_log_file_is_corrupt_not_legacy(tmp_path: Path) -> None:
    """TASK-118：0 字节 events.jsonl 视为空账（shadow.status=empty），不选 event_log；
    内核 load_events 仍判其损坏（EventLogError 不受影响），读路径不改动文件。"""
    _seed(tmp_path)
    log_path = store.engagement_dir(tmp_path, "e1") / "events.jsonl"
    log_path.write_bytes(b"")
    detail = api.engagement_detail(tmp_path, "e1")
    assert detail["lifecycle"]["source"] == "legacy_stage_mapping"
    assert detail["lifecycle"]["internal_phase"]["key"] == "phase1"
    assert detail["lifecycle_shadow"]["status"] == "empty"
    assert detail["lifecycle_shadow"]["event_log_present"] is True
    assert detail["lifecycle_shadow"]["event_log"] is None
    assert api.list_engagements(tmp_path)[0]["lifecycle"]["source"] == "legacy_stage_mapping"
    # 内核语义不变：load_events 仍判 0 字节为 corrupt_log
    with pytest.raises(events.EventLogError) as ei:
        events.load_events(tmp_path, "e1")
    assert ei.value.code == "corrupt_log"
    # 未改动文件
    assert log_path.read_bytes() == b""


def test_lifecycle_tampered_event_log_fails_closed(tmp_path: Path) -> None:
    """TASK-118：篡改事件账 → 不走 event_log，legacy 兜底且 shadow 显式暴露 corrupt（不静默掩盖）。"""
    _seed(tmp_path)
    _phase_signoff(tmp_path, "phase1")
    log_path = store.engagement_dir(tmp_path, "e1") / "events.jsonl"
    original = log_path.read_bytes()
    lines = original.decode("utf-8").splitlines()
    tampered = lines[:-1] + [lines[-1].replace('"phase1"', '"phase2"')]
    log_path.write_text("\n".join(tampered) + "\n", encoding="utf-8", newline="\n")
    detail = api.engagement_detail(tmp_path, "e1")
    assert detail["lifecycle"]["source"] == "legacy_stage_mapping"
    assert detail["lifecycle_shadow"]["status"] == "corrupt"
    assert detail["lifecycle_shadow"]["error"] == "corrupt_log"
    assert api.list_engagements(tmp_path)[0]["lifecycle"]["source"] == "legacy_stage_mapping"
    # 内核仍 fail-closed：直接 load_events 抛 corrupt_log
    with pytest.raises(events.EventLogError) as ei:
        events.load_events(tmp_path, "e1")
    assert ei.value.code == "corrupt_log"
    # 坏 JSON 同样 corrupt
    log_path.write_text("{bad\n", encoding="utf-8")
    assert api.engagement_detail(tmp_path, "e1")["lifecycle_shadow"]["status"] == "corrupt"
    # 恢复原日志后重新变绿（选 event_log，phase1 与 legacy design→phase1 一致）
    log_path.write_bytes(original)
    restored = api.engagement_detail(tmp_path, "e1")
    assert restored["lifecycle"]["source"] == "event_log"
    assert restored["lifecycle"]["internal_phase"]["key"] == "phase1"
    assert restored["lifecycle_shadow"]["status"] == "event_log_selected"


def test_event_log_projection_does_not_affect_portal_client_view(tmp_path: Path) -> None:
    """TASK-118：Portal 客户视图与 FDE API 走同一双投影安全选源；不一致时都 legacy 兜底，
    且客户视图不暴露 shadow。"""
    _seed(tmp_path)   # legacy stage=design → phase1
    _phase_signoff(tmp_path, "phase1")
    _phase_signoff(tmp_path, "phase2")   # event phase2 != legacy phase1 → mismatch
    detail = api.engagement_detail(tmp_path, "e1")
    view = http_api.engagement_view(tmp_path, "e1")
    assert detail["lifecycle_shadow"]["status"] == "mismatch"
    for proj in (detail["lifecycle"], view["lifecycle"]):
        assert proj["source"] == "legacy_stage_mapping"
        assert proj["legacy_stage"] == "design"
        assert proj["internal_phase"]["key"] == "phase1"
        assert proj["customer_step"]["key"] == "requirements"
    assert "lifecycle_shadow" not in view
    assert view["engagement"]["stage"] == "design"


def test_lifecycle_helper_is_directly_testable_on_raw_engagement(tmp_path: Path) -> None:
    """内部 helper _engagement_lifecycle 可直接用 raw engagement dict 调用（契约要求）。"""
    _seed(tmp_path)
    raw = api._read_json(store.engagement_dir(tmp_path, "e1") / "engagement.json")
    assert raw is not None
    legacy = api._engagement_lifecycle(tmp_path, raw)
    assert legacy["source"] == "legacy_stage_mapping"
    assert legacy["legacy_stage"] == "design"
    _phase_signoff(tmp_path, "phase1")
    from_events = api._engagement_lifecycle(tmp_path, raw)
    assert from_events["source"] == "event_log"
    assert from_events["internal_phase"]["key"] == "phase1"
    assert from_events["legacy_stage"] == ""
