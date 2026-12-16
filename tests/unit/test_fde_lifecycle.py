"""TASK-089：生命周期口径统一（D-043）—— 客户四步 / 内部五段兼容投影测试。

覆盖：
- v2/fde/lifecycle.py 唯一映射源：7 个旧 stage 确定性映射、常量顺序/label/short、副本隔离、
  未知/None 不崩、source=legacy_stage_mapping、纯函数；
- TASK-094：lifecycle_for_phase（phase0..phase4 → customer step 映射、source、未知不崩、副本隔离）；
- FDE API（v2/fde/api.py）：list_engagements / engagement_detail 新 lifecycle 字段且旧字段不变；
- Portal（v2/portal/http_api.py::engagement_view）：顶层 lifecycle；lifecycle 不进快照 payload、
  不影响 canonical sha / current_snapshot_sha。

运行：
    .venv/Scripts/python.exe -m pytest tests/unit/test_fde_lifecycle.py -q
"""
from __future__ import annotations

import ast
import copy
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import api as fde_api  # noqa: E402
from v2.fde import lifecycle, models, store  # noqa: E402
from v2.portal import http_api, snapshots  # noqa: E402

NOW = datetime(2026, 12, 16, 1, 0, 0, tzinfo=timezone.utc)

#: D-043 期望映射：旧 stage → (内部段 key, 内部 index, 客户步 key, 客户 index)
EXPECTED = {
    "draft": ("phase0", 0, "requirements", 0),
    "discovery": ("phase1", 1, "requirements", 0),
    "design": ("phase1", 1, "requirements", 0),
    "build": ("phase2", 2, "poc", 1),
    "prove": ("phase2", 2, "poc", 1),
    "go_live": ("phase3", 3, "privatization", 2),
    "operate": ("phase4", 4, "handover", 3),
}

#: TASK-094 期望映射：内部段 key → (内部 index, 客户步 key, 客户 index)
EXPECTED_PHASE = {
    "phase0": (0, "requirements", 0),
    "phase1": (1, "requirements", 0),
    "phase2": (2, "poc", 1),
    "phase3": (3, "privatization", 2),
    "phase4": (4, "handover", 3),
}

EXPECTED_PHASES = [
    {"key": "phase0", "label": "Phase 0 准入清障", "short": "P0"},
    {"key": "phase1", "label": "Phase 1 需求/边界", "short": "P1"},
    {"key": "phase2", "label": "Phase 2 真实 POC", "short": "P2"},
    {"key": "phase3", "label": "Phase 3 私有化+灰度", "short": "P3"},
    {"key": "phase4", "label": "Phase 4 移交+运营", "short": "P4"},
]

EXPECTED_STEPS = [
    {"key": "requirements", "label": "需求拆解与边界", "short": "S1"},
    {"key": "poc", "label": "2 周真实 POC", "short": "S2"},
    {"key": "privatization", "label": "私有化与灰度", "short": "S3"},
    {"key": "handover", "label": "移交与周会运营", "short": "S4"},
]


# ================================================================ A. 常量 / 唯一映射源

def test_constants_order_label_short() -> None:
    """D-043：客户四步 / 内部五段的顺序、label、short 固定。"""
    assert [dict(x) for x in lifecycle.CUSTOMER_STEPS] == EXPECTED_STEPS
    assert [dict(x) for x in lifecycle.INTERNAL_PHASES] == EXPECTED_PHASES
    assert "CUSTOMER_STEPS" in lifecycle.__all__
    assert "INTERNAL_PHASES" in lifecycle.__all__
    assert "lifecycle_for" in lifecycle.__all__
    # TASK-094：新函数导出
    assert "lifecycle_for_phase" in lifecycle.__all__
    assert callable(lifecycle.lifecycle_for_phase)


@pytest.mark.parametrize("stage", list(EXPECTED))
def test_legacy_stage_mapping_per_stage(stage: str) -> None:
    """7 个旧 stage 逐项断言：客户步 + 内部段 + index + source。"""
    phase_key, phase_idx, step_key, step_idx = EXPECTED[stage]
    proj = lifecycle.lifecycle_for(stage)
    assert proj["legacy_stage"] == stage
    assert proj["source"] == "legacy_stage_mapping"
    assert proj["internal_phase"] == EXPECTED_PHASES[phase_idx]
    assert proj["customer_step"] == EXPECTED_STEPS[step_idx]
    assert proj["internal_phase"]["key"] == phase_key
    assert proj["customer_step"]["key"] == step_key
    assert proj["internal_index"] == phase_idx
    assert proj["customer_index"] == step_idx
    assert proj["internal_phases"] == EXPECTED_PHASES
    assert proj["customer_steps"] == EXPECTED_STEPS
    # JSON 可序列化
    assert json.loads(json.dumps(proj, ensure_ascii=False)) == proj


def test_unknown_and_none_do_not_crash() -> None:
    """未知 / None stage 不崩：current 为 None、index -1、不抛错。"""
    for stage in (None, "", "nope", "DRAFT", "phase9"):
        proj = lifecycle.lifecycle_for(stage)
        assert proj["internal_phase"] is None
        assert proj["customer_step"] is None
        assert proj["internal_index"] == -1
        assert proj["customer_index"] == -1
        assert proj["internal_phases"] == EXPECTED_PHASES
        assert proj["customer_steps"] == EXPECTED_STEPS
        assert proj["source"] in ("legacy_stage_mapping", "unknown")
        assert proj["legacy_stage"] == (stage or "")
        json.dumps(proj, ensure_ascii=False)


def test_returned_lists_are_copies() -> None:
    """返回值是副本：改返回的 list/dict 不污染模块常量。"""
    before_phases = copy.deepcopy([dict(x) for x in lifecycle.INTERNAL_PHASES])
    before_steps = copy.deepcopy([dict(x) for x in lifecycle.CUSTOMER_STEPS])
    proj = lifecycle.lifecycle_for("design")
    proj["internal_phases"].append({"key": "hacked", "label": "x", "short": "x"})
    proj["internal_phases"][0]["label"] = "被改"
    proj["customer_steps"][0]["key"] = "被改"
    proj["internal_phase"]["label"] = "被改"
    proj["customer_step"]["label"] = "被改"
    assert [dict(x) for x in lifecycle.INTERNAL_PHASES] == before_phases
    assert [dict(x) for x in lifecycle.CUSTOMER_STEPS] == before_steps
    again = lifecycle.lifecycle_for("design")
    assert again["internal_phases"][0]["label"] == "Phase 0 准入清障"
    assert again["internal_phase"]["label"] == "Phase 1 需求/边界"
    # 常量本身是 tuple（不可变结构）
    assert isinstance(lifecycle.INTERNAL_PHASES, tuple)
    assert isinstance(lifecycle.CUSTOMER_STEPS, tuple)


def test_lifecycle_is_pure_and_independent_of_portal() -> None:
    """纯函数：同输入同输出；不读写文件（源码不导入 portal / 不 open 文件）。"""
    a = lifecycle.lifecycle_for("prove")
    b = lifecycle.lifecycle_for("prove")
    assert a == b
    src = Path(lifecycle.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
    assert sorted(imported) == ["__future__", "typing"], imported
    assert not any("portal" in name for name in imported)
    for banned in ("open(", "write_text", "read_text", "os.", "json.load"):
        assert banned not in src, banned


def test_legacy_stage_values_and_validation_untouched() -> None:
    """不改 v2/fde/models.py：旧 STAGES 仍七段、Engagement 仍接受旧 stage。"""
    assert models.STAGES == ("draft", "discovery", "design", "build", "prove", "go_live", "operate")
    for stage in models.STAGES:
        eng = models.Engagement(tenant_id="t", engagement_id="e1", customer="客户", title="试点", stage=stage)
        assert eng.stage == stage


# ================================================================ A2. TASK-094 lifecycle_for_phase

@pytest.mark.parametrize("phase_key", list(EXPECTED_PHASE))
def test_lifecycle_for_phase_mapping_per_phase(phase_key: str) -> None:
    """TASK-094：5 个 phase key → 同形状投影（source 默认 event_log、legacy_stage 空、customer step 映射）。"""
    phase_idx, step_key, step_idx = EXPECTED_PHASE[phase_key]
    proj = lifecycle.lifecycle_for_phase(phase_key)
    assert proj["legacy_stage"] == ""
    assert proj["source"] == "event_log"
    assert proj["internal_phase"] == EXPECTED_PHASES[phase_idx]
    assert proj["customer_step"] == EXPECTED_STEPS[step_idx]
    assert proj["internal_phase"]["key"] == phase_key
    assert proj["customer_step"]["key"] == step_key
    assert proj["internal_index"] == phase_idx
    assert proj["customer_index"] == step_idx
    assert proj["internal_phases"] == EXPECTED_PHASES
    assert proj["customer_steps"] == EXPECTED_STEPS
    assert len(proj["internal_phases"]) == 5 and len(proj["customer_steps"]) == 4
    assert json.loads(json.dumps(proj, ensure_ascii=False)) == proj
    # 与 legacy 投影同形状（同一组键）
    assert set(proj) == set(lifecycle.lifecycle_for("draft"))


def test_lifecycle_for_phase_source_override_and_unknown() -> None:
    """source 可传入覆盖；未知/None phase 不崩：current None、index -1、source=unknown。"""
    custom = lifecycle.lifecycle_for_phase("phase2", source="custom_src")
    assert custom["source"] == "custom_src"
    assert custom["internal_phase"]["key"] == "phase2"
    for bad in (None, "", "phase9", "PHASE0", "phase1 "):
        proj = lifecycle.lifecycle_for_phase(bad)
        assert proj["internal_phase"] is None
        assert proj["customer_step"] is None
        assert proj["internal_index"] == -1
        assert proj["customer_index"] == -1
        assert proj["legacy_stage"] == ""
        assert proj["source"] == "unknown"
        assert proj["internal_phases"] == EXPECTED_PHASES
        assert proj["customer_steps"] == EXPECTED_STEPS
        json.dumps(proj, ensure_ascii=False)


def test_lifecycle_for_phase_returns_copies() -> None:
    """lifecycle_for_phase 返回副本：改返回值不污染模块常量，且每次调用为全新对象。"""
    proj = lifecycle.lifecycle_for_phase("phase3")
    proj["internal_phases"].append({"key": "hacked", "label": "x", "short": "x"})
    proj["internal_phases"][0]["label"] = "被改"
    proj["customer_steps"][0]["key"] = "被改"
    proj["internal_phase"]["label"] = "被改"
    proj["customer_step"]["label"] = "被改"
    assert [dict(x) for x in lifecycle.INTERNAL_PHASES] == EXPECTED_PHASES
    assert [dict(x) for x in lifecycle.CUSTOMER_STEPS] == EXPECTED_STEPS
    again = lifecycle.lifecycle_for_phase("phase3")
    assert again["internal_phase"] == EXPECTED_PHASES[3]
    assert again["customer_step"] == EXPECTED_STEPS[2]
    assert again["internal_phases"][0]["label"] == "Phase 0 准入清障"
    # 两次调用互不共享可变对象
    a = lifecycle.lifecycle_for_phase("phase1")
    b = lifecycle.lifecycle_for_phase("phase1")
    assert a == b and a is not b
    a["internal_phase"]["label"] = "改"
    assert b["internal_phase"]["label"] == "Phase 1 需求/边界"


# ================================================================ B. FDE API 投影

def _seed_eng(data_dir: Path, eid: str, stage: str) -> None:
    store.save_engagement(data_dir, models.Engagement(
        tenant_id="t", engagement_id=eid, customer="客户", title=f"试点-{eid}", stage=stage, data_level="L2",
    ))


def test_fde_api_list_and_detail_include_lifecycle(tmp_path: Path) -> None:
    """FDE API：列表 / 详情都带 lifecycle；旧 engagement 字段不变、raw dict 键集合不变。"""
    for i, stage in enumerate(EXPECTED):
        _seed_eng(tmp_path, f"e{i}", stage)
    items = fde_api.list_engagements(tmp_path)
    by_id = {item["engagement_id"]: item for item in items}
    assert len(by_id) == len(EXPECTED)
    for i, stage in enumerate(EXPECTED):
        eid = f"e{i}"
        item = by_id[eid]
        expected = lifecycle.lifecycle_for(stage)
        assert item["lifecycle"] == expected
        assert item["lifecycle"]["source"] == "legacy_stage_mapping"
        assert item["stage"] == stage
        detail = fde_api.engagement_detail(tmp_path, eid)
        assert detail["lifecycle"] == expected
        # 不改内部 engagement raw dict 键集合（与磁盘 raw 完全一致，且不含 lifecycle）
        raw = json.loads(
            (store.engagement_dir(tmp_path, eid) / "engagement.json").read_text(encoding="utf-8"))
        assert detail["engagement"] == raw
        assert "lifecycle" not in detail["engagement"]
        assert detail["engagement"]["stage"] == stage
        # 旧字段仍在
        for key in ("ac_total", "ac_covered", "packet_status", "next_action", "readiness"):
            assert key in item


def test_fde_api_lifecycle_is_derived_not_in_engagement_raw(tmp_path: Path) -> None:
    """lifecycle 是派生字段：改 stage 只改投影，不改 raw engagement.json 的键集合。"""
    _seed_eng(tmp_path, "e1", "build")
    detail = fde_api.engagement_detail(tmp_path, "e1")
    raw = json.loads((store.engagement_dir(tmp_path, "e1") / "engagement.json").read_text(encoding="utf-8"))
    assert "lifecycle" not in raw
    assert detail["lifecycle"]["internal_phase"]["key"] == "phase2"
    assert detail["lifecycle"]["customer_step"]["key"] == "poc"


# ================================================================ C. Portal engagement_view 投影

def _seed_portal_engagement(data_dir: Path, stage: str = "prove") -> None:
    store.save_engagement(data_dir, models.Engagement(
        tenant_id="t1", engagement_id="e1", customer="客户A", title="试点", stage=stage, data_level="L1",
    ))
    store.save_ard(data_dir, models.ARD(
        engagement_id="e1", version=1, problem="慢", scope="首页", non_goals=("后台",),
        acceptance=(models.AcceptanceCriterion("AC-1", "首屏 < 2s", "压测"),), status="locked",
    ))
    store.save_evidence(data_dir, models.Evidence(
        evidence_id="ev-client", engagement_id="e1", ac_ids=("AC-1",), kind="report",
        ref="reports/ev-client.md", sha256="a" * 64, visibility="client",
    ))
    store.save_packet(data_dir, models.GoLivePacket(
        engagement_id="e1", status="ready", evidence_ids=("ev-client",),
    ))


def test_engagement_view_top_level_lifecycle_published(tmp_path: Path) -> None:
    """已发布：engagement_view 顶层 lifecycle 取自已发布 payload 的 engagement.stage。"""
    _seed_portal_engagement(tmp_path, stage="prove")
    snap = snapshots.publish_release(tmp_path, "e1", published_by="fde@corp.com", now=NOW)
    view = http_api.engagement_view(tmp_path, "e1")
    assert view["snapshot_sha256"] == snap.sha256
    assert view["lifecycle"] == lifecycle.lifecycle_for("prove")
    assert view["lifecycle"]["source"] == "legacy_stage_mapping"
    assert view["lifecycle"]["internal_index"] == 2
    assert view["lifecycle"]["customer_index"] == 1
    # 其它客户响应字段不变
    assert view["engagement"]["stage"] == "prove"
    assert set(view["approvals"]) == {"ac_statuses", "go_live"}


def test_engagement_view_lifecycle_uses_published_stage_not_live(tmp_path: Path) -> None:
    """lifecycle 跟随已发布 payload 的 stage：live 改了 stage 但未重新发布 → 仍是旧发布投影。"""
    _seed_portal_engagement(tmp_path, stage="prove")
    snapshots.publish_release(tmp_path, "e1", published_by="fde@corp.com", now=NOW)
    _seed_portal_engagement(tmp_path, stage="operate")   # 覆盖 live engagement.json，未发布
    view = http_api.engagement_view(tmp_path, "e1")
    assert view["lifecycle"] == lifecycle.lifecycle_for("prove")
    assert view["engagement"]["stage"] == "prove"


def test_engagement_view_unpublished_shell_has_lifecycle(tmp_path: Path) -> None:
    """无发布安全壳：engagement_view 也有 lifecycle（取安全壳 engagement.stage）。"""
    _seed_portal_engagement(tmp_path, stage="design")
    view = http_api.engagement_view(tmp_path, "e1")
    assert view["snapshot_sha256"] == ""
    assert view["lifecycle"] == lifecycle.lifecycle_for("design")
    assert view["lifecycle"]["internal_phase"]["key"] == "phase1"
    assert view["lifecycle"]["customer_step"]["key"] == "requirements"


def test_engagement_view_unknown_stage_does_not_crash(tmp_path: Path) -> None:
    """安全壳 engagement.stage 缺失/未知也不崩（lifecycle current=None / index=-1）。"""
    _seed_portal_engagement(tmp_path, stage="prove")
    eng_path = store.engagement_dir(tmp_path, "e1") / "engagement.json"
    raw = json.loads(eng_path.read_text(encoding="utf-8"))
    raw["stage"] = "mystery"
    eng_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    view = http_api.engagement_view(tmp_path, "e1")
    assert view["lifecycle"]["internal_phase"] is None
    assert view["lifecycle"]["customer_step"] is None
    assert view["lifecycle"]["internal_index"] == -1
    assert view["lifecycle"]["customer_index"] == -1
    # 缺失 stage 键
    raw.pop("stage", None)
    eng_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    view2 = http_api.engagement_view(tmp_path, "e1")
    assert view2["lifecycle"]["internal_index"] == -1
    assert view2["lifecycle"]["legacy_stage"] == ""


def test_lifecycle_not_in_snapshot_payload_or_sha(tmp_path: Path) -> None:
    """lifecycle 不进快照 payload / 不参与 canonical sha：发布前后 sha 稳定且 payload 无 lifecycle 键。"""
    _seed_portal_engagement(tmp_path, stage="prove")
    payload_before = snapshots.build_snapshot_payload(tmp_path, "e1")
    sha_before = snapshots._sha(payload_before)
    assert "lifecycle" not in payload_before
    assert "lifecycle" not in payload_before["engagement"]
    canonical_before = snapshots.canonical_json(payload_before)

    snap = snapshots.publish_release(tmp_path, "e1", published_by="fde@corp.com", now=NOW)
    assert snap.sha256 == sha_before
    assert snapshots.current_snapshot_sha(tmp_path, "e1") == sha_before
    assert "lifecycle" not in snap.payload
    assert "lifecycle" not in snap.payload["engagement"]
    assert snapshots.canonical_json(snap.payload) == canonical_before

    # 调用 engagement_view 不改变快照 / sha / payload
    view = http_api.engagement_view(tmp_path, "e1")
    assert view["lifecycle"]["legacy_stage"] == "prove"
    assert snapshots.current_snapshot_sha(tmp_path, "e1") == sha_before
    assert snapshots.canonical_json(snapshots.build_snapshot_payload(tmp_path, "e1")) == canonical_before
    # 快照文件里也不含 lifecycle 键
    raw_snap = json.loads(
        (snapshots.snapshots_dir(tmp_path, "e1") / f"{sha_before}.json").read_text(encoding="utf-8"))
    assert "lifecycle" not in raw_snap["payload"]
    assert "lifecycle" not in raw_snap["payload"]["engagement"]
