"""TASK-102：FDE API 派生 gates 摘要与 next_action 门禁测试。

覆盖：
A. 无 gate 文件：list / detail 的 gates 三块为 None；旧字段 / next_action 不变；只读不建文件；
B. Discovery：blocked → 摘要 blocked + next_action 优先“补齐 Discovery 门禁”；ready 版本 →
   摘要 ready + next_action 回旧行为；list 反映最新版本；
C. Capability / Handover：摘要形状与计数；_next_action 直接构造 readiness 验证门禁顺序
   （capability 先于 handover；emergency overdue 仍优先；gates=None 旧结果不变）；
D. 损坏文件：统一 corrupt 摘要（status/ready/blocked_reasons/latest_version），不抛穿列表/详情、
   不把损坏当 ready、其它 gates 不受影响、未知文件忽略、多版本取最大；
E. 卫生：JSON 可序列化、摘要不含正文/敏感字段、detail raw engagement 键集不变。

仅本地合成数据与 tmp_path；无 DB、无网络。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import api as fde_api  # noqa: E402
from v2.fde import capability_matrix as cm  # noqa: E402
from v2.fde import discovery as dis  # noqa: E402
from v2.fde import handover_drill as hd  # noqa: E402
from v2.fde import models, store  # noqa: E402

CORRUPT_REASONS = ["gate_file_corrupt"]
GATE_KEYS = {"discovery", "capability", "handover"}


# ---------------------------------------------------------------------------
# 构造辅助（合成数据，不含真实客户信息；与 TASK-098/TASK-101 测试同风格）
# ---------------------------------------------------------------------------


def _seed_engagement(tmp_path: Path, eid: str = "e1", stage: str = "discovery") -> Path:
    """seed 一个 Engagement（默认无 ARD / packet / 发布 / 任何 gate 文件）。"""
    store.save_engagement(
        tmp_path,
        models.Engagement(
            tenant_id="t", engagement_id=eid, customer="合成客户", title="门禁摘要试点",
            stage=stage, data_level="L2",
        ),
    )
    return store.engagement_dir(tmp_path, eid)


def _brief(version: int = 1, engagement_id: str = "e1") -> dict:
    """合法且门禁全过的 Brief。"""
    return {
        "format_version": 1,
        "engagement_id": engagement_id,
        "version": version,
        "problem": {
            "statement": "索引诊断耗时过长",
            "target_user": "DBA",
            "task": "慢查询归因",
            "frequency": "每周",
            "consequence": "上线延迟",
        },
        "maps": {
            "stakeholders": [
                {"role": "business_owner", "name": "业务甲", "responsibility": "结果负责"},
                {"role": "real_user", "name": "使用乙", "responsibility": "实际使用"},
                {"role": "data_owner", "name": "数据丙", "responsibility": "数据解释"},
                {"role": "decision_maker", "name": "裁决丁", "responsibility": "最终裁决"},
            ],
            "process": {
                "steps": ["采集慢查询", "人工归因"],
                "exceptions": ["缺执行计划"],
                "pain_points": ["耗时"],
            },
            "systems_data": {
                "systems": [{"name": "订单库", "interface": "只读账号", "owner": "平台组"}],
                "data_sources": [
                    {
                        "name": "慢查询日志",
                        "authoritative": True,
                        "fields": ["sql", "duration"],
                        "quality": "较完整",
                        "access_owner": "平台组",
                        "update_mode": "每日同步",
                    },
                ],
            },
            "risk_permissions": {
                "data_level": "L2",
                "allowed_scope": "只读脱敏样本",
                "prohibited": ["写生产库"],
                "human_review": "DBA 复核",
                "rollback": "关闭只读账号",
            },
            "value_decision": {
                "metrics": [
                    {
                        "name": "归因耗时",
                        "baseline": "120min",
                        "target": "20min",
                        "source": "工单系统",
                        "window": "每周",
                        "decision_owner": "裁决丁",
                    },
                ],
                "decision_owner": "裁决丁",
                "continue_criteria": ["达到目标"],
                "stop_conditions": ["DBA 判定不可行"],
                "pause_conditions": [],
            },
        },
        "psf": {
            "specific": {
                "who": "DBA", "task": "慢查询归因", "frequency": "每周", "consequence": "上线延迟",
            },
            "valuable": {
                "time": "节省 100min/周", "quality": "", "revenue": "", "risk": "", "adoption": "",
            },
            "feasible": {
                "data": True, "technology": True, "system": True,
                "security": True, "people": True, "time": True,
            },
            "ai_fit": "suitable",
            "ai_fit_reason": "历史样本充足",
        },
    }


def _blocked_brief(version: int = 1) -> dict:
    """缺真实用户/数据/裁决 role + psf.time=false + 无结果指标/停止条件 的阻塞 Brief。"""
    data = _brief(version)
    data["maps"]["stakeholders"] = [
        {"role": "business_owner", "name": "业务甲", "responsibility": "结果负责"},
    ]
    data["maps"]["value_decision"]["metrics"] = []
    data["maps"]["value_decision"]["stop_conditions"] = []
    data["psf"]["feasible"]["time"] = False
    return data


def _capability(**overrides) -> dict:
    base = {
        "capability": "index_review",
        "test_id": "cap-1",
        "checks": ["single_task", "negative_control", "artifact_trace"],
        "input_ref": "fixture:in",
        "expected_ref": "exp:1",
        "observed_ref": "obs:1",
        "negative_control_ref": "neg:1",
        "reviewer": "reviewer@local",
        "passed": True,
    }
    base.update(overrides)
    return base


def _matrix(version: int = 1) -> dict:
    """合法且门禁全过的矩阵：两角色各有一条通过能力。"""
    return {
        "format_version": 1,
        "engagement_id": "e1",
        "version": version,
        "roles": [
            {
                "role": "builder",
                "capabilities": [
                    _capability(test_id="cap-1"),
                    _capability(
                        test_id="cap-2", capability="artifact_publish",
                        checks=["single_task", "artifact_trace"],
                    ),
                ],
            },
            {
                "role": "reviewer",
                "capabilities": [
                    _capability(
                        test_id="cap-3", capability="index_approval",
                        checks=["single_task", "human_review", "negative_control"],
                        reviewer="reviewer2@local",
                    )
                ],
            },
        ],
    }


def _blocked_matrix(version: int = 1) -> dict:
    """门禁阻塞的矩阵：builder 全失败（无通过）→ role_without_passing；
    reviewer 有一条失败 + 一条通过（该角色不算无通过）。"""
    data = _matrix(version)
    data["roles"][0]["capabilities"][0]["passed"] = False
    data["roles"][0]["capabilities"][1]["passed"] = False
    data["roles"][1]["capabilities"][0]["passed"] = False
    data["roles"][1]["capabilities"].append(
        _capability(
            test_id="cap-4", capability="artifact_publish",
            checks=["single_task", "artifact_trace"], reviewer="reviewer2@local",
        )
    )
    return data


def _drill(version: int = 1) -> dict:
    """合法且门禁全过的完整演练记录。"""
    return {
        "format_version": 1,
        "engagement_id": "e1",
        "version": version,
        "operator": "客户运维-张三",
        "performed": ["use", "troubleshoot", "restore", "train"],
        "backup_ref": "backup:2026-12-17",
        "restore_ref": "restore:2026-12-17",
        "solution_manifest_ref": "manifest:v1",
        "evidence_refs": ["ev:1", "ev:2"],
        "restore_verified": True,
        "secrets_rotated": True,
        "verified_by": "fde@local",
        "verified_at": "2026-12-17T10:00:00Z",
    }


def _blocked_drill(version: int = 1) -> dict:
    """门禁阻塞的草稿：只做 use、引用与证据缺失、恢复未验证、凭据未轮换。"""
    data = _drill(version)
    data["performed"] = ["use"]
    data["backup_ref"] = ""
    data["restore_ref"] = ""
    data["solution_manifest_ref"] = ""
    data["evidence_refs"] = []
    data["restore_verified"] = False
    data["secrets_rotated"] = False
    return data


def _gate_dirs(tmp_path: Path, eid: str = "e1") -> tuple[Path, Path, Path]:
    root = store.engagement_dir(tmp_path, eid)
    return root / "discovery", root / "capability", root / "handover"


def _write_raw(path: Path, content: str) -> Path:
    """写原始文本（用于构造坏 JSON / 坏形状）；必要时建父目录。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _snapshot(base: Path) -> dict[str, tuple[int, int, bytes]]:
    """文件集合 + (size, mtime_ns, bytes)，用于断言未写盘。"""
    snap: dict[str, tuple[int, int, bytes]] = {}
    if not base.exists():
        return snap
    for p in sorted(base.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            st = p.stat()
            snap[str(p)] = (st.st_size, st.st_mtime_ns, p.read_bytes())
    return snap


def _none_gates() -> dict:
    return {"discovery": None, "capability": None, "handover": None}


# ---------------------------------------------------------------------------
# A. 无 gate 文件：旧行为不变、gates 三块 None、只读
# ---------------------------------------------------------------------------


def test_without_gate_files_list_and_detail_keep_legacy_behavior(tmp_path: Path) -> None:
    """无 Brief / matrix / drill：gates 三块 None；旧字段与 next_action 完全照旧。"""
    _seed_engagement(tmp_path)
    root = store.engagement_dir(tmp_path, "e1")
    before = _snapshot(root)

    item = fde_api.list_engagements(tmp_path)[0]
    detail = fde_api.engagement_detail(tmp_path, "e1")

    assert item["gates"] == _none_gates()
    assert detail["gates"] == _none_gates()
    assert set(item["gates"]) == GATE_KEYS
    # 旧行为：无 ARD → 补 ARD 与 AC；packet missing
    assert item["next_action"] == "补 ARD 与 AC"
    assert item["packet_status"] == "missing"
    assert item["readiness"] == detail["readiness"]
    assert item["readiness"]["ready"] is False
    # 只读：未创建任何新文件 / 未改动既有文件
    assert _snapshot(root) == before
    for kind_dir in _gate_dirs(tmp_path):
        assert not kind_dir.exists(), kind_dir


def test_gates_derivation_does_not_create_lock_or_event_log(tmp_path: Path) -> None:
    """gates 派生纯只读：不建 events.lock / events.jsonl（与 lifecycle 读路径同纪律）。"""
    _seed_engagement(tmp_path)
    fde_api.list_engagements(tmp_path)
    fde_api.engagement_detail(tmp_path, "e1")
    root = store.engagement_dir(tmp_path, "e1")
    assert not (root / "events.jsonl").exists()
    assert not (root / "events.lock").exists()


# ---------------------------------------------------------------------------
# B. Discovery gate 摘要与 next_action 优先级
# ---------------------------------------------------------------------------


def test_discovery_blocked_summary_and_next_action_priority(tmp_path: Path) -> None:
    """blocked Brief：摘要 blocked/false + blockers/缺角色/指标数正确；
    无 ARD 时 next_action 优先“补齐 Discovery 门禁”（压过“补 ARD 与 AC”）。"""
    _seed_engagement(tmp_path)
    dis.save_brief(tmp_path, _blocked_brief(1))

    item = fde_api.list_engagements(tmp_path)[0]
    detail = fde_api.engagement_detail(tmp_path, "e1")
    for gate in (item["gates"]["discovery"], detail["gates"]["discovery"]):
        assert gate["present"] is True
        assert gate["latest_version"] == 1
        assert gate["status"] == "blocked"
        assert gate["ready"] is False
        assert gate["outcome_metrics_count"] == 0
        assert gate["missing_required_roles"] == ["real_user", "data_owner", "decision_maker"]
        assert gate["blocked_reasons"] == [
            "stakeholder_missing:real_user",
            "stakeholder_missing:data_owner",
            "stakeholder_missing:decision_maker",
            "outcome_metrics_missing",
            "stop_conditions_missing",
            "psf_feasibility_false:time",
        ]
        # 摘要键集固定，不多带正文
        assert set(gate) == {
            "present", "latest_version", "status", "ready", "blocked_reasons",
            "missing_required_roles", "outcome_metrics_count",
        }
    assert item["next_action"] == "补齐 Discovery 门禁"
    # 其它两块仍 None（没有文件）
    assert item["gates"]["capability"] is None and item["gates"]["handover"] is None


def test_discovery_ready_latest_version_restores_legacy_next_action(tmp_path: Path) -> None:
    """v1 blocked → v2 ready：摘要取最新版本 ready/blockers 空；next_action 回旧“补 ARD 与 AC”；
    list 与 detail 同步反映最新。"""
    _seed_engagement(tmp_path)
    dis.save_brief(tmp_path, _blocked_brief(1))
    assert fde_api.list_engagements(tmp_path)[0]["next_action"] == "补齐 Discovery 门禁"

    dis.save_brief(tmp_path, _brief(2))
    item = fde_api.list_engagements(tmp_path)[0]
    detail = fde_api.engagement_detail(tmp_path, "e1")
    for gate in (item["gates"]["discovery"], detail["gates"]["discovery"]):
        assert gate["latest_version"] == 2
        assert gate["status"] == "ready"
        assert gate["ready"] is True
        assert gate["blocked_reasons"] == []
        assert gate["missing_required_roles"] == []
        assert gate["outcome_metrics_count"] == 1
    assert item["next_action"] == "补 ARD 与 AC"


def test_discovery_gate_does_not_override_emergency_overdue(tmp_path: Path) -> None:
    """Discovery 已 ready 时不影响旧的 emergency overdue 优先级（旧顺序原样保留）。"""
    _seed_engagement(tmp_path)
    dis.save_brief(tmp_path, _brief(1))
    readiness = {
        "published": True, "ac_ready": True, "go_live_state": "approved",
        "emergency_overdue": True, "ready": False,
    }
    gates = fde_api._derive_gates(tmp_path, "e1")
    assert fde_api._next_action(
        ard={"status": "locked"}, packet={"status": "ready"}, covered=1, total=1,
        readiness=readiness, gates=gates,
    ) == "补紧急变更复盘（逾期）"


# ---------------------------------------------------------------------------
# C. Capability / Handover gate 摘要与 _next_action 顺序
# ---------------------------------------------------------------------------


def test_capability_blocked_and_ready_summaries(tmp_path: Path) -> None:
    """blocked 矩阵摘要：counts / roles_without_passing / blockers；ready 版本 → ready true。"""
    _seed_engagement(tmp_path)
    cm.save_capability_matrix(tmp_path, _blocked_matrix(1))

    item = fde_api.list_engagements(tmp_path)[0]
    gate = item["gates"]["capability"]
    assert gate == {
        "present": True,
        "latest_version": 1,
        "status": "blocked",
        "ready": False,
        "blocked_reasons": [
            "capability_failed:builder:index_review:cap-1",
            "capability_failed:builder:artifact_publish:cap-2",
            "role_without_passing:builder",
            "capability_failed:reviewer:index_approval:cap-3",
        ],
        "role_count": 2,
        "capability_count": 4,
        "passed_count": 1,
        "roles_without_passing": ["builder"],
    }

    cm.save_capability_matrix(tmp_path, _matrix(2))
    gate2 = fde_api.engagement_detail(tmp_path, "e1")["gates"]["capability"]
    assert gate2["latest_version"] == 2
    assert gate2["status"] == "ready" and gate2["ready"] is True
    assert gate2["blocked_reasons"] == [] and gate2["roles_without_passing"] == []
    assert gate2["role_count"] == 2 and gate2["capability_count"] == 3 and gate2["passed_count"] == 3


def test_handover_blocked_and_ready_summaries(tmp_path: Path) -> None:
    """blocked 演练摘要：missing_actions / evidence_count / blockers；完整演练 → ready true。"""
    _seed_engagement(tmp_path)
    hd.save_handover_drill(tmp_path, _blocked_drill(1))

    gate = fde_api.engagement_detail(tmp_path, "e1")["gates"]["handover"]
    assert gate == {
        "present": True,
        "latest_version": 1,
        "status": "blocked",
        "ready": False,
        "blocked_reasons": [
            "missing_action:troubleshoot",
            "missing_action:restore",
            "missing_action:train",
            "backup_ref_missing",
            "restore_ref_missing",
            "solution_manifest_ref_missing",
            "evidence_refs_missing",
            "restore_not_verified",
            "secrets_not_rotated",
        ],
        "missing_actions": ["troubleshoot", "restore", "train"],
        "evidence_count": 0,
    }

    hd.save_handover_drill(tmp_path, _drill(2))
    gate2 = fde_api.list_engagements(tmp_path)[0]["gates"]["handover"]
    assert gate2["latest_version"] == 2
    assert gate2["status"] == "ready" and gate2["ready"] is True
    assert gate2["blocked_reasons"] == [] and gate2["missing_actions"] == []
    assert gate2["evidence_count"] == 2


def _ready_readiness() -> dict:
    return {
        "published": True, "ac_ready": True, "go_live_state": "approved",
        "emergency_overdue": False, "ready": True,
    }


def _gate(ready: bool | None) -> dict | None:
    """构造 next_action 测试用 gate 摘要；None 表示无文件。"""
    if ready is None:
        return None
    return {
        "present": True, "latest_version": 1,
        "status": "ready" if ready else "blocked", "ready": ready,
        "blocked_reasons": [] if ready else ["synthetic_blocker"],
    }


def test_next_action_capability_then_handover_order() -> None:
    """readiness 全 ready 时：capability blocked 先提示；capability ready + handover blocked
    → 交接；两者 ready → 进入运营复查。"""
    kwargs = dict(ard={"status": "locked"}, packet={"status": "ready"}, covered=1, total=1,
                  readiness=_ready_readiness())
    assert fde_api._next_action(
        **kwargs, gates={"discovery": None, "capability": _gate(False), "handover": _gate(False)},
    ) == "补齐岗位能力验收"
    assert fde_api._next_action(
        **kwargs, gates={"discovery": _gate(True), "capability": _gate(True), "handover": _gate(False)},
    ) == "补齐交接恢复演练"
    assert fde_api._next_action(
        **kwargs, gates={"discovery": _gate(True), "capability": _gate(True), "handover": _gate(True)},
    ) == "进入运营复查"
    # 三块 None（无文件）与不传 gates 等价：旧结果
    assert fde_api._next_action(**kwargs, gates=_none_gates()) == "进入运营复查"
    assert fde_api._next_action(**kwargs) == "进入运营复查"


def test_next_action_emergency_overdue_still_first_among_new_gates() -> None:
    """emergency overdue 仍优先于 capability/handover 门禁（旧分支原顺序）。"""
    readiness = {
        "published": True, "ac_ready": True, "go_live_state": "approved",
        "emergency_overdue": True, "ready": False,
    }
    gates = {"discovery": _gate(True), "capability": _gate(False), "handover": _gate(False)}
    assert fde_api._next_action(
        ard={"status": "locked"}, packet={"status": "ready"}, covered=1, total=1,
        readiness=readiness, gates=gates,
    ) == "补紧急变更复盘（逾期）"


def test_next_action_legacy_preconditions_win_over_capability_handover() -> None:
    """没到 readiness.ready 分支前，能力/交接门禁不提前插队（旧前置分支原样优先）。"""
    gates = {"discovery": None, "capability": _gate(False), "handover": _gate(False)}
    base = dict(readiness={"published": False, "ac_ready": False,
                           "go_live_state": "unpublished", "emergency_overdue": False, "ready": False})
    assert fde_api._next_action(ard=None, packet=None, covered=0, total=0, gates=gates, **base) == "补 ARD 与 AC"
    assert fde_api._next_action(ard={"status": "draft"}, packet=None, covered=0, total=0,
                                gates=gates, **base) == "锁定 AC/DoD"
    assert fde_api._next_action(ard={"status": "locked"}, packet=None, covered=1, total=2,
                                gates=gates, **base) == "补证据（1/2 AC）"
    assert fde_api._next_action(ard={"status": "locked"}, packet=None, covered=2, total=2,
                                gates=gates, **base) == "生成 GoLivePacket"
    assert fde_api._next_action(ard={"status": "locked"}, packet={"status": "ready"}, covered=2, total=2,
                                gates=gates, **base) == "发布客户版本"


def test_next_action_none_gates_keeps_legacy_results() -> None:
    """``gates=None`` / 空 dict：所有旧分支结果与接入 gates 前完全一致。"""
    rdy = {"published": True, "ac_ready": True, "go_live_state": "approved",
           "emergency_overdue": False, "ready": True}
    assert fde_api._next_action(ard=None, packet=None, covered=0, total=0,
                                readiness=rdy, gates=None) == "补 ARD 与 AC"
    assert fde_api._next_action(ard={"status": "locked"}, packet={"status": "ready"},
                                covered=1, total=1, readiness=rdy, gates={}) == "进入运营复查"


def test_corrupt_capability_or_handover_blocks_via_next_action(tmp_path: Path) -> None:
    """损坏的能力/交接门禁同样按 not ready 处理（fail-closed），提示对应补齐动作。"""
    _seed_engagement(tmp_path)
    dis.save_brief(tmp_path, _brief(1))
    cm_dir, hd_dir = _gate_dirs(tmp_path)[1], _gate_dirs(tmp_path)[2]
    _write_raw(cm_dir / "matrix-1.json", "{bad json\n")
    _write_raw(hd_dir / "drill-1.json", "{bad json\n")

    gates = fde_api._derive_gates(tmp_path, "e1")
    assert gates["capability"]["status"] == "corrupt"
    assert gates["handover"]["status"] == "corrupt"
    assert fde_api._next_action(
        ard={"status": "locked"}, packet={"status": "ready"}, covered=1, total=1,
        readiness=_ready_readiness(), gates=gates,
    ) == "补齐岗位能力验收"


# ---------------------------------------------------------------------------
# D. 损坏文件：fail-closed corrupt 摘要、不崩、不误当 ready、其它块不受影响
# ---------------------------------------------------------------------------


def test_corrupt_discovery_file_is_fail_closed_without_crashing_list(tmp_path: Path) -> None:
    """坏 JSON 的 brief-1.json：discovery 摘要 corrupt / latest_version None / ready False /
    blocked_reasons=["gate_file_corrupt"]；列表与详情不崩；next_action 为补齐 Discovery。"""
    _seed_engagement(tmp_path)
    disc_dir = _gate_dirs(tmp_path)[0]
    _write_raw(disc_dir / "brief-1.json", "{not json\n")

    item = fde_api.list_engagements(tmp_path)[0]
    detail = fde_api.engagement_detail(tmp_path, "e1")
    for gate in (item["gates"]["discovery"], detail["gates"]["discovery"]):
        assert gate == {
            "present": True,
            "latest_version": None,
            "status": "corrupt",
            "ready": False,
            "blocked_reasons": CORRUPT_REASONS,
        }
    assert item["next_action"] == "补齐 Discovery 门禁"
    # 其它两块不受影响（无文件 → None）
    assert item["gates"]["capability"] is None and item["gates"]["handover"] is None


def test_corrupt_capability_shape_raw_write_is_isolated(tmp_path: Path) -> None:
    """裸写坏形状 matrix-1.json：capability corrupt；discovery 摘要照常 ready；列表不崩。"""
    _seed_engagement(tmp_path)
    dis.save_brief(tmp_path, _brief(1))
    cm_dir = _gate_dirs(tmp_path)[1]
    _write_raw(cm_dir / "matrix-1.json", json.dumps({"format_version": 1, "engagement_id": "e1"}))

    item = fde_api.list_engagements(tmp_path)[0]
    assert item["gates"]["capability"]["status"] == "corrupt"
    assert item["gates"]["capability"]["ready"] is False
    assert item["gates"]["capability"]["blocked_reasons"] == CORRUPT_REASONS
    assert item["gates"]["discovery"]["status"] == "ready"
    assert item["gates"]["handover"] is None


def test_corrupt_handover_shape_is_fail_closed(tmp_path: Path) -> None:
    """坏形态 drill-1.json：handover corrupt / latest_version None / ready False，不误当 ready。"""
    _seed_engagement(tmp_path)
    hd_dir = _gate_dirs(tmp_path)[2]
    _write_raw(hd_dir / "drill-1.json", json.dumps({"format_version": 1, "performed": ["use"]}))

    gate = fde_api.engagement_detail(tmp_path, "e1")["gates"]["handover"]
    assert gate == {
        "present": True,
        "latest_version": None,
        "status": "corrupt",
        "ready": False,
        "blocked_reasons": CORRUPT_REASONS,
    }


def test_corrupt_gate_does_not_leak_path_or_body(tmp_path: Path) -> None:
    """corrupt 摘要不含内部文件名 / 路径 / 原始正文（防泄露）。"""
    _seed_engagement(tmp_path)
    _write_raw(_gate_dirs(tmp_path)[0] / "brief-1.json", "SECRET-BODY-{bad\n")
    gate = fde_api.engagement_detail(tmp_path, "e1")["gates"]["discovery"]
    text = json.dumps(gate, ensure_ascii=False)
    for needle in ("brief-1", "discovery/", "SECRET-BODY", str(tmp_path)):
        assert needle not in text, needle


def test_gate_ignores_unrelated_files_and_picks_max_version(tmp_path: Path) -> None:
    """无关文件忽略；多个版本取最大（最新的内容生效）。"""
    _seed_engagement(tmp_path)
    disc_dir, cm_dir, hd_dir = _gate_dirs(tmp_path)
    dis.save_brief(tmp_path, _blocked_brief(1))
    dis.save_brief(tmp_path, _brief(2))
    _write_raw(disc_dir / "notes.txt", "unrelated")
    _write_raw(disc_dir / "brief-x.json", "{bad json\n")
    _write_raw(disc_dir / "brief-0.json", "{bad json\n")          # 前导零/0 不识别
    _write_raw(disc_dir / "brief-3.json.tmp", "{bad json\n")      # 非 .json 后缀不识别
    cm.save_capability_matrix(tmp_path, _matrix(1))
    _write_raw(cm_dir / "matrix-99.json.bak", "{bad json\n")
    hd.save_handover_drill(tmp_path, _drill(1))
    _write_raw(hd_dir / "drill-abc.json", "{bad json\n")

    item = fde_api.list_engagements(tmp_path)[0]
    assert item["gates"]["discovery"]["latest_version"] == 2
    assert item["gates"]["discovery"]["status"] == "ready"
    assert item["gates"]["capability"]["status"] == "ready"
    assert item["gates"]["handover"]["status"] == "ready"


def test_corrupt_max_version_does_not_fall_back_to_older_ready(tmp_path: Path) -> None:
    """v1 ready、v2 损坏：gates 取最大版本 → corrupt（不静默回退旧 ready）。"""
    _seed_engagement(tmp_path)
    disc_dir = _gate_dirs(tmp_path)[0]
    dis.save_brief(tmp_path, _brief(1))
    _write_raw(disc_dir / "brief-2.json", "{bad json\n")
    gate = fde_api.list_engagements(tmp_path)[0]["gates"]["discovery"]
    assert gate["status"] == "corrupt" and gate["ready"] is False and gate["latest_version"] is None


def test_unexpected_errors_are_not_swallowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """未预期异常（非 DomainError）不吞：继续上抛，保持代码 bug 可见。"""
    _seed_engagement(tmp_path)

    def _boom(*_args, **_kwargs):
        raise RuntimeError("unexpected bug")

    monkeypatch.setattr(dis, "latest_brief", _boom)
    with pytest.raises(RuntimeError, match="unexpected bug"):
        fde_api.engagement_detail(tmp_path, "e1")
    with pytest.raises(RuntimeError, match="unexpected bug"):
        fde_api.list_engagements(tmp_path)


# ---------------------------------------------------------------------------
# E. 卫生：JSON 可序列化、无正文泄露、raw engagement 键集不变
# ---------------------------------------------------------------------------


def test_gates_are_json_serializable_and_body_free(tmp_path: Path) -> None:
    """gates 摘要 JSON 可序列化；不含 Brief / Matrix / Drill 正文与敏感字段。"""
    _seed_engagement(tmp_path)
    dis.save_brief(tmp_path, _blocked_brief(1))
    cm.save_capability_matrix(tmp_path, _blocked_matrix(1))
    hd.save_handover_drill(tmp_path, _blocked_drill(1))

    payload = fde_api.engagement_detail(tmp_path, "e1")
    json.dumps(payload, ensure_ascii=False)   # 不抛 = 可序列化
    gates_text = json.dumps(payload["gates"], ensure_ascii=False, sort_keys=True)
    for needle in (
        "索引诊断耗时过长", "慢查询归因", "业务甲",           # Brief 正文
        "fixture:in", "reviewer@local", "neg:1",             # Matrix 正文 / 引用
        "客户运维-张三", "backup:2026-12-17", "ev:1",        # Drill 正文 / 证据
    ):
        assert needle not in gates_text, needle
    # 摘要只出现引用型字段名与计数，不含正文键
    assert "problem" not in payload["gates"]["discovery"]
    assert "roles" not in payload["gates"]["capability"]
    assert "performed" not in payload["gates"]["handover"]
    assert "operator" not in payload["gates"]["handover"]


def test_detail_raw_engagement_keys_unchanged_with_gates(tmp_path: Path) -> None:
    """detail['engagement'] 仍是磁盘 raw dict（键集/值不变），gates 只在顶层。"""
    _seed_engagement(tmp_path)
    dis.save_brief(tmp_path, _brief(1))
    raw = json.loads(
        (store.engagement_dir(tmp_path, "e1") / "engagement.json").read_text(encoding="utf-8"))
    detail = fde_api.engagement_detail(tmp_path, "e1")
    assert detail["engagement"] == raw
    assert "gates" not in detail["engagement"]
    assert set(detail["engagement"]) == {
        "tenant_id", "engagement_id", "customer", "title", "stage", "data_level", "created_at"}


def test_list_gates_matches_detail_gates(tmp_path: Path) -> None:
    """同一 Engagement 的 list 项 gates 与 detail.gates 逐字段一致。"""
    _seed_engagement(tmp_path)
    dis.save_brief(tmp_path, _brief(1))
    cm.save_capability_matrix(tmp_path, _blocked_matrix(1))
    hd.save_handover_drill(tmp_path, _drill(1))
    item = fde_api.list_engagements(tmp_path)[0]
    detail = fde_api.engagement_detail(tmp_path, "e1")
    assert item["gates"] == detail["gates"]
