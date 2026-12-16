"""TASK-095：事件账只读对账与迁移预检测试（v2/fde/event_reconcile.py + scripts/fde_event_reconcile.py）。

覆盖（真实读写 tmp_path，不 mock 核心）：
- 无事件账：no_event_log / clean False / migration_required True；不调用 load_events、
  不创建 events.jsonl / events.lock；文件集合与字节前后不变；
- 一致：legacy stage discovery→phase1 + 事件 phase1 签认；legacy evidence 与事件投影一致
  （含 invalidated 且 invalidated_by 相同）→ consistent / clean True；
- 差异：phase mismatch / only_in_legacy / only_in_events / field_mismatches（各比较字段）/
  legacy_errors（坏 JSON、非对象、非法 Evidence、文件名不匹配、重复 id 等，不崩）；
- 损坏事件账：0 字节 / 坏 JSON / 篡改 → EventLogError 原样上抛，不改文件；
- 未知 engagement / 路径穿越 → EventReconcileError("not_found")，不建目录；
- 只读：目录文件集合与字节不变；重复调用结果相等；报告 JSON 可序列化；
- CLI：--json / 中文摘要 / --strict / 错误 exit 2 无 traceback / --help / 真 subprocess；
- 静态：模块与脚本仅标准库 + 相对导入，无 DB/网络/subprocess。

运行：
    .venv/Scripts/python.exe -m pytest tests/unit/test_fde_event_reconcile.py -q -p no:cacheprovider
"""
from __future__ import annotations

import ast
import io
import json
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import event_reconcile as er  # noqa: E402
from v2.fde import events, models, store  # noqa: E402
from scripts import fde_event_reconcile as cli  # noqa: E402

T0 = "2026-12-17T08:00:00+00:00"
T1 = "2026-12-17T08:01:00+00:00"
T2 = "2026-12-17T08:02:00+00:00"


# ================================================================ 辅助

def _seed(data_dir: Path, eid: str = "e1", stage: str = "discovery") -> Path:
    """创建合法 Engagement（走既有 fde_store），返回 engagement 目录。"""
    store.save_engagement(data_dir, models.Engagement(
        tenant_id="t", engagement_id=eid, customer="客户", title=f"试点-{eid}", stage=stage, data_level="L2",
    ))
    return store.engagement_dir(data_dir, eid)


def _save_legacy(data_dir: Path, ev_id: str, *, eid: str = "e1", **over) -> Path:
    """用 fde_store.save_evidence 写旧 Evidence。"""
    payload = dict(
        evidence_id=ev_id, engagement_id=eid, ac_ids=("AC-1",), kind="report", ref=f"reports/{ev_id}.md",
    )
    payload.update(over)
    return store.save_evidence(data_dir, models.Evidence(**payload))


def _ev_payload(ev_id: str = "ev-1", **over) -> dict:
    payload = {"evidence_id": ev_id, "ac_ids": ["AC-1"], "kind": "report", "ref": f"reports/{ev_id}.md"}
    payload.update(over)
    return payload


def _signoff(target: str, decision: str = "approved") -> dict:
    return {"scope": "phase", "target": target, "decision": decision}


def _log_path(data_dir: Path, eid: str = "e1") -> Path:
    return data_dir / "fde" / "engagements" / eid / "events.jsonl"


def _evidence_dir(data_dir: Path, eid: str = "e1") -> Path:
    return data_dir / "fde" / "engagements" / eid / "evidence"


def _write_raw(edir: Path, name: str, content: str | bytes) -> Path:
    edir.mkdir(parents=True, exist_ok=True)
    path = edir / name
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


def _legacy_payload(ev_id: str, *, eid: str = "e1", **over) -> dict:
    """手工构造旧 Evidence JSON（测试坏文件/默认值用）。"""
    payload = {
        "evidence_id": ev_id, "engagement_id": eid, "ac_ids": ["AC-1"], "kind": "report",
        "ref": f"reports/{ev_id}.md", "sha256": "", "invalidated_by": "", "visibility": "internal",
    }
    payload.update(over)
    return payload


def _snapshot(root: Path) -> dict[str, bytes]:
    """目录内所有文件的相对路径（统一斜杠）→ 字节。"""
    return {
        str(p.relative_to(root)).replace("\\", "/"): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _dirs(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)).replace("\\", "/") for p in root.rglob("*") if p.is_dir())


def _assert_report_shape(report: dict) -> None:
    """报告顶层字段必须与契约固定集合一致（阴性对照用：删任一字段即断言失败）。"""
    assert set(report) == set(er.REPORT_FIELDS)
    assert set(report["summary"]) == {"only_in_legacy", "only_in_events", "field_mismatches", "legacy_errors"}


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


# ================================================================ A. 无事件账

def test_no_event_log_reports_migration_and_is_read_only(tmp_path: Path, monkeypatch) -> None:
    """无事件账：no_event_log / clean False / migration True；不调 load_events；不建 log/lock；字节不变。"""
    _seed(tmp_path, stage="discovery")
    _save_legacy(tmp_path, "ev-1", ac_ids=("AC-1",), kind="report", ref="reports/ev-1.md")
    _save_legacy(tmp_path, "ev-2", ac_ids=("AC-2",), kind="note", ref="notes/ev-2.md",
                 invalidated_by="dba@corp")

    def _forbidden(*_args, **_kwargs):
        raise AssertionError("无事件账时不得调用 events.load_events")

    monkeypatch.setattr(events, "load_events", _forbidden)
    before_files = _snapshot(tmp_path)
    before_dirs = _dirs(tmp_path)

    report = er.reconcile_engagement(tmp_path, "e1")

    assert report == {
        "engagement_id": "e1",
        "event_log_present": False,
        "event_count": 0,
        "legacy_stage": "discovery",
        "legacy_phase": "phase1",
        "event_phase": None,
        "phase_comparable": False,
        "phase_mismatch": None,
        "legacy_evidence_count": 2,
        "event_evidence_count": 0,
        "only_in_legacy": ["ev-1", "ev-2"],
        "only_in_events": [],
        "field_mismatches": {},
        "legacy_errors": [],
        "status": "no_event_log",
        "clean": False,
        "migration_required": True,
        "summary": {"only_in_legacy": 2, "only_in_events": 0, "field_mismatches": 0, "legacy_errors": 0},
    }
    assert _snapshot(tmp_path) == before_files
    assert _dirs(tmp_path) == before_dirs
    edir = store.engagement_dir(tmp_path, "e1")
    assert not (edir / "events.jsonl").exists()
    assert not (edir / "events.lock").exists()


def test_no_event_log_without_legacy_evidence_is_still_not_clean(tmp_path: Path) -> None:
    """无事件账且无旧证据：仍固定 no_event_log / clean False（仍建议迁移）。"""
    _seed(tmp_path, stage="draft")
    before = _snapshot(tmp_path)
    report = er.reconcile_engagement(tmp_path, "e1")
    assert report["status"] == "no_event_log"
    assert report["clean"] is False
    assert report["migration_required"] is True
    assert report["legacy_phase"] == "phase0"
    assert report["event_phase"] is None
    assert report["phase_mismatch"] is None
    assert report["only_in_legacy"] == [] and report["only_in_events"] == []
    assert _snapshot(tmp_path) == before


# ================================================================ B. 一致

def test_consistent_event_log_and_legacy(tmp_path: Path) -> None:
    """旧 stage discovery→phase1 + 事件 phase1 签认；证据一致（含 invalidated）→ consistent / clean True。"""
    _seed(tmp_path, stage="discovery")
    _save_legacy(tmp_path, "ev-1", ac_ids=("AC-1",), kind="report", ref="reports/ev-1.md")
    _save_legacy(tmp_path, "ev-2", ac_ids=("AC-1", "AC-2"), kind="screenshot",
                 ref="reports/ev-2.png", sha256="a" * 64, visibility="client", invalidated_by="dba@corp")

    events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T0)
    events.append_event(tmp_path, "e1", "evidence.recorded",
                        _ev_payload("ev-1", ac_ids=["AC-1"], kind="report", ref="reports/ev-1.md"),
                        occurred_at=T1)
    events.append_event(tmp_path, "e1", "evidence.recorded",
                        _ev_payload("ev-2", ac_ids=["AC-1", "AC-2"], kind="screenshot",
                                    ref="reports/ev-2.png", sha256="a" * 64, visibility="client"),
                        occurred_at=T1)
    events.append_event(tmp_path, "e1", "evidence.invalidated",
                        {"evidence_id": "ev-2", "reason": "过期", "invalidated_by": "dba@corp"},
                        occurred_at=T2)

    before = _snapshot(tmp_path)
    report = er.reconcile_engagement(tmp_path, "e1")
    assert report == {
        "engagement_id": "e1",
        "event_log_present": True,
        "event_count": 4,
        "legacy_stage": "discovery",
        "legacy_phase": "phase1",
        "event_phase": "phase1",
        "phase_comparable": True,
        "phase_mismatch": False,
        "legacy_evidence_count": 2,
        "event_evidence_count": 2,
        "only_in_legacy": [],
        "only_in_events": [],
        "field_mismatches": {},
        "legacy_errors": [],
        "status": "consistent",
        "clean": True,
        "migration_required": False,
        "summary": {"only_in_legacy": 0, "only_in_events": 0, "field_mismatches": 0, "legacy_errors": 0},
    }
    assert _snapshot(tmp_path) == before


# ================================================================ C. 差异

def test_phase_mismatch_legacy_discovery_vs_event_phase2(tmp_path: Path) -> None:
    """旧 stage discovery（phase1）vs 事件推进到 phase2 → phase_mismatch True / mismatch。"""
    _seed(tmp_path, stage="discovery")
    events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T0)
    events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase2"), occurred_at=T1)
    report = er.reconcile_engagement(tmp_path, "e1")
    assert report["event_log_present"] is True
    assert report["phase_comparable"] is True
    assert report["phase_mismatch"] is True
    assert report["legacy_phase"] == "phase1"
    assert report["event_phase"] == "phase2"
    assert report["status"] == "mismatch"
    assert report["clean"] is False
    assert report["migration_required"] is True
    assert report["only_in_legacy"] == [] and report["only_in_events"] == [] and report["field_mismatches"] == {}


def test_only_in_legacy_and_only_in_events(tmp_path: Path) -> None:
    """多一条旧证据 / 多一条事件证据 → 分别进入 only_in_legacy / only_in_events。"""
    _seed(tmp_path, stage="discovery")
    _save_legacy(tmp_path, "ev-1", ac_ids=("AC-1",), kind="report", ref="reports/ev-1.md")
    _save_legacy(tmp_path, "ev-old", ac_ids=("AC-1",), kind="note", ref="notes/ev-old.md")
    events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T0)
    events.append_event(tmp_path, "e1", "evidence.recorded",
                        _ev_payload("ev-1", ac_ids=["AC-1"], kind="report", ref="reports/ev-1.md"),
                        occurred_at=T1)
    events.append_event(tmp_path, "e1", "evidence.recorded",
                        _ev_payload("ev-new", ac_ids=["AC-2"], kind="report", ref="reports/ev-new.md"),
                        occurred_at=T1)

    report = er.reconcile_engagement(tmp_path, "e1")
    assert report["only_in_legacy"] == ["ev-old"]
    assert report["only_in_events"] == ["ev-new"]
    assert report["field_mismatches"] == {}
    assert report["legacy_errors"] == []
    assert report["status"] == "mismatch"
    assert report["clean"] is False
    assert report["migration_required"] is True
    assert report["summary"]["only_in_legacy"] == 1 and report["summary"]["only_in_events"] == 1
    # 排序确定性
    assert report["only_in_legacy"] == sorted(report["only_in_legacy"])
    assert report["only_in_events"] == sorted(report["only_in_events"])


def test_field_mismatches_each_compared_field(tmp_path: Path) -> None:
    """共有证据：visibility/ac_ids/kind/ref/sha256/valid/invalidated_by 差异全部列出且字段名排序。"""
    _seed(tmp_path, stage="discovery")
    _save_legacy(tmp_path, "ev-vis", visibility="client")
    _save_legacy(tmp_path, "ev-ac", ac_ids=("AC-2", "AC-1"))
    _save_legacy(tmp_path, "ev-kind", kind="note")
    _save_legacy(tmp_path, "ev-ref", ref="reports/other.md")
    _save_legacy(tmp_path, "ev-sha", sha256="b" * 64)
    _save_legacy(tmp_path, "ev-valid", invalidated_by="old@corp")          # 旧失效，事件仍有效
    _save_legacy(tmp_path, "ev-invby", invalidated_by="old@corp")          # 两边都失效，作废人不同

    events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T0)
    for ev_id in ("ev-vis", "ev-kind", "ev-ref", "ev-sha"):
        events.append_event(tmp_path, "e1", "evidence.recorded", _ev_payload(ev_id), occurred_at=T1)
    events.append_event(tmp_path, "e1", "evidence.recorded",
                        _ev_payload("ev-ac", ac_ids=["AC-1", "AC-2"]), occurred_at=T1)
    events.append_event(tmp_path, "e1", "evidence.recorded", _ev_payload("ev-valid"), occurred_at=T1)
    events.append_event(tmp_path, "e1", "evidence.recorded", _ev_payload("ev-invby"), occurred_at=T1)
    events.append_event(tmp_path, "e1", "evidence.invalidated",
                        {"evidence_id": "ev-invby", "reason": "作废", "invalidated_by": "new@corp"},
                        occurred_at=T2)

    report = er.reconcile_engagement(tmp_path, "e1")
    assert report["field_mismatches"] == {
        "ev-ac": ["ac_ids"],
        "ev-invby": ["invalidated_by"],
        "ev-kind": ["kind"],
        "ev-ref": ["ref"],
        "ev-sha": ["sha256"],
        "ev-valid": ["invalidated_by", "valid"],
        "ev-vis": ["visibility"],
    }
    for fields in report["field_mismatches"].values():
        assert fields == sorted(fields)
    assert report["only_in_legacy"] == [] and report["only_in_events"] == []
    assert report["status"] == "mismatch"
    assert report["clean"] is False
    assert report["migration_required"] is True
    assert report["summary"]["field_mismatches"] == 7


def test_legacy_errors_collected_without_crashing(tmp_path: Path) -> None:
    """坏 JSON/非对象/非法 Evidence/未知字段/文件名不匹配/错 engagement → legacy_errors，合法项仍可用。"""
    _seed(tmp_path, stage="discovery")
    edir = _evidence_dir(tmp_path, "e1")
    _write_raw(edir, "bad.json", "{not json")
    _write_raw(edir, "array.json", json.dumps([1, 2, 3]))
    _write_raw(edir, "missing.json", json.dumps({
        "evidence_id": "missing", "engagement_id": "e1", "ac_ids": ["AC-1"], "kind": "report",
    }))
    _write_raw(edir, "badvis.json", json.dumps(_legacy_payload("badvis", visibility="public")))
    _write_raw(edir, "extra.json", json.dumps(_legacy_payload("extra", bogus=1)))
    _write_raw(edir, "emptyac.json", json.dumps(_legacy_payload("emptyac", ac_ids=[])))
    _write_raw(edir, "eng.json", json.dumps(_legacy_payload("eng", eid="e2")))
    _write_raw(edir, "wrongname.json", json.dumps(_legacy_payload("other-id")))
    _write_raw(edir, "ev-ok.json", json.dumps(_legacy_payload("ev-ok")))
    _write_raw(edir, "notes.txt", "ignored")

    events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T0)
    events.append_event(tmp_path, "e1", "evidence.recorded", _ev_payload("ev-ok"), occurred_at=T1)

    before = _snapshot(tmp_path)
    report = er.reconcile_engagement(tmp_path, "e1")
    assert _snapshot(tmp_path) == before

    errors = report["legacy_errors"]
    assert all(set(item) == {"file", "error"} for item in errors)
    by_file = {item["file"]: item["error"] for item in errors}
    assert by_file == {
        "array.json": "not_object",
        "bad.json": "bad_json",
        "badvis.json": "invalid_evidence",
        "emptyac.json": "invalid_evidence",
        "eng.json": "engagement_mismatch",
        "extra.json": "invalid_evidence",
        "missing.json": "invalid_evidence",
        "wrongname.json": "filename_mismatch",
    }
    assert report["legacy_evidence_count"] == 1
    assert report["event_evidence_count"] == 1
    assert report["only_in_legacy"] == [] and report["only_in_events"] == [] and report["field_mismatches"] == {}
    assert report["status"] == "mismatch"
    assert report["clean"] is False
    assert report["migration_required"] is True
    assert report["summary"]["legacy_errors"] == len(errors) == 8

    # 直接调 scan：合法归一化 + 默认值（缺 visibility → internal）
    evidence, scan_errors = er.scan_legacy_evidence(tmp_path, "e1")
    assert evidence["ev-ok"] == {
        "ac_ids": ["AC-1"], "kind": "report", "ref": "reports/ev-ok.md", "sha256": "",
        "visibility": "internal", "valid": True, "invalidated_by": "",
    }
    assert [item["file"] for item in scan_errors] == [item["file"] for item in errors]


def test_duplicate_legacy_evidence_id_is_reported(tmp_path: Path) -> None:
    """重复 evidence_id（两个不同子目录同名文件）→ 先出现者保留，后者进 legacy_errors[duplicate_id]。"""
    first = tmp_path / "a" / "ev-dup.json"
    second = tmp_path / "b" / "ev-dup.json"
    for path, kind in ((first, "report"), (second, "note")):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(_legacy_payload("ev-dup", kind=kind)), encoding="utf-8")
    evidence, errors = er._scan_evidence_paths([first, second], "e1")
    assert list(evidence) == ["ev-dup"]
    assert evidence["ev-dup"]["kind"] == "report"
    assert errors == [{"file": "ev-dup.json", "error": "duplicate_id"}]


def test_scan_legacy_defaults_and_missing_dir(tmp_path: Path) -> None:
    """缺 visibility/sha256/invalidated_by 的旧文件默认 internal/""/""；无 evidence 目录 → 空。"""
    _seed(tmp_path, stage="draft")
    assert er.scan_legacy_evidence(tmp_path, "e1") == ({}, [])
    edir = _evidence_dir(tmp_path, "e1")
    _write_raw(edir, "ev-old.json", json.dumps({
        "evidence_id": "ev-old", "engagement_id": "e1", "ac_ids": ["AC-1", "AC-2"],
        "kind": "report", "ref": "reports/old.md",
    }))
    evidence, errors = er.scan_legacy_evidence(tmp_path, "e1")
    assert errors == []
    assert evidence == {"ev-old": {
        "ac_ids": ["AC-1", "AC-2"], "kind": "report", "ref": "reports/old.md", "sha256": "",
        "visibility": "internal", "valid": True, "invalidated_by": "",
    }}


# ================================================================ D. 损坏事件账

def _make_corrupt_log(tmp_path: Path, kind: str) -> Path:
    """先走 append_event 建合法日志（含 events.lock），再制造损坏。"""
    _seed(tmp_path, stage="discovery")
    events.append_event(tmp_path, "e1", "evidence.recorded", _ev_payload("ev-1"), occurred_at=T0)
    path = _log_path(tmp_path, "e1")
    if kind == "zero":
        path.write_bytes(b"")
    elif kind == "bad_json":
        path.write_bytes(b"{not json\n")
    elif kind == "non_utf8":
        path.write_bytes(b"\xff\xfe\n")
    elif kind == "tampered":
        record = json.loads(path.read_text(encoding="utf-8").strip())
        record["payload"]["kind"] = "tampered"
        path.write_text(
            json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n",
            encoding="utf-8", newline="\n",
        )
    else:  # pragma: no cover
        raise AssertionError(kind)
    return path


@pytest.mark.parametrize("kind", ["zero", "bad_json", "non_utf8", "tampered"])
def test_corrupt_event_log_raises_event_log_error_and_file_unchanged(tmp_path: Path, kind: str) -> None:
    """0 字节/坏 JSON/非 UTF-8/篡改 → EventLogError 原样上抛，不返回假报告，文件字节不变。"""
    _make_corrupt_log(tmp_path, kind)
    before = _snapshot(tmp_path)
    with pytest.raises(events.EventLogError) as exc_info:
        er.reconcile_engagement(tmp_path, "e1")
    assert exc_info.value.code == "corrupt_log"
    assert not isinstance(exc_info.value, er.EventReconcileError)
    assert _snapshot(tmp_path) == before


# ================================================================ E. 未知 engagement / 路径穿越

@pytest.mark.parametrize("bad_id", ["e-missing", "../e1", "a/b", "a\\b", "", "  ", "..", "e1..x"])
def test_unknown_or_invalid_engagement_raises_not_found_and_creates_nothing(tmp_path: Path, bad_id: str) -> None:
    """未知 engagement / 路径穿越 → EventReconcileError("not_found")，不建目录/文件。"""
    _seed(tmp_path, "e1")
    before_files = _snapshot(tmp_path)
    before_dirs = _dirs(tmp_path)
    with pytest.raises(er.EventReconcileError) as exc_info:
        er.reconcile_engagement(tmp_path, bad_id)
    assert exc_info.value.code == "not_found"
    with pytest.raises(er.EventReconcileError) as exc_info2:
        er.scan_legacy_evidence(tmp_path, bad_id)
    assert exc_info2.value.code == "not_found"
    assert _snapshot(tmp_path) == before_files
    assert _dirs(tmp_path) == before_dirs


def test_invalid_engagement_json_raises_not_found(tmp_path: Path) -> None:
    """engagement.json 损坏 → EventReconcileError("not_found")，不改文件。"""
    edir = _seed(tmp_path, "e1")
    (edir / "engagement.json").write_text("{bad", encoding="utf-8")
    before = _snapshot(tmp_path)
    with pytest.raises(er.EventReconcileError) as exc_info:
        er.reconcile_engagement(tmp_path, "e1")
    assert exc_info.value.code == "not_found"
    assert _snapshot(tmp_path) == before


# ================================================================ F. 只读 / 确定性 / 形状

def test_read_only_deterministic_and_json_serializable(tmp_path: Path) -> None:
    """有事件账时：文件集合与字节不变；重复调用结果相等；报告 JSON 可序列化且往返一致。"""
    _seed(tmp_path, stage="discovery")
    _save_legacy(tmp_path, "ev-1")
    events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T0)
    events.append_event(tmp_path, "e1", "evidence.recorded", _ev_payload("ev-1"), occurred_at=T1)
    edir = store.engagement_dir(tmp_path, "e1")
    assert (edir / "events.lock").exists()  # 既有事件账已带 lock
    before_files = _snapshot(tmp_path)
    before_dirs = _dirs(tmp_path)
    r1 = er.reconcile_engagement(tmp_path, "e1")
    r2 = er.reconcile_engagement(tmp_path, "e1")
    assert r1 == r2
    assert _snapshot(tmp_path) == before_files
    assert _dirs(tmp_path) == before_dirs
    dumped = json.dumps(r1, ensure_ascii=False, sort_keys=True)
    assert json.loads(dumped) == r1
    # 返回的是新 dict：改返回值不污染下一次调用
    r1["status"] = "hacked"
    assert er.reconcile_engagement(tmp_path, "e1")["status"] == "consistent"


def test_report_shape_and_negative_control_missing_field(tmp_path: Path) -> None:
    """报告顶层字段集合固定；阴性对照：删掉任一必填字段（如 status）形状断言必须变红。"""
    _seed(tmp_path, stage="discovery")
    report = er.reconcile_engagement(tmp_path, "e1")
    _assert_report_shape(report)
    broken = dict(report)
    broken.pop("status")
    with pytest.raises(AssertionError):
        _assert_report_shape(broken)
    broken2 = dict(report)
    broken2.pop("summary")
    with pytest.raises(AssertionError):
        _assert_report_shape(broken2)


# ================================================================ G. CLI

def test_cli_json_exit_0_and_parseable(tmp_path: Path) -> None:
    """CLI --json：正常 exit 0、stdout 与 reconcile 报告一致、stderr 空、不写文件。"""
    _seed(tmp_path, stage="discovery")
    _save_legacy(tmp_path, "ev-1")
    events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T0)
    events.append_event(tmp_path, "e1", "evidence.recorded", _ev_payload("ev-1"), occurred_at=T1)
    before = _snapshot(tmp_path)
    code, out, err = _run_cli(["--data-dir", str(tmp_path), "--engagement", "e1", "--json"])
    assert code == 0
    assert err == ""
    data = json.loads(out)
    assert data == er.reconcile_engagement(tmp_path, "e1")
    assert data["status"] == "consistent"
    assert _snapshot(tmp_path) == before


def test_cli_summary_chinese_exit_0(tmp_path: Path) -> None:
    """CLI 摘要：中文短摘要含状态/阶段/计数；不写文件；exit 0。"""
    _seed(tmp_path, stage="discovery")
    _save_legacy(tmp_path, "ev-1")
    before = _snapshot(tmp_path)
    code, out, err = _run_cli(["--data-dir", str(tmp_path), "--engagement", "e1"])
    assert code == 0
    assert err == ""
    assert "状态: no_event_log" in out
    assert "phase1" in out
    assert "only_in_legacy: 1" in out
    assert "only_in_events: 0" in out
    assert "field_mismatches: 0" in out
    assert "legacy_errors: 0" in out
    assert "clean: false" in out and "migration_required: true" in out
    assert _snapshot(tmp_path) == before


def test_cli_strict_exit_codes(tmp_path: Path) -> None:
    """--strict：clean True → 0；no_event_log → 1；mismatch → 1。"""
    # 1) consistent → strict 0
    _seed(tmp_path, stage="discovery")
    events.append_event(tmp_path, "e1", "signoff.recorded", _signoff("phase1"), occurred_at=T0)
    code, out, err = _run_cli(["--data-dir", str(tmp_path), "--engagement", "e1", "--strict", "--json"])
    assert code == 0 and err == ""
    assert json.loads(out)["clean"] is True

    # 2) e2 无事件账 → strict 1，非 strict 0
    _seed(tmp_path, "e2", stage="discovery")
    code, out, _err = _run_cli(["--data-dir", str(tmp_path), "--engagement", "e2", "--strict", "--json"])
    assert code == 1
    assert json.loads(out)["status"] == "no_event_log"
    code, _out, _err = _run_cli(["--data-dir", str(tmp_path), "--engagement", "e2", "--json"])
    assert code == 0

    # 3) e3 mismatch（旧证据多一条）→ strict 1
    _seed(tmp_path, "e3", stage="discovery")
    events.append_event(tmp_path, "e3", "signoff.recorded", _signoff("phase1"), occurred_at=T0)
    _save_legacy(tmp_path, "ev-extra", eid="e3")
    code, out, _err = _run_cli(["--data-dir", str(tmp_path), "--engagement", "e3", "--strict", "--json"])
    assert code == 1
    data = json.loads(out)
    assert data["status"] == "mismatch" and data["only_in_legacy"] == ["ev-extra"]


def test_cli_bad_engagement_exit_2_no_traceback(tmp_path: Path) -> None:
    """坏 engagement / 路径穿越 → stderr 简短、exit 2、无 traceback、stdout 为空。"""
    _seed(tmp_path, "e1")
    before = _snapshot(tmp_path)
    for bad in ("ghost", "../e1", "a/b"):
        code, out, err = _run_cli(["--data-dir", str(tmp_path), "--engagement", bad, "--json"])
        assert code == 2
        assert out == ""
        assert err.strip() != ""
        assert "Traceback" not in err
        assert "not_found" in err
    assert _snapshot(tmp_path) == before


def test_cli_corrupt_log_exit_2_no_traceback(tmp_path: Path) -> None:
    """事件账损坏 → exit 2、stderr 简短（含 corrupt_log）、无 traceback。"""
    _make_corrupt_log(tmp_path, "zero")
    before = _snapshot(tmp_path)
    code, out, err = _run_cli(["--data-dir", str(tmp_path), "--engagement", "e1", "--json"])
    assert code == 2
    assert out == ""
    assert err.strip() != ""
    assert "Traceback" not in err
    assert "corrupt_log" in err
    assert _snapshot(tmp_path) == before


def test_cli_missing_engagement_arg_and_help(tmp_path: Path) -> None:
    """缺 --engagement → argparse 错误 exit 2；--help → exit 0 且列出参数。"""
    code, _out, err = _run_cli(["--data-dir", str(tmp_path)])
    assert code == 2
    assert "Traceback" not in err
    code, out, err = _run_cli(["--help"])
    assert code == 0
    assert err == ""
    for flag in ("--data-dir", "--engagement", "--json", "--strict"):
        assert flag in out


def test_cli_real_subprocess_run(tmp_path: Path) -> None:
    """真跑脚本进程（sys.executable）：exit 0、stdout 为合法 JSON、数据目录不被修改。"""
    _seed(tmp_path, stage="discovery")
    _save_legacy(tmp_path, "ev-1")
    before = _snapshot(tmp_path)
    script = REPO_ROOT / "scripts" / "fde_event_reconcile.py"
    proc = subprocess.run(
        [sys.executable, str(script), "--data-dir", str(tmp_path), "--engagement", "e1", "--json"],
        cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""
    data = json.loads(proc.stdout)
    assert data == er.reconcile_engagement(tmp_path, "e1")
    assert data["status"] == "no_event_log"
    assert _snapshot(tmp_path) == before


# ================================================================ H. 静态断言：导出 / 仅标准库

def test_module_exports_public_api() -> None:
    """导出 EventReconcileError / scan_legacy_evidence / reconcile_engagement；错误带 code。"""
    assert set(er.__all__) == {"EventReconcileError", "scan_legacy_evidence", "reconcile_engagement"}
    for name in er.__all__:
        assert hasattr(er, name)
    assert issubclass(er.EventReconcileError, Exception)
    exc = er.EventReconcileError("not_found", "x")
    assert exc.code == "not_found" and str(exc) == "x"
    assert str(er.EventReconcileError("not_found")) == "not_found"
    assert set(er.REPORT_FIELDS) == {
        "engagement_id", "event_log_present", "event_count", "legacy_stage", "legacy_phase", "event_phase",
        "phase_comparable", "phase_mismatch", "legacy_evidence_count", "event_evidence_count",
        "only_in_legacy", "only_in_events", "field_mismatches", "legacy_errors", "status", "clean",
        "migration_required", "summary",
    }


FORBIDDEN_MODULES = {
    "sqlite3", "psycopg", "psycopg2", "pymysql", "mysql", "sqlalchemy", "urllib", "requests",
    "httpx", "socket", "subprocess", "http", "asyncio",
}


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


@pytest.mark.parametrize("path", [
    REPO_ROOT / "v2" / "fde" / "event_reconcile.py",
    REPO_ROOT / "scripts" / "fde_event_reconcile.py",
])
def test_no_db_network_subprocess_imports(path: Path) -> None:
    imported = _imported_modules(path)
    assert not (imported & FORBIDDEN_MODULES), imported & FORBIDDEN_MODULES


def test_module_only_uses_allowed_imports() -> None:
    imported = _imported_modules(REPO_ROOT / "v2" / "fde" / "event_reconcile.py")
    allowed = {"__future__", "json", "pathlib", "typing", "events", "lifecycle", "store", "models"}
    assert imported <= allowed, imported - allowed


def test_cli_source_only_uses_allowed_imports() -> None:
    imported = _imported_modules(REPO_ROOT / "scripts" / "fde_event_reconcile.py")
    allowed = {"__future__", "argparse", "json", "sys", "pathlib", "typing", "v2"}
    assert imported <= allowed, imported - allowed
