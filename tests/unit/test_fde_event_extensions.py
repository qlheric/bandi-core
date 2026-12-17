"""TASK-099：事件账扩展（决策 / 交付物签认 / 采用观测 / 交接演练）测试。

覆盖（真实读/写 tmp_path，不 mock 核心）：
- 旧日志兼容：旧事件写账 → 投影带新增默认字段且旧字段/哈希不变；追加新事件链延续可重读；
- decision.recorded：4 种取值/字段校验/pause 必填 resume_condition/未知值/空字段拒绝不写；
  pause 阻断 phase approved（phase_advance_blocked）且日志不变，phase rejected 仍可记录；
  continue/adjust 解锁；stop 终态（后续决策与 phase approved 拒绝，证据事件仍可）；
  投影 decisions/last_decision/stopped/phase_advance_blocked 正确；决策不改 internal_phase；
- deliverable 签认：approved/rejected、最新状态覆盖、actor/sequence；不推进 phase；
  未知 scope 仍拒绝；ac/go_live/handover 旧行为回归；signoff_count 含 deliverable；
- adoption.recorded：数字/字符串指标、字段校验（bool/NaN/空/缺字段/未知字段拒绝不写）；
  投影 records/count 不自动判定达标（无 adoption_met）；多条保序；
- handover.recorded：部分动作不完成、四动作齐全一条才 completed；重复动作去重；累计分条不算完成；
  未知动作/空 performed/缺 evidence_ref 拒绝；多记录多操作者计数；投影 JSON 可序列化、重复一致；
- 篡改含新类型日志 → EventLogError；project_events 对合成合法哈希链中的语义违规也拒绝。

运行：
    .venv/Scripts/python.exe -m pytest tests/unit/test_fde_event_extensions.py -q -p no:cacheprovider
"""
from __future__ import annotations

import copy
import hashlib
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import events, models, store  # noqa: E402

T0 = "2026-12-17T09:00:00+00:00"
T1 = "2026-12-17T09:01:00+00:00"
T2 = "2026-12-17T09:02:00+00:00"
T3 = "2026-12-17T09:03:00+00:00"
Z = events.ZERO_HASH


# ================================================================ 辅助（独立构造，不依赖旧测试内部）

def _seed(data_dir: Path, eid: str = "e1", stage: str = "draft") -> Path:
    """创建合法 Engagement（走既有 fde_store），返回 engagement 目录。"""
    store.save_engagement(data_dir, models.Engagement(
        tenant_id="t", engagement_id=eid, customer="客户", title=f"试点-{eid}", stage=stage, data_level="L2",
    ))
    return store.engagement_dir(data_dir, eid)


def _log_path(data_dir: Path, eid: str = "e1") -> Path:
    return data_dir / "fde" / "engagements" / eid / "events.jsonl"


def _ev(eid: str = "ev-1", **over) -> dict:
    payload = {"evidence_id": eid, "ac_ids": ["AC-1"], "kind": "report", "ref": f"reports/{eid}.md"}
    payload.update(over)
    return payload


def _signoff(target: str, decision: str = "approved", scope: str = "phase", **extra) -> dict:
    payload = {"scope": scope, "target": target, "decision": decision}
    payload.update(extra)
    return payload


def _decision(decision: str, **over) -> dict:
    payload = {"decision": decision, "reason": "客户确认后继续", "owner": "lead@fde"}
    payload.update(over)
    return payload


def _adoption(**over) -> dict:
    payload = {
        "metric": "weekly_active_users",
        "baseline": 120,
        "target": "150",
        "observed": 138.5,
        "window": "2026-12-01..2026-12-14",
        "source": "ops_dashboard",
        "decision_owner": "cs@fde",
        "evidence_ref": "reports/adoption-w2.md",
    }
    payload.update(over)
    return payload


def _handover(operator: str = "客户管理员-王工", performed: list[str] | None = None, **over) -> dict:
    payload = {
        "operator": operator,
        "performed": ["use"] if performed is None else performed,
        "evidence_ref": "reports/handover-drill-1.md",
    }
    payload.update(over)
    return payload


def _canon(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _forge_records(engagement_id: str, steps: list[tuple[str, dict]]) -> list[dict]:
    """合成一条哈希链自洽的事件列表（用于 project_events 语义校验测试，不写盘）。"""
    records: list[dict] = []
    prev = Z
    for index, (event_type, payload) in enumerate(steps, start=1):
        body = {
            "sequence": index,
            "event_id": "evt_" + hashlib.sha256(f"{index}:{event_type}".encode()).hexdigest()[:24],
            "engagement_id": engagement_id,
            "event_type": event_type,
            "actor": "fde@local",
            "occurred_at": T0,
            "payload": payload,
            "prev_hash": prev,
        }
        digest = hashlib.sha256(_canon(body).encode("utf-8")).hexdigest()
        record = dict(body)
        record["hash"] = digest
        records.append(record)
        prev = digest
    return records


# ================================================================ A. 常量 / 旧日志兼容

def test_event_types_and_scopes_extended_keeping_old_order() -> None:
    """EVENT_TYPES 保留旧 3 种及顺序并追加 3 种；SIGNOFF_SCOPES 追加 deliverable；动作元组固定。"""
    assert events.EVENT_TYPES[:3] == ("signoff.recorded", "evidence.recorded", "evidence.invalidated")
    assert events.EVENT_TYPES[3:] == ("decision.recorded", "adoption.recorded", "handover.recorded")
    assert events.SIGNOFF_SCOPES == ("phase", "ac", "go_live", "handover", "deliverable")
    assert events.DECISION_VALUES == ("continue", "adjust", "pause", "stop")
    assert events.HANDOVER_ACTIONS == ("use", "troubleshoot", "restore", "train")


def test_old_log_projection_has_new_defaults_and_hash_unchanged(tmp_path: Path) -> None:
    """旧 3 种事件写账：投影带新增默认字段，旧字段/哈希/事件链不变；再追加新事件链延续。"""
    _seed(tmp_path)
    r1 = events.append_event(tmp_path, "e1", "evidence.recorded", _ev("ev-1"), occurred_at=T0)
    r2 = events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T1)
    old_hash = r2["hash"]
    proj = events.project_engagement(tmp_path, "e1")
    # 旧字段保持
    assert proj["internal_phase"]["key"] == "phase1"
    assert proj["customer_step"]["key"] == "requirements"
    assert proj["phase_index"] == 1
    assert proj["evidence_count"] == 1 and proj["valid_evidence_count"] == 1
    assert proj["signoff_count"] == 1
    assert proj["last_sequence"] == 2 and proj["last_hash"] == old_hash
    # 新默认字段
    assert proj["decisions"] == []
    assert proj["last_decision"] == ""
    assert proj["stopped"] is False
    assert proj["phase_advance_blocked"] is False
    assert proj["deliverables"] == {}
    assert proj["adoption_records"] == [] and proj["adoption_count"] == 0
    assert proj["handover_records"] == [] and proj["handover_count"] == 0
    assert proj["handover_completed"] is False
    assert proj["handover_required_actions"] == ["use", "troubleshoot", "restore", "train"]
    # 不含伪造的达标结论字段
    assert "adoption_met" not in proj
    # 旧事件哈希与磁盘字节未变；追加新事件后链延续
    loaded = events.load_events(tmp_path, "e1")
    assert [e["hash"] for e in loaded] == [r1["hash"], old_hash]
    r3 = events.append_event(tmp_path, "e1", "decision.recorded", _decision("pause", resume_condition="客户排期确认"),
                             occurred_at=T2)
    assert r3["sequence"] == 3 and r3["prev_hash"] == old_hash
    reloaded = events.load_events(tmp_path, "e1")
    assert reloaded == [r1, r2, r3]
    assert events.verify_events(reloaded, "e1") is True
    proj2 = events.project_engagement(tmp_path, "e1")
    assert proj2["last_decision"] == "pause" and proj2["phase_advance_blocked"] is True
    assert proj2["decisions"][0]["sequence"] == 3 and proj2["decisions"][0]["resume_condition"] == "客户排期确认"


def test_empty_projection_new_defaults_pure_function() -> None:
    """纯函数空账投影也包含全部新默认字段。"""
    proj = events.project_events("e1", [])
    assert proj["decisions"] == [] and proj["last_decision"] == ""
    assert proj["stopped"] is False and proj["phase_advance_blocked"] is False
    assert proj["deliverables"] == {}
    assert proj["adoption_count"] == 0 and proj["handover_count"] == 0
    assert proj["handover_completed"] is False
    json.dumps(proj, ensure_ascii=False)


# ================================================================ B. 决策 decision.recorded

def test_decision_four_legal_values_recorded_and_projection(tmp_path: Path) -> None:
    """continue/adjust/pause（带 resume_condition）/stop 合法写入；投影逐条正确；决策不改 phase。"""
    _seed(tmp_path)
    events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T0)
    d1 = events.append_event(tmp_path, "e1", "decision.recorded", _decision("continue"), occurred_at=T0)
    d2 = events.append_event(tmp_path, "e1", "decision.recorded",
                             _decision("adjust", evidence_ref="reports/scope-change.md"), occurred_at=T1)
    d3 = events.append_event(tmp_path, "e1", "decision.recorded",
                             _decision("pause", resume_condition="等客户预算确认"), occurred_at=T2)
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["internal_phase"]["key"] == "phase1"
    assert proj["phase_index"] == 1
    assert [d["decision"] for d in proj["decisions"]] == ["continue", "adjust", "pause"]
    assert [d["sequence"] for d in proj["decisions"]] == [2, 3, 4]
    first = proj["decisions"][0]
    assert set(first) == {"sequence", "decision", "reason", "owner", "evidence_ref", "resume_condition", "occurred_at"}
    assert first["evidence_ref"] == "" and first["resume_condition"] == ""
    assert first["occurred_at"] == T0 and first["owner"] == "lead@fde" and first["reason"]
    assert proj["decisions"][1]["evidence_ref"] == "reports/scope-change.md"
    assert proj["decisions"][2]["resume_condition"] == "等客户预算确认"
    assert proj["last_decision"] == "pause"
    assert proj["stopped"] is False
    assert proj["phase_advance_blocked"] is True
    assert d3["payload"]["decision"] == "pause"
    assert d1["sequence"] == 2 and d2["sequence"] == 3
    json.dumps(proj, ensure_ascii=False)


def test_decision_stop_sets_stopped_and_blocks(tmp_path: Path) -> None:
    """stop 后：stopped=True、phase_advance_blocked=True；投影保留全部决策。"""
    _seed(tmp_path)
    events.append_event(tmp_path, "e1", "decision.recorded", _decision("stop", reason="客户终止试点"), occurred_at=T0)
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["last_decision"] == "stop"
    assert proj["stopped"] is True
    assert proj["phase_advance_blocked"] is True
    assert proj["decisions"][0]["reason"] == "客户终止试点"
    assert proj["internal_phase"]["key"] == "phase0"


@pytest.mark.parametrize("payload", [
    {"decision": "pause", "reason": "r", "owner": "o"},                      # pause 缺 resume_condition
    {"decision": "pause", "reason": "r", "owner": "o", "resume_condition": ""},   # pause 空 resume_condition
    {"decision": "pause", "reason": "r", "owner": "o", "resume_condition": "   "},  # pause 空白
    {"decision": "go", "reason": "r", "owner": "o"},                          # 未知取值
    {"decision": "continue", "reason": "", "owner": "o"},                     # 空 reason
    {"decision": "continue", "reason": "r", "owner": "  "},                   # 空白 owner
    {"decision": "continue", "reason": "r"},                                  # 缺 owner
    {"reason": "r", "owner": "o"},                                            # 缺 decision
    {"decision": "continue", "reason": "r", "owner": "o", "evidence_ref": ""},       # 空 evidence_ref
    {"decision": "continue", "reason": "r", "owner": "o", "resume_condition": ""},   # 空 resume_condition
    {"decision": "continue", "reason": "r", "owner": "o", "extra": 1},        # 未知字段
    {"decision": "continue", "reason": 1, "owner": "o"},                      # reason 非 str
    "not-a-dict",
])
def test_decision_invalid_payload_rejected_and_not_written(tmp_path: Path, payload) -> None:
    """非法决策 payload → EventError 且不写（无日志文件）。"""
    _seed(tmp_path)
    with pytest.raises(events.EventError) as ei:
        events.append_event(tmp_path, "e1", "decision.recorded", payload, occurred_at=T0)
    assert ei.value.code == "invalid_payload"
    assert not _log_path(tmp_path).exists()


def test_decision_pause_blocks_phase_approved_but_allows_rejected(tmp_path: Path) -> None:
    """pause 后 phase approved 被拒（phase_advance_blocked）且日志不变；rejected phase 仍可记录。"""
    _seed(tmp_path)
    events.append_event(tmp_path, "e1", "decision.recorded",
                        _decision("pause", resume_condition="等法务"), occurred_at=T0)
    path = _log_path(tmp_path)
    before = path.read_bytes()
    with pytest.raises(events.EventError) as ei:
        events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T1)
    assert ei.value.code == "phase_advance_blocked"
    assert path.read_bytes() == before
    assert events.project_engagement(tmp_path, "e1")["internal_phase"]["key"] == "phase0"
    # rejected phase 只记签认历史，不推进，允许
    rej = events.append_event(tmp_path, "e1", "signoff.recorded",
                              _signoff("phase1", decision="rejected", comment="暂停期间退回补材料"), occurred_at=T1)
    assert rej["payload"]["decision"] == "rejected"
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["internal_phase"]["key"] == "phase0"
    assert proj["signoff_count"] == 1
    assert proj["phase_advance_blocked"] is True


def test_decision_continue_and_adjust_unlock_phase_advance(tmp_path: Path) -> None:
    """pause → continue 解锁，phase approved 成功；再 pause → adjust 解锁成功。"""
    _seed(tmp_path)
    events.append_event(tmp_path, "e1", "decision.recorded",
                        _decision("pause", resume_condition="等排期"), occurred_at=T0)
    with pytest.raises(events.EventError) as ei:
        events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T0)
    assert ei.value.code == "phase_advance_blocked"
    events.append_event(tmp_path, "e1", "decision.recorded", _decision("continue"), occurred_at=T1)
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["last_decision"] == "continue"
    assert proj["phase_advance_blocked"] is False and proj["stopped"] is False
    events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T1)
    assert events.project_engagement(tmp_path, "e1")["internal_phase"]["key"] == "phase1"
    # 再 pause，然后用 adjust 解锁
    events.append_event(tmp_path, "e1", "decision.recorded",
                        _decision("pause", resume_condition="范围要调整"), occurred_at=T2)
    with pytest.raises(events.EventError) as ei:
        events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase2"), occurred_at=T2)
    assert ei.value.code == "phase_advance_blocked"
    events.append_event(tmp_path, "e1", "decision.recorded", _decision("adjust"), occurred_at=T2)
    events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase2"), occurred_at=T2)
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["internal_phase"]["key"] == "phase2"
    assert proj["last_decision"] == "adjust"
    assert proj["phase_advance_blocked"] is False


def test_decision_stop_is_terminal(tmp_path: Path) -> None:
    """stop 后：后续任何 decision 拒绝（project_stopped）、phase approved 拒绝、证据事件仍可。"""
    _seed(tmp_path)
    events.append_event(tmp_path, "e1", "decision.recorded", _decision("stop"), occurred_at=T0)
    path = _log_path(tmp_path)
    before = path.read_bytes()
    for payload in (_decision("continue"), _decision("adjust"),
                    _decision("pause", resume_condition="x"), _decision("stop")):
        with pytest.raises(events.EventError) as ei:
            events.append_event(tmp_path, "e1", "decision.recorded", payload, occurred_at=T1)
        assert ei.value.code == "project_stopped"
        assert path.read_bytes() == before
    with pytest.raises(events.EventError) as ei:
        events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T1)
    assert ei.value.code == "project_stopped"
    assert path.read_bytes() == before
    # rejected phase 仍可记录（不推进）
    events.append_event(tmp_path, "e1", "signoff.recorded",
                        _signoff("phase1", decision="rejected"), occurred_at=T1)
    # 证据事件照旧允许
    ev = events.append_event(tmp_path, "e1", "evidence.recorded", _ev("ev-after-stop"), occurred_at=T1)
    assert ev["sequence"] == 3
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["stopped"] is True and proj["phase_advance_blocked"] is True
    assert proj["internal_phase"]["key"] == "phase0"
    assert proj["evidence_count"] == 1
    assert proj["deliverables"] == {} and proj["adoption_count"] == 0


def test_decision_does_not_change_phase_or_engagement(tmp_path: Path) -> None:
    """决策事件不改变 internal_phase / customer_step / engagement.json；暂停回退都不动阶段。"""
    _seed(tmp_path)
    eng_path = store.engagement_dir(tmp_path, "e1") / "engagement.json"
    before = eng_path.read_bytes()
    events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T0)
    for d in ("pause", "continue", "adjust", "stop"):
        extra = {"resume_condition": "等"} if d == "pause" else {}
        events.append_event(tmp_path, "e1", "decision.recorded", _decision(d, **extra), occurred_at=T0)
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["internal_phase"]["key"] == "phase1"
    assert proj["customer_step"]["key"] == "requirements"
    assert eng_path.read_bytes() == before
    assert store.load_engagement(tmp_path, "e1").stage == "draft"


# ================================================================ C. 交付物签认 signoff scope=deliverable

def test_deliverable_signoff_latest_status_and_not_advance_phase(tmp_path: Path) -> None:
    """deliverable approved/rejected 记录；投影取最新状态含 actor/sequence/comment；不推进 phase。"""
    _seed(tmp_path)
    r1 = events.append_event(tmp_path, "e1", "signoff.recorded",
                             _signoff("script:v2", scope="deliverable", actor_email="客户-李工",
                                      comment="脚本确认", evidence_ref="reports/script-v2.md"), occurred_at=T0)
    assert r1["payload"]["scope"] == "deliverable"
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["internal_phase"]["key"] == "phase0"
    assert proj["phase_index"] == 0
    assert proj["signoff_count"] == 1
    assert proj["deliverables"]["script:v2"] == {
        "status": "approved", "actor_email": "客户-李工", "sequence": 1,
        "comment": "脚本确认", "occurred_at": T0,
    }
    # 同一 target 再驳回：覆盖最新状态，sequence 更新；历史仍在事件日志
    r2 = events.append_event(tmp_path, "e1", "signoff.recorded",
                             _signoff("script:v2", scope="deliverable", decision="rejected",
                                      comment="字段缺失"), occurred_at=T1)
    assert r2["sequence"] == 2
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["deliverables"]["script:v2"] == {
        "status": "rejected", "actor_email": "", "sequence": 2,
        "comment": "字段缺失", "occurred_at": T1,
    }
    assert proj["signoff_count"] == 2
    assert proj["phase_index"] == 0
    # 多个交付物互不影响
    events.append_event(tmp_path, "e1", "signoff.recorded",
                        _signoff("cover", scope="deliverable"), occurred_at=T2)
    proj = events.project_engagement(tmp_path, "e1")
    assert set(proj["deliverables"]) == {"script:v2", "cover"}
    assert proj["deliverables"]["cover"]["status"] == "approved"
    assert proj["deliverables"]["cover"]["actor_email"] == ""
    assert len(events.load_events(tmp_path, "e1")) == 3  # 历史保留


def test_deliverable_signoff_validation(tmp_path: Path) -> None:
    """deliverable 缺 target / 空 target / 非法 decision / 空 actor_email 拒绝且不写。"""
    _seed(tmp_path)
    for bad in (
        {"scope": "deliverable", "target": "", "decision": "approved"},
        {"scope": "deliverable", "target": "   ", "decision": "approved"},
        {"scope": "deliverable", "target": "cover", "decision": "ok"},
        {"scope": "deliverable", "target": "cover", "decision": "approved", "actor_email": ""},
        {"scope": "deliverable", "decision": "approved"},
        {"scope": "deliverable", "target": "cover", "decision": "approved", "extra": 1},
    ):
        with pytest.raises(events.EventError) as ei:
            events.append_event(tmp_path, "e1", "signoff.recorded", bad, occurred_at=T0)
        assert ei.value.code == "invalid_payload"
    assert not _log_path(tmp_path).exists()


def test_unknown_scope_still_rejected_and_old_scopes_regression(tmp_path: Path) -> None:
    """未知 scope 仍拒绝；ac/go_live/handover 旧行为（只记录不改阶段）回归。"""
    _seed(tmp_path)
    with pytest.raises(events.EventError) as ei:
        events.append_event(tmp_path, "e1", "signoff.recorded",
                            _signoff("x", scope="unknown"), occurred_at=T0)
    assert ei.value.code == "invalid_payload"
    assert not _log_path(tmp_path).exists()
    for i, scope in enumerate(("ac", "go_live", "handover")):
        rec = events.append_event(tmp_path, "e1", "signoff.recorded",
                                  _signoff(f"{scope}-target-{i}", scope=scope, evidence_ref="reports/x.md"),
                                  occurred_at=T0)
        assert rec["payload"]["scope"] == scope
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["internal_phase"]["key"] == "phase0"
    assert proj["phase_index"] == 0
    assert proj["signoff_count"] == 3
    assert proj["deliverables"] == {}
    # 随后 phase 仍可按顺序推进
    events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T1)
    assert events.project_engagement(tmp_path, "e1")["internal_phase"]["key"] == "phase1"


def test_deliverable_allowed_when_paused_and_does_not_count_as_phase(tmp_path: Path) -> None:
    """pause 阻断的是 phase approved；deliverable 签认仍可记录且不计入阶段推进。"""
    _seed(tmp_path)
    events.append_event(tmp_path, "e1", "decision.recorded",
                        _decision("pause", resume_condition="等客户"), occurred_at=T0)
    rec = events.append_event(tmp_path, "e1", "signoff.recorded",
                              _signoff("cover", scope="deliverable"), occurred_at=T1)
    assert rec["sequence"] == 2
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["deliverables"]["cover"]["status"] == "approved"
    assert proj["internal_phase"]["key"] == "phase0"
    assert proj["phase_advance_blocked"] is True


# ================================================================ D. 采用观测 adoption.recorded

def test_adoption_numeric_and_str_values_recorded_in_order(tmp_path: Path) -> None:
    """合法 numeric/str 指标值写入；投影 records 保序、count 正确；不自动判定达标。"""
    _seed(tmp_path)
    a1 = events.append_event(tmp_path, "e1", "adoption.recorded", _adoption(), occurred_at=T0)
    a2 = events.append_event(tmp_path, "e1", "adoption.recorded",
                             _adoption(metric="defect_escape_rate", baseline="0.12%", target="0.05%",
                                       observed="0.07%", source="qa_report", note="第 2 周观测"),
                             occurred_at=T1)
    assert a1["sequence"] == 1 and a2["sequence"] == 2
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["adoption_count"] == 2
    assert [r["metric"] for r in proj["adoption_records"]] == ["weekly_active_users", "defect_escape_rate"]
    r1, r2 = proj["adoption_records"]
    assert set(r1) == {"sequence", "metric", "baseline", "target", "observed", "window", "source",
                       "decision_owner", "evidence_ref", "note", "occurred_at"}
    assert r1["sequence"] == 1 and r1["baseline"] == 120 and r1["target"] == "150" and r1["observed"] == 138.5
    assert r1["window"] == "2026-12-01..2026-12-14" and r1["source"] == "ops_dashboard"
    assert r1["decision_owner"] == "cs@fde" and r1["evidence_ref"] == "reports/adoption-w2.md"
    assert r1["note"] == "" and r1["occurred_at"] == T0
    assert r2["baseline"] == "0.12%" and r2["target"] == "0.05%" and r2["observed"] == "0.07%"
    assert r2["note"] == "第 2 周观测"
    # 不伪造达标结论
    assert "adoption_met" not in proj
    assert all("met" not in r and "matched" not in r for r in proj["adoption_records"])
    # payload 规范化：显式 note 保留，未给 note 时不补
    assert "note" not in a1["payload"]
    assert a2["payload"]["note"] == "第 2 周观测"
    json.dumps(proj, ensure_ascii=False)


@pytest.mark.parametrize("payload", [
    _adoption(metric=""),                                   # 空 metric
    _adoption(metric="   "),
    _adoption(evidence_ref=""),                             # 空 evidence_ref
    _adoption(window=""),                                   # 空 window
    _adoption(source=""),                                   # 空 source
    _adoption(decision_owner=""),                           # 空 decision_owner
    _adoption(baseline=True),                               # bool 不算数字
    _adoption(target=False),
    _adoption(observed=True),
    _adoption(baseline=""),                                 # 空字符串
    _adoption(observed="  "),
    _adoption(baseline=None),                               # None 不算数字/字符串
    _adoption(observed=[1]),                                # list 不算
    _adoption(observed=float("nan")),                       # NaN 不是有限数字
    _adoption(observed=float("inf")),                       # inf 不是有限数字
    _adoption(observed=float("-inf")),
    _adoption(note=123),                                    # note 非 str
    _adoption(extra="x"),                                   # 未知字段
    "not-a-dict",
])
def test_adoption_invalid_payload_rejected_and_not_written(tmp_path: Path, payload) -> None:
    """adoption 非法 payload → invalid_payload 且不写。"""
    _seed(tmp_path)
    with pytest.raises(events.EventError) as ei:
        events.append_event(tmp_path, "e1", "adoption.recorded", payload, occurred_at=T0)
    assert ei.value.code == "invalid_payload"
    assert not _log_path(tmp_path).exists()


@pytest.mark.parametrize("missing", ["metric", "baseline", "target", "observed", "window", "source",
                                     "decision_owner", "evidence_ref"])
def test_adoption_missing_required_field_rejected(tmp_path: Path, missing: str) -> None:
    """缺任一必填字段 → invalid_payload 且不写。"""
    _seed(tmp_path)
    payload = _adoption()
    payload.pop(missing)
    with pytest.raises(events.EventError) as ei:
        events.append_event(tmp_path, "e1", "adoption.recorded", payload, occurred_at=T0)
    assert ei.value.code == "invalid_payload"
    assert not _log_path(tmp_path).exists()


def test_adoption_does_not_change_phase_or_block(tmp_path: Path) -> None:
    """adoption 只记录，不改阶段/阻断/决策字段。"""
    _seed(tmp_path)
    events.append_event(tmp_path, "e1", "adoption.recorded", _adoption(), occurred_at=T0)
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["internal_phase"]["key"] == "phase0"
    assert proj["last_decision"] == "" and proj["phase_advance_blocked"] is False
    assert proj["deliverables"] == {} and proj["signoff_count"] == 0


# ================================================================ E. 交接演练 handover.recorded

def test_handover_partial_actions_not_completed_then_full_completed(tmp_path: Path) -> None:
    """部分动作合法但 handover_completed=False；一条记录四动作齐全后 completed=True。"""
    _seed(tmp_path)
    h1 = events.append_event(tmp_path, "e1", "handover.recorded",
                             _handover(performed=["use", "troubleshoot"]), occurred_at=T0)
    assert h1["payload"]["performed"] == ["use", "troubleshoot"]
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["handover_count"] == 1
    assert proj["handover_completed"] is False
    assert proj["handover_records"][0] == {
        "sequence": 1, "operator": "客户管理员-王工", "performed": ["use", "troubleshoot"],
        "evidence_ref": "reports/handover-drill-1.md", "note": "", "occurred_at": T0,
    }
    h2 = events.append_event(tmp_path, "e1", "handover.recorded",
                             _handover(operator="客户运维-赵工",
                                       performed=["restore", "train", "use", "troubleshoot"],
                                       evidence_ref="reports/handover-drill-2.md", note="现场演练"),
                             occurred_at=T1)
    assert h2["sequence"] == 2
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["handover_count"] == 2
    assert proj["handover_completed"] is True
    assert proj["handover_records"][1]["operator"] == "客户运维-赵工"
    assert proj["handover_records"][1]["note"] == "现场演练"
    assert proj["handover_records"][1]["performed"] == ["restore", "train", "use", "troubleshoot"]
    assert proj["handover_required_actions"] == ["use", "troubleshoot", "restore", "train"]
    # 交接不改阶段
    assert proj["internal_phase"]["key"] == "phase0"
    json.dumps(proj, ensure_ascii=False)


def test_handover_split_across_records_does_not_complete(tmp_path: Path) -> None:
    """四动作分散在两条记录（甚至不同操作者）不算 completed——固定规则：单条 record 须齐全。"""
    _seed(tmp_path)
    events.append_event(tmp_path, "e1", "handover.recorded",
                        _handover(operator="操作者A", performed=["use", "troubleshoot"]), occurred_at=T0)
    events.append_event(tmp_path, "e1", "handover.recorded",
                        _handover(operator="操作者B", performed=["restore", "train"]), occurred_at=T1)
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["handover_count"] == 2
    assert proj["handover_completed"] is False
    # 同一操作者分两次也不行
    events.append_event(tmp_path, "e1", "handover.recorded",
                        _handover(operator="操作者C", performed=["use", "train"]), occurred_at=T2)
    events.append_event(tmp_path, "e1", "handover.recorded",
                        _handover(operator="操作者C", performed=["restore", "troubleshoot"]), occurred_at=T3)
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["handover_count"] == 4
    assert proj["handover_completed"] is False
    # 再来一条四动作齐全 → completed
    events.append_event(tmp_path, "e1", "handover.recorded",
                        _handover(operator="操作者C", performed=["use", "troubleshoot", "restore", "train"],
                                  evidence_ref="reports/full.md"), occurred_at=T3)
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["handover_count"] == 5
    assert proj["handover_completed"] is True


def test_handover_duplicate_actions_deduped_preserving_order(tmp_path: Path) -> None:
    """performed 重复动作去重保序（规范化后写入 payload 与投影）。"""
    _seed(tmp_path)
    rec = events.append_event(tmp_path, "e1", "handover.recorded",
                              _handover(performed=["train", "use", "train", "use", "train"]), occurred_at=T0)
    assert rec["payload"]["performed"] == ["train", "use"]
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["handover_records"][0]["performed"] == ["train", "use"]
    assert proj["handover_completed"] is False
    # 四动作各自重复仍算齐全
    rec2 = events.append_event(tmp_path, "e1", "handover.recorded",
                               _handover(performed=["use", "use", "troubleshoot", "restore", "train",
                                                    "train"]), occurred_at=T1)
    assert rec2["payload"]["performed"] == ["use", "troubleshoot", "restore", "train"]
    assert events.project_engagement(tmp_path, "e1")["handover_completed"] is True


@pytest.mark.parametrize("payload", [
    _handover(performed=[]),                                   # 空 performed
    _handover(performed="use"),                                # 非 list
    _handover(performed=["use", ""]),                          # 空元素
    _handover(performed=["use", 1]),                           # 非 str 元素
    _handover(performed=["use", "deploy"]),                    # 未知动作
    _handover(operator=""),                                    # 空 operator
    _handover(operator="   "),
    _handover(evidence_ref=""),                                # 空 evidence_ref
    _handover(note=123),                                       # note 非 str
    _handover(extra=1),                                        # 未知字段
    {"operator": "o", "performed": ["use"]},                   # 缺 evidence_ref
    {"performed": ["use"], "evidence_ref": "r"},               # 缺 operator
    "not-a-dict",
])
def test_handover_invalid_payload_rejected_and_not_written(tmp_path: Path, payload) -> None:
    """handover 非法 payload → invalid_payload 且不写。"""
    _seed(tmp_path)
    with pytest.raises(events.EventError) as ei:
        events.append_event(tmp_path, "e1", "handover.recorded", payload, occurred_at=T0)
    assert ei.value.code == "invalid_payload"
    assert not _log_path(tmp_path).exists()


def test_handover_multiple_records_different_operators_and_determinism(tmp_path: Path) -> None:
    """多条记录/不同 operator 计数正确；投影重复一致、JSON 可序列化、返回副本隔离。"""
    _seed(tmp_path)
    events.append_event(tmp_path, "e1", "handover.recorded", _handover(operator="甲", performed=["use"]),
                        occurred_at=T0)
    events.append_event(tmp_path, "e1", "handover.recorded", _handover(operator="乙", performed=["train"]),
                        occurred_at=T1)
    events.append_event(tmp_path, "e1", "handover.recorded", _handover(operator="甲", performed=["restore"]),
                        occurred_at=T2)
    proj1 = events.project_engagement(tmp_path, "e1")
    proj2 = events.project_engagement(tmp_path, "e1")
    assert proj1 == proj2
    assert proj1["handover_count"] == 3
    assert proj1["handover_completed"] is False
    assert [r["operator"] for r in proj1["handover_records"]] == ["甲", "乙", "甲"]
    assert [r["sequence"] for r in proj1["handover_records"]] == [1, 2, 3]
    dumped = json.dumps(proj1, ensure_ascii=False, sort_keys=True)
    assert json.loads(dumped) == proj1
    # 返回副本隔离
    proj1["handover_records"][0]["performed"].append("train")
    proj1["decisions"].append({"fake": 1})
    proj3 = events.project_engagement(tmp_path, "e1")
    assert proj3["handover_records"][0]["performed"] == ["use"]
    assert proj3["decisions"] == []


# ================================================================ F. 新事件 + 篡改检测

def _extended_log(tmp_path: Path) -> Path:
    """写一条包含新旧全部事件类型的自洽日志，返回路径。"""
    _seed(tmp_path)
    events.append_event(tmp_path, "e1", "evidence.recorded", _ev("ev-1"), occurred_at=T0)
    events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T0)
    events.append_event(tmp_path, "e1", "decision.recorded", _decision("continue"), occurred_at=T1)
    events.append_event(tmp_path, "e1", "signoff.recorded",
                        _signoff("script:v2", scope="deliverable", actor_email="客户-李工"), occurred_at=T1)
    events.append_event(tmp_path, "e1", "adoption.recorded", _adoption(), occurred_at=T2)
    events.append_event(tmp_path, "e1", "handover.recorded",
                        _handover(performed=["use", "troubleshoot", "restore", "train"]), occurred_at=T3)
    return _log_path(tmp_path)


def _mutate_line(path: Path, idx: int, fn) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    obj = json.loads(lines[idx])
    fn(obj)
    lines[idx] = _canon(obj)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


@pytest.mark.parametrize("name,mutator", [
    ("decision_value", lambda o: o["payload"].__setitem__("decision", "bogus")),
    ("decision_reason", lambda o: o["payload"].__setitem__("reason", "")),
    ("deliverable_scope", lambda o: o["payload"].__setitem__("scope", "nope")),
    ("adoption_metric", lambda o: o["payload"].__setitem__("metric", "hacked")),
    ("adoption_bool", lambda o: o["payload"].__setitem__("observed", True)),
    ("handover_action", lambda o: o["payload"].__setitem__("performed", ["fly"])),
    ("handover_empty", lambda o: o["payload"].__setitem__("performed", [])),
    ("hash", lambda o: o.__setitem__("hash", "e" * 64)),
    ("prev_hash", lambda o: o.__setitem__("prev_hash", "f" * 64)),
    ("event_type", lambda o: o.__setitem__("event_type", "decision.deleted")),
])
def test_tamper_extended_log_detected(tmp_path: Path, name: str, mutator) -> None:
    """含新类型的日志被篡改（payload 语义违例/哈希链断/未知类型）→ load_events 抛 EventLogError。"""
    path = _extended_log(tmp_path)
    idx = {"decision_value": 2, "decision_reason": 2, "deliverable_scope": 3, "adoption_metric": 4,
           "adoption_bool": 4, "handover_action": 5, "handover_empty": 5,
           "hash": 2, "prev_hash": 2, "event_type": 2}[name]
    _mutate_line(path, idx, mutator)
    with pytest.raises(events.EventLogError):
        events.load_events(tmp_path, "e1")


def test_extended_log_roundtrip_and_project_deterministic(tmp_path: Path) -> None:
    """扩展日志 load/verify/project 全绿，重复投影一致、JSON 可序列化、字节不变。"""
    path = _extended_log(tmp_path)
    before = path.read_bytes()
    loaded = events.load_events(tmp_path, "e1")
    assert len(loaded) == 6
    assert events.verify_events(loaded, "e1") is True
    p1 = events.project_events("e1", loaded)
    p2 = events.project_engagement(tmp_path, "e1")
    assert p1 == p2
    assert path.read_bytes() == before
    assert p1["internal_phase"]["key"] == "phase1"
    assert p1["last_decision"] == "continue"
    assert p1["deliverables"]["script:v2"]["status"] == "approved"
    assert p1["adoption_count"] == 1
    assert p1["handover_count"] == 1 and p1["handover_completed"] is True
    json.dumps(p1, ensure_ascii=False)
    # 不修改入参
    snapshot = copy.deepcopy(loaded)
    events.project_events("e1", loaded)
    assert loaded == snapshot


def test_project_events_rejects_semantic_violations_in_forged_chain() -> None:
    """project_events 不信任外部 list：合成哈希链自洽但语义违规（stop 后决策/phase approved、pause 后 approved）也拒绝。"""
    appr = _signoff("phase1")
    # pause → phase approved：phase_advance_blocked
    forged_pause = _forge_records("e1", [
        ("decision.recorded", _decision("pause", resume_condition="等")),
        ("signoff.recorded", appr),
    ])
    with pytest.raises(events.EventError) as ei:
        events.project_events("e1", forged_pause)
    assert ei.value.code == "phase_advance_blocked"
    assert events.verify_events(forged_pause, "e1") is False
    # stop → 后续决策：project_stopped
    forged_stop_dec = _forge_records("e1", [
        ("decision.recorded", _decision("stop")),
        ("decision.recorded", _decision("continue")),
    ])
    with pytest.raises(events.EventError) as ei:
        events.project_events("e1", forged_stop_dec)
    assert ei.value.code == "project_stopped"
    # stop → phase approved：project_stopped
    forged_stop_phase = _forge_records("e1", [
        ("decision.recorded", _decision("stop")),
        ("signoff.recorded", appr),
    ])
    with pytest.raises(events.EventError) as ei:
        events.project_events("e1", forged_stop_phase)
    assert ei.value.code == "project_stopped"
    # pause → rejected phase 合法；continue → approved 合法
    ok = _forge_records("e1", [
        ("decision.recorded", _decision("pause", resume_condition="等")),
        ("signoff.recorded", _signoff("phase1", decision="rejected")),
        ("decision.recorded", _decision("continue")),
        ("signoff.recorded", appr),
    ])
    proj = events.project_events("e1", ok)
    assert proj["internal_phase"]["key"] == "phase1"
    assert proj["phase_advance_blocked"] is False
