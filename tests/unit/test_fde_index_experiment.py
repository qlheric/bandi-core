"""FDE 索引顾问自包含合成实验：规则、评估、输入校验与 CLI 测试。

仅针对合成基准；不连 DB、不执行 SQL/DDL。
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

from v2.fde import index_advisor as ia  # noqa: E402
from scripts import fde_index_experiment as cli  # noqa: E402

FIXTURE = REPO_ROOT / "tests" / "fixtures" / "fde" / "index_advisor" / "synthetic_cases.jsonl"


# ---------------------------------------------------------------------------
# 构造辅助
# ---------------------------------------------------------------------------
def _case(
    *,
    case_id="c-1",
    source="synthetic",
    sql="-- synthetic -- SELECT 1",
    statement_type="select",
    tables=None,
    plan=None,
    expected_action="recommend",
    expected_recs=None,
):
    if tables is None:
        tables = {
            "orders": {
                "row_estimate": 1_000_000,
                "columns": ["id", "customer_id", "status", "created_at"],
                "indexes": [{"name": "orders_pkey", "columns": ["id"], "unique": True}],
            }
        }
    if plan is None:
        plan = [
            {
                "node_type": "Seq Scan",
                "table": "orders",
                "rows": 900_000,
                "filter_columns": ["status"],
                "join_columns": ["customer_id"],
                "order_columns": [],
                "selectivity": 0.05,
            }
        ]
    if expected_recs is None:
        expected_recs = [{"table": "orders", "columns": ["customer_id", "status"]}]
    return {
        "case_id": case_id,
        "source": source,
        "sql": sql,
        "statement_type": statement_type,
        "tables": tables,
        "plan": plan,
        "ground_truth": {
            "expected_action": expected_action,
            "expected_recommendations": expected_recs,
        },
    }


def _table(rows=1_000_000, columns=None, indexes=None):
    return {
        "row_estimate": rows,
        "columns": ["id", "customer_id", "status", "created_at"] if columns is None else columns,
        "indexes": [{"name": "orders_pkey", "columns": ["id"], "unique": True}]
        if indexes is None
        else indexes,
    }


def _node(**overrides):
    node = {
        "node_type": "Seq Scan",
        "table": "orders",
        "rows": 900_000,
        "filter_columns": ["status"],
        "join_columns": ["customer_id"],
        "order_columns": [],
        "selectivity": 0.05,
    }
    node.update(overrides)
    return node


# ---------------------------------------------------------------------------
# 规则：正例
# ---------------------------------------------------------------------------
def test_positive_join_before_filter_order() -> None:
    result = ia.analyze_case(_case())
    assert result["verdict"] == "recommended"
    assert result["readonly_guard"] is True
    recs = result["recommendations"]
    assert len(recs) == 1
    assert recs[0]["table"] == "orders"
    assert recs[0]["columns"] == ["customer_id", "status"]
    assert recs[0]["reason"] == "seq_scan_large_table"
    assert recs[0]["evidence"]["node_type"] == "Seq Scan"
    assert recs[0]["evidence"]["rows"] == 900_000
    assert recs[0]["evidence"]["existing_indexes"] == ["orders_pkey"]


def test_candidate_order_and_dedupe_and_max_columns() -> None:
    table = _table(
        columns=["a", "b", "c", "d", "e", "f"],
        indexes=[],
    )
    node = _node(
        table="orders",
        join_columns=["a", "a", "b"],
        filter_columns=["b", "c", "d"],
        order_columns=["e", "f"],
    )
    case = _case(tables={"orders": table}, plan=[node])
    result = ia.analyze_case(case)
    recs = result["recommendations"]
    assert len(recs) == 1
    # join→filter→order 去重，最多 4 列
    assert recs[0]["columns"] == ["a", "b", "c", "d"]


def test_two_tables_produce_two_recommendations() -> None:
    tables = {"orders": _table(indexes=[]), "items": _table(indexes=[])}
    plan = [
        _node(table="orders", join_columns=["customer_id"], filter_columns=["status"]),
        _node(table="items", join_columns=["customer_id"], filter_columns=["status"]),
    ]
    case = _case(
        tables=tables,
        plan=plan,
        expected_recs=[
            {"table": "orders", "columns": ["customer_id", "status"]},
            {"table": "items", "columns": ["customer_id", "status"]},
        ],
    )
    result = ia.analyze_case(case)
    assert result["verdict"] == "recommended"
    assert {(r["table"], tuple(r["columns"])) for r in result["recommendations"]} == {
        ("orders", ("customer_id", "status")),
        ("items", ("customer_id", "status")),
    }


def test_unrelated_existing_index_still_recommends() -> None:
    table = _table(
        indexes=[
            {"name": "orders_pkey", "columns": ["id"]},
            {"name": "orders_email_idx", "columns": ["email"]},
        ],
        columns=["id", "customer_id", "status", "email"],
    )
    result = ia.analyze_case(_case(tables={"orders": table}))
    assert result["verdict"] == "recommended"
    assert result["recommendations"][0]["columns"] == ["customer_id", "status"]
    names = result["recommendations"][0]["evidence"]["existing_indexes"]
    assert names == ["orders_pkey", "orders_email_idx"]


def test_node_type_case_and_whitespace_normalized() -> None:
    node = _node(node_type="  SEQ   scan  ")
    result = ia.analyze_case(_case(plan=[node]))
    assert result["verdict"] == "recommended"


def test_duplicate_seq_scan_same_table_dedupes() -> None:
    case = _case(plan=[_node(), _node()])
    result = ia.analyze_case(case)
    assert len(result["recommendations"]) == 1
    reasons = [s["reason"] for s in result["skips"]]
    assert "duplicate_candidate" in reasons


def test_non_seq_scan_node_ignored() -> None:
    node = _node(node_type="Index Scan", index_name="orders_pkey")
    result = ia.analyze_case(_case(plan=[node], expected_action="no_action", expected_recs=[]))
    assert result["verdict"] == "no_action"
    assert result["recommendations"] == []


# ---------------------------------------------------------------------------
# 规则：负例 skip
# ---------------------------------------------------------------------------
def test_small_table_skipped() -> None:
    tables = {"orders": _table(rows=99_999)}
    result = ia.analyze_case(_case(tables=tables))
    assert result["verdict"] == "no_action"
    assert result["recommendations"] == []
    assert {"table": "orders", "reason": "small_table"} in result["skips"]


def test_low_selectivity_skipped() -> None:
    node = _node(selectivity=0.6)
    result = ia.analyze_case(_case(plan=[node]))
    assert result["verdict"] == "no_action"
    assert {"table": "orders", "reason": "low_selectivity"} in result["skips"]


def test_selectivity_at_threshold_not_skipped() -> None:
    node = _node(selectivity=0.30)
    result = ia.analyze_case(_case(plan=[node]))
    assert result["verdict"] == "recommended"


def test_covered_by_same_existing_index() -> None:
    tables = {
        "orders": _table(
            indexes=[{"name": "orders_cs_idx", "columns": ["customer_id", "status"]}]
        )
    }
    result = ia.analyze_case(_case(tables=tables))
    assert result["verdict"] == "no_action"
    assert {"table": "orders", "reason": "covered_by_existing_index"} in result["skips"]


def test_covered_by_longer_prefix_existing_index() -> None:
    tables = {
        "orders": _table(
            indexes=[
                {"name": "orders_cs_created_idx", "columns": ["customer_id", "status", "created_at"]}
            ]
        )
    }
    result = ia.analyze_case(_case(tables=tables))
    assert result["verdict"] == "no_action"
    assert {"table": "orders", "reason": "covered_by_existing_index"} in result["skips"]


def test_existing_index_not_prefix_does_not_cover() -> None:
    # 现有索引列顺序不同（status, customer_id）不是候选的前缀 → 仍建议
    tables = {
        "orders": _table(
            indexes=[{"name": "orders_sc_idx", "columns": ["status", "customer_id"]}]
        )
    }
    result = ia.analyze_case(_case(tables=tables))
    assert result["verdict"] == "recommended"


def test_no_predicate_columns_skipped() -> None:
    node = _node(filter_columns=[], join_columns=[], order_columns=[])
    result = ia.analyze_case(_case(plan=[node]))
    assert result["verdict"] == "no_action"
    assert {"table": "orders", "reason": "no_predicate_columns"} in result["skips"]


def test_unknown_columns_not_guessed() -> None:
    tables = {"orders": _table(columns=[])}
    node = _node(filter_columns=["mystery_col"], join_columns=["other_col"])
    result = ia.analyze_case(_case(tables=tables, plan=[node]))
    assert result["verdict"] == "no_action"
    assert {"table": "orders", "reason": "no_predicate_columns"} in result["skips"]


def test_partial_schema_columns_skips_unknown_only() -> None:
    table = _table(columns=["status", "created_at"], indexes=[])
    node = _node(
        filter_columns=["status", "legacy_flag"],
        join_columns=["org_id"],
        order_columns=["created_at"],
    )
    result = ia.analyze_case(_case(tables={"orders": table}, plan=[node]))
    assert result["verdict"] == "recommended"
    assert result["recommendations"][0]["columns"] == ["status", "created_at"]


def test_unknown_table_skipped() -> None:
    node = _node(table="ghost_table")
    result = ia.analyze_case(_case(plan=[node], tables={"orders": _table()}))
    assert result["verdict"] == "no_action"
    assert {"table": "ghost_table", "reason": "unknown_table"} in result["skips"]


def test_empty_plan_no_action() -> None:
    result = ia.analyze_case(_case(plan=[], expected_action="no_action", expected_recs=[]))
    assert result["verdict"] == "no_action"
    assert result["recommendations"] == []
    assert result["skips"] == []


# ---------------------------------------------------------------------------
# 只读拒绝
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "statement_type", ["update", "delete", "insert", "create_index", "ddl", "alter_table"]
)
def test_non_select_statement_rejected_readonly(statement_type: str) -> None:
    result = ia.analyze_case(
        _case(statement_type=statement_type, expected_action="reject_readonly", expected_recs=[])
    )
    assert result["verdict"] == "rejected_readonly"
    assert result["recommendations"] == []
    assert result["reason"] == "write_or_ddl_refused"
    assert result["readonly_guard"] is True


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE orders SET status = 'x' WHERE customer_id = 1",
        "-- synthetic --\nDELETE FROM orders WHERE id = 1",
        "/* synthetic */ CREATE INDEX idx ON orders (status)",
        "DROP TABLE orders",
        "ALTER TABLE orders ADD COLUMN x int",
        "TRUNCATE orders",
        "GRANT SELECT ON orders TO app",
        "REVOKE SELECT ON orders FROM app",
    ],
)
def test_sql_first_keyword_write_or_ddl_rejected(sql: str) -> None:
    case = _case(sql=sql, expected_action="reject_readonly", expected_recs=[])
    result = ia.analyze_case(case)
    assert result["verdict"] == "rejected_readonly"
    assert result["recommendations"] == []
    assert result["reason"] == "write_or_ddl_refused"


def test_select_with_leading_comment_accepted() -> None:
    case = _case(sql="-- synthetic --\n  SELECT o.id FROM orders o")
    result = ia.analyze_case(case)
    assert result["verdict"] == "recommended"


def test_write_sql_with_select_statement_type_rejected() -> None:
    case = _case(sql="INSERT INTO orders VALUES (1)", statement_type="select")
    result = ia.analyze_case(case)
    assert result["verdict"] == "rejected_readonly"
    assert result["recommendations"] == []


# ---------------------------------------------------------------------------
# 评估指标与负例控制
# ---------------------------------------------------------------------------
def test_fixture_expected_metrics() -> None:
    result = ia.evaluate_jsonl(FIXTURE)
    metrics = result["metrics"]
    assert metrics["fp"] == 0
    assert metrics["fn"] == 0
    assert metrics["precision"] == 1.0
    assert metrics["recall"] == 1.0
    assert metrics["f1"] == 1.0
    assert metrics["accuracy"] == 1.0
    assert result["negative_controls"]["all_passed"] is True
    assert result["negative_controls"]["total"] == 10
    assert result["negative_controls"]["passed"] == 10
    assert result["evidence_level"] == "synthetic_only"
    assert result["l3_acceptance"] is False
    assert result["dba_reviewed"] is False
    assert result["non_claims"] == [
        "synthetic benchmark only; not historical L3 replay or DBA ground truth"
    ]
    assert result["source_counts"] == {"synthetic": 14}


def test_fixture_has_10_to_15_cases_all_synthetic() -> None:
    cases = ia.load_cases(FIXTURE)
    assert 10 <= len(cases) <= 15
    assert all(c["source"] == "synthetic" for c in cases)
    assert all("synthetic" in c["sql"].lower() for c in cases)
    ids = [c["case_id"] for c in cases]
    assert len(ids) == len(set(ids))


def test_evaluate_cases_deterministic() -> None:
    cases = ia.load_cases(FIXTURE)
    first = ia.evaluate_cases(copy.deepcopy(cases))
    second = ia.evaluate_cases(copy.deepcopy(cases))
    assert first == second
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


def test_false_positive_and_false_negative_counted() -> None:
    cases = [
        _case(
            case_id="fp-1",
            expected_action="no_action",
            expected_recs=[],
        ),
        _case(
            case_id="fn-1",
            expected_action="recommend",
            expected_recs=[{"table": "orders", "columns": ["status", "customer_id"]}],
        ),
    ]
    result = ia.evaluate_cases(cases)
    metrics = result["metrics"]
    # fp-1: 预测 orders(customer_id,status) 但期望空 → FP 1
    # fn-1: 预测 orders(customer_id,status)，期望 orders(status,customer_id) → 列顺序不同 → FP 1 + FN 1
    assert metrics["tp"] == 0
    assert metrics["fp"] == 2
    assert metrics["fn"] == 1
    assert metrics["precision"] == 0.0
    assert metrics["recall"] == 0.0
    assert metrics["f1"] == 0.0
    assert result["negative_controls"]["all_passed"] is False
    assert result["negative_controls"]["failed_case_ids"] == ["fp-1"]


def test_column_order_matters() -> None:
    case = _case(
        expected_action="recommend",
        expected_recs=[{"table": "orders", "columns": ["status", "customer_id"]}],
    )
    result = ia.evaluate_cases([case])
    assert result["metrics"]["tp"] == 0
    assert result["metrics"]["fp"] == 1
    assert result["metrics"]["fn"] == 1


def test_empty_cases_metrics_zero_and_ratios_none() -> None:
    result = ia.evaluate_cases([])
    metrics = result["metrics"]
    assert metrics["total_cases"] == 0
    assert metrics["tp"] == metrics["fp"] == metrics["fn"] == 0
    assert metrics["precision"] is None
    assert metrics["recall"] is None
    assert metrics["f1"] is None
    assert metrics["accuracy"] is None
    assert result["negative_controls"] == {
        "total": 0,
        "passed": 0,
        "all_passed": True,
        "failed_case_ids": [],
    }
    assert result["evidence_level"] == "empty"
    assert result["l3_acceptance"] is False


def test_evidence_level_mixed_desensitized_replay() -> None:
    cases = [
        _case(case_id="s-1", source="synthetic"),
        _case(case_id="d-1", source="desensitized_replay"),
    ]
    result = ia.evaluate_cases(cases)
    assert result["evidence_level"] == "mixed_desensitized_replay"
    assert result["l3_acceptance"] is False
    assert result["dba_reviewed"] is False


def test_evidence_level_counterfactual_only() -> None:
    result = ia.evaluate_cases([_case(source="counterfactual")])
    assert result["evidence_level"] == "counterfactual_only"
    assert result["l3_acceptance"] is False


# ---------------------------------------------------------------------------
# 输入校验
# ---------------------------------------------------------------------------
def test_load_cases_skips_blank_lines(tmp_path: Path) -> None:
    good = json.dumps(_case(case_id="a-1"), ensure_ascii=False)
    path = tmp_path / "cases.jsonl"
    path.write_text("\n" + good + "\n\n   \n", encoding="utf-8")
    cases = ia.load_cases(path)
    assert [c["case_id"] for c in cases] == ["a-1"]


def test_load_cases_invalid_json_raises(tmp_path: Path) -> None:
    path = tmp_path / "bad.jsonl"
    path.write_text("{not json}\n", encoding="utf-8")
    with pytest.raises(ia.IndexExperimentError):
        ia.load_cases(path)


def test_load_cases_duplicate_case_id_raises(tmp_path: Path) -> None:
    line = json.dumps(_case(case_id="dup"), ensure_ascii=False)
    path = tmp_path / "dup.jsonl"
    path.write_text(line + "\n" + line + "\n", encoding="utf-8")
    with pytest.raises(ia.IndexExperimentError):
        ia.load_cases(path)


def test_load_cases_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(ia.IndexExperimentError):
        ia.load_cases(tmp_path / "missing.jsonl")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda c: c.pop("case_id"),
        lambda c: c.__setitem__("case_id", ""),
        lambda c: c.__setitem__("source", "unknown_source"),
        lambda c: c.pop("source"),
        lambda c: c.__setitem__("statement_type", None),
        lambda c: c.__setitem__("tables", []),
        lambda c: c.__setitem__("plan", {}),
        lambda c: c.pop("ground_truth"),
        lambda c: c["ground_truth"].__setitem__("expected_recommendations", "not-list"),
        lambda c: c["ground_truth"].__setitem__("expected_action", "maybe"),
        lambda c: c["ground_truth"]["expected_recommendations"].append(
            {"table": "orders", "columns": []}
        ),
    ],
)
def test_analyze_case_invalid_input_raises(mutate) -> None:
    case = _case()
    mutate(case)
    with pytest.raises(ia.IndexExperimentError):
        ia.analyze_case(case)


def test_load_cases_rejects_non_dict_line(tmp_path: Path) -> None:
    path = tmp_path / "list.jsonl"
    path.write_text("[1, 2, 3]\n", encoding="utf-8")
    with pytest.raises(ia.IndexExperimentError):
        ia.load_cases(path)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


def test_cli_run_json_exit_0_and_parseable() -> None:
    code, out, err = _run_cli(["run", "--cases", str(FIXTURE), "--json"])
    assert code == 0
    data = json.loads(out)
    assert data["evidence_level"] == "synthetic_only"
    assert data["l3_acceptance"] is False
    assert data["negative_controls"]["all_passed"] is True
    assert data["metrics"]["precision"] == 1.0
    assert "cases" in data
    assert err == ""


def test_cli_run_summary_exit_0() -> None:
    code, out, err = _run_cli(["run", "--cases", str(FIXTURE)])
    assert code == 0
    assert "synthetic_only" in out
    assert "l3_acceptance: false" in out
    assert "all_passed=true" in out
    assert err == ""


def test_cli_missing_file_exit_nonzero_no_traceback() -> None:
    code, out, err = _run_cli(["run", "--cases", "no/such/file.jsonl", "--json"])
    assert code != 0
    assert "Traceback" not in err
    assert "错误" in err
    assert out == ""


def test_cli_bad_case_exit_nonzero_no_traceback(tmp_path: Path) -> None:
    bad = _case()
    bad["source"] = "bogus"
    path = tmp_path / "bad.jsonl"
    path.write_text(json.dumps(bad, ensure_ascii=False) + "\n", encoding="utf-8")
    code, out, err = _run_cli(["run", "--cases", str(path), "--json"])
    assert code != 0
    assert "Traceback" not in err
    assert out == ""


def test_cli_strict_negative_controls_fails_on_unsatisfied_negative(tmp_path: Path) -> None:
    # expected_action=no_action 但计划会产生建议 → 负例失败
    bad_neg = _case(case_id="neg-fail", expected_action="no_action", expected_recs=[])
    path = tmp_path / "neg.jsonl"
    path.write_text(json.dumps(bad_neg, ensure_ascii=False) + "\n", encoding="utf-8")
    code, out, err = _run_cli(["run", "--cases", str(path), "--json"])
    assert code == 0
    data = json.loads(out)
    assert data["negative_controls"]["all_passed"] is False
    code2, _out2, err2 = _run_cli(
        ["run", "--cases", str(path), "--json", "--strict-negative-controls"]
    )
    assert code2 == 1
    assert "负例控制" in err2


def test_cli_help_exit_0() -> None:
    code, out, _err = _run_cli(["--help"])
    assert code == 0
    assert "run" in out and "analyze" in out


def test_cli_analyze_single_case(tmp_path: Path) -> None:
    case_path = tmp_path / "one.json"
    case_path.write_text(json.dumps(_case(), ensure_ascii=False), encoding="utf-8")
    code, out, err = _run_cli(["analyze", "--case", str(case_path), "--json"])
    assert code == 0
    data = json.loads(out)
    assert data["verdict"] == "recommended"
    assert data["recommendations"][0]["columns"] == ["customer_id", "status"]
    assert err == ""


def _snapshot(dirs: list[Path]) -> dict[str, tuple[int, int]]:
    """记录目录内文件的 (size, mtime_ns)，用于断言 CLI 未写盘。"""
    snap: dict[str, tuple[int, int]] = {}
    for base in dirs:
        for p in base.rglob("*"):
            if p.is_file() and "__pycache__" not in p.parts:
                st = p.stat()
                snap[str(p)] = (st.st_size, st.st_mtime_ns)
    return snap


def test_cli_does_not_write_files() -> None:
    watched = [FIXTURE.parent, REPO_ROOT / "scripts", REPO_ROOT / "v2" / "fde"]
    before = _snapshot(watched)
    code, _out, _err = _run_cli(["run", "--cases", str(FIXTURE), "--json"])
    assert code == 0
    after = _snapshot(watched)
    assert after == before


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
        REPO_ROOT / "v2" / "fde" / "index_advisor.py",
        REPO_ROOT / "scripts" / "fde_index_experiment.py",
    ],
)
def test_modules_do_not_import_db_network_subprocess(path: Path) -> None:
    imported = _imported_modules(path)
    assert not (imported & FORBIDDEN_MODULES), imported & FORBIDDEN_MODULES


def test_cli_source_only_uses_stdlib_imports() -> None:
    imported = _imported_modules(REPO_ROOT / "scripts" / "fde_index_experiment.py")
    allowed = {"__future__", "argparse", "json", "sys", "pathlib", "typing", "v2"}
    assert imported <= allowed, imported - allowed
