"""TASK-097：Discovery 契约内核测试（validate_brief / brief gate / evidence gate）。"""
from __future__ import annotations

import ast
import copy
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import discovery  # noqa: E402
from v2.fde import models  # noqa: E402

DIS = discovery


# ---------------------------------------------------------------------------
# 构造合法的合成 brief（测试数据，不含真实客户信息）
# ---------------------------------------------------------------------------


def _brief() -> dict:
    return {
        "format_version": 1,
        "engagement_id": "e1",
        "version": 1,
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
                "systems": [
                    {"name": "订单库", "interface": "只读账号", "owner": "平台组"},
                ],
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
                "who": "DBA",
                "task": "慢查询归因",
                "frequency": "每周",
                "consequence": "上线延迟",
            },
            "valuable": {
                "time": "节省 100min/周",
                "quality": "",
                "revenue": "",
                "risk": "",
                "adoption": "",
            },
            "feasible": {
                "data": True,
                "technology": True,
                "system": True,
                "security": True,
                "people": True,
                "time": True,
            },
            "ai_fit": "suitable",
            "ai_fit_reason": "历史样本充足",
        },
    }


def _fresh() -> dict:
    return copy.deepcopy(_brief())


# ---------------------------------------------------------------------------
# 1. 合法 brief / gate 正常路径
# ---------------------------------------------------------------------------


def test_valid_brief_validate_and_gate_ready() -> None:
    brief = _brief()
    assert DIS.validate_brief(brief) is None

    gate1 = DIS.evaluate_brief_gate(brief)
    gate2 = DIS.evaluate_brief_gate(brief)  # 重复调用确定性

    assert gate1 == gate2
    assert gate1["ready_for_ard"] is True
    assert gate1["blocked_reasons"] == []
    assert gate1["stakeholder_roles_present"] == [
        "business_owner",
        "real_user",
        "data_owner",
        "decision_maker",
    ]
    assert gate1["missing_required_roles"] == []
    assert gate1["outcome_metrics_count"] == 1
    assert gate1["psf"] == {
        "specific": True,
        "valuable": True,
        "feasible": True,
        "ai_fit": True,
    }
    assert gate1["psf_feasibility_failed"] == []


def test_gate_does_not_mutate_input_and_is_json_serializable() -> None:
    import json

    brief = _brief()
    snapshot = copy.deepcopy(brief)
    gate = DIS.evaluate_brief_gate(brief)
    assert brief == snapshot  # deepcopy 比较：输入未被修改
    assert json.loads(json.dumps(gate, ensure_ascii=False)) == gate


def test_validate_ignores_unknown_top_level_keys() -> None:
    brief = _fresh()
    brief["future_field"] = {"anything": [1, 2, 3]}
    assert DIS.validate_brief(brief) is None
    assert DIS.evaluate_brief_gate(brief)["ready_for_ard"] is True


def test_validate_allows_empty_optional_lists_and_extra_stakeholders() -> None:
    brief = _fresh()
    brief["maps"]["value_decision"]["pause_conditions"] = []
    brief["maps"]["value_decision"]["continue_criteria"] = []
    brief["maps"]["value_decision"]["metrics"][0]["name"] = "归因耗时"  # str ok
    # 多人同 role + 额外 role 合法
    brief["maps"]["stakeholders"].append(
        {"role": "it_system", "name": "系统戊", "responsibility": "系统对接"}
    )
    brief["maps"]["stakeholders"].append(
        {"role": "real_user", "name": "使用己", "responsibility": "另一名使用者"}
    )
    assert DIS.validate_brief(brief) is None
    gate = DIS.evaluate_brief_gate(brief)
    assert gate["ready_for_ard"] is True
    assert "it_system" in gate["stakeholder_roles_present"]
    assert gate["stakeholder_roles_present"].count("real_user") == 1


def test_validate_metric_numeric_fields_accepted() -> None:
    brief = _fresh()
    m = brief["maps"]["value_decision"]["metrics"][0]
    m["baseline"] = 120
    m["target"] = 20.5
    assert DIS.validate_brief(brief) is None


# ---------------------------------------------------------------------------
# 2. validate_brief 的 invalid 场景
# ---------------------------------------------------------------------------


def _m_brief_not_dict(b):
    return "not-a-dict"


def _m_format_version(b):
    b["format_version"] = 2


def _m_format_version_bool(b):
    b["format_version"] = True


def _m_version_zero(b):
    b["version"] = 0


def _m_version_bool(b):
    b["version"] = True


def _m_version_str(b):
    b["version"] = "1"


def _m_engagement_empty(b):
    b["engagement_id"] = "   "


def _m_engagement_missing(b):
    del b["engagement_id"]


def _m_problem_missing(b):
    del b["problem"]


def _m_problem_not_dict(b):
    b["problem"] = []


def _m_problem_field_missing(b):
    del b["problem"]["statement"]


def _m_problem_field_blank(b):
    b["problem"]["target_user"] = "  "


def _m_maps_not_dict(b):
    b["maps"] = "x"


def _m_stakeholders_not_list(b):
    b["maps"]["stakeholders"] = {}


def _m_stakeholder_not_dict(b):
    b["maps"]["stakeholders"][0] = "x"


def _m_stakeholder_bad_role(b):
    b["maps"]["stakeholders"][0]["role"] = "boss"


def _m_stakeholder_missing_name(b):
    del b["maps"]["stakeholders"][0]["name"]


def _m_stakeholder_blank_responsibility(b):
    b["maps"]["stakeholders"][0]["responsibility"] = ""


def _m_process_not_dict(b):
    b["maps"]["process"] = []


def _m_process_steps_not_list(b):
    b["maps"]["process"]["steps"] = "采集"


def _m_process_steps_non_str(b):
    b["maps"]["process"]["steps"] = ["采集", 3]


def _m_process_exceptions_missing(b):
    del b["maps"]["process"]["exceptions"]


def _m_systems_data_not_dict(b):
    b["maps"]["systems_data"] = None


def _m_systems_not_list(b):
    b["maps"]["systems_data"]["systems"] = {}


def _m_system_missing_interface(b):
    del b["maps"]["systems_data"]["systems"][0]["interface"]


def _m_system_blank_owner(b):
    b["maps"]["systems_data"]["systems"][0]["owner"] = " "


def _m_data_sources_not_list(b):
    b["maps"]["systems_data"]["data_sources"] = "x"


def _m_datasource_authoritative_not_bool(b):
    b["maps"]["systems_data"]["data_sources"][0]["authoritative"] = "yes"


def _m_datasource_fields_non_str(b):
    b["maps"]["systems_data"]["data_sources"][0]["fields"] = ["sql", 1]


def _m_datasource_blank_quality(b):
    b["maps"]["systems_data"]["data_sources"][0]["quality"] = ""


def _m_datasource_blank_access_owner(b):
    b["maps"]["systems_data"]["data_sources"][0]["access_owner"] = "  "


def _m_datasource_missing_update_mode(b):
    del b["maps"]["systems_data"]["data_sources"][0]["update_mode"]


def _m_risk_not_dict(b):
    b["maps"]["risk_permissions"] = []


def _m_risk_bad_level(b):
    b["maps"]["risk_permissions"]["data_level"] = "L4"


def _m_risk_blank_allowed_scope(b):
    b["maps"]["risk_permissions"]["allowed_scope"] = " "


def _m_risk_prohibited_not_list(b):
    b["maps"]["risk_permissions"]["prohibited"] = "写生产库"


def _m_risk_blank_human_review(b):
    b["maps"]["risk_permissions"]["human_review"] = ""


def _m_risk_missing_rollback(b):
    del b["maps"]["risk_permissions"]["rollback"]


def _m_value_decision_not_dict(b):
    b["maps"]["value_decision"] = "x"


def _m_metrics_not_list(b):
    b["maps"]["value_decision"]["metrics"] = {}


def _m_metric_not_dict(b):
    b["maps"]["value_decision"]["metrics"][0] = "x"


def _m_metric_missing_field(b):
    del b["maps"]["value_decision"]["metrics"][0]["window"]


def _m_metric_blank_field(b):
    b["maps"]["value_decision"]["metrics"][0]["source"] = "  "


def _m_metric_bool_baseline(b):
    b["maps"]["value_decision"]["metrics"][0]["baseline"] = True


def _m_metric_duplicate_name(b):
    second = copy.deepcopy(b["maps"]["value_decision"]["metrics"][0])
    b["maps"]["value_decision"]["metrics"].append(second)


def _m_value_blank_decision_owner(b):
    b["maps"]["value_decision"]["decision_owner"] = ""


def _m_stop_conditions_not_list(b):
    b["maps"]["value_decision"]["stop_conditions"] = "x"


def _m_stop_conditions_non_str(b):
    b["maps"]["value_decision"]["stop_conditions"] = ["a", 1]


def _m_pause_conditions_not_list(b):
    b["maps"]["value_decision"]["pause_conditions"] = None


def _m_psf_not_dict(b):
    b["psf"] = []


def _m_psf_specific_missing_key(b):
    del b["psf"]["specific"]["who"]


def _m_psf_specific_blank(b):
    b["psf"]["specific"]["task"] = "  "


def _m_psf_valuable_not_dict(b):
    b["psf"]["valuable"] = []


def _m_psf_valuable_not_str(b):
    b["psf"]["valuable"]["time"] = 3


def _m_psf_valuable_missing_key(b):
    del b["psf"]["valuable"]["adoption"]


def _m_psf_feasible_missing_key(b):
    del b["psf"]["feasible"]["time"]


def _m_psf_feasible_not_bool(b):
    b["psf"]["feasible"]["data"] = "true"


def _m_psf_ai_fit_invalid(b):
    b["psf"]["ai_fit"] = "maybe"


def _m_psf_ai_fit_reason_blank(b):
    b["psf"]["ai_fit_reason"] = " "


INVALID_MUTATORS = [
    _m_brief_not_dict,
    _m_format_version,
    _m_format_version_bool,
    _m_version_zero,
    _m_version_bool,
    _m_version_str,
    _m_engagement_empty,
    _m_engagement_missing,
    _m_problem_missing,
    _m_problem_not_dict,
    _m_problem_field_missing,
    _m_problem_field_blank,
    _m_maps_not_dict,
    _m_stakeholders_not_list,
    _m_stakeholder_not_dict,
    _m_stakeholder_bad_role,
    _m_stakeholder_missing_name,
    _m_stakeholder_blank_responsibility,
    _m_process_not_dict,
    _m_process_steps_not_list,
    _m_process_steps_non_str,
    _m_process_exceptions_missing,
    _m_systems_data_not_dict,
    _m_systems_not_list,
    _m_system_missing_interface,
    _m_system_blank_owner,
    _m_data_sources_not_list,
    _m_datasource_authoritative_not_bool,
    _m_datasource_fields_non_str,
    _m_datasource_blank_quality,
    _m_datasource_blank_access_owner,
    _m_datasource_missing_update_mode,
    _m_risk_not_dict,
    _m_risk_bad_level,
    _m_risk_blank_allowed_scope,
    _m_risk_prohibited_not_list,
    _m_risk_blank_human_review,
    _m_risk_missing_rollback,
    _m_value_decision_not_dict,
    _m_metrics_not_list,
    _m_metric_not_dict,
    _m_metric_missing_field,
    _m_metric_blank_field,
    _m_metric_bool_baseline,
    _m_metric_duplicate_name,
    _m_value_blank_decision_owner,
    _m_stop_conditions_not_list,
    _m_stop_conditions_non_str,
    _m_pause_conditions_not_list,
    _m_psf_not_dict,
    _m_psf_specific_missing_key,
    _m_psf_specific_blank,
    _m_psf_valuable_not_dict,
    _m_psf_valuable_not_str,
    _m_psf_valuable_missing_key,
    _m_psf_feasible_missing_key,
    _m_psf_feasible_not_bool,
    _m_psf_ai_fit_invalid,
    _m_psf_ai_fit_reason_blank,
]


@pytest.mark.parametrize(
    "mutate",
    INVALID_MUTATORS,
    ids=[m.__name__[3:] for m in INVALID_MUTATORS],
)
def test_validate_brief_rejects_invalid(mutate) -> None:
    brief = _fresh()
    replaced = mutate(brief)
    if replaced is not None:
        brief = replaced
    with pytest.raises(DIS.DiscoveryError) as ei:
        DIS.validate_brief(brief)
    assert ei.value.code == "invalid"
    assert str(ei.value)


def test_validate_error_message_has_path_not_sensitive_body() -> None:
    brief = _fresh()
    brief["engagement_id"] = "SECRET-SENTINEL-TOKEN"
    brief["problem"]["statement"] = ""  # 触发 invalid
    with pytest.raises(DIS.DiscoveryError) as ei:
        DIS.validate_brief(brief)
    msg = str(ei.value)
    assert "problem.statement" in msg
    assert "SECRET-SENTINEL-TOKEN" not in msg


def test_gate_rejects_invalid_brief() -> None:
    brief = _fresh()
    brief["format_version"] = 9
    with pytest.raises(DIS.DiscoveryError) as ei:
        DIS.evaluate_brief_gate(brief)
    assert ei.value.code == "invalid"


# ---------------------------------------------------------------------------
# 3. gate blocker 逐项
# ---------------------------------------------------------------------------


def _assert_only_blocker(brief: dict, expected: list[str]) -> None:
    gate = DIS.evaluate_brief_gate(brief)
    assert gate["ready_for_ard"] is False
    assert gate["blocked_reasons"] == expected
    return gate


@pytest.mark.parametrize("role", DIS.REQUIRED_STAKEHOLDER_ROLES)
def test_gate_missing_required_role(role: str) -> None:
    brief = _fresh()
    # 把该必需 role 改成 other，确保只缺这一个角色
    for item in brief["maps"]["stakeholders"]:
        if item["role"] == role:
            item["role"] = "other"
    gate = DIS.evaluate_brief_gate(brief)
    assert gate["blocked_reasons"] == [f"stakeholder_missing:{role}"]
    assert gate["missing_required_roles"] == [role]
    assert role not in gate["stakeholder_roles_present"]
    assert gate["ready_for_ard"] is False
    # 恢复后 ready
    for item in brief["maps"]["stakeholders"]:
        if item["role"] == "other":
            item["role"] = role
    assert DIS.evaluate_brief_gate(brief)["ready_for_ard"] is True


def test_gate_missing_all_roles_in_required_order() -> None:
    brief = _fresh()
    brief["maps"]["stakeholders"] = []
    gate = DIS.evaluate_brief_gate(brief)
    assert gate["blocked_reasons"] == [
        "stakeholder_missing:business_owner",
        "stakeholder_missing:real_user",
        "stakeholder_missing:data_owner",
        "stakeholder_missing:decision_maker",
    ]
    assert gate["missing_required_roles"] == list(DIS.REQUIRED_STAKEHOLDER_ROLES)
    assert gate["stakeholder_roles_present"] == []


def test_gate_process_steps_missing() -> None:
    brief = _fresh()
    brief["maps"]["process"]["steps"] = []
    _assert_only_blocker(brief, ["process_steps_missing"])
    brief = _fresh()
    brief["maps"]["process"]["steps"] = ["  "]
    _assert_only_blocker(brief, ["process_steps_missing"])


def test_gate_systems_missing() -> None:
    brief = _fresh()
    brief["maps"]["systems_data"]["systems"] = []
    _assert_only_blocker(brief, ["systems_missing"])


def test_gate_authoritative_data_source_missing() -> None:
    brief = _fresh()
    brief["maps"]["systems_data"]["data_sources"][0]["authoritative"] = False
    gate = _assert_only_blocker(brief, ["authoritative_data_source_missing"])
    assert gate["ready_for_ard"] is False
    brief = _fresh()
    brief["maps"]["systems_data"]["data_sources"] = []
    gate = DIS.evaluate_brief_gate(brief)
    assert gate["blocked_reasons"] == ["authoritative_data_source_missing"]


def test_gate_outcome_metrics_missing() -> None:
    brief = _fresh()
    brief["maps"]["value_decision"]["metrics"] = []
    gate = _assert_only_blocker(brief, ["outcome_metrics_missing"])
    assert gate["outcome_metrics_count"] == 0


def test_gate_stop_conditions_missing_and_pause_optional() -> None:
    brief = _fresh()
    brief["maps"]["value_decision"]["stop_conditions"] = []
    _assert_only_blocker(brief, ["stop_conditions_missing"])

    brief = _fresh()
    brief["maps"]["value_decision"]["pause_conditions"] = []
    assert DIS.evaluate_brief_gate(brief)["ready_for_ard"] is True


def test_gate_psf_valuable_missing() -> None:
    brief = _fresh()
    for key in brief["psf"]["valuable"]:
        brief["psf"]["valuable"][key] = ""
    gate = _assert_only_blocker(brief, ["psf_valuable_missing"])
    assert gate["psf"]["valuable"] is False
    # 任一非空即恢复
    brief["psf"]["valuable"]["adoption"] = "有人愿意用"
    assert DIS.evaluate_brief_gate(brief)["ready_for_ard"] is True


@pytest.mark.parametrize("key", DIS.FEASIBILITY_KEYS)
def test_gate_feasibility_false_single(key: str) -> None:
    brief = _fresh()
    brief["psf"]["feasible"][key] = False
    gate = DIS.evaluate_brief_gate(brief)
    assert gate["blocked_reasons"] == [f"psf_feasibility_false:{key}"]
    assert gate["psf_feasibility_failed"] == [key]
    assert gate["psf"]["feasible"] is False
    assert gate["ready_for_ard"] is False
    brief["psf"]["feasible"][key] = True
    assert DIS.evaluate_brief_gate(brief)["ready_for_ard"] is True


def test_gate_feasibility_false_multiple_kept_in_fixed_order() -> None:
    brief = _fresh()
    # 故意乱序设置：输出仍按 FEASIBILITY_KEYS 顺序
    brief["psf"]["feasible"]["time"] = False
    brief["psf"]["feasible"]["data"] = False
    brief["psf"]["feasible"]["security"] = False
    gate = DIS.evaluate_brief_gate(brief)
    assert gate["blocked_reasons"] == [
        "psf_feasibility_false:data",
        "psf_feasibility_false:security",
        "psf_feasibility_false:time",
    ]
    assert gate["psf_feasibility_failed"] == ["data", "security", "time"]


def test_gate_ai_not_suitable() -> None:
    brief = _fresh()
    brief["psf"]["ai_fit"] = "not_suitable"
    gate = _assert_only_blocker(brief, ["psf_ai_not_suitable"])
    assert gate["psf"]["ai_fit"] is False
    brief["psf"]["ai_fit"] = "suitable"
    assert DIS.evaluate_brief_gate(brief)["ready_for_ard"] is True


def test_gate_all_blockers_in_fixed_order() -> None:
    brief = _fresh()
    brief["maps"]["stakeholders"] = []
    brief["maps"]["process"]["steps"] = []
    brief["maps"]["systems_data"]["systems"] = []
    brief["maps"]["systems_data"]["data_sources"][0]["authoritative"] = False
    brief["maps"]["value_decision"]["metrics"] = []
    brief["maps"]["value_decision"]["stop_conditions"] = []
    for key in brief["psf"]["valuable"]:
        brief["psf"]["valuable"][key] = ""
    brief["psf"]["feasible"]["time"] = False
    brief["psf"]["feasible"]["data"] = False
    brief["psf"]["ai_fit"] = "not_suitable"
    gate = DIS.evaluate_brief_gate(brief)
    assert gate["blocked_reasons"] == [
        "stakeholder_missing:business_owner",
        "stakeholder_missing:real_user",
        "stakeholder_missing:data_owner",
        "stakeholder_missing:decision_maker",
        "process_steps_missing",
        "systems_missing",
        "authoritative_data_source_missing",
        "outcome_metrics_missing",
        "stop_conditions_missing",
        "psf_valuable_missing",
        "psf_feasibility_false:data",
        "psf_feasibility_false:time",
        "psf_ai_not_suitable",
    ]
    assert gate["ready_for_ard"] is False


# ---------------------------------------------------------------------------
# 4. 证据分层门
# ---------------------------------------------------------------------------


def _claim(tier: str, source: str, valid: bool = True, ref: str = "r1", **extra) -> dict:
    item = {"tier": tier, "source": source, "valid": valid, "ref": ref}
    item.update(extra)
    return item


def test_evidence_poc_synthetic_valid_satisfies_poc() -> None:
    claims = [_claim("poc", "synthetic", True, "poc-s1")]
    snapshot = copy.deepcopy(claims)
    res = DIS.evaluate_evidence_gate(claims, "poc")
    assert claims == snapshot  # 不改输入
    assert res["target"] == "poc"
    assert res["gate_satisfied"] is True
    assert res["required_tiers"] == ["poc"]
    assert res["accepted_by_tier"]["poc"] == ["poc-s1"]
    assert res["missing"] == []
    assert res["rejected_claims"] == []


def test_evidence_poc_accepts_desensitized_replay_and_any_source() -> None:
    for source in DIS.EVIDENCE_SOURCES:
        res = DIS.evaluate_evidence_gate(
            [_claim("poc", source, True, "p1")], "poc"
        )
        assert res["gate_satisfied"] is True, source


def test_evidence_target_mvd_without_mvd_missing_mvd() -> None:
    claims = [_claim("poc", "synthetic", True, "p1")]
    res = DIS.evaluate_evidence_gate(claims, "mvd")
    assert res["required_tiers"] == ["poc", "mvd"]
    assert res["missing"] == ["mvd"]
    assert res["gate_satisfied"] is False
    assert res["accepted_by_tier"]["poc"] == ["p1"]
    assert res["accepted_by_tier"]["mvd"] == []


def test_evidence_cumulative_no_poc_only_mvd_real_missing_poc() -> None:
    claims = [_claim("mvd", "real", True, "m1")]
    res = DIS.evaluate_evidence_gate(claims, "mvd")
    assert res["missing"] == ["poc"]
    assert res["gate_satisfied"] is False
    assert res["accepted_by_tier"]["mvd"] == ["m1"]
    assert res["accepted_by_tier"]["poc"] == []


def test_evidence_poc_synthetic_plus_mvd_real_satisfies_mvd() -> None:
    claims = [
        _claim("poc", "synthetic", True, "p1"),
        _claim("mvd", "real", True, "m1"),
    ]
    res = DIS.evaluate_evidence_gate(claims, "mvd")
    assert res["gate_satisfied"] is True
    assert res["missing"] == []
    assert res["rejected_claims"] == []


@pytest.mark.parametrize("bad_source", ["synthetic", "desensitized_replay"])
def test_evidence_mvd_rejects_non_real(bad_source: str) -> None:
    claims = [
        _claim("poc", "synthetic", True, "p1"),
        _claim("mvd", bad_source, True, "m-bad"),
    ]
    res = DIS.evaluate_evidence_gate(claims, "mvd")
    assert res["gate_satisfied"] is False
    assert res["missing"] == ["mvd"]
    assert res["accepted_by_tier"]["mvd"] == []
    assert res["rejected_claims"] == [
        {
            "tier": "mvd",
            "source": bad_source,
            "ref": "m-bad",
            "reason": "source_not_real_for_tier",
        }
    ]


@pytest.mark.parametrize("tier", ["shadow", "production"])
def test_evidence_shadow_production_require_real(tier: str) -> None:
    claims = [_claim(tier, "desensitized_replay", True, "x")]
    res = DIS.evaluate_evidence_gate(claims, tier)
    assert any(
        r["tier"] == tier and r["reason"] == "source_not_real_for_tier"
        for r in res["rejected_claims"]
    )
    assert tier in res["missing"]


def _full_real_claims(tiers) -> list[dict]:
    return [_claim(t, "real" if t != "poc" else "synthetic", True, f"{t}-1") for t in tiers]


def test_evidence_shadow_requires_poc_mvd_shadow() -> None:
    claims = _full_real_claims(["poc", "mvd"])
    res = DIS.evaluate_evidence_gate(claims, "shadow")
    assert res["required_tiers"] == ["poc", "mvd", "shadow"]
    assert res["missing"] == ["shadow"]
    assert res["gate_satisfied"] is False

    claims = _full_real_claims(["poc", "mvd", "shadow"])
    res = DIS.evaluate_evidence_gate(claims, "shadow")
    assert res["gate_satisfied"] is True
    assert res["missing"] == []


def test_evidence_production_requires_all_four_tiers() -> None:
    res = DIS.evaluate_evidence_gate(_full_real_claims(["poc", "mvd", "shadow"]), "production")
    assert res["required_tiers"] == ["poc", "mvd", "shadow", "production"]
    assert res["missing"] == ["production"]
    assert res["gate_satisfied"] is False

    # 缺 shadow 也过不了（累积）
    res = DIS.evaluate_evidence_gate(_full_real_claims(["poc", "mvd", "production"]), "production")
    assert res["missing"] == ["shadow"]
    assert res["gate_satisfied"] is False

    res = DIS.evaluate_evidence_gate(_full_real_claims(DIS.EVIDENCE_TIERS), "production")
    assert res["gate_satisfied"] is True
    assert res["missing"] == []


def test_evidence_invalid_claim_rejected_with_reason_invalid() -> None:
    claims = [
        _claim("poc", "synthetic", False, "p-invalid"),
        _claim("poc", "synthetic", True, "p-ok"),
    ]
    res = DIS.evaluate_evidence_gate(claims, "poc")
    assert res["gate_satisfied"] is True
    assert res["accepted_by_tier"]["poc"] == ["p-ok"]
    assert res["rejected_claims"] == [
        {"tier": "poc", "source": "synthetic", "ref": "p-invalid", "reason": "invalid"}
    ]


def test_evidence_only_invalid_poc_means_missing_poc() -> None:
    claims = [_claim("poc", "synthetic", False, "p-invalid")]
    res = DIS.evaluate_evidence_gate(claims, "poc")
    assert res["missing"] == ["poc"]
    assert res["gate_satisfied"] is False


def test_evidence_claims_outside_required_tiers_ignored() -> None:
    claims = [
        _claim("poc", "synthetic", True, "p1"),
        _claim("shadow", "synthetic", False, "sh-bad"),
        _claim("production", "real", True, "prod-1"),
    ]
    res = DIS.evaluate_evidence_gate(claims, "poc")
    assert res["gate_satisfied"] is True
    assert res["required_tiers"] == ["poc"]
    assert res["rejected_claims"] == []
    # accepted_by_tier 固定含全部四个 tier key，目标之外为空
    assert set(res["accepted_by_tier"]) == set(DIS.EVIDENCE_TIERS)
    assert res["accepted_by_tier"]["shadow"] == []
    assert res["accepted_by_tier"]["production"] == []


def test_evidence_dedup_refs_preserve_first_seen_order() -> None:
    claims = [
        _claim("poc", "synthetic", True, "p2"),
        _claim("poc", "synthetic", True, "p1"),
        _claim("poc", "synthetic", True, "p2"),  # 重复 ref
        _claim("mvd", "real", True, "m2"),
        _claim("mvd", "real", True, "m1"),
        _claim("mvd", "real", True, "m2"),  # 重复 ref
    ]
    res = DIS.evaluate_evidence_gate(claims, "mvd")
    assert res["accepted_by_tier"]["poc"] == ["p2", "p1"]
    assert res["accepted_by_tier"]["mvd"] == ["m2", "m1"]
    assert res["gate_satisfied"] is True


def test_evidence_helper_exports_and_constants() -> None:
    assert DIS.STAKEHOLDER_ROLES == (
        "business_owner",
        "real_user",
        "data_owner",
        "it_system",
        "risk_security",
        "decision_maker",
        "other",
    )
    assert DIS.REQUIRED_STAKEHOLDER_ROLES == (
        "business_owner",
        "real_user",
        "data_owner",
        "decision_maker",
    )
    assert DIS.DATA_LEVELS is models.DATA_LEVELS
    assert DIS.FEASIBILITY_KEYS == ("data", "technology", "system", "security", "people", "time")
    assert DIS.EVIDENCE_TIERS == ("poc", "mvd", "shadow", "production")
    assert DIS.EVIDENCE_SOURCES == ("synthetic", "desensitized_replay", "real")
    assert DIS.AI_FIT_VALUES == ("suitable", "not_suitable")
    for name in (
        "DiscoveryError",
        "STAKEHOLDER_ROLES",
        "REQUIRED_STAKEHOLDER_ROLES",
        "DATA_LEVELS",
        "FEASIBILITY_KEYS",
        "EVIDENCE_TIERS",
        "EVIDENCE_SOURCES",
        "AI_FIT_VALUES",
        "validate_brief",
        "evaluate_brief_gate",
        "evaluate_evidence_gate",
    ):
        assert name in DIS.__all__
        assert hasattr(DIS, name)


# ---------------------------------------------------------------------------
# 5. evaluate_evidence_gate 的 invalid 场景
# ---------------------------------------------------------------------------


def test_evidence_gate_rejects_unknown_target() -> None:
    for bad in ("pilot", "", None, 1):
        with pytest.raises(DIS.DiscoveryError) as ei:
            DIS.evaluate_evidence_gate([], bad)
        assert ei.value.code == "invalid"


@pytest.mark.parametrize("claims", ["x", {}, None, 123])
def test_evidence_gate_rejects_non_list_claims(claims) -> None:
    with pytest.raises(DIS.DiscoveryError) as ei:
        DIS.evaluate_evidence_gate(claims, "poc")
    assert ei.value.code == "invalid"


def _c_tier(c):
    c["tier"] = "beta"


def _c_source(c):
    c["source"] = "imported"


def _c_valid(c):
    c["valid"] = "true"


def _c_missing_valid(c):
    del c["valid"]


def _c_ref_blank(c):
    c["ref"] = "  "


def _c_missing_ref(c):
    del c["ref"]


def _c_missing_tier(c):
    del c["tier"]


def _c_missing_source(c):
    del c["source"]


def _c_note_not_str(c):
    c["note"] = 5


def _c_not_dict(c):
    return "claim"


CLAIM_MUTATORS = [
    _c_tier,
    _c_source,
    _c_valid,
    _c_missing_valid,
    _c_ref_blank,
    _c_missing_ref,
    _c_missing_tier,
    _c_missing_source,
    _c_note_not_str,
    _c_not_dict,
]


@pytest.mark.parametrize(
    "mutate",
    CLAIM_MUTATORS,
    ids=[m.__name__[3:] for m in CLAIM_MUTATORS],
)
def test_evidence_gate_rejects_bad_claim_shape(mutate) -> None:
    claims = [_claim("poc", "synthetic", True, "p1")]
    replaced = mutate(claims[0])
    if replaced is not None:
        claims[0] = replaced
    with pytest.raises(DIS.DiscoveryError) as ei:
        DIS.evaluate_evidence_gate(claims, "poc")
    assert ei.value.code == "invalid"


def test_evidence_gate_ignores_unknown_extra_keys_in_claim() -> None:
    claims = [_claim("poc", "synthetic", True, "p1", note="ok", extra_field={"x": 1})]
    res = DIS.evaluate_evidence_gate(claims, "poc")
    assert res["gate_satisfied"] is True


# ---------------------------------------------------------------------------
# 6. 静态卫生：仅标准库，无 DB / 网络 / subprocess
# ---------------------------------------------------------------------------

_FORBIDDEN_MODULES = {
    "sqlite3",
    "psycopg",
    "psycopg2",
    "pymysql",
    "mysql",
    "sqlalchemy",
    "urllib",
    "requests",
    "httpx",
    "socket",
    "subprocess",
    "http",
    "asyncio",
}


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                names.add(node.module.split(".")[0])
    return names


def test_discovery_imports_only_stdlib_and_models() -> None:
    imported = _imported_modules(REPO_ROOT / "v2" / "fde" / "discovery.py")
    assert not (imported & _FORBIDDEN_MODULES), imported & _FORBIDDEN_MODULES
    assert imported <= {"__future__", "math", "typing"}, imported


def test_discovery_module_has_no_forbidden_calls() -> None:
    src = (REPO_ROOT / "v2" / "fde" / "discovery.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    forbidden_names = {"open", "exec", "eval", "compile", "__import__"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in forbidden_names:
            raise AssertionError(f"forbidden name: {node.id}")
        if isinstance(node, ast.Attribute) and node.attr in {"system", "popen", "run"}:
            raise AssertionError(f"forbidden attribute: {node.attr}")
