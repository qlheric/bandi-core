"""FDE 索引顾问最小只读闭环：输入校验、聚合报告、持久化/存证、CLI 与静态约束测试。

仅本地合成/只读文件；不连 DB、不执行 SQL/DDL。
"""
from __future__ import annotations

import ast
import copy
import io
import json
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import index_review as ir  # noqa: E402
from v2.fde import models, store as fde_store  # noqa: E402
from scripts import fde_index_review as cli  # noqa: E402

FIXTURE = (
    REPO_ROOT
    / "tests"
    / "fixtures"
    / "fde"
    / "index_advisor"
    / "synthetic_review_input.json"
)


# ---------------------------------------------------------------------------
# 构造辅助
# ---------------------------------------------------------------------------
def _minimal_input() -> dict:
    return {
        "format_version": 1,
        "source": "synthetic",
        "engine": "postgresql",
        "tables": {
            "orders": {
                "row_estimate": 1_000_000,
                "columns": ["id", "customer_id", "status", "created_at"],
                "indexes": [{"name": "orders_pkey", "columns": ["id"], "unique": True}],
            }
        },
        "queries": [
            {
                "query_id": "q-1",
                "sql": "-- synthetic -- SELECT id FROM orders WHERE customer_id = 1 AND status = 'paid'",
                "statement_type": "select",
                "plan": [
                    {
                        "node_type": "Seq Scan",
                        "table": "orders",
                        "rows": 900_000,
                        "filter_columns": ["status"],
                        "join_columns": ["customer_id"],
                        "order_columns": [],
                        "selectivity": 0.05,
                    }
                ],
            }
        ],
    }


def _seed_engagement(tmp_path: Path) -> None:
    fde_store.save_engagement(
        tmp_path,
        models.Engagement(
            tenant_id="t",
            engagement_id="e1",
            customer="合成客户",
            title="索引审查试点",
            stage="design",
            data_level="L2",
        ),
    )


def _engagement_dir(tmp_path: Path, eid: str = "e1") -> Path:
    return fde_store.engagement_dir(tmp_path, eid)


def _snapshot(dirs: list[Path]) -> dict[str, tuple[int, int]]:
    """记录目录内文件的 (size, mtime_ns)，用于断言未写盘。"""
    snap: dict[str, tuple[int, int]] = {}
    for base in dirs:
        if not base.exists():
            continue
        for p in base.rglob("*"):
            if p.is_file() and "__pycache__" not in p.parts:
                st = p.stat()
                snap[str(p)] = (st.st_size, st.st_mtime_ns)
    return snap


# ---------------------------------------------------------------------------
# 输入加载 / 校验
# ---------------------------------------------------------------------------
def test_load_fixture_passes() -> None:
    data = ir.load_review_input(FIXTURE)
    assert data["format_version"] == 1
    assert data["source"] == "synthetic"
    assert isinstance(data["queries"], list) and 8 <= len(data["queries"]) <= 12


def test_fixture_all_synthetic_and_sql_marked() -> None:
    data = ir.load_review_input(FIXTURE)
    assert data["source"] == "synthetic"
    assert all("synthetic" in q["sql"].lower() for q in data["queries"])
    ids = [q["query_id"] for q in data["queries"]]
    assert len(ids) == len(set(ids))


def test_load_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(ir.IndexReviewError) as exc:
        ir.load_review_input(tmp_path / "missing.json")
    assert exc.value.code == "io_error"


def test_load_bad_json_raises(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text("{not json}", encoding="utf-8")
    with pytest.raises(ir.IndexReviewError) as exc:
        ir.load_review_input(path)
    assert exc.value.code == "invalid_json"


def test_load_non_object_raises(tmp_path: Path) -> None:
    path = tmp_path / "list.json"
    path.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(ir.IndexReviewError) as exc:
        ir.load_review_input(path)
    assert exc.value.code == "invalid_input"


@pytest.mark.parametrize("bad_version", [2, 0, "1", None, True])
def test_build_bad_format_version_raises(bad_version) -> None:
    data = _minimal_input()
    data["format_version"] = bad_version
    with pytest.raises(ir.IndexReviewError) as exc:
        ir.build_review(data)
    assert exc.value.code == "invalid_input"


@pytest.mark.parametrize("bad_source", ["unknown", "prod", "", None, 1])
def test_build_bad_source_raises(bad_source) -> None:
    data = _minimal_input()
    data["source"] = bad_source
    with pytest.raises(ir.IndexReviewError):
        ir.build_review(data)


@pytest.mark.parametrize("bad_queries", [[], "x", {"a": 1}, None])
def test_build_bad_queries_raises(bad_queries) -> None:
    data = _minimal_input()
    data["queries"] = bad_queries
    with pytest.raises(ir.IndexReviewError):
        ir.build_review(data)


def test_build_duplicate_query_id_raises() -> None:
    data = _minimal_input()
    data["queries"].append(copy.deepcopy(data["queries"][0]))
    with pytest.raises(ir.IndexReviewError) as exc:
        ir.build_review(data)
    assert "重复 query_id" in str(exc.value)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda q: q.pop("statement_type"),
        lambda q: q.__setitem__("statement_type", ""),
        lambda q: q.pop("plan"),
        lambda q: q.__setitem__("plan", {}),
        lambda q: q.__setitem__("sql", 123),
        lambda q: q.__setitem__("query_id", ""),
        lambda q: q.__setitem__("query_id", None),
    ],
)
def test_build_bad_query_field_raises(mutate) -> None:
    data = _minimal_input()
    mutate(data["queries"][0])
    with pytest.raises(ir.IndexReviewError):
        ir.build_review(data)


def test_build_non_object_query_raises() -> None:
    data = _minimal_input()
    data["queries"].append("not-a-dict")
    with pytest.raises(ir.IndexReviewError):
        ir.build_review(data)


@pytest.mark.parametrize(
    "bad_tables",
    [
        [],
        "x",
        None,
        {"": {"columns": []}},
        {"orders": []},
        {"orders": {"row_estimate": "big"}},
        {"orders": {"row_estimate": True}},
        {"orders": {"columns": "id"}},
        {"orders": {"indexes": {}}},
        {"orders": {"indexes": ["x"]}},
        {"orders": {"indexes": [{"columns": "id"}]}},
    ],
)
def test_build_bad_tables_raises(bad_tables) -> None:
    data = _minimal_input()
    data["tables"] = bad_tables
    with pytest.raises(ir.IndexReviewError):
        ir.build_review(data)


@pytest.mark.parametrize(
    "bad_node",
    [
        "x",
        {"node_type": 1},
        {"table": 1},
        {"filter_columns": "status"},
        {"join_columns": [1]},
        {"order_columns": "created_at"},
        {"rows": "many"},
        {"selectivity": "low"},
    ],
)
def test_build_bad_plan_node_raises(bad_node) -> None:
    data = _minimal_input()
    data["queries"][0]["plan"] = [bad_node]
    with pytest.raises(ir.IndexReviewError):
        ir.build_review(data)


def test_build_over_max_queries_raises() -> None:
    data = _minimal_input()
    base = data["queries"][0]
    data["queries"] = []
    for i in range(ir.MAX_REVIEW_QUERIES + 1):
        q = copy.deepcopy(base)
        q["query_id"] = f"q-{i:04d}"
        data["queries"].append(q)
    with pytest.raises(ir.IndexReviewError) as exc:
        ir.build_review(data)
    assert "超过上限" in str(exc.value)


def test_build_exactly_max_queries_accepted() -> None:
    data = _minimal_input()
    base = data["queries"][0]
    data["queries"] = []
    for i in range(ir.MAX_REVIEW_QUERIES):
        q = copy.deepcopy(base)
        q["query_id"] = f"q-{i:04d}"
        # 用空 plan 让每条都不产生建议，避免汇总过大
        q["plan"] = []
        data["queries"].append(q)
    report = ir.build_review(data)
    assert report["query_count"] == ir.MAX_REVIEW_QUERIES
    assert report["recommendation_count"] == 0


def test_missing_sql_defaults_to_empty_string() -> None:
    data = _minimal_input()
    data["queries"][0].pop("sql")
    report = ir.build_review(data)
    # sql 缺失按空串处理：首关键字为空 → 不是写操作，按 select 规则正常建议
    assert report["queries"][0]["verdict"] == "recommended"


def test_load_and_build_do_not_write_files() -> None:
    watched = [FIXTURE.parent, REPO_ROOT / "scripts", REPO_ROOT / "v2" / "fde"]
    before = _snapshot(watched)
    data = ir.load_review_input(FIXTURE)
    ir.build_review(data)
    after = _snapshot(watched)
    assert after == before


def test_input_sql_never_executed_and_not_echoed_in_report() -> None:
    data = ir.load_review_input(FIXTURE)
    report = ir.build_review(data)
    dumped = json.dumps(report, ensure_ascii=False).lower()
    # 输入 SQL 原文不进入报告；报告不含任何 DDL 文本或 SQL 语句
    assert "select " not in dumped
    assert "update " not in dumped
    assert "create index" not in dumped
    assert "drop " not in dumped
    assert "alter " not in dumped
    assert "insert " not in dumped
    assert "delete " not in dumped


# ---------------------------------------------------------------------------
# 聚合报告
# ---------------------------------------------------------------------------
def test_fixture_report_aggregates_expected() -> None:
    report = ir.build_review(ir.load_review_input(FIXTURE))
    assert report["format_version"] == 1
    assert report["source"] == "synthetic"
    assert report["evidence_level"] == "synthetic_only"
    assert report["l3_acceptance"] is False
    assert report["dba_reviewed"] is False
    assert report["no_database_connection"] is True
    assert report["database_connections"] == 0
    assert report["ddl_executed"] is False
    assert report["sql_executed"] is False
    assert report["not_a_dba_decision"] is True
    assert report["query_count"] == 12
    assert report["recommendation_count"] == 3

    recs = report["recommendations"]
    # 首次出现顺序：q-001 的 syn_orders → q-002 的 syn_order_items → q-004 的 syn_products
    assert [(r["table"], r["columns"]) for r in recs] == [
        ("syn_orders", ["customer_id", "status"]),
        ("syn_order_items", ["order_id", "product_id"]),
        ("syn_products", ["category", "created_at"]),
    ]

    orders = recs[0]
    assert orders["reason"] == "seq_scan_large_table"
    assert orders["evidence_query_ids"] == ["q-001", "q-003", "q-005"]
    assert orders["occurrences"] == 3
    # rows 口径：主 evidence 取最大（q-005 的 4900000）
    assert orders["evidence"]["rows"] == 4_900_000
    assert orders["evidence"]["node_type"] == "Seq Scan"
    assert orders["evidence"]["existing_indexes"] == [
        "syn_orders_pkey",
        "syn_orders_customer_idx",
    ]
    assert orders["draft_only"] is True
    assert orders["not_executed"] is True

    items = recs[1]
    assert items["occurrences"] == 1
    assert items["evidence_query_ids"] == ["q-002"]
    assert items["evidence"]["rows"] == 7_000_000

    products = recs[2]
    assert products["occurrences"] == 1
    assert products["evidence_query_ids"] == ["q-004"]
    assert products["evidence"]["rows"] == 1_900_000


def test_fixture_skips_and_rejected_readonly() -> None:
    report = ir.build_review(ir.load_review_input(FIXTURE))
    skip_pairs = [(s["query_id"], s["table"], s["reason"]) for s in report["skips"]]
    assert skip_pairs == [
        ("q-006", "syn_audit_log", "covered_by_existing_index"),
        ("q-007", "syn_sessions", "small_table"),
        ("q-008", "syn_tickets", "low_selectivity"),
        ("q-009", "syn_customers", "no_predicate_columns"),
        ("q-012", "syn_ghost_events", "unknown_table"),
    ]
    assert report["rejected_readonly"] == [
        {"query_id": "q-010", "reason": "write_or_ddl_refused"}
    ]
    # 只读拒绝的 query 不产生任何建议
    assert all(
        "q-010" not in r["evidence_query_ids"] for r in report["recommendations"]
    )


def test_fixture_query_summaries() -> None:
    report = ir.build_review(ir.load_review_input(FIXTURE))
    by_id = {q["query_id"]: q for q in report["queries"]}
    assert by_id["q-001"] == {
        "query_id": "q-001",
        "verdict": "recommended",
        "recommendation_count": 1,
        "skip_count": 0,
        "skip_reasons": [],
    }
    assert by_id["q-007"]["verdict"] == "no_action"
    assert by_id["q-007"]["skip_reasons"] == ["small_table"]
    assert by_id["q-010"]["verdict"] == "rejected_readonly"
    assert by_id["q-010"]["recommendation_count"] == 0
    assert by_id["q-010"]["reason"] == "write_or_ddl_refused"
    assert by_id["q-011"]["verdict"] == "no_action"
    assert by_id["q-011"]["skip_reasons"] == []
    assert by_id["q-012"]["skip_reasons"] == ["unknown_table"]


def test_rows_rule_max_and_none_is_smallest() -> None:
    data = _minimal_input()
    base_query = data["queries"][0]
    q2 = copy.deepcopy(base_query)
    q2["query_id"] = "q-2"
    q2["plan"][0]["rows"] = 5_000_000
    q3 = copy.deepcopy(base_query)
    q3["query_id"] = "q-3"
    q3["plan"][0]["rows"] = None
    data["queries"] = [base_query, q2, q3]
    report = ir.build_review(data)
    assert len(report["recommendations"]) == 1
    rec = report["recommendations"][0]
    assert rec["evidence_query_ids"] == ["q-1", "q-2", "q-3"]
    assert rec["occurrences"] == 3
    assert rec["evidence"]["rows"] == 5_000_000


def test_first_query_not_max_keeps_first_evidence() -> None:
    data = _minimal_input()
    base_query = data["queries"][0]
    data["queries"][0]["plan"][0]["rows"] = 900_000
    q2 = copy.deepcopy(base_query)
    q2["query_id"] = "q-2"
    q2["plan"][0]["rows"] = 100_000
    data["queries"] = [base_query, q2]
    report = ir.build_review(data)
    rec = report["recommendations"][0]
    # 先出现者 rows 更大 → 保留首个
    assert rec["evidence"]["rows"] == 900_000
    assert rec["evidence_query_ids"] == ["q-1", "q-2"]


def test_same_index_evidence_query_ids_dedupe_preserve_order() -> None:
    data = _minimal_input()
    q_dup = copy.deepcopy(data["queries"][0])
    q_dup["query_id"] = "q-dup"
    # 同 query 两个同样的 Seq Scan 节点：analyze_case 内部已去重，只有一条建议
    q_dup["plan"].append(copy.deepcopy(q_dup["plan"][0]))
    data["queries"] = [data["queries"][0], q_dup]
    report = ir.build_review(data)
    rec = report["recommendations"][0]
    assert rec["evidence_query_ids"] == ["q-1", "q-dup"]
    assert rec["occurrences"] == 2


def test_column_order_creates_separate_recommendations() -> None:
    data = _minimal_input()
    q2 = copy.deepcopy(data["queries"][0])
    q2["query_id"] = "q-2"
    q2["plan"][0]["join_columns"] = ["status"]
    q2["plan"][0]["filter_columns"] = ["customer_id"]
    data["queries"].append(q2)
    report = ir.build_review(data)
    assert [(r["table"], r["columns"]) for r in report["recommendations"]] == [
        ("orders", ["customer_id", "status"]),
        ("orders", ["status", "customer_id"]),
    ]
    assert report["recommendation_count"] == 2


def test_deterministic_review_id_and_change_sensitivity() -> None:
    data = ir.load_review_input(FIXTURE)
    first = ir.build_review(copy.deepcopy(data))
    second = ir.build_review(copy.deepcopy(data))
    assert first == second
    assert first["review_id"] == second["review_id"]
    assert len(first["input_sha256"]) == 64
    assert first["review_id"] == "ir_" + first["input_sha256"][:16]

    modified = copy.deepcopy(data)
    modified["queries"][0]["plan"][0]["rows"] = 123
    third = ir.build_review(modified)
    assert third["review_id"] != first["review_id"]
    assert third["input_sha256"] != first["input_sha256"]


def test_input_key_order_does_not_change_review_id() -> None:
    data = _minimal_input()
    reordered = {k: data[k] for k in reversed(list(data.keys()))}
    assert ir.build_review(data)["review_id"] == ir.build_review(reordered)["review_id"]


@pytest.mark.parametrize(
    "source, expected_level",
    [
        ("synthetic", "synthetic_only"),
        ("desensitized_replay", "contains_desensitized_replay_not_dba_reviewed"),
        ("counterfactual", "counterfactual_only"),
    ],
)
def test_evidence_level_variants_never_claim_l3(source: str, expected_level: str) -> None:
    data = _minimal_input()
    data["source"] = source
    report = ir.build_review(data)
    assert report["source"] == source
    assert report["evidence_level"] == expected_level
    assert report["evidence_level"] != "l3"
    assert report["l3_acceptance"] is False
    assert report["dba_reviewed"] is False
    assert report["not_a_dba_decision"] is True


def test_zero_recommendations_report() -> None:
    data = _minimal_input()
    data["queries"][0]["plan"] = []
    report = ir.build_review(data)
    assert report["recommendation_count"] == 0
    assert report["recommendations"] == []
    assert report["queries"][0]["verdict"] == "no_action"


# ---------------------------------------------------------------------------
# 持久化 + Evidence 存证
# ---------------------------------------------------------------------------
def _fixture_report() -> dict:
    return ir.build_review(ir.load_review_input(FIXTURE))


def test_save_review_writes_report_without_evidence(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    report = _fixture_report()
    saved = ir.save_review(tmp_path, "e1", report)
    assert saved["saved"] is True
    assert saved["review_id"] == report["review_id"]
    assert saved["input_sha256"] == report["input_sha256"]
    assert saved["evidence_id"] == ""

    report_path = Path(saved["report_path"])
    assert report_path == _engagement_dir(tmp_path) / "index-reviews" / f"{report['review_id']}.json"
    assert report_path.exists()
    on_disk = json.loads(report_path.read_text(encoding="utf-8"))
    assert on_disk == report
    import hashlib

    assert hashlib.sha256(report_path.read_bytes()).hexdigest() == saved["report_sha256"]
    # 无 ac_ids 不创建 Evidence、不建 evidence 目录
    assert not (_engagement_dir(tmp_path) / "evidence").exists()
    # 无临时文件残留
    assert not list(report_path.parent.glob("*.tmp"))


def test_save_review_with_ac_creates_internal_evidence(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    # 先放一个既有 ARD 和既有 Evidence，确认 save_review 不动它们
    fde_store.save_ard(
        tmp_path,
        models.ARD(
            engagement_id="e1",
            version=1,
            problem="p",
            scope="s",
            non_goals=(),
            acceptance=(models.AcceptanceCriterion("AC-1", "s", "v"),),
            status="locked",
        ),
    )
    fde_store.save_evidence(
        tmp_path,
        models.Evidence(
            evidence_id="ev-existing",
            engagement_id="e1",
            ac_ids=("AC-1",),
            kind="eval",
            ref="eval/1.json",
        ),
    )
    ard_before = (_engagement_dir(tmp_path) / "ard-v1.json").read_bytes()
    existing_ev_before = (_engagement_dir(tmp_path) / "evidence" / "ev-existing.json").read_bytes()

    report = _fixture_report()
    saved = ir.save_review(
        tmp_path, "e1", report, ac_ids=["AC-2", "AC-1", "AC-2"]
    )
    evidence_id = saved["evidence_id"]
    assert evidence_id == f"ev_{report['review_id']}"

    evidence = fde_store.load_evidence(tmp_path, "e1", evidence_id)
    assert evidence.kind == "index_review"
    assert evidence.ref == f"index-reviews/{report['review_id']}.json"
    assert evidence.sha256 == saved["report_sha256"]
    assert evidence.ac_ids == ("AC-2", "AC-1")  # 去重保序
    assert evidence.visibility == "internal"
    assert evidence.client_visible is False
    assert evidence.invalidated_by == ""

    # 既有文件未被改动
    assert (_engagement_dir(tmp_path) / "ard-v1.json").read_bytes() == ard_before
    assert (
        _engagement_dir(tmp_path) / "evidence" / "ev-existing.json"
    ).read_bytes() == existing_ev_before


def test_save_review_explicit_now_used(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    report = _fixture_report()
    saved = ir.save_review(
        tmp_path, "e1", report, ac_ids=["AC-1"], now="2026-12-17T00:00:00+00:00"
    )
    evidence = fde_store.load_evidence(tmp_path, "e1", saved["evidence_id"])
    assert evidence.created_at == "2026-12-17T00:00:00+00:00"


def test_save_review_idempotent_same_content(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    report = _fixture_report()
    first = ir.save_review(
        tmp_path, "e1", report, ac_ids=["AC-1"], now="2026-12-17T00:00:00+00:00"
    )
    second = ir.save_review(
        tmp_path, "e1", report, ac_ids=["AC-1"], now="2026-12-17T00:00:00+00:00"
    )
    assert first == second
    evidence_files = list((_engagement_dir(tmp_path) / "evidence").glob("*.json"))
    assert len(evidence_files) == 1


def test_save_review_conflicting_evidence_not_overwritten(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    report = _fixture_report()
    ir.save_review(tmp_path, "e1", report, ac_ids=["AC-1"], now="2026-12-17T00:00:00+00:00")
    with pytest.raises(ir.IndexReviewError) as exc:
        ir.save_review(tmp_path, "e1", report, ac_ids=["AC-9"], now="2026-12-17T00:00:00+00:00")
    assert exc.value.code == "evidence_conflict"
    evidence = fde_store.load_evidence(tmp_path, "e1", f"ev_{report['review_id']}")
    assert evidence.ac_ids == ("AC-1",)


def test_save_review_does_not_overwrite_other_review_id(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    data = ir.load_review_input(FIXTURE)
    report_a = ir.build_review(data)
    saved_a = ir.save_review(tmp_path, "e1", report_a)
    modified = copy.deepcopy(data)
    modified["queries"][0]["plan"][0]["rows"] = 123
    report_b = ir.build_review(modified)
    assert report_b["review_id"] != report_a["review_id"]
    saved_b = ir.save_review(tmp_path, "e1", report_b)
    path_a = Path(saved_a["report_path"])
    path_b = Path(saved_b["report_path"])
    assert path_a.exists() and path_b.exists()
    assert json.loads(path_a.read_text(encoding="utf-8")) == report_a


def test_save_review_unknown_engagement_not_found_no_dir(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    report = _fixture_report()
    with pytest.raises(ir.IndexReviewError) as exc:
        ir.save_review(tmp_path, "ghost", report)
    assert exc.value.code == "not_found"
    assert not (tmp_path / "fde" / "engagements" / "ghost").exists()
    assert not (tmp_path / "fde" / "engagements" / "ghost" / "index-reviews").exists()


@pytest.mark.parametrize("bad_eid", ["", "  ", "../evil", "a/b", "a\\b", None, 1])
def test_save_review_bad_engagement_id_rejected(tmp_path: Path, bad_eid) -> None:
    _seed_engagement(tmp_path)
    report = _fixture_report()
    with pytest.raises(ir.IndexReviewError) as exc:
        ir.save_review(tmp_path, bad_eid, report)
    assert exc.value.code == "invalid_engagement_id"


@pytest.mark.parametrize(
    "bad_ac_ids",
    [
        "AC-1",
        b"AC-1",
        [""],
        ["AC-1", "  "],
        [123],
        ["AC-1", None],
        123,
    ],
)
def test_save_review_bad_ac_ids_rejected(tmp_path: Path, bad_ac_ids) -> None:
    _seed_engagement(tmp_path)
    report = _fixture_report()
    with pytest.raises(ir.IndexReviewError) as exc:
        ir.save_review(tmp_path, "e1", report, ac_ids=bad_ac_ids)
    assert exc.value.code == "invalid_ac_ids"
    # 坏 ac_ids 拒绝时不创建 Evidence，也不应写报告文件（校验先于落盘）
    assert not (_engagement_dir(tmp_path) / "index-reviews").exists()
    assert not (_engagement_dir(tmp_path) / "evidence").exists()


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r.pop("review_id"),
        lambda r: r.__setitem__("review_id", "bad-id"),
        lambda r: r.pop("input_sha256"),
        lambda r: r.__setitem__("input_sha256", "zz"),
        lambda r: r.__setitem__("review_id", "ir_0000000000000000"),
    ],
)
def test_save_review_bad_report_rejected(tmp_path: Path, mutate) -> None:
    _seed_engagement(tmp_path)
    report = _fixture_report()
    mutate(report)
    with pytest.raises(ir.IndexReviewError) as exc:
        ir.save_review(tmp_path, "e1", report)
    assert exc.value.code == "invalid_report"


def test_save_review_does_not_publish_or_touch_packet_or_audit(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    report = _fixture_report()
    ir.save_review(tmp_path, "e1", report, ac_ids=["AC-1"])
    eng = _engagement_dir(tmp_path)
    assert not (eng / "go-live-packet.json").exists()
    assert not (eng / "ard-v1.json").exists()
    # 只有 index-reviews 报告与 internal evidence 两个产物；无 audit 目录
    assert not (tmp_path / "fde" / "portal").exists()
    files = sorted(str(p.relative_to(eng)).replace("\\", "/") for p in eng.rglob("*") if p.is_file())
    assert files == [
        "engagement.json",
        f"evidence/ev_{report['review_id']}.json",
        f"index-reviews/{report['review_id']}.json",
    ]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


def test_cli_review_json_exit_0_and_parseable() -> None:
    code, out, err = _run_cli(["review", "--input", str(FIXTURE), "--json"])
    assert code == 0
    data = json.loads(out)
    assert data["evidence_level"] == "synthetic_only"
    assert data["l3_acceptance"] is False
    assert data["dba_reviewed"] is False
    assert data["ddl_executed"] is False
    assert data["sql_executed"] is False
    assert data["database_connections"] == 0
    assert data["not_a_dba_decision"] is True
    assert data["recommendation_count"] > 0
    assert err == ""


def test_cli_review_summary_exit_0() -> None:
    code, out, err = _run_cli(["review", "--input", str(FIXTURE)])
    assert code == 0
    assert "synthetic_only" in out
    assert "l3_acceptance: false" in out
    assert "recommendation_count: 3" in out
    assert "skip_count: 5" in out
    assert "rejected_readonly_count: 1" in out
    assert "saved: false" in out
    # 摘要不打印 SQL 原文
    assert "SELECT" not in out
    assert "UPDATE" not in out
    assert err == ""


def test_cli_review_does_not_write_when_no_data_dir() -> None:
    watched = [FIXTURE.parent, REPO_ROOT / "scripts", REPO_ROOT / "v2" / "fde"]
    before = _snapshot(watched)
    code, _out, _err = _run_cli(["review", "--input", str(FIXTURE), "--json"])
    assert code == 0
    assert _snapshot(watched) == before


def test_cli_review_save_with_ac(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    code, out, err = _run_cli(
        [
            "review",
            "--input",
            str(FIXTURE),
            "--data-dir",
            str(tmp_path),
            "--engagement",
            "e1",
            "--ac",
            "AC-1",
            "--ac",
            "AC-2",
            "--json",
        ]
    )
    assert code == 0
    assert err == ""
    payload = json.loads(out)
    assert payload["save"]["saved"] is True
    assert payload["save"]["evidence_id"].startswith("ev_ir_")
    assert payload["report"]["evidence_level"] == "synthetic_only"
    evidence = fde_store.load_evidence(tmp_path, "e1", payload["save"]["evidence_id"])
    assert evidence.ac_ids == ("AC-1", "AC-2")
    assert evidence.visibility == "internal"
    assert evidence.kind == "index_review"


def test_cli_review_save_without_ac_summary(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    code, out, err = _run_cli(
        [
            "review",
            "--input",
            str(FIXTURE),
            "--data-dir",
            str(tmp_path),
            "--engagement",
            "e1",
        ]
    )
    assert code == 0
    assert "saved: true" in out
    assert "(未存证)" in out
    assert err == ""
    assert not (_engagement_dir(tmp_path) / "evidence").exists()


def test_cli_data_dir_without_engagement_exit_nonzero_no_traceback(tmp_path: Path) -> None:
    code, out, err = _run_cli(
        ["review", "--input", str(FIXTURE), "--data-dir", str(tmp_path), "--json"]
    )
    assert code != 0
    assert "Traceback" not in err
    assert "错误" in err
    assert out == ""


def test_cli_engagement_without_data_dir_exit_nonzero() -> None:
    code, out, err = _run_cli(
        ["review", "--input", str(FIXTURE), "--engagement", "e1", "--json"]
    )
    assert code != 0
    assert "Traceback" not in err
    assert out == ""


def test_cli_ac_without_data_dir_exit_nonzero() -> None:
    code, out, err = _run_cli(
        ["review", "--input", str(FIXTURE), "--ac", "AC-1", "--json"]
    )
    assert code != 0
    assert "Traceback" not in err
    assert out == ""


def test_cli_missing_input_exit_nonzero_no_traceback() -> None:
    code, out, err = _run_cli(["review", "--input", "no/such/file.json", "--json"])
    assert code != 0
    assert "Traceback" not in err
    assert "错误" in err
    assert out == ""


def test_cli_bad_input_exit_nonzero_no_traceback(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    data = _minimal_input()
    data["source"] = "bogus"
    bad.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    code, out, err = _run_cli(["review", "--input", str(bad), "--json"])
    assert code != 0
    assert "Traceback" not in err
    assert "错误" in err
    assert out == ""


def test_cli_bad_json_exit_nonzero_no_traceback(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{oops", encoding="utf-8")
    code, out, err = _run_cli(["review", "--input", str(bad), "--json"])
    assert code != 0
    assert "Traceback" not in err
    assert out == ""


def test_cli_unknown_engagement_exit_nonzero_no_traceback(tmp_path: Path) -> None:
    _seed_engagement(tmp_path)
    code, out, err = _run_cli(
        [
            "review",
            "--input",
            str(FIXTURE),
            "--data-dir",
            str(tmp_path),
            "--engagement",
            "ghost",
            "--json",
        ]
    )
    assert code != 0
    assert "Traceback" not in err
    assert "not_found" in err
    assert out == ""
    assert not (tmp_path / "fde" / "engagements" / "ghost").exists()


def test_cli_help_exit_0_and_explains_readonly() -> None:
    code, out, _err = _run_cli(["--help"])
    assert code == 0
    assert "review" in out
    assert "只读" in out
    assert "DDL" in out
    assert "合成" in out
    code2, out2, _err2 = _run_cli(["review", "--help"])
    assert code2 == 0
    assert "--input" in out2
    assert "--data-dir" in out2
    assert "--engagement" in out2
    assert "--ac" in out2
    assert "DDL" in out2


# ---------------------------------------------------------------------------
# 静态断言：纯标准库、无 DB/网络/子进程
# ---------------------------------------------------------------------------
FORBIDDEN_MODULES = {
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
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


@pytest.mark.parametrize(
    "path",
    [
        REPO_ROOT / "v2" / "fde" / "index_review.py",
        REPO_ROOT / "scripts" / "fde_index_review.py",
    ],
)
def test_modules_do_not_import_db_network_subprocess(path: Path) -> None:
    imported = _imported_modules(path)
    assert not (imported & FORBIDDEN_MODULES), imported & FORBIDDEN_MODULES


def test_index_review_only_uses_allowed_imports() -> None:
    imported = _imported_modules(REPO_ROOT / "v2" / "fde" / "index_review.py")
    allowed = {
        "__future__",
        "hashlib",
        "json",
        "pathlib",
        "typing",
        # 相对导入 (from . import ...)
        "index_advisor",
        "store",
        "models",
    }
    assert imported <= allowed, imported - allowed


def test_cli_source_only_uses_allowed_imports() -> None:
    imported = _imported_modules(REPO_ROOT / "scripts" / "fde_index_review.py")
    allowed = {"__future__", "argparse", "json", "sys", "pathlib", "typing", "v2"}
    assert imported <= allowed, imported - allowed


def test_module_exports_public_api() -> None:
    assert set(ir.__all__) == {
        "IndexReviewError",
        "load_review_input",
        "build_review",
        "save_review",
    }
    assert issubclass(ir.IndexReviewError, ValueError)
