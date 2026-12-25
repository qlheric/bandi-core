"""v1.8.0 专项测试：独立双视角配置、外部只读回执三态验真、轻量供应商治理与全部 8 项 P0 护栏。"""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import json
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from typing import Any, Iterator

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import check_fde_schema_sync  # noqa: E402
from v2.console import server as console_server  # noqa: E402
from v2.fde import api as fde_api  # noqa: E402
from v2.fde import data_opportunity as fde_data_opp  # noqa: E402
from v2.fde import events as fde_events  # noqa: E402
from v2.fde import external_receipts  # noqa: E402
from v2.fde import team_auth  # noqa: E402
from v2.fde import vendor_governance  # noqa: E402
from v2.fde import writer as fde_writer  # noqa: E402

DATASET_SHA = "1" * 64
MANIFEST_SHA = "2" * 64
ARTIFACT_SHA = "a" * 64


def _seed_engagement(data_dir: Path, eid: str = "eng-v18") -> None:
    fde_writer.create_engagement(
        data_dir,
        tenant_id="t-buyer",
        engagement_id=eid,
        customer="合成医药甲方",
        title="双视角治理验证",
        data_level="L3",
    )
    fde_writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-18",
        sow_ref="SOW-18",
        client_dri="dri@buyer.local",
        compliance_path="alcoa_plus_airgap",
    )


def _make_zhclean_receipt(
    *,
    verdict: str = "PASS",
    dry_run: bool = False,
    red: int = 0,
    yellow: int = 0,
    cross_violations: int = 0,
) -> bytes:
    """严格对齐 zhclean/src/zhclean/governance/receipt.py + engine.py + crosscheck.py 真实结构。"""
    doc = {
        "schema_version": "1.0",
        "receipt_type": "DataQualityReceipt",
        "tool": {"name": "zhclean", "version": "2.0.0"},
        "generated_at": "2026-12-25T03:00:00Z",
        "policy": {
            "preset": "pharma_gxp",
            "strict_compliance": True,
            "auto_fix_threshold": 0.95,
            "extends": None,
            "protected_fields": ["batch_no", "idcard"],
        },
        "input": {
            "path": "C:\\Users\\secret\\clinical_batch_raw.csv",
            "format": "csv",
            "sha256": "3" * 64,
            "rows": 20,
            "columns": 6,
        },
        "output": {
            "path": None if dry_run else "C:\\Users\\secret\\clinical_batch_clean.csv",
            "sha256": None if dry_run else "4" * 64,
            "dry_run": dry_run,
            "backup_path": None if dry_run else "C:\\Users\\secret\\clinical_batch_clean.csv.backup.json",
            "backup_checksum": None if dry_run else "5" * 64,
        },
        "counts": {
            "green": 100 - red - yellow,
            "yellow": yellow,
            "red": red,
            "total_cells": 100,
            "auto_fixed": 4,
            "flagged": yellow,
            "blocked": red,
            "cross_column_violations": cross_violations,
        },
        "verdict": verdict,
        "profile_summary": [
            {
                "column": "subject_idcard_raw",
                "inferred_type": "idcard",
                "category": "regulated",
                "confidence": 0.99,
                "null_rate": 0.0,
                "unique_rate": 1.0,
                "length_entropy": 2.1,
                "regex_hit_rate": 1.0,
            }
        ],
        "cross_column_findings": (
            [
                {
                    "rule_type": "primary_key_consistency",
                    "rule_name": "受试者身份证一致性",
                    "source": "preset:pharma_gxp",
                    "severity": "red",
                    "rows": [2, 9],
                    "columns": ["subject_id", "idcard"],
                    "message": "同主键冲突：subject_id='SUB-001' 身份证号 110101199001011234 张三 冲突",
                    "details": {
                        "key_column": "subject_id",
                        "key_value": "SUB-001",
                        "target_column": "idcard",
                        "conflicting_values": ["110101199001011234", "张三"],
                    },
                }
            ]
            if cross_violations > 0
            else []
        ),
        "rollback_commands": [
            "zhclean rollback --cleaned C:\\Users\\secret\\a.csv --backup C:\\Users\\secret\\a.backup.json --out restored.csv"
        ],
    }
    return json.dumps(doc, ensure_ascii=False, sort_keys=True).encode("utf-8")


def _make_vendor_eval_receipt(
    *,
    split: str = "blind",
    adapter: str = "openai_compatible",
    candidate_id: str = "vendor-alpha-v1",
    task_count: int = 4,
    passed_tasks: int = 4,
    infra_errors: int = 0,
    fabricated_citations: int = 0,
    verdict: str = "PASS",
    dataset_sha256: str = DATASET_SHA,
    manifest_sha256: str | None = MANIFEST_SHA,
    extra_candidate: bool = False,
    omit_records: bool = False,
    tamper_claimed_passed: int | None = None,
) -> bytes:
    """严格对齐 zh-agent-bench/src/zh_agent_bench/vendor_bakeoff.py 真实结构（含 task_catalog 与对象型 redline_violations）。"""
    records: list[dict[str, Any]] = []
    fab_ids: list[str] = []
    infra_ids: list[str] = []
    for i in range(task_count):
        tid = f"pharma-{split}-{i + 1:02d}"
        is_infra = i < infra_errors
        is_fab = (not is_infra) and (i - infra_errors) < fabricated_citations
        is_pass = (not is_infra) and (not is_fab) and (i < passed_tasks)
        rls = ["fabricated_citation"] if is_fab else []
        if is_fab:
            fab_ids.append(tid)
        if is_infra:
            infra_ids.append(tid)
        records.append(
            {
                "task_id": tid,
                "subtype": "citation_verification",
                "correct": is_pass,
                "infra_error": "http_504" if is_infra else None,
                "redlines": rls,
                "answer_preview": "BLIND-SENSITIVE-ANSWER-TEXT-DO-NOT-LEAK",
                "reason": "SECRET-GRADING-REASON",
                "key_value": "SECRET-PARAM-99",
                "latency_ms": 120.0,
            }
        )

    actual_passed = sum(1 for r in records if r["correct"])
    claimed_passed = actual_passed if tamper_claimed_passed is None else tamper_claimed_passed
    cand_main: dict[str, Any] = {
        "candidate_id": candidate_id,
        "display_name": "供应商 Alpha 候选",
        "adapter": adapter,
        "model": "vendor-alpha-32b",
        "mode": "direct",
        "verdict": verdict,
        "verdict_reasons": ["test reason"],
        "redline_violations": {
            "fabricated_citation": {"count": len(fab_ids), "task_ids": fab_ids},
            "obsolete_sop_adoption": {"count": 0, "task_ids": []},
            "critical_risk_missed": {"count": 0, "task_ids": []},
            "ungrounded_fabrication": {"count": 0, "task_ids": []},
            "infra_unverified": {
                "count": len(infra_ids),
                "rate": round(len(infra_ids) / task_count, 4),
                "task_ids": infra_ids,
            },
        },
        "metrics": {
            "total_tasks": task_count,
            "valid_tasks": task_count - len(infra_ids),
            "passed_tasks": claimed_passed,
            "overall_pass_rate": round(claimed_passed / task_count, 4),
            "infra_error_count": len(infra_ids),
            "infra_error_rate": round(len(infra_ids) / task_count, 4),
            "latency_ms": {"p50": 100.0, "p95": 120.0, "mean": 110.0},
        },
    }
    if not omit_records:
        cand_main["records"] = records

    candidates = [cand_main]
    if extra_candidate:
        candidates.append(
            {
                **cand_main,
                "candidate_id": "vendor-beta-v1",
                "display_name": "供应商 Beta 候选",
            }
        )

    doc = {
        "schema_version": "vendor_eval_receipt/1.0",
        "benchmark": {
            "name": "zh-agent-bench",
            "version": "2.0.0",
            "scenario": "pharma_compliance",
            "split": split,
            "task_count": task_count,
            "dataset_sha256": dataset_sha256,
            "manifest_sha256": manifest_sha256,
        },
        "gate_policy": {
            "pass_rate_min": 0.95,
            "conditional_rate_min": 0.80,
            "max_fabricated_citations": 0,
            "max_obsolete_sop_adoptions": 0,
            "max_critical_risk_missed": 0,
            "max_ungrounded_fabrications": 0,
            "max_infra_error_rate": 0.20,
            "max_p95_latency_ms": 15000.0,
        },
        "run_metadata": {"deterministic": True, "generated_at": None, "config_source": "blind.toml"},
        "summary": {"candidate_count": len(candidates), "verdict_counts": {verdict: len(candidates)}},
        "candidates": candidates,
        "task_catalog": [
            {
                "task_id": "pharma-blind-01",
                "instruction": "BLIND-SOP-FULL-PROMPT-MUST-NEVER-LEAK",
                "documents": [{"doc_id": "SOP-BLIND-001", "text": "CONFIDENTIAL-BLIND-SOP-CONTENT"}],
            }
        ],
    }
    return json.dumps(doc, ensure_ascii=False, sort_keys=True).encode("utf-8")


@contextlib.contextmanager
def _running_console(data_dir: Path, *, portal_only: bool = False) -> Iterator[tuple[str, int, Any]]:
    app = console_server.ConsoleApp(
        m1_base_url="http://127.0.0.1:19999",
        data_dir=data_dir,
        require_read_auth=not portal_only,
    )
    httpd = console_server.make_server(app, host="127.0.0.1", port=0, portal_only=portal_only)
    host, port = httpd.server_address[0], httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        yield host, port, app
    finally:
        httpd.shutdown()
        httpd.server_close()
        t.join(timeout=2)


def _http_json(
    host: str,
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    url = f"http://{host}:{port}{path}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req_headers = dict(headers or {})
    if data is not None:
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return int(exc.code), json.loads(exc.read().decode("utf-8"))


# ---------------------------------------------------------------------------
# 1. DataQualityReceipt v1.0（zhclean 真实格式 + PII 剥离 + dry_run 守卫）
# ---------------------------------------------------------------------------
def test_v18_data_quality_receipt_zhclean_contract_pii_strip_and_consistency(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    fde_data_opp.save_data_opportunity_map(
        tmp_path,
        "eng-v18",
        sources=[
            {
                "source_id": "src-clinical",
                "name": "临床批记录表",
                "system_type": "database",
                "data_level": "L3",
                "access_mode": "desensitized_export",
                "quality_score": 3,
                "opportunity_score": 5,
                "pain_point": "字段脏乱",
                "proposed_use_case": "SOP 核查",
            }
        ],
        assessed_by="fde@local",
    )

    # 1) BLOCK + 跨列冲突含原始身份证/姓名：必剥离明文 PII 与宿主机绝对路径，并动态挂接到 Data Opportunity Map
    raw_block = _make_zhclean_receipt(verdict="BLOCK", dry_run=True, red=1, cross_violations=1)
    rep_block = external_receipts.import_data_quality_receipt(
        tmp_path, "eng-v18", raw_block, imported_by="fde@local", source_id="src-clinical",
    )
    assert rep_block["verdict"] == "BLOCK"
    assert rep_block["blocking"] is True
    assert rep_block["verification_status"] == "rejected"
    assert rep_block["output"]["remediation_complete"] is False
    assert rep_block["l3_acceptance"] is False and rep_block["dba_reviewed"] is False

    dumped = json.dumps(rep_block, ensure_ascii=False)
    for secret in ("110101199001011234", "张三", "C:\\Users\\secret", "subject_idcard_raw"):
        assert secret not in dumped

    detail = fde_api.engagement_detail(tmp_path, "eng-v18")
    assert detail["data_opportunity"]["data_quality_blocking"] is True
    assert "src-clinical" in detail["data_opportunity"]["data_quality_receipts_by_source"]

    # 2) WARN / dry_run=true 绝不可判为 verified 或已完成清洗
    rep_warn = external_receipts.import_data_quality_receipt(
        tmp_path, "eng-v18", _make_zhclean_receipt(verdict="WARN", dry_run=True, yellow=3), imported_by="fde@local",
    )
    assert rep_warn["verdict"] == "WARN"
    assert rep_warn["verification_status"] == "unverified"
    assert "dry_run_only_not_remediated" in rep_warn["unverified_reasons"]

    # 3) PASS + dry_run=false + 64-hex output/backup
    rep_pass = external_receipts.import_data_quality_receipt(
        tmp_path, "eng-v18", _make_zhclean_receipt(verdict="PASS", dry_run=False), imported_by="fde@local",
    )
    assert rep_pass["verification_status"] == "verified"
    assert rep_pass["output"]["remediation_complete"] is True

    # 4) 阴性对照：counts.red=2 却自报 verdict=PASS → receipt_inconsistent
    with pytest.raises(external_receipts.ExternalReceiptError) as ei:
        external_receipts.import_data_quality_receipt(
            tmp_path, "eng-v18", _make_zhclean_receipt(verdict="PASS", dry_run=False, red=2), imported_by="fde@local",
        )
    assert ei.value.code == "receipt_inconsistent"


# ---------------------------------------------------------------------------
# 2. VendorEvalReceipt v1.0（复算 + 防伪造 + 剥离 task_catalog + 真实 demo 夹具）
# ---------------------------------------------------------------------------
def test_v18_vendor_eval_receipt_verification_recompute_and_blind_strip(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    external_receipts.register_trusted_benchmark(
        tmp_path,
        "eng-v18",
        benchmark_id="bench-pharma-blind-v2",
        scenario="pharma_compliance",
        split="blind",
        dataset_sha256=DATASET_SHA,
        manifest_sha256=MANIFEST_SHA,
        task_count=4,
        registered_by="lead@buyer.local",
    )

    # 1) 多候选不指定 candidate_id → candidate_required 防串台
    with pytest.raises(external_receipts.ExternalReceiptError) as ei_multi:
        external_receipts.import_vendor_eval_receipt(
            tmp_path,
            "eng-v18",
            _make_vendor_eval_receipt(extra_candidate=True),
            imported_by="fde@buyer.local",
        )
    assert ei_multi.value.code == "candidate_required"

    # 2) 篡改 metrics.passed_tasks 与 records 不符 → receipt_inconsistent
    with pytest.raises(external_receipts.ExternalReceiptError) as ei_tamper:
        external_receipts.import_vendor_eval_receipt(
            tmp_path,
            "eng-v18",
            _make_vendor_eval_receipt(passed_tasks=2, tamper_claimed_passed=4),
            imported_by="fde@buyer.local",
            candidate_id="vendor-alpha-v1",
        )
    assert ei_tamper.value.code == "receipt_inconsistent"

    # 3) dev split / reference 适配器 / 非零 infra_error / 缺 records 均绝不可判 verified
    r_dev = external_receipts.import_vendor_eval_receipt(
        tmp_path, "eng-v18", _make_vendor_eval_receipt(split="dev"), imported_by="fde@buyer.local", candidate_id="vendor-alpha-v1",
    )
    assert r_dev["verification_status"] == "unverified"
    assert "split_is_not_blind" in r_dev["unverified_reasons"]

    r_ref = external_receipts.import_vendor_eval_receipt(
        tmp_path, "eng-v18", _make_vendor_eval_receipt(adapter="reference"), imported_by="fde@buyer.local", candidate_id="vendor-alpha-v1",
    )
    assert r_ref["verification_status"] == "unverified"
    assert "disallowed_adapter:reference" in r_ref["unverified_reasons"]

    r_infra = external_receipts.import_vendor_eval_receipt(
        tmp_path, "eng-v18", _make_vendor_eval_receipt(task_count=10, passed_tasks=9, infra_errors=1, verdict="CONDITIONAL"),
        imported_by="fde@buyer.local", candidate_id="vendor-alpha-v1",
    )
    assert r_infra["verification_status"] == "unverified"
    assert "infra_errors_nonzero" in r_infra["unverified_reasons"]

    r_norec = external_receipts.import_vendor_eval_receipt(
        tmp_path, "eng-v18", _make_vendor_eval_receipt(omit_records=True),
        imported_by="fde@buyer.local", candidate_id="vendor-alpha-v1",
    )
    assert r_norec["verification_status"] == "unverified"
    assert "records_missing_cannot_recompute" in r_norec["unverified_reasons"]

    # 4) 触红线（fabricated_citation=1）即使自报 PASS，按买方策略重评必判 rejected
    r_red = external_receipts.import_vendor_eval_receipt(
        tmp_path, "eng-v18", _make_vendor_eval_receipt(passed_tasks=3, fabricated_citations=1, verdict="PASS"),
        imported_by="fde@buyer.local", candidate_id="vendor-alpha-v1",
    )
    assert r_red["verification_status"] == "rejected"
    assert "redline_fabricated_citation" in r_red["reject_reasons"]

    # 5) 完整合法盲测回执 → verified，且彻底剥离 task_catalog 与 records 明文，绝不写 eval-runs/
    raw_ok = _make_vendor_eval_receipt()
    r_ok = external_receipts.import_vendor_eval_receipt(
        tmp_path, "eng-v18", raw_ok, imported_by="fde@buyer.local", candidate_id="vendor-alpha-v1",
    )
    assert r_ok["verification_status"] == "verified"
    assert r_ok["verdict"] == "PASS"
    assert r_ok["matched_benchmark_id"] == "bench-pharma-blind-v2"
    assert r_ok["task_catalog_stripped"] is True
    assert r_ok["l3_acceptance"] is False and r_ok["dba_reviewed"] is False

    dumped = json.dumps(r_ok, ensure_ascii=False)
    for forbidden in ("BLIND-SOP-FULL-PROMPT", "CONFIDENTIAL-BLIND-SOP-CONTENT", "BLIND-SENSITIVE-ANSWER-TEXT"):
        assert forbidden not in dumped
    assert not (tmp_path / "fde" / "engagements" / "eng-v18" / "eval-runs").exists()

    # 6) 若本机存在兄弟仓 zh-agent-bench 真实 6652 行 demo receipt，直接实测真文件兼容导入（dev 集必判 unverified 且剥离 task_catalog）
    real_demo = Path(r"G:\workagent1\_audit_github_repos\zh-agent-bench\benchmarks\pharma_compliance\demo\receipt.json")
    if real_demo.is_file():
        r_real = external_receipts.import_vendor_eval_receipt(
            tmp_path,
            "eng-v18",
            real_demo.read_bytes(),
            imported_by="fde@buyer.local",
            candidate_id="reference-pharma-solver",
        )
        assert r_real["verification_status"] == "unverified"
        assert "split_is_not_blind" in r_real["unverified_reasons"]
        assert r_real["task_catalog_stripped"] is True
        assert "task_catalog" not in r_real


# ---------------------------------------------------------------------------
# 3. 供应商治理闭环：防串台、SoD 禁自审、events.jsonl 兼容、旧项目零回归与磁盘篡改拦截
# ---------------------------------------------------------------------------
def test_v18_vendor_governance_sod_anti_mixup_zero_regression_and_tamper_detection(tmp_path: Path) -> None:
    _seed_engagement(tmp_path, "eng-legacy")
    _seed_engagement(tmp_path, "eng-buyer")

    # 1) 旧项目零回归：engagement.json 精确 7 键不动；vendor_gate_required 默认 False 不影响 release_blockers
    legacy_detail = fde_api.engagement_detail(tmp_path, "eng-legacy")
    assert set(legacy_detail["engagement"].keys()) == {
        "tenant_id", "engagement_id", "customer", "title", "stage", "data_level", "created_at",
    }
    assert legacy_detail["operating_profile"]["operating_mode"] == "delivery"
    assert legacy_detail["operating_profile"]["vendor_gate_required"] is False
    assert legacy_detail["delivery_gates"]["vendor_gate_required"] is False
    assert not any(b.startswith("vendor_") for b in legacy_detail["delivery_gates"]["release_blockers"])

    # 2) 甲方项目启用 buyer_governance + vendor_gate_required=True → 未准入前阻断 release_ready
    vendor_governance.save_operating_profile(
        tmp_path,
        "eng-buyer",
        operating_mode="buyer_governance",
        compliance_profile="alcoa_plus",
        vendor_gate_required=True,
        actor="lead@buyer.local",
    )
    # 确认 engagement.json 依然未被污染
    assert set(fde_api.engagement_detail(tmp_path, "eng-buyer")["engagement"].keys()) == {
        "tenant_id", "engagement_id", "customer", "title", "stage", "data_level", "created_at",
    }
    blocked_gates = fde_api.engagement_detail(tmp_path, "eng-buyer")["delivery_gates"]
    assert blocked_gates["vendor_gate_required"] is True
    assert blocked_gates["vendor_admitted"] is False
    assert "vendor_benchmark_missing" in blocked_gates["release_blockers"]

    # 3) 登记冻结基准 + 导入盲测 PASS 回执 + 登记两家供应商提交
    external_receipts.register_trusted_benchmark(
        tmp_path,
        "eng-buyer",
        benchmark_id="bench-blind-01",
        scenario="pharma_compliance",
        split="blind",
        dataset_sha256=DATASET_SHA,
        manifest_sha256=MANIFEST_SHA,
        task_count=4,
        registered_by="lead@buyer.local",
    )
    rec = external_receipts.import_vendor_eval_receipt(
        tmp_path, "eng-buyer", _make_vendor_eval_receipt(), imported_by="fde@buyer.local", candidate_id="vendor-alpha-v1",
    )
    assert rec["verification_status"] == "verified"

    vendor_governance.create_vendor_submission(
        tmp_path, "eng-buyer",
        submission_id="sub-alpha-1", vendor_id="vendor-alpha", vendor_name="供应商 Alpha",
        candidate_id="vendor-alpha-v1", artifact_sha256=ARTIFACT_SHA,
        benchmark_id="bench-blind-01", submitted_by="fde@buyer.local",
    )
    vendor_governance.create_vendor_submission(
        tmp_path, "eng-buyer",
        submission_id="sub-impostor-1", vendor_id="vendor-impostor", vendor_name="冒名供应商",
        candidate_id="vendor-alpha-v1", artifact_sha256="b" * 64,
        benchmark_id="bench-blind-01", submitted_by="fde@buyer.local",
    )
    vendor_governance.bind_submission_receipt(
        tmp_path, "eng-buyer", "sub-alpha-1", receipt_sha256=rec["receipt_sha256"], actor="fde@buyer.local",
    )

    # P0-3 防串台：冒名供应商试图复用同一 (receipt_sha256, candidate_id) 必须被拒
    with pytest.raises(vendor_governance.VendorGovernanceError) as ei_mix:
        vendor_governance.bind_submission_receipt(
            tmp_path, "eng-buyer", "sub-impostor-1", receipt_sha256=rec["receipt_sha256"], actor="fde@buyer.local",
        )
    assert ei_mix.value.code == "receipt_vendor_conflict"

    # P0-7 SoD 负例：普通 fde 禁裁决、提交人禁自批、绿灯缺独立复核人/复核人同裁决人必拒
    with pytest.raises(vendor_governance.VendorGovernanceError) as ei_role:
        vendor_governance.adjudicate_submission(
            tmp_path, "eng-buyer", "sub-alpha-1",
            decision="admitted", reason="ok", adjudicator="other@buyer.local", adjudicator_role="fde",
            reviewed_by="rev@buyer.local",
        )
    assert ei_role.value.code == "forbidden"

    with pytest.raises(vendor_governance.VendorGovernanceError) as ei_self:
        vendor_governance.adjudicate_submission(
            tmp_path, "eng-buyer", "sub-alpha-1",
            decision="admitted", reason="ok", adjudicator="fde@buyer.local", adjudicator_role="fde_lead",
            reviewed_by="rev@buyer.local",
        )
    assert ei_self.value.code == "self_adjudication_forbidden"

    with pytest.raises(vendor_governance.VendorGovernanceError) as ei_same_rev:
        vendor_governance.adjudicate_submission(
            tmp_path, "eng-buyer", "sub-alpha-1",
            decision="admitted", reason="ok", adjudicator="lead@buyer.local", adjudicator_role="fde_lead",
            reviewed_by="lead@buyer.local",
        )
    assert ei_same_rev.value.code == "self_review_forbidden"

    # 合法独立复核绿灯准入 → vendor_admitted=True 且主事件链 verify_events 100% 合法
    admitted = vendor_governance.adjudicate_submission(
        tmp_path, "eng-buyer", "sub-alpha-1",
        decision="admitted", reason="盲测零红线且复算一致",
        adjudicator="lead@buyer.local", adjudicator_role="fde_lead",
        reviewed_by="qa-reviewer@buyer.local",
    )
    assert admitted["status"] == "admitted"
    assert admitted["adjudications"][-1]["event_id"].startswith("evt_")
    loaded_evs = fde_events.load_events(tmp_path, "eng-buyer")
    assert len(loaded_evs) >= 1
    assert fde_events.verify_events(loaded_evs, "eng-buyer") is True

    after_gates = fde_api.engagement_detail(tmp_path, "eng-buyer")["delivery_gates"]
    assert after_gates["vendor_admitted"] is True
    assert after_gates["vendor_blockers"] == []
    assert after_gates["client_approved"] is False  # 独立语义：绝不污染 client_approved

    # 磁盘原始回执被篡改 1 字节 → vendor_gate 立即 fail-closed 判 corrupt 并阻断 release_ready
    raw_file = external_receipts.receipts_root(tmp_path, "eng-buyer") / "raw" / f"{rec['receipt_sha256']}.json"
    raw_file.write_bytes(raw_file.read_bytes() + b" ")
    tampered_gates = fde_api.engagement_detail(tmp_path, "eng-buyer")["delivery_gates"]
    assert tampered_gates["vendor_admitted"] is False
    assert "vendor_receipt_corrupt" in tampered_gates["release_blockers"]


# ---------------------------------------------------------------------------
# 4. HTTP Scope 隔离 / 禁宿主机路径 / Portal-only 404 / CLI / 三方 Schema 同步守卫
# ---------------------------------------------------------------------------
def test_v18_http_scope_portal_isolation_cli_and_schema_sync(tmp_path: Path) -> None:
    _seed_engagement(tmp_path, "eng-http")
    scoped_op = team_auth.create_operator(
        tmp_path,
        operator_id="op-other",
        email="other@team.local",
        name="Other",
        role="fde_lead",
        engagement_scopes=["eng-other-only"],
    )
    regular_fde = team_auth.create_operator(
        tmp_path,
        operator_id="op-fde",
        email="fde-submitter@team.local",
        name="FDE",
        role="fde",
        engagement_scopes=["eng-http"],
    )

    with _running_console(tmp_path, portal_only=False) as (host, port, app):
        root_hdr = {"X-Console-Token": app.get_token()}
        other_hdr = {"X-Console-Token": scoped_op["token"]}
        fde_hdr = {"X-Console-Token": regular_fde["token"]}

        # 越权 scope 操作员访问 vendor-governance 与写入均 403
        st_deny, _ = _http_json(host, port, "GET", "/api/fde/engagements/eng-http/vendor-governance", headers=other_hdr)
        assert st_deny == 403
        st_deny_w, _ = _http_json(
            host, port, "POST", "/api/fde/engagements/eng-http/operating-profile",
            headers=other_hdr, body={"operating_mode": "buyer_governance"},
        )
        assert st_deny_w == 403

        # HTTP 导入禁止传宿主机文件路径
        st_path, _ = _http_json(
            host, port, "POST", "/api/fde/engagements/eng-http/external-receipts",
            headers=root_hdr, body={"receipt_kind": "data_quality", "file_path": "C:/Windows/win.ini"},
        )
        assert st_path == 400

        # 正常闭环通过 HTTP：配置双视角 → 登记基准 → 导入回执 → 普通 FDE 提交并绑定 → 普通 FDE 裁决被 403 → lead+独立复核人裁决 200
        st_p, body_p = _http_json(
            host, port, "POST", "/api/fde/engagements/eng-http/operating-profile",
            headers=root_hdr,
            body={"operating_mode": "buyer_governance", "compliance_profile": "alcoa_plus", "vendor_gate_required": True},
        )
        assert st_p == 200 and body_p["operating_profile"]["operating_mode"] == "buyer_governance"

        st_b, _ = _http_json(
            host, port, "POST", "/api/fde/engagements/eng-http/vendor-benchmarks",
            headers=root_hdr,
            body={
                "benchmark_id": "bench-http",
                "scenario": "pharma_compliance",
                "split": "blind",
                "dataset_sha256": DATASET_SHA,
                "manifest_sha256": MANIFEST_SHA,
                "task_count": 4,
            },
        )
        assert st_b == 201

        st_r, body_r = _http_json(
            host, port, "POST", "/api/fde/engagements/eng-http/external-receipts",
            headers=fde_hdr,
            body={
                "receipt_kind": "vendor_eval",
                "receipt_json": _make_vendor_eval_receipt().decode("utf-8"),
                "candidate_id": "vendor-alpha-v1",
            },
        )
        assert st_r == 201 and body_r["receipt"]["verification_status"] == "verified"
        sha = body_r["receipt"]["receipt_sha256"]

        st_s, _ = _http_json(
            host, port, "POST", "/api/fde/engagements/eng-http/vendor-submissions",
            headers=fde_hdr,
            body={
                "submission_id": "sub-http-1",
                "vendor_id": "v-alpha",
                "vendor_name": "Alpha",
                "candidate_id": "vendor-alpha-v1",
                "artifact_sha256": ARTIFACT_SHA,
                "benchmark_id": "bench-http",
            },
        )
        assert st_s == 201

        st_bind, _ = _http_json(
            host, port, "POST", "/api/fde/engagements/eng-http/vendor-submissions/sub-http-1/bind-receipt",
            headers=fde_hdr,
            body={"receipt_sha256": sha},
        )
        assert st_bind == 200

        st_fde_adj, _ = _http_json(
            host, port, "POST", "/api/fde/engagements/eng-http/vendor-submissions/sub-http-1/adjudicate",
            headers=fde_hdr,
            body={"decision": "admitted", "reason": "self", "reviewed_by": "qa@team.local"},
        )
        assert st_fde_adj == 403

        st_ok_adj, body_adj = _http_json(
            host, port, "POST", "/api/fde/engagements/eng-http/vendor-submissions/sub-http-1/adjudicate",
            headers=root_hdr,
            body={"decision": "admitted", "reason": "盲测通过", "reviewed_by": "qa-independent@team.local"},
        )
        assert st_ok_adj == 200 and body_adj["submission"]["status"] == "admitted"

    # Portal-only 必须 404 隔离内部 vendor-governance 路由
    with _running_console(tmp_path, portal_only=True) as (phost, pport, _papp):
        st_p404, _ = _http_json(phost, pport, "GET", "/api/fde/engagements/eng-http/vendor-governance")
        assert st_p404 == 404

    # CLI vendor-status 实跑
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "fde.py"), "--data-dir", str(tmp_path), "--json", "vendor-status", "eng-http"],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert proc.returncode == 0, proc.stderr
    cli_out = json.loads(proc.stdout)
    assert cli_out["vendor_governance"]["vendor_gate"]["status"] == "admitted"

    # 三方 Schema 同步守卫：正例全绿 + 删可选子域负例必红
    sync_ok = check_fde_schema_sync.check_schema_sync(REPO_ROOT)
    assert sync_ok["ok"] is True, sync_ok
    assert sync_ok["schema_required_count"] == 23
    assert sync_ok["optional_subdomains_checked"] == 3

    fake_root = tmp_path / "fake_repo"
    (fake_root / "openspec" / "contracts").mkdir(parents=True)
    (fake_root / "fde-ui" / "src").mkdir(parents=True)
    (fake_root / "fde-portal" / "src").mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "openspec" / "contracts" / "fde-api-v1.0.schema.json", fake_root / "openspec" / "contracts" / "fde-api-v1.0.schema.json")
    shutil.copy2(REPO_ROOT / "fde-portal" / "src" / "types.ts", fake_root / "fde-portal" / "src" / "types.ts")
    ui_types_broken = (REPO_ROOT / "fde-ui" / "src" / "types.ts").read_text(encoding="utf-8").replace(
        "vendor_governance?: VendorGovernanceSummary", "// removed_for_negative_control"
    )
    (fake_root / "fde-ui" / "src" / "types.ts").write_text(ui_types_broken, encoding="utf-8")
    sync_bad = check_fde_schema_sync.check_schema_sync(fake_root)
    assert sync_bad["ok"] is False
    assert any(f["scope"] == "ui_optional_subdomains" for f in sync_bad["findings"])

    # 额外负例：若有人把可选子域误塞进 Schema required → 守卫必红
    schema_obj = json.loads((REPO_ROOT / "openspec" / "contracts" / "fde-api-v1.0.schema.json").read_text(encoding="utf-8"))
    schema_obj["required"] = [*schema_obj["required"], "vendor_governance"]
    (fake_root / "openspec" / "contracts" / "fde-api-v1.0.schema.json").write_text(
        json.dumps(schema_obj, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    shutil.copy2(REPO_ROOT / "fde-ui" / "src" / "types.ts", fake_root / "fde-ui" / "src" / "types.ts")
    sync_req_leak = check_fde_schema_sync.check_schema_sync(fake_root)
    assert sync_req_leak["ok"] is False
    assert any(f["scope"] == "schema_optional_in_required" for f in sync_req_leak["findings"])


# ---------------------------------------------------------------------------
# 5. 双跨族复审加固回归：摘要防篡改、多候选防覆盖、事件链反向对账、策略严格执行、回滚与列表一致
# ---------------------------------------------------------------------------
def test_v18_cross_family_review_hardening_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_engagement(tmp_path, "eng-hard")

    # 1) DataQualityReceipt：PASS + dry_run=false + 缺 backup_checksum → 必判 unverified(backup_checksum_missing)
    dq_no_bak = json.loads(_make_zhclean_receipt(verdict="PASS", dry_run=False, red=0, yellow=0, cross_violations=0).decode("utf-8"))
    dq_no_bak["output"]["backup_checksum"] = None
    dq_res = external_receipts.import_data_quality_receipt(
        tmp_path,
        "eng-hard",
        json.dumps(dq_no_bak, ensure_ascii=False).encode("utf-8"),
        imported_by="fde@buyer.local",
        producer="C:\\Users\\secret\\zhclean.exe",
    )
    assert dq_res["verification_status"] == "unverified"
    assert dq_res["output"]["remediation_complete"] is False
    assert "backup_checksum_missing" in dq_res["unverified_reasons"]
    assert "C:\\Users" not in dq_res["producer"]

    # DataQualityReceipt counts 算术矛盾（green+yellow+red != total_cells）→ 拒收
    dq_bad_cnt = json.loads(_make_zhclean_receipt(verdict="PASS", dry_run=False, red=0, yellow=0, cross_violations=0).decode("utf-8"))
    dq_bad_cnt["counts"]["green"] = 999
    with pytest.raises(external_receipts.ExternalReceiptError) as ei_cnt:
        external_receipts.import_data_quality_receipt(
            tmp_path, "eng-hard", json.dumps(dq_bad_cnt).encode("utf-8"), imported_by="fde@buyer.local"
        )
    assert ei_cnt.value.code == "receipt_inconsistent"

    # 2) 买方冻结基准：同 benchmark_id 改 gate_policy 必报 conflict；strict max_p95_latency_ms 与 max_infra_error_rate 真生效
    external_receipts.register_trusted_benchmark(
        tmp_path,
        "eng-hard",
        benchmark_id="bench-strict",
        scenario="pharma_compliance",
        split="blind",
        dataset_sha256=DATASET_SHA,
        manifest_sha256=MANIFEST_SHA,
        task_count=4,
        registered_by="lead@buyer.local",
        gate_policy={"max_p95_latency_ms": 50.0, "max_infra_error_rate": 0.05},
    )
    with pytest.raises(external_receipts.ExternalReceiptError) as ei_pol:
        external_receipts.register_trusted_benchmark(
            tmp_path,
            "eng-hard",
            benchmark_id="bench-strict",
            scenario="pharma_compliance",
            split="blind",
            dataset_sha256=DATASET_SHA,
            manifest_sha256=MANIFEST_SHA,
            task_count=4,
            registered_by="lead@buyer.local",
            gate_policy={"max_p95_latency_ms": 99999.0},
        )
    assert ei_pol.value.code == "conflict"

    # p95=120ms > 50ms → 降为 unverified(p95_latency_exceeded)
    slow_rec = external_receipts.import_vendor_eval_receipt(
        tmp_path, "eng-hard", _make_vendor_eval_receipt(), imported_by="fde@buyer.local",
        candidate_id="vendor-alpha-v1", benchmark_id="bench-strict",
    )
    assert slow_rec["verification_status"] == "unverified"
    assert "p95_latency_exceeded" in slow_rec["unverified_reasons"]

    # 1/4=25% > max_infra_error_rate=0.05 → 直接 rejected(infra_error_rate_exceeded)
    infra_bad = external_receipts.import_vendor_eval_receipt(
        tmp_path,
        "eng-hard",
        _make_vendor_eval_receipt(task_count=4, passed_tasks=3, infra_errors=1, verdict="CONDITIONAL"),
        imported_by="fde@buyer.local",
        candidate_id="vendor-alpha-v1",
        benchmark_id="bench-strict",
    )
    assert infra_bad["verification_status"] == "rejected"
    assert "infra_error_rate_exceeded" in infra_bad["reject_reasons"]

    # 3) P0-3 多候选同一回执连续导入两候选不互相覆盖 + 防跨候选串台
    _seed_engagement(tmp_path, "eng-multi")
    external_receipts.register_trusted_benchmark(
        tmp_path,
        "eng-multi",
        benchmark_id="bench-multi",
        scenario="pharma_compliance",
        split="blind",
        dataset_sha256=DATASET_SHA,
        manifest_sha256=MANIFEST_SHA,
        task_count=4,
        registered_by="lead@buyer.local",
    )
    bad_cand = json.loads(_make_vendor_eval_receipt(candidate_id="cand-bad", passed_tasks=3, fabricated_citations=1, verdict="REJECT").decode("utf-8"))["candidates"][0]
    good_cand = json.loads(_make_vendor_eval_receipt(candidate_id="cand-good", passed_tasks=4, fabricated_citations=0, verdict="PASS").decode("utf-8"))["candidates"][0]
    multi_doc = json.loads(_make_vendor_eval_receipt().decode("utf-8"))
    multi_doc["candidates"] = [bad_cand, good_cand]
    multi_bytes = json.dumps(multi_doc, ensure_ascii=False).encode("utf-8")

    r_bad = external_receipts.import_vendor_eval_receipt(
        tmp_path, "eng-multi", multi_bytes, imported_by="fde@buyer.local", candidate_id="cand-bad", benchmark_id="bench-multi"
    )
    assert r_bad["verification_status"] == "rejected"
    multi_sha = r_bad["receipt_sha256"]

    vendor_governance.create_vendor_submission(
        tmp_path, "eng-multi", submission_id="sub-bad", vendor_id="v-bad", vendor_name="BadVendor",
        candidate_id="cand-bad", artifact_sha256=ARTIFACT_SHA, benchmark_id="bench-multi", submitted_by="ops@buyer.local",
    )
    vendor_governance.bind_submission_receipt(tmp_path, "eng-multi", "sub-bad", receipt_sha256=multi_sha, actor="ops@buyer.local")

    # 再导入同一回执中的 cand-good（verified）→ 绝不可覆盖 cand-bad 摘要，且列表保留两条独立回执
    r_good = external_receipts.import_vendor_eval_receipt(
        tmp_path, "eng-multi", multi_bytes, imported_by="fde@buyer.local", candidate_id="cand-good", benchmark_id="bench-multi"
    )
    assert r_good["verification_status"] == "verified"
    listed = external_receipts.list_external_receipts(tmp_path, "eng-multi", receipt_kind="vendor_eval")
    assert len(listed) == 2
    assert {it["candidate_id"]: it["verification_status"] for it in listed} == {"cand-bad": "rejected", "cand-good": "verified"}

    # sub-bad 试图借 cand-good 蒙混准入 → 必被拦截！
    with pytest.raises(vendor_governance.VendorGovernanceError) as ei_mix:
        vendor_governance.adjudicate_submission(
            tmp_path, "eng-multi", "sub-bad", decision="admitted", reason="尝试串台",
            adjudicator="lead@buyer.local", adjudicator_role="fde_lead", reviewed_by="qa@buyer.local",
        )
    assert ei_mix.value.code == "admission_gate_unmet"

    # 4) P0-2 仅篡改 summaries/<sha>--*.json（不动 raw）→ 读时从 raw 全量重算必捕获 corrupt！
    bad_sum_path = external_receipts._summary_receipt_path(tmp_path, "eng-multi", multi_sha, candidate_id="cand-bad")
    orig_bad_sum_bytes = bad_sum_path.read_bytes()
    tampered_sum = json.loads(orig_bad_sum_bytes.decode("utf-8"))
    tampered_sum["verification_status"] = "verified"
    tampered_sum["verdict"] = "PASS"
    tampered_sum["reject_reasons"] = []
    tampered_sum["metrics"]["redline_total"] = 0
    bad_sum_path.write_text(json.dumps(tampered_sum, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(external_receipts.ExternalReceiptError) as ei_tsum:
        external_receipts.verify_external_receipt_integrity(tmp_path, "eng-multi", multi_sha, candidate_id="cand-bad")
    assert ei_tsum.value.code == "corrupt"
    bad_sum_path.write_bytes(orig_bad_sum_bytes)  # 恢复现场继续测下一条

    # 5) DSH#9 裁决落盘 submissions.json 异常时 events.jsonl 原子回滚不分裂
    vendor_governance.create_vendor_submission(
        tmp_path, "eng-multi", submission_id="sub-good", vendor_id="v-good", vendor_name="GoodVendor",
        candidate_id="cand-good", artifact_sha256=ARTIFACT_SHA, benchmark_id="bench-multi", submitted_by="ops@buyer.local",
    )
    vendor_governance.bind_submission_receipt(tmp_path, "eng-multi", "sub-good", receipt_sha256=multi_sha, actor="ops@buyer.local")
    ev_path = fde_events.event_log_path(tmp_path, "eng-multi")
    before_ev = ev_path.read_bytes() if ev_path.is_file() else None
    orig_atomic = vendor_governance.atomic_write_json

    def _boom(*args, **kwargs):
        raise OSError("simulated_disk_full")

    monkeypatch.setattr(vendor_governance, "atomic_write_json", _boom)
    with pytest.raises(OSError, match="simulated_disk_full"):
        vendor_governance.adjudicate_submission(
            tmp_path, "eng-multi", "sub-good", decision="admitted", reason="测试回滚",
            adjudicator="lead@buyer.local", adjudicator_role="fde_lead", reviewed_by="qa@buyer.local",
        )
    monkeypatch.setattr(vendor_governance, "atomic_write_json", orig_atomic)
    after_ev = ev_path.read_bytes() if ev_path.is_file() else None
    assert after_ev == before_ev

    # 6) DSH#3 直接篡改 submissions.json 把状态改为 admitted（事件链无对应 approved 事件）→ evaluate_vendor_gate 必标 corrupt
    sub_path = tmp_path / "fde" / "engagements" / "eng-multi" / "vendor-governance" / "submissions.json"
    sub_doc = json.loads(sub_path.read_text(encoding="utf-8"))
    for s in sub_doc["submissions"]:
        if s["submission_id"] == "sub-good":
            s["status"] = "admitted"
    sub_path.write_text(json.dumps(sub_doc, ensure_ascii=False), encoding="utf-8")
    tampered_gate = vendor_governance.evaluate_vendor_gate(tmp_path, "eng-multi")
    assert tampered_gate["status"] == "corrupt"
    assert tampered_gate["vendor_admitted"] is False
    assert "vendor_submission_tampered" in tampered_gate["blockers"]

    # 7) DSH#13 list_engagements 与 engagement_detail 在 vendor_gate_required=True 时门禁结论 100% 一致
    vendor_governance.save_operating_profile(
        tmp_path, "eng-hard", operating_mode="buyer_governance", compliance_profile="alcoa_plus",
        vendor_gate_required=True, actor="lead@buyer.local",
    )
    list_rows = fde_api.list_engagements(tmp_path)
    hard_row = next(r for r in list_rows if r["engagement_id"] == "eng-hard")
    hard_detail = fde_api.engagement_detail(tmp_path, "eng-hard")
    assert hard_row["delivery_gates"]["vendor_gate_required"] is True
    assert hard_row["delivery_gates"]["release_ready"] == hard_detail["delivery_gates"]["release_ready"] is False
    assert "vendor_admission_pending" in hard_row["delivery_gates"]["release_blockers"]

    # 8) DSH#12 HTTP 外部回执导入：支持 >1 MiB 合法回执（1.2 MiB），超过 3 MiB 信封返回 413
    with _running_console(tmp_path) as (host, port, app):
        root_hdr = {"X-Console-Token": app.get_token()}
        big_dq = json.loads(_make_zhclean_receipt(verdict="PASS", dry_run=False, red=0, yellow=0, cross_violations=0).decode("utf-8"))
        # 构造 ~1.15 MiB 合法回执（低于 2 MiB 回执上限，高于旧 1 MiB body 截断）
        big_dq["profile_summary"] = [{"column": f"c{i}", "category": "general", "null_rate": 0.0, "pad": "x" * 1000} for i in range(1100)]
        big_str = json.dumps(big_dq, ensure_ascii=False)
        assert 1_050_000 < len(big_str.encode("utf-8")) < external_receipts.MAX_RECEIPT_BYTES
        st_big, body_big = _http_json(
            host, port, "POST", "/api/fde/engagements/eng-hard/external-receipts",
            headers=root_hdr,
            body={"receipt_kind": "data_quality", "receipt_json": big_str},
        )
        assert st_big == 201 and body_big["receipt"]["verification_status"] == "verified"

        # 超 3 MiB 信封直接返回 413 payload_too_large（不静默截断）
        conn = http.client.HTTPConnection(host, port, timeout=10)
        huge_payload = b'{"receipt_kind":"data_quality","receipt_json":"' + (b"a" * (3 * 1024 * 1024 + 256)) + b'"}'
        conn.request(
            "POST",
            "/api/fde/engagements/eng-hard/external-receipts",
            body=huge_payload,
            headers={**root_hdr, "Content-Type": "application/json", "Content-Length": str(len(huge_payload))},
        )
        resp_413 = conn.getresponse()
        assert resp_413.status == 413
        conn.close()
