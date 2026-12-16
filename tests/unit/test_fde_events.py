"""TASK-093：append-only 事件账 + 阶段/证据投影内核测试（D-002 / D-039）。

覆盖（真实读/写 tmp_path，不 mock 核心）：
- append_event / load_events：首条事件 seq/prev zeros/64hex hash/唯一 id/确定 occurred_at、
  链式 prev/hash、UTF-8 中文、换行格式；
- 阶段：phase0→phase1→phase2→phase3→phase4 与客户步映射；跳过/回退/重复/未知 target/
  非法 decision/非法 scope 拒绝且日志字节不变；rejected 记录不推进；ac/go_live/handover 不改阶段；
- 证据：recorded 默认 internal / client / ac_ids 去重；重复 evidence_id 拒绝；
  invalidated 保留记录 + valid=false + 计数变化 + 字段正确；重复失效/未知 id 拒绝；失效后再 recorded 拒绝；
- 篡改/损坏检测：改 payload/event_id/prev_hash/hash/sequence、删中间行、交换两行、追加假行、
  截断末行、坏 JSON、空行、非对象、未知字段、空文件 → load_events 抛 EventLogError；
  损坏后 append_event 拒绝且原文件字节不变；未知 event_type/payload 非 dict 不写；
- Engagement：不存在/路径穿越 id → not_found/错误且不建目录/events.jsonl；e1 其它文件不被触碰；
- 并发：20 线程并发 append 20 条最终 seq 1..N 连续、链完整、无半行/坏 JSON；锁文件存在；
- 确定性投影：重复 project 相等；project_engagement == load+project；JSON 可序列化；只读不改日志。

运行：
    .venv/Scripts/python.exe -m pytest tests/unit/test_fde_events.py -q -p no:cacheprovider
"""
from __future__ import annotations

import ast
import hashlib
import json
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import events, models, store  # noqa: E402

T0 = "2026-12-17T08:00:00+00:00"
T1 = "2026-12-17T08:01:00+00:00"
T2 = "2026-12-17T08:02:00+00:00"
Z = events.ZERO_HASH


# ================================================================ 辅助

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


def _canon(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def _write_lines(path: Path, lines: list[str]) -> None:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


# ================================================================ A. 基本记录与哈希链

def test_event_log_path_uses_safe_engagement_dir(tmp_path: Path) -> None:
    """事件账路径固定 <data_dir>/fde/engagements/<eid>/events.jsonl，复用安全 id 规则。"""
    p = events.event_log_path(tmp_path, "e1")
    assert p == tmp_path / "fde" / "engagements" / "e1" / "events.jsonl"
    for bad in ("", "  ", "../x", "a/b", "a\\b", "..", "a..b"):
        with pytest.raises(ValueError):
            events.event_log_path(tmp_path, bad)


def test_first_event_record_shape_and_hash(tmp_path: Path) -> None:
    """首条事件：sequence=1、prev_hash=64 个 0、hash=64hex、event_id 唯一、occurred_at 确定。"""
    _seed(tmp_path)
    rec = events.append_event(tmp_path, "e1", "evidence.recorded", _ev(), occurred_at=T0)
    assert rec["sequence"] == 1
    assert rec["engagement_id"] == "e1"
    assert rec["event_type"] == "evidence.recorded"
    assert rec["actor"] == "fde@local"
    assert rec["occurred_at"] == T0
    assert rec["prev_hash"] == "0" * 64
    assert len(rec["hash"]) == 64 and all(c in "0123456789abcdef" for c in rec["hash"])
    assert rec["event_id"].startswith("evt_") and len(rec["event_id"]) > 8
    # 哈希 = sha256(canonical_json(record_without_hash))
    body = {k: v for k, v in rec.items() if k != "hash"}
    expected = hashlib.sha256(_canon(body).encode("utf-8")).hexdigest()
    assert rec["hash"] == expected
    # payload 规范化：默认 visibility=internal
    assert rec["payload"]["visibility"] == "internal"
    assert rec["payload"]["ac_ids"] == ["AC-1"]

    # 磁盘一行 UTF-8 JSON、以 \n 结尾、稳定写法
    raw = _log_path(tmp_path).read_bytes()
    assert raw.endswith(b"\n")
    assert raw.count(b"\n") == 1
    on_disk = json.loads(raw.decode("utf-8").strip())
    assert on_disk == rec

    loaded = events.load_events(tmp_path, "e1")
    assert loaded == [rec]
    assert events.verify_events(loaded) is True
    assert events.verify_events(loaded, "e1") is True


def test_second_third_event_chain_and_unique_ids(tmp_path: Path) -> None:
    """第二/第三事件 prev 链、hash 验证、event_id 唯一；load_events 一致。"""
    _seed(tmp_path)
    e1 = events.append_event(tmp_path, "e1", "evidence.recorded", _ev("ev-1", ac_ids=["AC-1"]), occurred_at=T0)
    e2 = events.append_event(tmp_path, "e1", "evidence.recorded", _ev("ev-2", ac_ids=["AC-2"]), occurred_at=T1)
    e3 = events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T2)
    assert [e["sequence"] for e in (e1, e2, e3)] == [1, 2, 3]
    assert e2["prev_hash"] == e1["hash"]
    assert e3["prev_hash"] == e2["hash"]
    assert len({e["event_id"] for e in (e1, e2, e3)}) == 3
    for i, e in enumerate((e1, e2, e3)):
        assert e["sequence"] == i + 1
    loaded = events.load_events(tmp_path, "e1")
    assert loaded == [e1, e2, e3]
    assert _lines(_log_path(tmp_path)) == [_canon(e) for e in (e1, e2, e3)]


def test_utf8_chinese_payload_roundtrip(tmp_path: Path) -> None:
    """UTF-8 中文 payload 正常落盘与读回；落盘文件不是 \\uXXXX 转义。"""
    _seed(tmp_path)
    rec = events.append_event(tmp_path, "e1", "signoff.recorded",
                              _signoff("phase1", comment="需求边界确认，客户同意", actor_email="fde@本地"),
                              occurred_at=T0)
    raw = _log_path(tmp_path).read_text(encoding="utf-8")
    assert "需求边界确认，客户同意" in raw
    assert "\\u" not in raw
    loaded = events.load_events(tmp_path, "e1")
    assert loaded[0]["payload"]["comment"] == "需求边界确认，客户同意"
    assert loaded[0]["payload"]["actor_email"] == "fde@本地"
    assert loaded[0] == rec


def test_occurred_at_default_is_utc_iso_and_parseable(tmp_path: Path) -> None:
    """occurred_at 缺省为 UTC ISO；可被 datetime.fromisoformat 解析。"""
    _seed(tmp_path)
    rec = events.append_event(tmp_path, "e1", "evidence.recorded", _ev())
    parsed = datetime.fromisoformat(rec["occurred_at"])
    assert parsed.tzinfo is not None
    assert parsed.utcoffset().total_seconds() == 0
    assert events.load_events(tmp_path, "e1") == [rec]


def test_custom_actor_and_invalid_actor(tmp_path: Path) -> None:
    """actor 可自定义；空/非 str actor 拒绝且不写。"""
    _seed(tmp_path)
    rec = events.append_event(tmp_path, "e1", "evidence.recorded", _ev(), actor="dsh@brain", occurred_at=T0)
    assert rec["actor"] == "dsh@brain"
    for bad in ("", "  ", 123, None):
        with pytest.raises(events.EventError) as ei:
            events.append_event(tmp_path, "e1", "evidence.recorded", _ev("ev-2"), actor=bad)  # type: ignore[arg-type]
        assert ei.value.code == "invalid_actor"
    assert len(events.load_events(tmp_path, "e1")) == 1


def test_bad_occurred_at_rejected(tmp_path: Path) -> None:
    """occurred_at 不可解析 → 拒绝且不写。"""
    _seed(tmp_path)
    for bad in ("not-a-time", "", "   ", 12345):
        with pytest.raises(events.EventError) as ei:
            events.append_event(tmp_path, "e1", "evidence.recorded", _ev(), occurred_at=bad)  # type: ignore[arg-type]
        assert ei.value.code == "invalid_occurred_at"
    assert not _log_path(tmp_path).exists()


# ================================================================ B. 阶段推进

def test_initial_projection_phase0_requirements(tmp_path: Path) -> None:
    """空账投影：phase0 / requirements，source=event_log，last_hash=zeros。"""
    _seed(tmp_path)
    assert events.load_events(tmp_path, "e1") == []
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["engagement_id"] == "e1"
    assert proj["source"] == "event_log"
    assert proj["internal_phase"] == {"key": "phase0", "label": "Phase 0 准入清障", "short": "P0"}
    assert proj["customer_step"] == {"key": "requirements", "label": "需求拆解与边界", "short": "S1"}
    assert proj["phase_index"] == 0
    assert proj["evidence"] == {}
    assert proj["evidence_count"] == 0
    assert proj["valid_evidence_count"] == 0
    assert proj["signoff_count"] == 0
    assert proj["last_sequence"] == 0
    assert proj["last_hash"] == Z


@pytest.mark.parametrize("target,phase_idx,phase_key,step_key", [
    ("phase1", 1, "phase1", "requirements"),
    ("phase2", 2, "phase2", "poc"),
    ("phase3", 3, "phase3", "privatization"),
    ("phase4", 4, "phase4", "handover"),
])
def test_phase_progression_and_customer_mapping(tmp_path: Path, target: str, phase_idx: int,
                                                phase_key: str, step_key: str) -> None:
    """按顺序 approved 推进 phase0→…→phase4，投影内部段/客户步同步正确。"""
    _seed(tmp_path)
    for i in range(1, phase_idx + 1):
        events.append_event(tmp_path, "e1", "signoff.recorded", _signoff(f"phase{i}"), occurred_at=T0)
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["internal_phase"]["key"] == phase_key
    assert proj["phase_index"] == phase_idx
    assert proj["customer_step"]["key"] == step_key
    assert proj["signoff_count"] == phase_idx
    assert proj["last_sequence"] == phase_idx
    assert proj["source"] == "event_log"


def test_phase_full_walk_and_rejected_does_not_advance(tmp_path: Path) -> None:
    """走完全链；rejected 签认记录但不推进阶段；末段继续 approved 也 out_of_order。"""
    _seed(tmp_path)
    rej = events.append_event(tmp_path, "e1", "signoff.recorded",
                              _signoff("phase1", decision="rejected", comment="材料不全"), occurred_at=T0)
    assert rej["payload"]["decision"] == "rejected"
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["internal_phase"]["key"] == "phase0"
    assert proj["signoff_count"] == 1
    for i in range(1, 5):
        events.append_event(tmp_path, "e1", "signoff.recorded", _signoff(f"phase{i}"), occurred_at=T1)
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["internal_phase"]["key"] == "phase4"
    assert proj["customer_step"]["key"] == "handover"
    assert proj["phase_index"] == 4
    assert proj["signoff_count"] == 5
    with pytest.raises(events.EventError) as ei:
        events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase4"), occurred_at=T2)
    assert ei.value.code == "phase_out_of_order"


def test_rejected_phase_signoff_requires_valid_phase_target(tmp_path: Path) -> None:
    """rejected 的 phase target 也必须是合法 phase key；未知 target 拒绝且日志不变。"""
    _seed(tmp_path)
    with pytest.raises(events.EventError):
        events.append_event(tmp_path, "e1", "signoff.recorded",
                            _signoff("phase9", decision="rejected"), occurred_at=T0)
    assert not _log_path(tmp_path).exists()


@pytest.mark.parametrize("payload", [
    _signoff("phase3"),                      # 跳过 phase2
    _signoff("phase4"),                      # 跳过更多
    _signoff("phase0"),                      # 回退/重复当前段
    _signoff("phase9"),                      # 未知 target
    _signoff("bogus"),
])
def test_phase_approved_out_of_order_rejected_and_log_unchanged(tmp_path: Path, payload: dict) -> None:
    """phase approved 跳过/回退/重复/未知 target → EventError，且日志字节不变。"""
    _seed(tmp_path)
    events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T0)
    path = _log_path(tmp_path)
    before = path.read_bytes()
    with pytest.raises(events.EventError) as ei:
        events.append_event(tmp_path, "e1", "signoff.recorded", payload, occurred_at=T1)
    assert ei.value.code == "phase_out_of_order"
    assert path.read_bytes() == before
    assert len(events.load_events(tmp_path, "e1")) == 1


def test_phase_rollback_after_advance_rejected(tmp_path: Path) -> None:
    """推进到 phase2 后 approved phase1（回退）→ out_of_order，日志不变。"""
    _seed(tmp_path)
    events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T0)
    events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase2"), occurred_at=T0)
    before = _log_path(tmp_path).read_bytes()
    with pytest.raises(events.EventError) as ei:
        events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T1)
    assert ei.value.code == "phase_out_of_order"
    assert _log_path(tmp_path).read_bytes() == before
    assert events.project_engagement(tmp_path, "e1")["internal_phase"]["key"] == "phase2"


def test_phase_duplicate_enter_rejected(tmp_path: Path) -> None:
    """重复进入当前段（phase1 后再 approved phase1）→ out_of_order。"""
    _seed(tmp_path)
    events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T0)
    before = _log_path(tmp_path).read_bytes()
    with pytest.raises(events.EventError) as ei:
        events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T1)
    assert ei.value.code == "phase_out_of_order"
    assert _log_path(tmp_path).read_bytes() == before


@pytest.mark.parametrize("payload", [
    {"scope": "phase", "target": "phase1"},                              # 缺 decision
    {"scope": "phase", "decision": "approved"},                          # 缺 target
    {"scope": "phase", "target": "", "decision": "approved"},            # 空 target
    {"scope": "phase", "target": "phase1", "decision": "maybe"},         # 非法 decision
    {"scope": "nope", "target": "phase1", "decision": "approved"},       # 非法 scope
    {"target": "phase1", "decision": "approved"},                        # 缺 scope
    {"scope": "ac", "target": "AC-1", "decision": "approved", "extra": 1},  # 未知字段
    {"scope": "phase", "target": "phase1", "decision": "approved", "comment": 123},     # comment 非 str
    {"scope": "phase", "target": "phase1", "decision": "approved", "evidence_ref": 9},  # 非 str
    {"scope": "phase", "target": "phase1", "decision": "approved", "actor_email": ""},  # 空
    "not-a-dict",
])
def test_signoff_invalid_payload_rejected_and_not_written(tmp_path: Path, payload) -> None:
    """非法 scope/decision/缺字段/未知字段/非 dict → 拒绝且不写。"""
    _seed(tmp_path)
    with pytest.raises(events.EventError):
        events.append_event(tmp_path, "e1", "signoff.recorded", payload, occurred_at=T0)
    assert not _log_path(tmp_path).exists()


def test_non_phase_signoffs_only_recorded_not_advance(tmp_path: Path) -> None:
    """ac / go_live / handover 签认只记签认，不改 phase/customer。"""
    _seed(tmp_path)
    for i, scope in enumerate(("ac", "go_live", "handover")):
        rec = events.append_event(tmp_path, "e1", "signoff.recorded",
                                  _signoff(f"{scope}-target-{i}", scope=scope, evidence_ref="reports/x.md"),
                                  occurred_at=T0)
        assert rec["payload"]["scope"] == scope
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["internal_phase"]["key"] == "phase0"
    assert proj["customer_step"]["key"] == "requirements"
    assert proj["phase_index"] == 0
    assert proj["signoff_count"] == 3
    assert proj["last_sequence"] == 3


def test_phase_signoff_does_not_mutate_engagement_stage(tmp_path: Path) -> None:
    """投影/事件不改 models.Engagement.stage 与 engagement.json 字节。"""
    _seed(tmp_path, stage="draft")
    eng_path = store.engagement_dir(tmp_path, "e1") / "engagement.json"
    before = eng_path.read_bytes()
    for i in range(1, 5):
        events.append_event(tmp_path, "e1", "signoff.recorded", _signoff(f"phase{i}"), occurred_at=T0)
    assert eng_path.read_bytes() == before
    assert store.load_engagement(tmp_path, "e1").stage == "draft"
    assert events.project_engagement(tmp_path, "e1")["internal_phase"]["key"] == "phase4"


# ================================================================ C. 证据

def test_evidence_recorded_defaults_and_client(tmp_path: Path) -> None:
    """recorded 默认 visibility=internal；client 可选；ac_ids 去重保序。"""
    _seed(tmp_path)
    r1 = events.append_event(tmp_path, "e1", "evidence.recorded",
                             _ev("ev-1", ac_ids=["AC-2", "AC-1", "AC-2", "AC-3"]), occurred_at=T0)
    r2 = events.append_event(tmp_path, "e1", "evidence.recorded",
                             _ev("ev-2", ac_ids=["AC-1"], visibility="client", sha256="a" * 64), occurred_at=T1)
    assert r1["payload"]["visibility"] == "internal"
    assert r1["payload"]["ac_ids"] == ["AC-2", "AC-1", "AC-3"]
    assert "sha256" not in r1["payload"]
    assert r2["payload"]["visibility"] == "client"
    assert r2["payload"]["sha256"] == "a" * 64
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["evidence"]["ev-1"] == {
        "evidence_id": "ev-1", "ac_ids": ["AC-2", "AC-1", "AC-3"], "kind": "report",
        "ref": "reports/ev-1.md", "sha256": "", "visibility": "internal", "valid": True,
        "recorded_sequence": 1, "invalidated_by": "", "invalidated_at": "", "invalidation_reason": "",
    }
    assert proj["evidence"]["ev-2"]["visibility"] == "client"
    assert proj["evidence"]["ev-2"]["sha256"] == "a" * 64
    assert proj["evidence"]["ev-2"]["recorded_sequence"] == 2
    assert proj["evidence_count"] == 2
    assert proj["valid_evidence_count"] == 2
    assert proj["internal_phase"]["key"] == "phase0"


@pytest.mark.parametrize("payload", [
    {"evidence_id": "ev-1", "ac_ids": ["AC-1"], "kind": "report"},                       # 缺 ref
    {"evidence_id": "ev-1", "ac_ids": [], "kind": "report", "ref": "r"},                # 空 ac_ids
    {"evidence_id": "ev-1", "ac_ids": ["AC-1", ""], "kind": "report", "ref": "r"},      # 空元素
    {"evidence_id": "ev-1", "ac_ids": ["AC-1", 2], "kind": "report", "ref": "r"},       # 非 str 元素
    {"evidence_id": "ev-1", "ac_ids": "AC-1", "kind": "report", "ref": "r"},            # 非 list
    {"evidence_id": "", "ac_ids": ["AC-1"], "kind": "report", "ref": "r"},              # 空 id
    {"evidence_id": "../evil", "ac_ids": ["AC-1"], "kind": "report", "ref": "r"},       # 不安全 id
    {"evidence_id": "ev-1", "ac_ids": ["AC-1"], "kind": "", "ref": "r"},                # 空 kind
    {"evidence_id": "ev-1", "ac_ids": ["AC-1"], "kind": "report", "ref": ""},           # 空 ref
    {"evidence_id": "ev-1", "ac_ids": ["AC-1"], "kind": "report", "ref": "r", "visibility": "public"},
    {"evidence_id": "ev-1", "ac_ids": ["AC-1"], "kind": "report", "ref": "r", "sha256": 123},
    {"evidence_id": "ev-1", "ac_ids": ["AC-1"], "kind": "report", "ref": "r", "bogus": 1},
    "not-a-dict",
])
def test_evidence_recorded_invalid_payload_rejected(tmp_path: Path, payload) -> None:
    """evidence.recorded 非法 payload → 拒绝且不写。"""
    _seed(tmp_path)
    with pytest.raises(events.EventError):
        events.append_event(tmp_path, "e1", "evidence.recorded", payload, occurred_at=T0)
    assert not _log_path(tmp_path).exists()


def test_duplicate_evidence_id_rejected(tmp_path: Path) -> None:
    """重复 evidence_id（无论是否已 invalidated）→ duplicate_evidence，日志不变。"""
    _seed(tmp_path)
    events.append_event(tmp_path, "e1", "evidence.recorded", _ev("ev-1"), occurred_at=T0)
    path = _log_path(tmp_path)
    before = path.read_bytes()
    with pytest.raises(events.EventError) as ei:
        events.append_event(tmp_path, "e1", "evidence.recorded", _ev("ev-1", kind="other"), occurred_at=T1)
    assert ei.value.code == "duplicate_evidence"
    assert path.read_bytes() == before
    # 失效后再 recorded 同 id 仍拒绝
    events.append_event(tmp_path, "e1", "evidence.invalidated",
                        {"evidence_id": "ev-1", "reason": "过期", "invalidated_by": "fde@local"}, occurred_at=T1)
    before = path.read_bytes()
    with pytest.raises(events.EventError) as ei:
        events.append_event(tmp_path, "e1", "evidence.recorded", _ev("ev-1"), occurred_at=T2)
    assert ei.value.code == "duplicate_evidence"
    assert path.read_bytes() == before


def test_evidence_invalidated_keeps_record_and_counts(tmp_path: Path) -> None:
    """invalidated：valid=false 保留记录；valid_evidence_count 降、evidence_count 不变；字段正确。"""
    _seed(tmp_path)
    events.append_event(tmp_path, "e1", "evidence.recorded", _ev("ev-1"), occurred_at=T0)
    events.append_event(tmp_path, "e1", "evidence.recorded", _ev("ev-2"), occurred_at=T0)
    inv = events.append_event(tmp_path, "e1", "evidence.invalidated",
                              {"evidence_id": "ev-1", "reason": "文件被替换", "invalidated_by": "dsh@brain"},
                              occurred_at=T2)
    assert inv["payload"] == {"evidence_id": "ev-1", "reason": "文件被替换", "invalidated_by": "dsh@brain"}
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["evidence_count"] == 2
    assert proj["valid_evidence_count"] == 1
    entry = proj["evidence"]["ev-1"]
    assert entry["valid"] is False
    assert entry["invalidated_by"] == "dsh@brain"
    assert entry["invalidated_at"] == T2
    assert entry["invalidation_reason"] == "文件被替换"
    assert entry["recorded_sequence"] == 1
    # 原记录仍在
    assert proj["evidence"]["ev-2"]["valid"] is True
    assert proj["evidence"]["ev-1"]["kind"] == "report"
    # 事件账仍保留 3 条事件（不删除）
    assert len(events.load_events(tmp_path, "e1")) == 3


def test_evidence_invalidated_rejects_repeat_unknown_and_bad_payload(tmp_path: Path) -> None:
    """重复失效 / 未知 id / 非法 payload 拒绝，日志不变。"""
    _seed(tmp_path)
    events.append_event(tmp_path, "e1", "evidence.recorded", _ev("ev-1"), occurred_at=T0)
    events.append_event(tmp_path, "e1", "evidence.invalidated",
                        {"evidence_id": "ev-1", "reason": "r", "invalidated_by": "b"}, occurred_at=T1)
    path = _log_path(tmp_path)
    before = path.read_bytes()
    with pytest.raises(events.EventError) as ei:
        events.append_event(tmp_path, "e1", "evidence.invalidated",
                            {"evidence_id": "ev-1", "reason": "r2", "invalidated_by": "b"}, occurred_at=T2)
    assert ei.value.code == "already_invalidated"
    assert path.read_bytes() == before
    with pytest.raises(events.EventError) as ei:
        events.append_event(tmp_path, "e1", "evidence.invalidated",
                            {"evidence_id": "ev-ghost", "reason": "r", "invalidated_by": "b"}, occurred_at=T2)
    assert ei.value.code == "unknown_evidence"
    for bad in (
        {"evidence_id": "ev-1", "reason": "r"},
        {"evidence_id": "ev-1", "reason": "", "invalidated_by": "b"},
        {"evidence_id": "ev-1", "reason": "r", "invalidated_by": ""},
        {"evidence_id": "ev-1", "reason": "r", "invalidated_by": "b", "extra": 1},
        "not-a-dict",
    ):
        with pytest.raises(events.EventError):
            events.append_event(tmp_path, "e1", "evidence.invalidated", bad, occurred_at=T2)
    assert path.read_bytes() == before
    assert events.project_engagement(tmp_path, "e1")["evidence"]["ev-1"]["invalidation_reason"] == "r"


def test_unknown_event_type_rejected_not_written(tmp_path: Path) -> None:
    """未知 event_type → unknown_event_type；日志不建/不变。"""
    _seed(tmp_path)
    with pytest.raises(events.EventError) as ei:
        events.append_event(tmp_path, "e1", "stage.hacked", {"x": 1}, occurred_at=T0)
    assert ei.value.code == "unknown_event_type"
    assert not _log_path(tmp_path).exists()
    events.append_event(tmp_path, "e1", "evidence.recorded", _ev(), occurred_at=T0)
    before = _log_path(tmp_path).read_bytes()
    with pytest.raises(events.EventError) as ei:
        events.append_event(tmp_path, "e1", "signoff.deleted", {}, occurred_at=T1)
    assert ei.value.code == "unknown_event_type"
    assert _log_path(tmp_path).read_bytes() == before


def test_payload_oversize_rejected(tmp_path: Path) -> None:
    """超长异常 payload（comment 超 MAX_PAYLOAD_BYTES）→ payload_too_large 且不写。"""
    _seed(tmp_path)
    big = {"scope": "phase", "target": "phase1", "decision": "approved",
           "comment": "x" * (events.MAX_PAYLOAD_BYTES + 10)}
    with pytest.raises(events.EventError) as ei:
        events.append_event(tmp_path, "e1", "signoff.recorded", big, occurred_at=T0)
    assert ei.value.code == "payload_too_large"
    assert not _log_path(tmp_path).exists()


# ================================================================ D. 篡改 / 损坏检测

def _three_events(tmp_path: Path) -> Path:
    _seed(tmp_path)
    events.append_event(tmp_path, "e1", "evidence.recorded", _ev("ev-1"), occurred_at=T0)
    events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T1)
    events.append_event(tmp_path, "e1", "evidence.recorded", _ev("ev-2"), occurred_at=T2)
    return _log_path(tmp_path)


def _mutate_line(path: Path, idx: int, fn) -> None:
    lines = _lines(path)
    obj = json.loads(lines[idx])
    fn(obj)
    lines[idx] = _canon(obj)
    _write_lines(path, lines)


@pytest.mark.parametrize("name,mutator", [
    ("payload", lambda o: o["payload"].__setitem__("ac_ids", ["AC-9"])),
    ("event_id", lambda o: o.__setitem__("event_id", "evt_deadbeefdeadbeef")),
    ("prev_hash", lambda o: o.__setitem__("prev_hash", "f" * 64)),
    ("hash", lambda o: o.__setitem__("hash", "e" * 64)),
    ("sequence", lambda o: o.__setitem__("sequence", 99)),
    ("actor", lambda o: o.__setitem__("actor", "attacker")),
    ("occurred_at", lambda o: o.__setitem__("occurred_at", "not-a-time")),
    ("engagement_id", lambda o: o.__setitem__("engagement_id", "e2")),
    ("event_type", lambda o: o.__setitem__("event_type", "stage.hacked")),
    ("extra_field", lambda o: o.__setitem__("extra", 1)),
    ("drop_field", lambda o: o.pop("actor")),
    ("bad_event_id_format", lambda o: o.__setitem__("event_id", "bad-id")),
    ("dup_event_id", None),  # 特殊：把第 2 行 event_id 改成第 1 行同值（见下）
])
def test_tamper_detected(tmp_path: Path, name: str, mutator) -> None:
    """改某行 payload/event_id/prev_hash/hash/sequence/actor/... → load_events 抛 EventLogError。"""
    path = _three_events(tmp_path)
    if name == "dup_event_id":
        lines = _lines(path)
        first = json.loads(lines[0])
        second = json.loads(lines[1])
        second["event_id"] = first["event_id"]
        lines[1] = _canon(second)
        _write_lines(path, lines)
    else:
        _mutate_line(path, 1, mutator)
    with pytest.raises(events.EventLogError):
        events.load_events(tmp_path, "e1")


def test_tamper_detected_project_and_verify(tmp_path: Path) -> None:
    """project_events 拒绝篡改/乱序；verify_events 返回 False；project_engagement 抛错。"""
    path = _three_events(tmp_path)
    good = events.load_events(tmp_path, "e1")
    assert events.verify_events(good) is True
    tampered = [dict(e) for e in good]
    tampered[0] = dict(tampered[0], payload=dict(tampered[0]["payload"], ac_ids=["AC-9"]))
    assert events.verify_events(tampered) is False
    with pytest.raises(events.EventLogError):
        events.project_events("e1", tampered)
    # 外部传入乱序 list 也拒绝
    with pytest.raises(events.EventLogError):
        events.project_events("e1", [good[1], good[0], good[2]])
    with pytest.raises(events.EventLogError):
        events.project_events("e1", [dict(good[0], event_type="unknown.type")])
    # 磁盘篡改后 project_engagement 抛错
    _mutate_line(path, 0, lambda o: o["payload"].__setitem__("ac_ids", ["AC-9"]))
    assert events.verify_events(good) is True  # 内存旧 list 仍合法
    with pytest.raises(events.EventLogError):
        events.project_engagement(tmp_path, "e1")


def test_delete_middle_line_detected(tmp_path: Path) -> None:
    """删除中间行 → 序号不连续/prev 链断 → EventLogError。"""
    path = _three_events(tmp_path)
    lines = _lines(path)
    _write_lines(path, [lines[0], lines[2]])
    with pytest.raises(events.EventLogError):
        events.load_events(tmp_path, "e1")


def test_delete_first_line_detected(tmp_path: Path) -> None:
    """删除首行 → 第 1 行 sequence=2 且 prev_hash 非 zeros → EventLogError。"""
    path = _three_events(tmp_path)
    lines = _lines(path)
    _write_lines(path, lines[1:])
    with pytest.raises(events.EventLogError):
        events.load_events(tmp_path, "e1")


def test_swap_two_lines_detected(tmp_path: Path) -> None:
    """交换两行 → 链断/序号乱 → EventLogError。"""
    path = _three_events(tmp_path)
    lines = _lines(path)
    _write_lines(path, [lines[0], lines[2], lines[1]])
    with pytest.raises(events.EventLogError):
        events.load_events(tmp_path, "e1")


def test_append_fake_line_detected(tmp_path: Path) -> None:
    """手工追加假行（自洽但 prev 不衔接 / 乱序编号）→ EventLogError。"""
    path = _three_events(tmp_path)
    lines = _lines(path)
    fake = json.loads(lines[2])
    fake["sequence"] = 4
    fake["event_id"] = "evt_" + "a" * 32
    fake["payload"] = _ev("ev-9")
    fake["prev_hash"] = "b" * 64
    lines.append(_canon(fake))
    _write_lines(path, lines)
    with pytest.raises(events.EventLogError):
        events.load_events(tmp_path, "e1")


def test_truncate_last_line_detected(tmp_path: Path) -> None:
    """截断末行（含无换行与截半）→ EventLogError。"""
    path = _three_events(tmp_path)
    raw = path.read_bytes()
    path.write_bytes(raw[:-10])
    with pytest.raises(events.EventLogError):
        events.load_events(tmp_path, "e1")
    # 说明：整文件截尾（整行删掉且哈希链自洽）是哈希链本身的边界，见 docs/fde-event-ledger-kernel.md


def test_bad_json_blank_line_non_object_detected(tmp_path: Path) -> None:
    """坏 JSON / 空行 / 非对象 / 非 UTF-8 → EventLogError；空文件（0 字节）按损坏拒绝。"""
    path = _three_events(tmp_path)
    lines = _lines(path)
    _write_lines(path, [lines[0], "{not json", lines[2]])
    with pytest.raises(events.EventLogError):
        events.load_events(tmp_path, "e1")
    _write_lines(path, [lines[0], "", lines[2]])
    with pytest.raises(events.EventLogError):
        events.load_events(tmp_path, "e1")
    _write_lines(path, [lines[0], "[1,2,3]", lines[2]])
    with pytest.raises(events.EventLogError):
        events.load_events(tmp_path, "e1")
    path.write_bytes(b"\xff\xfe\n")
    with pytest.raises(events.EventLogError):
        events.load_events(tmp_path, "e1")
    path.write_bytes(b"")
    with pytest.raises(events.EventLogError):
        events.load_events(tmp_path, "e1")


def test_corrupt_log_blocks_append_and_bytes_unchanged(tmp_path: Path) -> None:
    """发现损坏后 append_event 必须拒绝且原文件字节不变（不覆盖/不修复）。"""
    path = _three_events(tmp_path)
    _mutate_line(path, 1, lambda o: o["payload"].__setitem__("scope", "hacked"))
    before = path.read_bytes()
    with pytest.raises(events.EventLogError):
        events.append_event(tmp_path, "e1", "evidence.recorded", _ev("ev-3"), occurred_at=T2)
    assert path.read_bytes() == before
    with pytest.raises(events.EventLogError):
        events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase2"), occurred_at=T2)
    assert path.read_bytes() == before


def test_bad_json_then_append_rejected(tmp_path: Path) -> None:
    """坏 JSON 后 append 拒绝且字节不变。"""
    path = _three_events(tmp_path)
    lines = _lines(path)
    lines.append("{broken")
    _write_lines(path, lines)
    before = path.read_bytes()
    with pytest.raises(events.EventLogError):
        events.append_event(tmp_path, "e1", "evidence.recorded", _ev("ev-3"), occurred_at=T2)
    assert path.read_bytes() == before


def test_duplicate_json_key_detected(tmp_path: Path) -> None:
    """同一行 JSON 重复键（如两个 hash）→ EventLogError。"""
    path = _three_events(tmp_path)
    line = _lines(path)[1]
    dup = line[:-1] + ',"hash":"' + "0" * 64 + '"}'
    lines = _lines(path)
    lines[1] = dup
    _write_lines(path, lines)
    with pytest.raises(events.EventLogError):
        events.load_events(tmp_path, "e1")


# ================================================================ E. Engagement 存在性与隔离

def test_missing_engagement_not_found_and_no_files_created(tmp_path: Path) -> None:
    """Engagement 不存在 → not_found，且不建目录/events.jsonl。"""
    with pytest.raises(events.EventError) as ei:
        events.append_event(tmp_path, "e-missing", "evidence.recorded", _ev(), occurred_at=T0)
    assert ei.value.code == "not_found"
    root = tmp_path / "fde" / "engagements" / "e-missing"
    assert not root.exists()
    with pytest.raises(events.EventLogError) as ei:
        events.load_events(tmp_path, "e-missing")
    assert ei.value.code == "not_found"
    with pytest.raises(events.EventLogError):
        events.project_engagement(tmp_path, "e-missing")
    assert not root.exists()


@pytest.mark.parametrize("bad_id", ["../e1", "a/b", "a\\b", "..", "", "  ", "e1..x"])
def test_path_traversal_and_invalid_id_rejected(tmp_path: Path, bad_id: str) -> None:
    """路径穿越/非法 id → 错误，不建目录/不写任何文件。"""
    _seed(tmp_path, "e1")
    before = sorted(str(p) for p in tmp_path.rglob("*"))
    with pytest.raises(events.EventLogError) as ei:
        events.append_event(tmp_path, bad_id, "evidence.recorded", _ev(), occurred_at=T0)
    assert ei.value.code == "not_found"
    with pytest.raises(events.EventLogError):
        events.load_events(tmp_path, bad_id)
    after = sorted(str(p) for p in tmp_path.rglob("*"))
    assert after == before


def test_existing_engagement_files_untouched_except_events(tmp_path: Path) -> None:
    """已有 e1 其它文件（engagement.json/ard/evidence）字节不被触碰。"""
    edir = _seed(tmp_path, "e1")
    store.save_evidence(tmp_path, models.Evidence(
        evidence_id="ev-old", engagement_id="e1", ac_ids=("AC-1",), kind="report", ref="r.md",
    ))
    before = {p.name: p.read_bytes() for p in edir.rglob("*") if p.is_file()}
    events.append_event(tmp_path, "e1", "evidence.recorded", _ev("ev-new"), occurred_at=T0)
    for name, data in before.items():
        assert next(p for p in edir.rglob("*") if p.name == name).read_bytes() == data, name
    names = set(p.name for p in edir.iterdir())
    assert "events.jsonl" in names and "events.lock" in names
    assert store.load_engagement(tmp_path, "e1").engagement_id == "e1"


def test_events_isolated_per_engagement(tmp_path: Path) -> None:
    """e2 的日志与 e1 互不影响。"""
    _seed(tmp_path, "e1")
    _seed(tmp_path, "e2")
    events.append_event(tmp_path, "e1", "evidence.recorded", _ev("ev-1"), occurred_at=T0)
    assert events.load_events(tmp_path, "e2") == []
    events.append_event(tmp_path, "e2", "signoff.recorded", _signoff("phase1"), occurred_at=T0)
    assert events.project_engagement(tmp_path, "e1")["internal_phase"]["key"] == "phase0"
    assert events.project_engagement(tmp_path, "e2")["internal_phase"]["key"] == "phase1"
    assert events.project_engagement(tmp_path, "e1")["evidence_count"] == 1
    assert events.project_engagement(tmp_path, "e2")["evidence_count"] == 0


# ================================================================ F. 并发

def test_concurrent_appends_keep_chain_intact(tmp_path: Path) -> None:
    """20 线程并发 append 20 个不同 evidence → seq 1..20 连续、链完整、无半行/坏 JSON。"""
    _seed(tmp_path)
    errors: list[BaseException] = []
    barrier = threading.Barrier(20)

    def worker(i: int) -> None:
        try:
            barrier.wait(timeout=10)
            events.append_event(tmp_path, "e1", "evidence.recorded",
                                _ev(f"ev-{i:02d}", ac_ids=[f"AC-{i:02d}"]), occurred_at=T0)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert errors == []
    loaded = events.load_events(tmp_path, "e1")
    assert len(loaded) == 20
    assert [e["sequence"] for e in loaded] == list(range(1, 21))
    for i in range(1, 20):
        assert loaded[i]["prev_hash"] == loaded[i - 1]["hash"]
    assert loaded[0]["prev_hash"] == Z
    assert len({e["event_id"] for e in loaded}) == 20
    assert len({e["payload"]["evidence_id"] for e in loaded}) == 20
    assert events.verify_events(loaded, "e1") is True
    proj = events.project_engagement(tmp_path, "e1")
    assert proj["evidence_count"] == 20
    assert proj["valid_evidence_count"] == 20
    assert proj["last_sequence"] == 20
    assert proj["last_hash"] == loaded[-1]["hash"]
    # 文件每行都是完整 JSON
    raw_lines = _log_path(tmp_path).read_text(encoding="utf-8").split("\n")
    assert raw_lines[-1] == ""
    assert len(raw_lines) - 1 == 20
    for line in raw_lines[:-1]:
        json.loads(line)
    # 跨进程锁文件存在
    assert (store.engagement_dir(tmp_path, "e1") / "events.lock").is_file()


def test_lock_reentrant_same_thread(tmp_path: Path) -> None:
    """进程内 RLock / 跨进程锁同线程可重入（嵌套加锁不死锁）。"""
    _seed(tmp_path)
    lock_path = store.engagement_dir(tmp_path, "e1") / "events.lock"
    with events._ledger_lock(lock_path):
        with events._ledger_lock(lock_path):
            events.append_event(tmp_path, "e1", "evidence.recorded", _ev(), occurred_at=T0)
    assert len(events.load_events(tmp_path, "e1")) == 1


# ================================================================ G. 确定性投影 / 只读 / 静态

def test_projection_deterministic_and_read_only(tmp_path: Path) -> None:
    """同一 logs 重复 project 相等；project_engagement == load+project；JSON 可序列化；不改日志文件。"""
    _seed(tmp_path)
    events.append_event(tmp_path, "e1", "evidence.recorded", _ev("ev-1", ac_ids=["AC-1", "AC-2"]), occurred_at=T0)
    events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T1)
    events.append_event(tmp_path, "e1", "evidence.invalidated",
                        {"evidence_id": "ev-1", "reason": "作废", "invalidated_by": "dba@corp"}, occurred_at=T2)
    log = _log_path(tmp_path)
    before = log.read_bytes()
    before_stat = log.stat().st_mtime_ns
    loaded = events.load_events(tmp_path, "e1")
    p1 = events.project_events("e1", loaded)
    p2 = events.project_events("e1", loaded)
    assert p1 == p2
    assert events.project_engagement(tmp_path, "e1") == p1
    assert log.read_bytes() == before
    assert log.stat().st_mtime_ns == before_stat
    # JSON 可序列化且往返一致
    dumped = json.dumps(p1, ensure_ascii=False, sort_keys=True)
    assert json.loads(dumped) == p1
    assert not isinstance(loaded, str)
    # 返回的是副本：改投影不污染后续
    p1["evidence"]["ev-1"]["valid"] = True
    p1["internal_phase"]["key"] = "hacked"
    p3 = events.project_engagement(tmp_path, "e1")
    assert p3["evidence"]["ev-1"]["valid"] is False
    assert p3["internal_phase"]["key"] == "phase1"
    # load_events 返回 dict 列表
    assert all(isinstance(e, dict) for e in loaded)


def test_project_events_initial_without_data_dir() -> None:
    """纯函数：project_events("e1", []) 即可得初始投影，不碰盘。"""
    proj = events.project_events("e1", [])
    assert proj["engagement_id"] == "e1"
    assert proj["internal_phase"]["key"] == "phase0"
    assert proj["customer_step"]["key"] == "requirements"
    assert proj["source"] == "event_log"
    assert proj["last_hash"] == Z
    json.dumps(proj, ensure_ascii=False)


def test_project_events_rejects_non_list_and_bad_inputs() -> None:
    """project_events 不信任外部 list：非 list / 坏 engagement_id 拒绝。"""
    with pytest.raises(events.EventLogError):
        events.project_events("e1", "not-a-list")
    with pytest.raises(events.EventError) as ei:
        events.project_events("", [])
    assert ei.value.code == "invalid_engagement_id"


def test_module_exports_and_stdlib_only() -> None:
    """导出 __all__ 完整；错误类继承关系；仅标准库 + 相对导入 fde 模块。"""
    for name in ("EventLogError", "EventError", "event_log_path", "append_event", "load_events",
                 "verify_events", "project_events", "project_engagement"):
        assert name in events.__all__
        assert hasattr(events, name)
    assert issubclass(events.EventError, events.EventLogError)
    assert issubclass(events.EventLogError, Exception)
    src = Path(events.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.append(("." * node.level) + (node.module or ""))
    banned = {"sqlite3", "psycopg", "urllib", "requests", "socket", "subprocess", "dotenv"}
    imported_names = {name.split(".")[0].lstrip(".") for name in imported}
    assert not (imported_names & banned), imported
    allowed_std = {"__future__", "contextlib", "hashlib", "json", "os", "re", "threading", "uuid",
                   "datetime", "pathlib", "typing", "msvcrt", "fcntl"}
    for name in imported:
        if name.startswith("."):
            assert name in (".", ".lifecycle", ".store") or name in (".lifecycle", ".store"), name
        else:
            assert name.split(".")[0] in allowed_std, name
    # 不导入 portal / api / 前端（只看 import 节点，不扫注释文本）
    assert not any("portal" in name or name.endswith(".api") for name in imported), imported
    assert "." in imported  # from . import lifecycle / store


def test_error_messages_carry_code_attribute(tmp_path: Path) -> None:
    """错误对象带机器可读 code，str() 为 message/code，不抛裸 JSONDecodeError/KeyError。"""
    _seed(tmp_path)
    try:
        events.append_event(tmp_path, "e1", "nope", {})
    except events.EventError as exc:
        assert exc.code == "unknown_event_type"
        assert str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected EventError")
    path = _three_events(tmp_path)
    path.write_text("{bad\n", encoding="utf-8")
    try:
        events.load_events(tmp_path, "e1")
    except events.EventLogError as exc:
        assert exc.code == "corrupt_log"
    else:  # pragma: no cover
        raise AssertionError("expected EventLogError")
