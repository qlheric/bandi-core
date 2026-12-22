"""SDD 机器可执行契约校验测试（v0.5）：验证真实 FDE API 输出符合 JSON Schema，且畸形载荷必红。"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import jsonschema
import pytest

from v2.fde import api as fde_api
from v2.fde import data_opportunity, poc_shadow, solution_manifest, value_operate, writer

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = REPO_ROOT / "openspec" / "contracts" / "fde-api-v0.5.schema.json"


def _load_schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def test_engagement_detail_complies_with_json_schema_and_negative_controls_fail(tmp_path: Path) -> None:
    schema = _load_schema()
    validator = jsonschema.Draft202012Validator(schema)

    # 1) 最小新建项目（各项可选子域为 None）必须符合契约
    writer.create_engagement(
        tmp_path,
        tenant_id="t-schema",
        engagement_id="eng-schema",
        customer="Schema客户",
        title="契约测试",
        data_level="L2",
    )
    minimal_detail = fde_api.engagement_detail(tmp_path, "eng-schema")
    validator.validate(minimal_detail)

    # 2) 补齐全部 v0.2 ~ v0.4 领域对象后再次校验契约
    writer.activate_engagement(
        tmp_path,
        "eng-schema",
        nda_ref="NDA-S",
        sow_ref="SOW-S",
        client_dri="dri@schema.local",
        compliance_path="脱敏离线",
    )
    writer.create_ard(
        tmp_path,
        "eng-schema",
        problem="契约漂移",
        scope="全链路校验",
        non_goals=["不写生产库"],
        acceptance=[{"ac_id": "AC-1", "statement": "契约一致", "verification": "jsonschema"}],
    )
    writer.lock_ard(tmp_path, "eng-schema")
    solution_manifest.save_solution_manifest(
        tmp_path,
        "eng-schema",
        version="0.5.0",
        core_version="0.5.0",
        customization_tier="L1",
        deliverable_kind="agent_app",
        rollback_ref="git:v0.4.0",
    )
    poc_shadow.save_poc_contract(
        tmp_path,
        "eng-schema",
        goal="2 周验证",
        falsification_criteria=["误报率 > 5% 即终止"],
        client_dri="dri@schema.local",
        fde_lead="lead@schema.local",
        start_date="2026-12-23",
    )
    poc_shadow.record_shadow_run(
        tmp_path,
        "eng-schema",
        run_id="sh-1",
        stage="shadow",
        sample_count=100,
        divergence_count=0,
        rollback_tested=True,
        verdict="pass",
        evidence_ref="ev/sh.json",
    )
    data_opportunity.save_data_opportunity_map(
        tmp_path,
        "eng-schema",
        sources=[
            {
                "source_id": "s1",
                "name": "脱敏慢查询",
                "system_type": "database",
                "data_level": "L2",
                "access_mode": "desensitized_export",
                "quality_score": 4,
                "opportunity_score": 5,
                "pain_point": "慢",
                "proposed_use_case": "索引建议",
            }
        ],
    )
    value_operate.save_scorecard(
        tmp_path,
        "eng-schema",
        dimensions={
            dim: {"score": 88, "evidence_level": "E3", "gate_type": "scorecard", "note": "ok"}
            for dim in value_operate.SCORECARD_DIMENSIONS
        },
        goodhart_guardrails=["抽检人工复核"],
        adoption_plan={"stage": "assisted", "embedded_workflow": "周审", "target_rate": 0.7},
        operate_config={
            "monitoring_enabled": True,
            "regression_suite_ref": "tests/reg.py",
            "drift_check_enabled": True,
            "sla_target": "99.5%",
            "rollback_runbook_ref": "docs/runbook.md",
        },
    )
    value_operate.record_post_launch_review(
        tmp_path,
        "eng-schema",
        review_id="rev-30d",
        window="30d",
        actual_adoption_rate=0.75,
        value_summary="稳定运行",
        regression_passed=True,
        drift_detected=False,
        decision="continue",
    )
    rich_detail = fde_api.engagement_detail(tmp_path, "eng-schema")
    validator.validate(rich_detail)

    # 3) 阴性对照：证明 Schema 门禁真能红（删除必填键 / 破坏枚举）
    broken_missing = copy.deepcopy(rich_detail)
    del broken_missing["realism_ladder"]
    with pytest.raises(jsonschema.ValidationError):
        validator.validate(broken_missing)

    broken_enum = copy.deepcopy(rich_detail)
    broken_enum["engagement"]["data_level"] = "L9"
    with pytest.raises(jsonschema.ValidationError):
        validator.validate(broken_enum)
