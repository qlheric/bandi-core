"""TASK-105：Template Catalog 复用证据与产品回流契约测试（纯内核）。"""
from __future__ import annotations

import ast
import copy
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import template_catalog as tc  # noqa: E402

MODULE_REL_PATH = "v2/fde/template_catalog.py"


# ---------------------------------------------------------------------------
# 构造器
# ---------------------------------------------------------------------------


def _evidence(**overrides) -> dict:
    base = {
        "engagement_id": "e1",
        "customer_ref": "cust-a",
        "success": True,
        "evidence_ref": "ev:1",
        "verified_by": "reviewer@local",
        "notes": "",
    }
    base.update(overrides)
    return base


def _template(**overrides) -> dict:
    """合法 pattern 模板（空复用/空回流，validate 通过即 eligible）。"""
    base = {
        "format_version": 1,
        "template_id": "tpl-1",
        "name": "index review template",
        "level": "pattern",
        "owner": "product-owner@local",
        "version": "1.0.0",
        "measured_at": "2026-12-17",
        "limitations": ["仅适用于索引评审"],
        "evaluation_ref": "eval:1",
        "upgrade_policy": "语义化版本，破坏性变更升主版本",
        "deprecation_policy": "弃用前提前一个版本公告",
        "product_feedback": {
            "knowledge_refs": [],
            "component_refs": [],
            "lesson_refs": [],
        },
        "reuse_evidence": [],
    }
    base.update(overrides)
    return base


def _with_feedback(refs: list[str]) -> dict:
    """返回带单个 knowledge_refs 引用的 product_feedback 对象。"""
    return {"knowledge_refs": list(refs), "component_refs": [], "lesson_refs": []}


# ---------------------------------------------------------------------------
# 1. 常量与导出
# ---------------------------------------------------------------------------


def test_exports_and_constants() -> None:
    for name in (
        "TemplateCatalogError",
        "TEMPLATE_LEVELS",
        "MIN_SUCCESSFUL_REUSES",
        "MIN_DISTINCT_CUSTOMERS",
        "validate_template",
        "evaluate_template",
    ):
        assert name in tc.__all__
    assert tc.TEMPLATE_LEVELS == ("pattern", "accelerator", "certified_solution")
    assert tc.MIN_SUCCESSFUL_REUSES == {
        "pattern": 0,
        "accelerator": 1,
        "certified_solution": 2,
    }
    assert tc.MIN_DISTINCT_CUSTOMERS == {
        "pattern": 0,
        "accelerator": 1,
        "certified_solution": 2,
    }


# ---------------------------------------------------------------------------
# 2. pattern：无复用/回流要求
# ---------------------------------------------------------------------------


def test_pattern_empty_evidence_and_feedback_eligible() -> None:
    data = _template()
    tc.validate_template(data)
    report = tc.evaluate_template(data)
    assert report == {
        "eligible": True,
        "level": "pattern",
        "blocked_reasons": [],
        "successful_reuses": 0,
        "distinct_customers": [],
        "required_successful_reuses": 0,
        "required_distinct_customers": 0,
        "feedback_ref_count": 0,
    }


def test_pattern_ignores_failed_evidence() -> None:
    data = _template(reuse_evidence=[_evidence(success=False)])
    report = tc.evaluate_template(data)
    assert report["eligible"] is True
    assert report["blocked_reasons"] == []
    assert report["successful_reuses"] == 0
    assert report["distinct_customers"] == []


# ---------------------------------------------------------------------------
# 3. accelerator：1 条成功复用 + feedback 1 引用
# ---------------------------------------------------------------------------


def test_accelerator_one_success_and_feedback_eligible() -> None:
    data = _template(
        level="accelerator",
        product_feedback=_with_feedback(["kb:1"]),
        reuse_evidence=[_evidence()],
    )
    tc.validate_template(data)
    report = tc.evaluate_template(data)
    assert report["eligible"] is True
    assert report["blocked_reasons"] == []
    assert report["successful_reuses"] == 1
    assert report["distinct_customers"] == ["cust-a"]
    assert report["required_successful_reuses"] == 1
    assert report["required_distinct_customers"] == 1
    assert report["feedback_ref_count"] == 1


def test_accelerator_no_success_blocked() -> None:
    # 空列表 / 仅成功=False 两种都不计成功
    for evidence in ([], [_evidence(success=False)]):
        data = _template(
            level="accelerator",
            product_feedback=_with_feedback(["kb:1"]),
            reuse_evidence=evidence,
        )
        report = tc.evaluate_template(data)
        assert report["eligible"] is False
        assert report["successful_reuses"] == 0
        assert report["distinct_customers"] == []
        assert report["blocked_reasons"] == [
            "insufficient_successful_reuses:0/1",
            "insufficient_distinct_customers:0/1",
        ]


def test_accelerator_missing_feedback_blocker_first() -> None:
    data = _template(
        level="accelerator",
        product_feedback={"knowledge_refs": [], "component_refs": [], "lesson_refs": []},
        reuse_evidence=[],
    )
    report = tc.evaluate_template(data)
    assert report["eligible"] is False
    assert report["feedback_ref_count"] == 0
    assert report["blocked_reasons"] == [
        "product_feedback_missing",
        "insufficient_successful_reuses:0/1",
        "insufficient_distinct_customers:0/1",
    ]


def test_accelerator_only_missing_feedback_blocked() -> None:
    data = _template(
        level="accelerator",
        product_feedback={"knowledge_refs": [], "component_refs": [], "lesson_refs": []},
        reuse_evidence=[_evidence()],
    )
    report = tc.evaluate_template(data)
    assert report["eligible"] is False
    assert report["successful_reuses"] == 1
    assert report["distinct_customers"] == ["cust-a"]
    assert report["blocked_reasons"] == ["product_feedback_missing"]


@pytest.mark.parametrize("bad_field", ["evidence_ref", "verified_by"])
def test_evidence_missing_required_field_is_invalid(bad_field: str) -> None:
    item = _evidence()
    item[bad_field] = ""
    data = _template(level="accelerator", reuse_evidence=[item])
    with pytest.raises(tc.TemplateCatalogError) as exc_info:
        tc.evaluate_template(data)
    assert exc_info.value.code == "invalid"
    assert bad_field in str(exc_info.value)


# ---------------------------------------------------------------------------
# 4. certified_solution：2 条成功复用 + 2 个不同客户 + feedback
# ---------------------------------------------------------------------------


def test_certified_two_customers_eligible() -> None:
    data = _template(
        level="certified_solution",
        product_feedback=_with_feedback(["kb:1"]),
        reuse_evidence=[
            _evidence(engagement_id="e1", customer_ref="cust-b"),
            _evidence(engagement_id="e2", customer_ref="cust-a"),
        ],
    )
    report = tc.evaluate_template(data)
    assert report["eligible"] is True
    assert report["blocked_reasons"] == []
    assert report["successful_reuses"] == 2
    # distinct_customers 排序输出
    assert report["distinct_customers"] == ["cust-a", "cust-b"]
    assert report["required_successful_reuses"] == 2
    assert report["required_distinct_customers"] == 2


def test_certified_two_success_same_customer_blocked() -> None:
    data = _template(
        level="certified_solution",
        product_feedback=_with_feedback(["kb:1"]),
        reuse_evidence=[
            _evidence(engagement_id="e1", customer_ref="cust-a"),
            _evidence(engagement_id="e2", customer_ref="cust-a"),
        ],
    )
    report = tc.evaluate_template(data)
    assert report["eligible"] is False
    assert report["successful_reuses"] == 2
    assert report["distinct_customers"] == ["cust-a"]
    assert report["blocked_reasons"] == ["insufficient_distinct_customers:1/2"]


def test_certified_zero_success_order_and_actuals() -> None:
    data = _template(
        level="certified_solution",
        product_feedback={"knowledge_refs": [], "component_refs": [], "lesson_refs": []},
        reuse_evidence=[],
    )
    report = tc.evaluate_template(data)
    assert report["eligible"] is False
    assert report["blocked_reasons"] == [
        "product_feedback_missing",
        "insufficient_successful_reuses:0/2",
        "insufficient_distinct_customers:0/2",
    ]


def test_certified_one_success_order_and_actuals() -> None:
    data = _template(
        level="certified_solution",
        product_feedback=_with_feedback(["kb:1"]),
        reuse_evidence=[_evidence()],
    )
    report = tc.evaluate_template(data)
    assert report["eligible"] is False
    assert report["successful_reuses"] == 1
    assert report["distinct_customers"] == ["cust-a"]
    assert report["blocked_reasons"] == [
        "insufficient_successful_reuses:1/2",
        "insufficient_distinct_customers:1/2",
    ]


def test_certified_duplicate_engagement_same_customer_blocked() -> None:
    # 两条完全相同记录：successful_reuses 计 2，但 distinct 只有 1 → 仍阻塞
    duplicate = _evidence(engagement_id="e1", customer_ref="cust-a")
    data = _template(
        level="certified_solution",
        product_feedback=_with_feedback(["kb:1"]),
        reuse_evidence=[dict(duplicate), dict(duplicate)],
    )
    report = tc.evaluate_template(data)
    assert report["eligible"] is False
    assert report["successful_reuses"] == 2
    assert report["distinct_customers"] == ["cust-a"]
    assert report["blocked_reasons"] == ["insufficient_distinct_customers:1/2"]


def test_certified_mixed_success_false_not_counted() -> None:
    data = _template(
        level="certified_solution",
        product_feedback=_with_feedback(["kb:1"]),
        reuse_evidence=[
            _evidence(engagement_id="e1", customer_ref="cust-a", success=True),
            _evidence(engagement_id="e2", customer_ref="cust-b", success=False),
            _evidence(engagement_id="e3", customer_ref="cust-c", success=False),
        ],
    )
    report = tc.evaluate_template(data)
    assert report["eligible"] is False
    assert report["successful_reuses"] == 1
    # 失败记录不进入 distinct_customers
    assert report["distinct_customers"] == ["cust-a"]
    assert report["blocked_reasons"] == [
        "insufficient_successful_reuses:1/2",
        "insufficient_distinct_customers:1/2",
    ]


@pytest.mark.parametrize(
    "feedback",
    [
        {"knowledge_refs": ["kb:1"], "component_refs": [], "lesson_refs": []},
        {"knowledge_refs": [], "component_refs": ["cmp:1"], "lesson_refs": []},
        {"knowledge_refs": [], "component_refs": [], "lesson_refs": ["lesson:1"]},
    ],
)
def test_certified_feedback_any_single_ref_counts(feedback: dict) -> None:
    data = _template(
        level="certified_solution",
        product_feedback=feedback,
        reuse_evidence=[
            _evidence(engagement_id="e1", customer_ref="cust-a"),
            _evidence(engagement_id="e2", customer_ref="cust-b"),
        ],
    )
    report = tc.evaluate_template(data)
    assert report["eligible"] is True
    assert report["feedback_ref_count"] == 1
    assert report["blocked_reasons"] == []


def test_feedback_ref_count_is_total_across_three_lists() -> None:
    data = _template(
        level="accelerator",
        product_feedback={
            "knowledge_refs": ["kb:1", "kb:2"],
            "component_refs": ["cmp:1"],
            "lesson_refs": ["lesson:1", "lesson:2"],
        },
        reuse_evidence=[_evidence()],
    )
    report = tc.evaluate_template(data)
    assert report["feedback_ref_count"] == 5
    assert report["eligible"] is True


# ---------------------------------------------------------------------------
# 5. invalid：每类坏输入统一 TemplateCatalogError(code="invalid")，不崩不吐正文
# ---------------------------------------------------------------------------


def test_invalid_top_level_not_dict() -> None:
    for bad in (None, [], "tpl", 1, True):
        with pytest.raises(tc.TemplateCatalogError) as exc_info:
            tc.validate_template(bad)
        assert exc_info.value.code == "invalid"


@pytest.mark.parametrize(
    "patch",
    [
        {"format_version": 2},
        {"format_version": 0},
        {"format_version": True},
        {"format_version": "1"},
        {"format_version": None},
        {"template_id": ""},
        {"template_id": "   "},
        {"template_id": 1},
        {"template_id": None},
        {"name": ""},
        {"name": None},
        {"owner": ""},
        {"owner": None},
        {"version": ""},
        {"version": None},
        {"measured_at": ""},
        {"measured_at": "   "},
        {"measured_at": "not-a-date"},
        {"measured_at": "2026-13-40"},
        {"measured_at": 20261217},
        {"measured_at": None},
        {"evaluation_ref": ""},
        {"evaluation_ref": None},
        {"upgrade_policy": ""},
        {"upgrade_policy": None},
        {"deprecation_policy": ""},
        {"deprecation_policy": None},
        {"level": ""},
        {"level": "gold"},
        {"level": "PATTERN"},
        {"level": None},
        {"level": 1},
        {"limitations": []},
        {"limitations": "x"},
        {"limitations": ["ok", ""]},
        {"limitations": ["ok", "   "]},
        {"limitations": ["ok", 1]},
        {"limitations": ["ok", None]},
        {"limitations": ["重复", "重复"]},
        {"product_feedback": None},
        {"product_feedback": []},
        {"product_feedback": "x"},
        {"product_feedback": {"component_refs": [], "lesson_refs": []}},
        {"product_feedback": {"knowledge_refs": [], "lesson_refs": []}},
        {"product_feedback": {"knowledge_refs": [], "component_refs": []}},
        {"product_feedback": {"knowledge_refs": "kb:1", "component_refs": [], "lesson_refs": []}},
        {"product_feedback": {"knowledge_refs": [], "component_refs": None, "lesson_refs": []}},
        {"product_feedback": {"knowledge_refs": [], "component_refs": [], "lesson_refs": {}}},
        {"product_feedback": {"knowledge_refs": [""], "component_refs": [], "lesson_refs": []}},
        {"product_feedback": {"knowledge_refs": [1], "component_refs": [], "lesson_refs": []}},
        {"product_feedback": {"knowledge_refs": ["kb:1", "kb:1"], "component_refs": [], "lesson_refs": []}},
        {"product_feedback": {"knowledge_refs": [], "component_refs": ["c", "c"], "lesson_refs": []}},
        {"product_feedback": {"knowledge_refs": [], "component_refs": [], "lesson_refs": ["l", "l"]}},
        {"reuse_evidence": None},
        {"reuse_evidence": {}},
        {"reuse_evidence": "x"},
        {"reuse_evidence": ["x"]},
        {"reuse_evidence": [None]},
        {"reuse_evidence": [{"customer_ref": "cust-a", "success": True, "evidence_ref": "ev", "verified_by": "r"}]},
        {"reuse_evidence": [{"engagement_id": "e1", "success": True, "evidence_ref": "ev", "verified_by": "r"}]},
        {"reuse_evidence": [{"engagement_id": "e1", "customer_ref": "cust-a", "success": True, "verified_by": "r"}]},
        {"reuse_evidence": [{"engagement_id": "e1", "customer_ref": "cust-a", "success": True, "evidence_ref": "ev"}]},
        {"reuse_evidence": [{"engagement_id": "", "customer_ref": "cust-a", "success": True, "evidence_ref": "ev", "verified_by": "r"}]},
        {"reuse_evidence": [{"engagement_id": "e1", "customer_ref": "  ", "success": True, "evidence_ref": "ev", "verified_by": "r"}]},
        {"reuse_evidence": [{"engagement_id": "e1", "customer_ref": "cust-a", "success": True, "evidence_ref": "", "verified_by": "r"}]},
        {"reuse_evidence": [{"engagement_id": "e1", "customer_ref": "cust-a", "success": True, "evidence_ref": "ev", "verified_by": ""}]},
        {"reuse_evidence": [{"engagement_id": "e1", "customer_ref": "cust-a", "success": True, "evidence_ref": "ev", "verified_by": "r", "notes": 1}]},
        {"reuse_evidence": [{"engagement_id": "e1", "customer_ref": "cust-a", "success": True, "evidence_ref": "ev", "verified_by": "r", "notes": None}]},
        {"reuse_evidence": [{"engagement_id": "e1", "customer_ref": "cust-a", "success": "true", "evidence_ref": "ev", "verified_by": "r"}]},
        {"reuse_evidence": [{"engagement_id": "e1", "customer_ref": "cust-a", "success": 1, "evidence_ref": "ev", "verified_by": "r"}]},
        {"reuse_evidence": [{"engagement_id": "e1", "customer_ref": "cust-a", "success": None, "evidence_ref": "ev", "verified_by": "r"}]},
        {"reuse_evidence": [{"engagement_id": "e1", "customer_ref": "cust-a", "evidence_ref": "ev", "verified_by": "r"}]},
    ],
)
def test_invalid_field_cases(patch: dict) -> None:
    data = _template()
    data.update(patch)
    with pytest.raises(tc.TemplateCatalogError) as exc_info:
        tc.validate_template(data)
    assert exc_info.value.code == "invalid"
    # 消息只带字段路径/原因，不回显整段正文
    msg = str(exc_info.value)
    assert "index review template" not in msg


def test_invalid_missing_required_keys() -> None:
    required = [
        "format_version",
        "template_id",
        "name",
        "level",
        "owner",
        "version",
        "measured_at",
        "limitations",
        "evaluation_ref",
        "upgrade_policy",
        "deprecation_policy",
        "product_feedback",
        "reuse_evidence",
    ]
    for key in required:
        data = _template()
        del data[key]
        with pytest.raises(tc.TemplateCatalogError) as exc_info:
            tc.validate_template(data)
        assert exc_info.value.code == "invalid"
        assert key in str(exc_info.value)


def test_invalid_in_evaluate_also_raises() -> None:
    data = _template(level="gold")
    with pytest.raises(tc.TemplateCatalogError) as exc_info:
        tc.evaluate_template(data)
    assert exc_info.value.code == "invalid"


def test_unknown_extra_fields_ignored() -> None:
    data = _template(
        extra_top="ignored",
        reuse_evidence=[_evidence(extra_ev="ignored", extra_num=1)],
        product_feedback={
            "knowledge_refs": [],
            "component_refs": [],
            "lesson_refs": [],
            "extra_fb": "ignored",
        },
    )
    tc.validate_template(data)
    report = tc.evaluate_template(data)
    assert report["eligible"] is True


def test_measured_at_accepts_iso_datetime() -> None:
    data = _template(measured_at="2026-12-17T08:30:00")
    tc.validate_template(data)
    assert tc.evaluate_template(data)["eligible"] is True


def test_evidence_notes_optional() -> None:
    item = _evidence()
    del item["notes"]
    data = _template(
        level="accelerator",
        product_feedback=_with_feedback(["kb:1"]),
        reuse_evidence=[item],
    )
    tc.validate_template(data)
    assert tc.evaluate_template(data)["eligible"] is True


# ---------------------------------------------------------------------------
# 6. 纯函数性质：不改输入 / 确定性 / JSON 可序列化 / 静态无 IO
# ---------------------------------------------------------------------------


def test_does_not_mutate_input_and_is_deterministic() -> None:
    data = _template(
        level="certified_solution",
        product_feedback=_with_feedback(["kb:1"]),
        reuse_evidence=[
            _evidence(engagement_id="e1", customer_ref="cust-b"),
            _evidence(engagement_id="e2", customer_ref="cust-a"),
        ],
    )
    snapshot = copy.deepcopy(data)
    first = tc.evaluate_template(data)
    second = tc.evaluate_template(data)
    assert data == snapshot
    assert first == second
    # 返回结果也是 JSON 可序列化的
    dumped = json.dumps(first, ensure_ascii=False)
    assert json.loads(dumped) == first


def test_returned_distinct_customers_not_shared_with_input() -> None:
    data = _template(
        level="accelerator",
        product_feedback=_with_feedback(["kb:1"]),
        reuse_evidence=[_evidence(customer_ref="cust-a")],
    )
    report = tc.evaluate_template(data)
    report["distinct_customers"].append("mutated")
    assert data["reuse_evidence"][0]["customer_ref"] == "cust-a"


def test_module_is_pure_stdlib_no_io_or_network() -> None:
    src = (REPO_ROOT / MODULE_REL_PATH).read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                imported.add(node.module.split(".")[0])
    assert imported <= {"__future__", "datetime", "typing"}, imported

    forbidden_calls = {
        "open",
        "exec",
        "eval",
        "compile",
        "__import__",
        "connect",
        "urlopen",
        "Popen",
        "mkdir",
        "write_text",
        "write_bytes",
        "run",
        "system",
        "popen",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            assert name not in forbidden_calls, name
