"""TASK-111：本地模拟 PostgreSQL 业务库 + 真实 EXPLAIN 驱动的 synthetic 回放基准测试。

默认单测不依赖 PostgreSQL、不启动任何服务、不联网、不连接任何数据库：
只测纯函数（schema/workload/ground truth/plan 归一化/tables 映射/摘要）、CLI 帮助与
错误输入（错误端口/缺失二进制/非法 batch），以及生成的 bundle 能被现有
``v2.fde.index_review`` 入口读取。
"""
from __future__ import annotations

import ast
import io
import json
import re
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import index_advisor as ia  # noqa: E402
from v2.fde import index_review as ir  # noqa: E402
from scripts import fde_sim_pg as cli  # noqa: E402


# ---------------------------------------------------------------------------
# 构造辅助
# ---------------------------------------------------------------------------
def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


def _spec(query_id: str) -> dict:
    for spec in cli.WORKLOAD:
        if spec["query_id"] == query_id:
            return spec
    raise AssertionError(f"WORKLOAD 缺少 {query_id}")


def _fake_seq_scan_explain(table: str, plan_rows: int = 24600) -> list:
    """仿真实 EXPLAIN (FORMAT JSON) 结构：Sort 无 Relation Name，子节点 Seq Scan 有。"""
    return [
        {
            "Plan": {
                "Node Type": "Sort",
                "Plan Rows": plan_rows,
                "Sort Key": ["created_at"],
                "Plans": [
                    {
                        "Node Type": "Seq Scan",
                        "Relation Name": table,
                        "Plan Rows": plan_rows,
                        "Filter": "(status = 'paid'::text)",
                    }
                ],
            },
            "Planning Time": 0.12,
            "Execution Time": 4.5,
        }
    ]


def _catalog_rows() -> list[dict]:
    """仿 catalog 结构化查询输出（orders/products 两张表足够验证映射形状）。"""
    return [
        {
            "table_name": "orders",
            "reltuples": 300000.0,
            "columns": ["id", "customer_id", "status", "channel", "created_at", "total_cents"],
            "indexes": [
                {"name": "orders_customer_id_idx", "columns": ["customer_id"], "unique": False},
                {"name": "orders_pkey", "columns": ["id"], "unique": True},
            ],
        },
        {
            "table_name": "products",
            "reltuples": 29999.6,
            "columns": ["id", "category_id", "price_cents", "active"],
            "indexes": [{"name": "products_pkey", "columns": ["id"], "unique": True}],
        },
    ]


def _write_bundle(base: Path, tables: dict, records: list[dict]) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    (base / "meta.json").write_text(
        json.dumps(cli.SIM_META, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (base / "tables.json").write_text(
        json.dumps(tables, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    (base / "queries.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records),
        encoding="utf-8",
    )
    return base


# ---------------------------------------------------------------------------
# 常量与边界
# ---------------------------------------------------------------------------
def test_defaults_match_contract() -> None:
    assert cli.DEFAULT_PORT == 55433
    assert cli.FORBIDDEN_PORTS == frozenset({5432, 55432})
    assert cli.DEFAULT_CLUSTER_DIR == REPO_ROOT / "var" / "fde-sim-pg"
    assert cli.DEFAULT_OUT_ROOT == REPO_ROOT / "var" / "fde-sim"
    assert cli.SIM_DB_NAME == "bandi_sim"
    assert cli.SIM_META == {
        "format_version": 1,
        "source": "synthetic",
        "engine": "postgresql",
    }
    assert cli.SIM_META["source"] != "desensitized_replay"
    assert set(cli.REQUIRED_PG_TOOLS) == {"initdb", "pg_ctl", "psql", "postgres"}
    assert "18.1.0" in str(cli.DEFAULT_PG_BIN)
    assert str(cli.DEFAULT_PG_BIN).lower().endswith("bin")


@pytest.mark.parametrize("port", [5432, 55432])
def test_validate_port_rejects_existing_instance_ports(port: int) -> None:
    with pytest.raises(cli.SimPgError) as exc:
        cli.validate_port(port)
    msg = str(exc.value)
    assert str(port) in msg
    assert "禁止" in msg


@pytest.mark.parametrize("port", [0, -1, 65536, 70000, True, False, "55433", None, 55433.0])
def test_validate_port_rejects_out_of_range_or_non_int(port) -> None:
    with pytest.raises(cli.SimPgError):
        cli.validate_port(port)


@pytest.mark.parametrize("port", [55433, 55434, 15433])
def test_validate_port_accepts_independent_ports(port: int) -> None:
    assert cli.validate_port(port) == port


@pytest.mark.parametrize("batch", ["", " ", "../evil", "a/b", "a\\b", ".hidden", "a" * 65, "x\ny"])
def test_validate_batch_rejects_unsafe_names(batch: str) -> None:
    with pytest.raises(cli.SimPgError):
        cli.validate_batch(batch)


@pytest.mark.parametrize("batch", ["sim-001", "sim-002", "run.2026_12", "A1"])
def test_validate_batch_accepts_safe_names(batch: str) -> None:
    assert cli.validate_batch(batch) == batch


# ---------------------------------------------------------------------------
# 表 schema / 数据量元数据完整性
# ---------------------------------------------------------------------------
def test_table_specs_cover_required_tables_and_columns() -> None:
    assert set(cli.TABLE_SPECS) == {
        "customers",
        "orders",
        "order_items",
        "payments",
        "products",
        "regions",
    }
    assert cli.TABLE_SPECS["customers"]["columns"] == [
        "id",
        "region_id",
        "status",
        "email_local",
        "created_at",
    ]
    assert cli.TABLE_SPECS["orders"]["columns"] == [
        "id",
        "customer_id",
        "status",
        "channel",
        "created_at",
        "total_cents",
    ]
    assert cli.TABLE_SPECS["order_items"]["columns"] == [
        "id",
        "order_id",
        "product_id",
        "quantity",
        "unit_price_cents",
    ]
    assert cli.TABLE_SPECS["payments"]["columns"] == [
        "id",
        "order_id",
        "status",
        "method",
        "paid_at",
        "amount_cents",
    ]
    assert cli.TABLE_SPECS["products"]["columns"] == [
        "id",
        "category_id",
        "price_cents",
        "active",
    ]
    assert cli.TABLE_SPECS["regions"]["columns"] == ["id", "code", "name"]


def test_table_specs_indexes_match_contract() -> None:
    orders_idx = cli.TABLE_SPECS["orders"]["declared_indexes"]
    assert {"name": "orders_customer_id_idx", "columns": ["customer_id"], "unique": False} in orders_idx
    items_idx = cli.TABLE_SPECS["order_items"]["declared_indexes"]
    assert {
        "name": "order_items_order_id_idx",
        "columns": ["order_id"],
        "unique": False,
    } in items_idx
    # customers / payments 不应有 region_id/status/paid_at 等二级索引
    assert cli.TABLE_SPECS["customers"]["declared_indexes"] == []
    assert cli.TABLE_SPECS["payments"]["declared_indexes"] == []
    assert cli.TABLE_SPECS["products"]["declared_indexes"] == []
    assert cli.TABLE_SPECS["regions"]["declared_indexes"] == []


def test_load_counts_meet_required_scale() -> None:
    counts = cli.LOAD_COUNTS
    assert counts["customers"] >= 120_000
    assert counts["orders"] >= 300_000
    assert counts["order_items"] >= 600_000
    assert counts["payments"] >= 200_000
    assert 30_000 <= counts["products"] < 100_000
    assert 1 <= counts["regions"] <= 30
    for table, spec in cli.TABLE_SPECS.items():
        assert counts[table] >= spec.get("min_rows", 1)
        if "max_rows" in spec:
            assert counts[table] <= spec["max_rows"]


def test_schema_sql_contains_required_tables_pks_and_indexes() -> None:
    sql = cli.build_schema_sql()
    for table in ("customers", "orders", "order_items", "payments", "products", "regions"):
        assert f"CREATE TABLE {table}" in sql
    assert "PRIMARY KEY" in sql
    assert "CREATE INDEX orders_customer_id_idx ON orders (customer_id);" in sql
    assert "CREATE INDEX order_items_order_id_idx ON order_items (order_id);" in sql
    # 只建合同要求的二级索引：不得在 customers/payments 上建索引
    index_names = re.findall(r"CREATE INDEX (\w+)", sql)
    assert index_names == ["orders_customer_id_idx", "order_items_order_id_idx"]


def test_load_sql_is_synthetic_and_has_no_real_pii_or_writes() -> None:
    sql = cli.build_load_sql()
    assert "@example.invalid" in sql
    assert "'user-' || g || '@example.invalid'" in sql
    assert "ANALYZE" in sql
    for table, count in cli.LOAD_COUNTS.items():
        assert f"generate_series(1, {count})" in sql, table
    # 灌数脚本只 INSERT/ANALYZE，不含 UPDATE/DELETE/TRUNCATE/DROP
    upper = sql.upper()
    for banned in ("UPDATE ", "DELETE ", "TRUNCATE ", "DROP "):
        assert banned not in upper
    # 不出现常见真实邮箱域
    for banned_domain in ("@gmail.com", "@qq.com", "@163.com", "@outlook.com"):
        assert banned_domain not in sql.lower()


def test_schema_and_load_sql_are_ascii() -> None:
    # psql 从 stdin 读 UTF-8；SQL 保持纯 ASCII 避免控制台编码干扰
    cli.build_schema_sql().encode("ascii")
    cli.build_load_sql().encode("ascii")


# ---------------------------------------------------------------------------
# 合成 workload：≥9 条，覆盖阳性 + 阴性 + 写/DDL 拒绝
# ---------------------------------------------------------------------------
def test_workload_has_at_least_nine_unique_stable_ids() -> None:
    assert len(cli.WORKLOAD) >= 9
    ids = [spec["query_id"] for spec in cli.WORKLOAD]
    assert len(ids) == len(set(ids))
    assert all(re.match(r"^q-\d{2}-[a-z0-9-]+$", qid) for qid in ids)


def test_workload_covers_positive_negative_and_refusals() -> None:
    actions = {spec["expected_action"] for spec in cli.WORKLOAD}
    assert {"recommend", "no_action", "reject_readonly"} <= actions
    categories = {spec["category"] for spec in cli.WORKLOAD}
    assert {
        "seq_scan_recommend",
        "covered_index_negative",
        "small_table_negative",
        "low_selectivity_negative",
        "write_refused",
    } <= categories
    recommend_tables = [
        spec["table"] for spec in cli.WORKLOAD if spec["expected_action"] == "recommend"
    ]
    assert {"orders", "payments", "customers"} <= set(recommend_tables)


def test_workload_specific_queries_and_expected_actions() -> None:
    q01 = _spec("q-01-orders-status-created-at")
    assert q01["expected_action"] == "recommend"
    assert q01["table"] == "orders"
    assert "status = 'paid'" in q01["sql"]
    assert "ORDER BY created_at" in q01["sql"]

    q02 = _spec("q-02-payments-status-paid-at")
    assert q02["expected_action"] == "recommend"
    assert q02["table"] == "payments"
    assert "status = 'failed'" in q02["sql"]
    assert "paid_at >=" in q02["sql"]

    q03 = _spec("q-03-customers-region-status")
    assert q03["expected_action"] == "recommend"
    assert q03["table"] == "customers"
    assert "region_id = 7" in q03["sql"]
    assert "status = 'active'" in q03["sql"]

    q04 = _spec("q-04-orders-customer-id")
    assert q04["expected_action"] == "no_action"
    assert q04["table"] == "orders"
    assert "customer_id = 12345" in q04["sql"]

    q05 = _spec("q-05-order-items-order-id")
    assert q05["expected_action"] == "no_action"
    assert q05["table"] == "order_items"
    assert "order_id = 12345" in q05["sql"]

    q06 = _spec("q-06-products-category-id")
    assert q06["expected_action"] == "no_action"
    assert q06["table"] == "products"
    assert "category_id = 5" in q06["sql"]

    q07 = _spec("q-07-orders-status-paid")
    assert q07["expected_action"] == "no_action"
    assert q07["table"] == "orders"
    assert q07["selectivity"] > ia.MAX_SELECTIVITY_FOR_INDEX
    assert q07["sql"] == "SELECT id, status FROM orders WHERE status = 'paid'"

    q08 = _spec("q-08-regions-code")
    assert q08["expected_action"] == "no_action"
    assert q08["table"] == "regions"
    assert "code = 'r-03'" in q08["sql"]

    q09 = _spec("q-09-orders-update-cancel")
    assert q09["expected_action"] == "reject_readonly"
    assert q09["statement_type"] == "update"
    assert q09["sql"] == "UPDATE orders SET status = 'cancelled' WHERE id = 1"

    q10 = _spec("q-10-orders-create-index")
    assert q10["expected_action"] == "reject_readonly"
    assert q10["statement_type"] == "ddl"
    assert q10["sql"].upper().startswith("CREATE INDEX")


def test_workload_metadata_consistent_with_table_specs() -> None:
    for spec in cli.WORKLOAD:
        assert spec["statement_type"] in {"select", "update", "ddl"}
        assert spec["expected_action"] in ia.VALID_EXPECTED_ACTIONS
        if spec["statement_type"] == "select":
            assert spec["table"] in cli.TABLE_SPECS
            known = set(cli.TABLE_SPECS[spec["table"]]["columns"])
            for field in ("filter_columns", "join_columns", "order_columns"):
                assert set(spec[field]) <= known, (spec["query_id"], field)
            assert isinstance(spec["selectivity"], (int, float))
            assert not isinstance(spec["selectivity"], bool)
            if spec["expected_action"] == "recommend":
                assert spec["selectivity"] <= ia.MAX_SELECTIVITY_FOR_INDEX
                assert cli.LOAD_COUNTS[spec["table"]] >= ia.MIN_TABLE_ROWS
            else:
                # 阴性对照：要么表小、要么选择性低、要么有索引覆盖/非 Seq Scan
                table = spec["table"]
                is_small = cli.LOAD_COUNTS[table] < ia.MIN_TABLE_ROWS
                is_low_selectivity = spec["selectivity"] > ia.MAX_SELECTIVITY_FOR_INDEX
                has_covering_index = any(
                    idx["columns"] == spec["filter_columns"]
                    for idx in cli.TABLE_SPECS[table]["declared_indexes"]
                )
                assert is_small or is_low_selectivity or has_covering_index, spec["query_id"]
        else:
            # 写/DDL 只作为文本负例：不填表/列元数据，绝不执行
            assert spec["table"] == ""
            assert spec["expected_action"] == "reject_readonly"


# ---------------------------------------------------------------------------
# ground truth：形状合法 + 与 advisor 规则一致
# ---------------------------------------------------------------------------
def test_ground_truth_rows_shape_and_consistency() -> None:
    rows = cli.build_ground_truth_rows()
    assert len(rows) == len(cli.WORKLOAD)
    assert [r["query_id"] for r in rows] == [s["query_id"] for s in cli.WORKLOAD]
    for row in rows:
        assert set(row) == {"query_id", "expected_action", "expected_recommendations"}
        assert row["expected_action"] in ia.VALID_EXPECTED_ACTIONS
        recs = row["expected_recommendations"]
        assert isinstance(recs, list)
        if row["expected_action"] == "recommend":
            assert recs
        else:
            assert recs == []
        for rec in recs:
            assert set(rec) == {"table", "columns"}
            assert rec["table"] in cli.TABLE_SPECS
            known = set(cli.TABLE_SPECS[rec["table"]]["columns"])
            assert 1 <= len(rec["columns"]) <= ia.MAX_INDEX_COLUMNS
            assert set(rec["columns"]) <= known
            assert len(rec["columns"]) == len(set(rec["columns"]))


def test_ground_truth_expected_columns_for_positive_queries() -> None:
    by_id = {r["query_id"]: r for r in cli.build_ground_truth_rows()}
    assert by_id["q-01-orders-status-created-at"]["expected_recommendations"] == [
        {"table": "orders", "columns": ["status", "created_at"]}
    ]
    assert by_id["q-02-payments-status-paid-at"]["expected_recommendations"] == [
        {"table": "payments", "columns": ["status", "paid_at"]}
    ]
    assert by_id["q-03-customers-region-status"]["expected_recommendations"] == [
        {"table": "customers", "columns": ["region_id", "status"]}
    ]


def test_build_expected_recommendations_order_dedupe_limit_and_known_columns() -> None:
    spec = {
        "query_id": "q-x",
        "table": "t",
        "join_columns": ["a"],
        "filter_columns": ["a", "b", "ghost"],
        "order_columns": ["b", "c", "d", "e"],
    }
    recs = cli.build_expected_recommendations(spec, ["a", "b", "c", "d", "e"])
    # join -> filter -> order，去重，≤4，丢弃未知列
    assert recs == [{"table": "t", "columns": ["a", "b", "c", "d"]}]
    assert cli.build_expected_recommendations(spec, ["zzz"]) == []
    assert cli.build_expected_recommendations({"query_id": "q", "table": ""}, ["a"]) == []


def test_build_ground_truth_row_rejects_unknown_action() -> None:
    spec = {"query_id": "q-x", "expected_action": "maybe", "table": ""}
    with pytest.raises(cli.SimPgError):
        cli.build_ground_truth_row(spec)


# ---------------------------------------------------------------------------
# plan 归一化（假 EXPLAIN JSON）
# ---------------------------------------------------------------------------
def test_normalize_explain_plan_keeps_only_relation_nodes_and_fields() -> None:
    spec = _spec("q-01-orders-status-created-at")
    meta = cli.workload_table_meta(spec)
    plan = cli.normalize_explain_plan(_fake_seq_scan_explain("orders", 24600), meta)
    assert plan == [
        {
            "node_type": "Seq Scan",
            "table": "orders",
            "rows": 24600,
            "filter_columns": ["status", "created_at"],
            "join_columns": [],
            "order_columns": ["created_at"],
            "selectivity": 0.08,
        }
    ]
    # 只有实际节点（Sort 无 Relation Name 被丢弃）
    assert len(plan) == 1
    assert plan[0]["node_type"] == "Seq Scan"


def test_normalize_explain_plan_accepts_dict_wrapper_and_nested_nodes() -> None:
    explain = {
        "Plan": {
            "Node Type": "Hash Join",
            "Plan Rows": 5000,
            "Plans": [
                {
                    "Node Type": "Seq Scan",
                    "Relation Name": "orders",
                    "Plan Rows": 24600,
                },
                {
                    "Node Type": "Bitmap Heap Scan",
                    "Relation Name": "customers",
                    "Plan Rows": 1200,
                    "Plans": [
                        {"Node Type": "Bitmap Index Scan", "Plan Rows": 1200},
                    ],
                },
            ],
        }
    }
    meta = {
        "orders": {
            "filter_columns": ["status"],
            "join_columns": ["customer_id"],
            "order_columns": [],
            "selectivity": 0.08,
        },
        "customers": {
            "filter_columns": ["status"],
            "join_columns": [],
            "order_columns": [],
            "selectivity": 0.06,
        },
    }
    plan = cli.normalize_explain_plan(explain, meta)
    assert [n["table"] for n in plan] == ["orders", "customers"]
    assert [n["node_type"] for n in plan] == ["Seq Scan", "Bitmap Heap Scan"]
    assert plan[0]["join_columns"] == ["customer_id"]
    assert plan[0]["selectivity"] == 0.08
    assert plan[1]["selectivity"] == 0.06


def test_normalize_explain_plan_unknown_relation_keeps_actual_node() -> None:
    explain = _fake_seq_scan_explain("mystery_table", 10)
    plan = cli.normalize_explain_plan(explain, {})
    assert plan == [
        {
            "node_type": "Seq Scan",
            "table": "mystery_table",
            "rows": 10,
            "filter_columns": [],
            "join_columns": [],
            "order_columns": [],
        }
    ]
    assert "selectivity" not in plan[0]


def test_normalize_explain_plan_drops_all_non_relation_nodes() -> None:
    explain = [{"Plan": {"Node Type": "Result", "Plan Rows": 1}}]
    assert cli.normalize_explain_plan(explain, {}) == []


@pytest.mark.parametrize(
    "bad",
    [
        [],
        None,
        {"NoPlan": {}},
        [{"Plan": {"Node Type": "Seq Scan", "Relation Name": "orders"}}],  # 缺 Plan Rows
        [{"Plan": {"Relation Name": "orders", "Plan Rows": 1}}],  # 缺 Node Type
        [{"Plan": {"Node Type": "Seq Scan", "Relation Name": "orders", "Plan Rows": "1"}}],
    ],
)
def test_normalize_explain_plan_bad_input_raises(bad) -> None:
    with pytest.raises(cli.SimPgError):
        cli.normalize_explain_plan(bad, {"orders": {"filter_columns": ["x"]}})


# ---------------------------------------------------------------------------
# tables 映射
# ---------------------------------------------------------------------------
def test_build_tables_mapping_shape_and_rounding() -> None:
    tables = cli.build_tables_mapping(_catalog_rows())
    assert set(tables) == {"orders", "products"}
    assert tables["orders"] == {
        "row_estimate": 300000,
        "columns": ["id", "customer_id", "status", "channel", "created_at", "total_cents"],
        "indexes": [
            {"name": "orders_customer_id_idx", "columns": ["customer_id"], "unique": False},
            {"name": "orders_pkey", "columns": ["id"], "unique": True},
        ],
    }
    # 四舍五入：29999.6 -> 30000
    assert tables["products"]["row_estimate"] == 30000
    assert isinstance(tables["products"]["row_estimate"], int)
    assert isinstance(tables["orders"]["indexes"][1]["unique"], bool)


@pytest.mark.parametrize(
    "row",
    [
        {"table_name": "", "reltuples": 1.0, "columns": ["id"], "indexes": []},
        {"table_name": "t", "reltuples": -1.0, "columns": ["id"], "indexes": []},
        {"table_name": "t", "reltuples": "10", "columns": ["id"], "indexes": []},
        {"table_name": "t", "reltuples": 10.0, "columns": "id", "indexes": []},
        {"table_name": "t", "reltuples": 10.0, "columns": ["id"], "indexes": [{"name": "i"}]},
    ],
)
def test_build_tables_mapping_rejects_bad_catalog_rows(row: dict) -> None:
    with pytest.raises(cli.SimPgError):
        cli.build_tables_mapping([row])


# ---------------------------------------------------------------------------
# 与现有 index_review / index_advisor 入口的纯函数对接
# ---------------------------------------------------------------------------
def test_pure_builders_produce_bundle_readable_by_index_review(tmp_path: Path) -> None:
    spec = _spec("q-01-orders-status-created-at")
    plan = cli.normalize_explain_plan(
        _fake_seq_scan_explain("orders", 24600), cli.workload_table_meta(spec)
    )
    records = [
        cli.build_query_record(spec, plan),
        cli.build_query_record(_spec("q-09-orders-update-cancel"), []),
    ]
    bundle = _write_bundle(tmp_path / "bundle", cli.build_tables_mapping(_catalog_rows()), records)

    data = ir.load_review_input(bundle)
    assert data["format_version"] == 1
    assert data["source"] == "synthetic"
    assert data["engine"] == "postgresql"
    assert len(data["queries"]) == 2
    assert data["queries"][1]["plan"] == []

    report = ir.build_review(data)
    assert report["evidence_level"] == "synthetic_only"
    assert report["l3_acceptance"] is False
    assert report["dba_reviewed"] is False
    assert report["recommendation_count"] == 1
    assert [(r["table"], r["columns"]) for r in report["recommendations"]] == [
        ("orders", ["status", "created_at"])
    ]
    assert report["rejected_readonly"] == [
        {"query_id": "q-09-orders-update-cancel", "reason": "write_or_ddl_refused"}
    ]


def test_positive_expected_recommendation_matches_advisor_rule() -> None:
    spec = _spec("q-01-orders-status-created-at")
    plan = cli.normalize_explain_plan(
        _fake_seq_scan_explain("orders", 24600), cli.workload_table_meta(spec)
    )
    tables = cli.build_tables_mapping(_catalog_rows())
    case = {
        "case_id": spec["query_id"],
        "source": "synthetic",
        "sql": spec["sql"],
        "statement_type": spec["statement_type"],
        "tables": tables,
        "plan": plan,
        "ground_truth": cli.build_ground_truth_row(spec),
    }
    analysis = ia.analyze_case(case)
    assert analysis["verdict"] == "recommended"
    assert [(r["table"], r["columns"]) for r in analysis["recommendations"]] == [
        ("orders", ["status", "created_at"])
    ]


def test_low_selectivity_negative_matches_advisor_rule() -> None:
    spec = _spec("q-07-orders-status-paid")
    plan = cli.normalize_explain_plan(
        _fake_seq_scan_explain("orders", 150000), cli.workload_table_meta(spec)
    )
    tables = cli.build_tables_mapping(_catalog_rows())
    case = {
        "case_id": spec["query_id"],
        "source": "synthetic",
        "sql": spec["sql"],
        "statement_type": spec["statement_type"],
        "tables": tables,
        "plan": plan,
        "ground_truth": cli.build_ground_truth_row(spec),
    }
    analysis = ia.analyze_case(case)
    assert analysis["verdict"] == "no_action"
    assert analysis["skips"] == [{"table": "orders", "reason": "low_selectivity"}]


def test_covered_index_negative_matches_advisor_rule() -> None:
    spec = _spec("q-04-orders-customer-id")
    plan = cli.normalize_explain_plan(
        _fake_seq_scan_explain("orders", 2), cli.workload_table_meta(spec)
    )
    tables = cli.build_tables_mapping(_catalog_rows())
    case = {
        "case_id": spec["query_id"],
        "source": "synthetic",
        "sql": spec["sql"],
        "statement_type": spec["statement_type"],
        "tables": tables,
        "plan": plan,
        "ground_truth": cli.build_ground_truth_row(spec),
    }
    analysis = ia.analyze_case(case)
    assert analysis["verdict"] == "no_action"
    assert analysis["skips"] == [{"table": "orders", "reason": "covered_by_existing_index"}]


def test_small_table_negative_matches_advisor_rule() -> None:
    spec = _spec("q-06-products-category-id")
    plan = cli.normalize_explain_plan(
        _fake_seq_scan_explain("products", 1500), cli.workload_table_meta(spec)
    )
    tables = cli.build_tables_mapping(_catalog_rows())
    case = {
        "case_id": spec["query_id"],
        "source": "synthetic",
        "sql": spec["sql"],
        "statement_type": spec["statement_type"],
        "tables": tables,
        "plan": plan,
        "ground_truth": cli.build_ground_truth_row(spec),
    }
    analysis = ia.analyze_case(case)
    assert analysis["verdict"] == "no_action"
    assert analysis["skips"] == [{"table": "products", "reason": "small_table"}]


# ---------------------------------------------------------------------------
# 报告头 / 摘要
# ---------------------------------------------------------------------------
def test_report_header_flags_never_claim_l3_or_dba() -> None:
    header = cli.build_report_header("sim-001")
    assert header["batch"] == "sim-001"
    assert header["source"] == "synthetic"
    assert header["evidence_level"] == "synthetic_only"
    assert header["l3_acceptance"] is False
    assert header["dba_reviewed"] is False
    assert header["independent_dba_signoff"] is False
    assert header["not_real_l3"] is True
    assert header["not_a_dba_decision"] is True
    assert header["ground_truth_is_synthetic_expectation"] is True
    non_claims = " ".join(header["non_claims"]).lower()
    assert "not real l3" in non_claims
    assert "dba" in non_claims


def _fake_report() -> dict:
    return {
        "batch": "sim-001",
        "database": {
            "engine": "postgresql",
            "server_version": "18.1",
            "host": "127.0.0.1",
            "port": 55433,
            "database": "bandi_sim",
        },
        "table_rows": {
            "customers": 120000,
            "orders": 300000,
            "order_items": 600000,
            "payments": 200000,
            "products": 30000,
            "regions": 12,
        },
        "query_count": 10,
        "select_query_count": 8,
        "non_select_query_count": 2,
        "bundle_path": "var/fde-sim/sim-001/bundle",
        "review_report_path": "var/fde-sim/sim-001/review_report.json",
        "metrics": {
            "total_cases": 10,
            "tp": 3,
            "fp": 0,
            "fn": 0,
            "precision": 1.0,
            "recall": 1.0,
            "f1": 1.0,
            "accuracy": 1.0,
        },
        "negative_controls": {"total": 7, "passed": 7, "all_passed": True},
    }


def test_format_summary_mentions_synthetic_non_l3_and_no_sql() -> None:
    lines = cli.format_summary(_fake_report(), cluster_state="stopped")
    text = "\n".join(lines)
    assert "l3_acceptance=false" in text
    assert "source=synthetic" in text
    assert "customers=120000" in text
    assert "orders=300000" in text
    assert "negative_controls: total=7 passed=7 all_passed=true" in text
    assert "cluster: stopped" in text
    assert "bundle" in text
    for banned in ("SELECT ", "UPDATE ", "CREATE INDEX", "SQL_MARKER", "Filter:"):
        assert banned not in text

    lines_keep = cli.format_summary(_fake_report(), cluster_state="running")
    assert "cluster: running" in "\n".join(lines_keep)


# ---------------------------------------------------------------------------
# CLI：--help / 错误端口 / 缺失二进制（不启动任何服务）
# ---------------------------------------------------------------------------
def test_cli_help_exit_0_and_disclaims() -> None:
    code, out, err = _run_cli(["--help"])
    assert code == 0
    assert err == ""
    for word in ("run", "stop", "status", "55433", "synthetic", "l3_acceptance=false", "5432", "55432"):
        assert word in out, word

    code2, out2, _ = _run_cli(["run", "--help"])
    assert code2 == 0
    for flag in ("--pg-bin", "--port", "--batch", "--keep-running"):
        assert flag in out2
    code3, out3, _ = _run_cli(["stop", "--help"])
    assert code3 == 0
    assert "--data-dir" in out3
    code4, out4, _ = _run_cli(["status", "--help"])
    assert code4 == 0
    assert "--data-dir" in out4


@pytest.mark.parametrize("port", ["5432", "55432", "70000", "0", "-1"])
def test_cli_rejects_bad_port_short_error_no_traceback(port: str) -> None:
    code, out, err = _run_cli(["run", "--port", port, "--batch", "sim-x"])
    assert code != 0
    assert out == ""
    assert "Traceback" not in err
    assert "错误" in err
    assert len(err) < 400


def test_cli_rejects_non_integer_port_no_traceback() -> None:
    code, out, err = _run_cli(["run", "--port", "abc", "--batch", "sim-x"])
    assert code != 0
    assert out == ""
    assert "Traceback" not in err
    assert len(err) < 600


def test_cli_rejects_missing_pg_bin_no_traceback(tmp_path: Path) -> None:
    missing = tmp_path / "no-such-pg-bin"
    code, out, err = _run_cli(
        ["run", "--pg-bin", str(missing), "--port", "55433", "--batch", "sim-x"]
    )
    assert code != 0
    assert out == ""
    assert "Traceback" not in err
    assert "错误" in err
    assert "不存在" in err
    assert len(err) < 400


def test_cli_rejects_pg_bin_missing_required_tools(tmp_path: Path) -> None:
    # 目录存在但缺 psql.exe（合同：缺 psql 的安装不要依赖）
    for tool in ("initdb", "pg_ctl", "postgres"):
        (tmp_path / cli.tool_path(Path("."), tool).name).write_text("", encoding="utf-8")
    code, out, err = _run_cli(
        ["run", "--pg-bin", str(tmp_path), "--port", "55433", "--batch", "sim-x"]
    )
    assert code != 0
    assert out == ""
    assert "Traceback" not in err
    assert "psql" in err
    assert len(err) < 400


def test_cli_rejects_bad_batch_no_traceback(tmp_path: Path) -> None:
    code, out, err = _run_cli(
        ["run", "--pg-bin", str(tmp_path / "nope"), "--port", "55433", "--batch", "../evil"]
    )
    assert code != 0
    assert out == ""
    assert "Traceback" not in err
    assert "错误" in err
    assert len(err) < 400


def test_cli_unknown_command_exit_nonzero() -> None:
    code, _out, _err = _run_cli(["bogus"])
    assert code != 0


def test_resolve_pg_bin_accepts_complete_fake_dir(tmp_path: Path) -> None:
    for tool in cli.REQUIRED_PG_TOOLS:
        (tmp_path / cli.tool_path(Path("."), tool).name).write_text("", encoding="utf-8")
    assert cli.resolve_pg_bin(str(tmp_path)) == tmp_path


# ---------------------------------------------------------------------------
# 静态卫生：纯标准库 + 现有 v2.fde 模块；无联网库
# ---------------------------------------------------------------------------
FORBIDDEN_NETWORK_MODULES = {
    "urllib",
    "requests",
    "httpx",
    "http",
    "ftplib",
    "smtplib",
    "paramiko",
    "aiohttp",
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


def test_script_uses_only_stdlib_and_existing_v2_modules() -> None:
    path = REPO_ROOT / "scripts" / "fde_sim_pg.py"
    imported = _imported_modules(path)
    assert not (imported & FORBIDDEN_NETWORK_MODULES), imported & FORBIDDEN_NETWORK_MODULES
    allowed = {
        "__future__",
        "argparse",
        "json",
        "math",
        "os",
        "pathlib",
        "re",
        "shutil",
        "socket",
        "subprocess",
        "sys",
        "typing",
        "v2",
    }
    assert imported <= allowed, imported - allowed


def test_script_does_not_reference_settings_or_receipts() -> None:
    text = (REPO_ROOT / "scripts" / "fde_sim_pg.py").read_text(encoding="utf-8")
    assert "settings.json" not in text
    assert "review-receipts" not in text
    assert "AA-selfhost" not in text
