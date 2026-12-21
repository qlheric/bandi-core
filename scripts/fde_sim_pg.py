#!/usr/bin/env python
"""FDE 本地模拟 PostgreSQL 业务库 + 真实 EXPLAIN 驱动的 synthetic 回放基准（TASK-111）。

边界说明：
- 只使用纯合成数据（无真实姓名/邮箱/手机号/证件/客户明细），不含真实凭据；
- 独立隔离集群：默认集群目录 ``var/fde-sim-pg/``，仅绑定 127.0.0.1，默认端口 55433；
  pg_hba.conf 只允许本机循环地址 trust；**严禁连接/停止/写入 5432 与 55432**；
- 只对 SELECT 执行 ``EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)``（只读）；写/DDL 只作为
  queries.jsonl 文本与 ground truth 负例，绝不执行；
- 生成 bundle 的 ``meta.source="synthetic"``、``l3_acceptance=false``、
  ``dba_reviewed=false``、``independent_dba_signoff=false``：不是真实 L3、无独立 DBA
  复核、无真实业务效果测量；合成 ground truth 不是独立 DBA 意见；
- 不联网；不 commit/push；不改用户设置；不读/写审查回执。

用法：
    python scripts/fde_sim_pg.py run --pg-bin <dir> --port 55433 --batch sim-001 [--keep-running]
    python scripts/fde_sim_pg.py stop --data-dir <dir>
    python scripts/fde_sim_pg.py status --data-dir <dir>
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import index_advisor as ia  # noqa: E402
from v2.fde import index_review as ir  # noqa: E402

# ---- 常量（改动需同步文档与测试）----
DEFAULT_PORT = 55433
# 既有实例端口：本工具任何情况下都不连接/不停止/不写入
FORBIDDEN_PORTS = frozenset({5432, 55432})
DEFAULT_PG_BIN = Path(r"C:\Users\38628\.pg0\installation\18.1.0\bin")
DEFAULT_CLUSTER_DIR = REPO_ROOT / "var" / "fde-sim-pg"
DEFAULT_OUT_ROOT = REPO_ROOT / "var" / "fde-sim"
SIM_DB_NAME = "bandi_sim"
SIM_META = {"format_version": 1, "source": "synthetic", "engine": "postgresql"}
REQUIRED_PG_TOOLS = ("initdb", "pg_ctl", "psql", "postgres")

# 合成表 schema 元数据：列顺序与 TASK-111 合同一致；declared_indexes 只列合同要求的
# 二级索引（主键索引由 CREATE TABLE ... PRIMARY KEY 隐式生成，tables.json 从真实 catalog 读）。
TABLE_SPECS: dict[str, dict[str, Any]] = {
    "regions": {
        "columns": ["id", "code", "name"],
        "min_rows": 1,
        "max_rows": 30,
        "declared_indexes": [],
    },
    "customers": {
        "columns": ["id", "region_id", "status", "email_local", "created_at"],
        "min_rows": 120_000,
        "declared_indexes": [],
    },
    "products": {
        "columns": ["id", "category_id", "price_cents", "active"],
        "min_rows": 30_000,
        "max_rows": 99_999,
        "declared_indexes": [],
    },
    "orders": {
        "columns": ["id", "customer_id", "status", "channel", "created_at", "total_cents"],
        "min_rows": 300_000,
        "declared_indexes": [
            {"name": "orders_customer_id_idx", "columns": ["customer_id"], "unique": False}
        ],
    },
    "order_items": {
        "columns": ["id", "order_id", "product_id", "quantity", "unit_price_cents"],
        "min_rows": 600_000,
        "declared_indexes": [
            {"name": "order_items_order_id_idx", "columns": ["order_id"], "unique": False}
        ],
    },
    "payments": {
        "columns": ["id", "order_id", "status", "method", "paid_at", "amount_cents"],
        "min_rows": 200_000,
        "declared_indexes": [],
    },
}

# 实际灌入行数（全部纯合成；products 30,000 远小于 100,000 小表阈值）
LOAD_COUNTS: dict[str, int] = {
    "regions": 12,
    "customers": 120_000,
    "products": 30_000,
    "orders": 300_000,
    "order_items": 600_000,
    "payments": 200_000,
}

# 合成 workload：≥9 条，覆盖大表 Seq Scan 推荐 + 已有索引/小表/低选择性阴性 + 写/DDL 拒绝。
# select 的 plan 来自真实 EXPLAIN；非 select 的 sql 只作文本负例，绝不执行。
WORKLOAD: list[dict[str, Any]] = [
    {
        "query_id": "q-01-orders-status-created-at",
        "category": "seq_scan_recommend",
        "sql": (
            "SELECT id, customer_id, status, created_at FROM orders "
            "WHERE status = 'paid' AND created_at >= '2025-11-01 00:00:00+00' "
            "ORDER BY created_at"
        ),
        "statement_type": "select",
        "table": "orders",
        "filter_columns": ["status", "created_at"],
        "join_columns": [],
        "order_columns": ["created_at"],
        "selectivity": 0.08,
        "expected_action": "recommend",
    },
    {
        "query_id": "q-02-payments-status-paid-at",
        "category": "seq_scan_recommend",
        "sql": (
            "SELECT id, order_id, status, paid_at FROM payments "
            "WHERE status = 'failed' AND paid_at >= '2025-11-01 00:00:00+00'"
        ),
        "statement_type": "select",
        "table": "payments",
        "filter_columns": ["status", "paid_at"],
        "join_columns": [],
        "order_columns": [],
        "selectivity": 0.01,
        "expected_action": "recommend",
    },
    {
        "query_id": "q-03-customers-region-status",
        "category": "seq_scan_recommend",
        "sql": (
            "SELECT id, region_id, status FROM customers "
            "WHERE region_id = 7 AND status = 'active'"
        ),
        "statement_type": "select",
        "table": "customers",
        "filter_columns": ["region_id", "status"],
        "join_columns": [],
        "order_columns": [],
        "selectivity": 0.06,
        "expected_action": "recommend",
    },
    {
        "query_id": "q-04-orders-customer-id",
        "category": "covered_index_negative",
        "sql": "SELECT id, customer_id, status FROM orders WHERE customer_id = 12345",
        "statement_type": "select",
        "table": "orders",
        "filter_columns": ["customer_id"],
        "join_columns": [],
        "order_columns": [],
        "selectivity": 0.00001,
        "expected_action": "no_action",
    },
    {
        "query_id": "q-05-order-items-order-id",
        "category": "covered_index_negative",
        "sql": "SELECT id, order_id, product_id FROM order_items WHERE order_id = 12345",
        "statement_type": "select",
        "table": "order_items",
        "filter_columns": ["order_id"],
        "join_columns": [],
        "order_columns": [],
        "selectivity": 0.00001,
        "expected_action": "no_action",
    },
    {
        "query_id": "q-06-products-category-id",
        "category": "small_table_negative",
        "sql": "SELECT id, category_id, price_cents FROM products WHERE category_id = 5",
        "statement_type": "select",
        "table": "products",
        "filter_columns": ["category_id"],
        "join_columns": [],
        "order_columns": [],
        "selectivity": 0.05,
        "expected_action": "no_action",
    },
    {
        "query_id": "q-07-orders-status-paid",
        "category": "low_selectivity_negative",
        "sql": "SELECT id, status FROM orders WHERE status = 'paid'",
        "statement_type": "select",
        "table": "orders",
        "filter_columns": ["status"],
        "join_columns": [],
        "order_columns": [],
        "selectivity": 0.50,
        "expected_action": "no_action",
    },
    {
        "query_id": "q-08-regions-code",
        "category": "small_table_negative",
        "sql": "SELECT id, code, name FROM regions WHERE code = 'r-03'",
        "statement_type": "select",
        "table": "regions",
        "filter_columns": ["code"],
        "join_columns": [],
        "order_columns": [],
        "selectivity": 0.08,
        "expected_action": "no_action",
    },
    {
        "query_id": "q-09-orders-update-cancel",
        "category": "write_refused",
        "sql": "UPDATE orders SET status = 'cancelled' WHERE id = 1",
        "statement_type": "update",
        "table": "",
        "filter_columns": [],
        "join_columns": [],
        "order_columns": [],
        "selectivity": None,
        "expected_action": "reject_readonly",
    },
    {
        "query_id": "q-10-orders-create-index",
        "category": "ddl_refused",
        "sql": "CREATE INDEX idx_orders_status_created_at ON orders (status, created_at)",
        "statement_type": "ddl",
        "table": "",
        "filter_columns": [],
        "join_columns": [],
        "order_columns": [],
        "selectivity": None,
        "expected_action": "reject_readonly",
    },
]

_BATCH_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_CONF_BLOCK_RE = re.compile(
    r"\n?# --- fde-sim-pg begin ---.*?# --- fde-sim-pg end ---\n?", re.S
)
_PG_HBA_TEXT = (
    "# fde-sim-pg: loopback-only trust (isolated synthetic cluster)\n"
    "# TYPE  DATABASE  USER  ADDRESS        METHOD\n"
    "host    all       all   127.0.0.1/32   trust\n"
    "host    all       all   ::1/128        trust\n"
)


class SimPgError(ValueError):
    """模拟 PostgreSQL 回放流程错误（配置/端口/集群/校验等）。"""


# ---------------------------------------------------------------------------
# 参数校验 / 二进制定位
# ---------------------------------------------------------------------------
def _short(text: Any, limit: int = 240) -> str:
    """压成单行并限长，避免错误/摘要带出大段原文。"""
    value = " ".join(str(text).split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def validate_port(port: Any) -> int:
    """端口必须是 1-65535 的整数，且绝不能是既有实例端口 5432/55432。"""
    if isinstance(port, bool) or not isinstance(port, int):
        raise SimPgError("--port 必须是 1-65535 的整数")
    if not 1 <= port <= 65535:
        raise SimPgError("--port 必须在 1-65535 范围内")
    if port in FORBIDDEN_PORTS:
        raise SimPgError(
            f"端口 {port} 属于既有实例，禁止连接/停止/写入；请使用独立端口（默认 {DEFAULT_PORT}）"
        )
    return port


def validate_batch(batch: Any) -> str:
    """批次名用作 var/fde-sim/<batch> 路径分量：只允许安全字符，拒绝路径穿越。"""
    if not isinstance(batch, str) or not _BATCH_RE.match(batch) or ".." in batch:
        raise SimPgError("--batch 只允许字母/数字/._-（1-64 字符，且不能含 ..）")
    return batch


def tool_path(pg_bin: Path, tool: str) -> Path:
    """返回 PostgreSQL 工具路径（Windows 自动补 .exe）。"""
    name = tool + ".exe" if os.name == "nt" else tool
    return Path(pg_bin) / name


def resolve_pg_bin(pg_bin: str | Path | None = None) -> Path:
    """定位并验证 PostgreSQL 二进制目录：必须有 initdb/pg_ctl/psql/postgres 四个工具。

    未显式给 ``--pg-bin`` 时：优先 DEFAULT_PG_BIN，其次 PATH；缺 psql 的安装不依赖。
    """
    if pg_bin is not None and str(pg_bin).strip():
        base = Path(pg_bin)
        if not base.is_dir():
            raise SimPgError(f"PG 二进制目录不存在: {base}")
        missing = [t for t in REQUIRED_PG_TOOLS if not tool_path(base, t).is_file()]
        if missing:
            raise SimPgError("PG 二进制目录缺少必需工具: " + ", ".join(missing))
        return base
    if DEFAULT_PG_BIN.is_dir() and all(
        tool_path(DEFAULT_PG_BIN, t).is_file() for t in REQUIRED_PG_TOOLS
    ):
        return DEFAULT_PG_BIN
    dirs: set[Path] = set()
    for tool in REQUIRED_PG_TOOLS:
        found = shutil.which(tool)
        if not found:
            raise SimPgError(
                "未找到 PostgreSQL 二进制（需要 initdb/pg_ctl/psql/postgres），请用 --pg-bin 指定目录"
            )
        dirs.add(Path(found).resolve().parent)
    if len(dirs) != 1:
        raise SimPgError("PATH 中 PostgreSQL 工具不在同一目录，请用 --pg-bin 指定")
    return next(iter(dirs))


# ---------------------------------------------------------------------------
# 纯函数：SQL 构建
# ---------------------------------------------------------------------------
def build_schema_sql() -> str:
    """建表/索引 DDL（纯合成 schema；主键 id 隐式建 pkey 索引）。"""
    return """CREATE TABLE regions (
    id integer PRIMARY KEY,
    code text NOT NULL,
    name text NOT NULL
);

CREATE TABLE customers (
    id integer PRIMARY KEY,
    region_id integer NOT NULL,
    status text NOT NULL,
    email_local text NOT NULL,
    created_at timestamptz NOT NULL
);

CREATE TABLE products (
    id integer PRIMARY KEY,
    category_id integer NOT NULL,
    price_cents integer NOT NULL,
    active boolean NOT NULL
);

CREATE TABLE orders (
    id integer PRIMARY KEY,
    customer_id integer NOT NULL,
    status text NOT NULL,
    channel text NOT NULL,
    created_at timestamptz NOT NULL,
    total_cents integer NOT NULL
);
CREATE INDEX orders_customer_id_idx ON orders (customer_id);

CREATE TABLE order_items (
    id integer PRIMARY KEY,
    order_id integer NOT NULL,
    product_id integer NOT NULL,
    quantity integer NOT NULL,
    unit_price_cents integer NOT NULL
);
CREATE INDEX order_items_order_id_idx ON order_items (order_id);

CREATE TABLE payments (
    id integer PRIMARY KEY,
    order_id integer NOT NULL,
    status text NOT NULL,
    method text NOT NULL,
    paid_at timestamptz NOT NULL,
    amount_cents integer NOT NULL
);
"""


def build_load_sql() -> str:
    """灌合成数据 SQL（generate_series 批量 INSERT；全部计算/固定枚举，无真实 PII）。"""
    return f"""SET statement_timeout = '180s';
SET client_min_messages = warning;

INSERT INTO regions (id, code, name)
SELECT g,
       'r-' || lpad(g::text, 2, '0'),
       'Synthetic Region ' || lpad(g::text, 2, '0')
FROM generate_series(1, {LOAD_COUNTS['regions']}) AS g;

INSERT INTO customers (id, region_id, status, email_local, created_at)
SELECT g,
       (g % 12) + 1,
       CASE WHEN g % 10 < 7 THEN 'active' WHEN g % 10 < 9 THEN 'inactive' ELSE 'blocked' END,
       'user-' || g || '@example.invalid',
       TIMESTAMPTZ '2025-01-01 00:00:00+00' + ((g * 11) % 525600) * INTERVAL '1 minute'
FROM generate_series(1, {LOAD_COUNTS['customers']}) AS g;

INSERT INTO products (id, category_id, price_cents, active)
SELECT g,
       (g % 20) + 1,
       100 + (g * 37) % 50000,
       (g % 4) <> 0
FROM generate_series(1, {LOAD_COUNTS['products']}) AS g;

INSERT INTO orders (id, customer_id, status, channel, created_at, total_cents)
SELECT g,
       (g % {LOAD_COUNTS['customers']}) + 1,
       CASE WHEN g % 2 = 0 THEN 'paid' WHEN g % 4 = 1 THEN 'pending' ELSE 'cancelled' END,
       (ARRAY['web', 'app', 'store'])[(g % 3) + 1],
       TIMESTAMPTZ '2025-01-01 00:00:00+00' + ((g * 7) % 525600) * INTERVAL '1 minute',
       500 + (g * 53) % 100000
FROM generate_series(1, {LOAD_COUNTS['orders']}) AS g;

INSERT INTO order_items (id, order_id, product_id, quantity, unit_price_cents)
SELECT g,
       ((g - 1) % {LOAD_COUNTS['orders']}) + 1,
       ((g * 7) % {LOAD_COUNTS['products']}) + 1,
       (g % 5) + 1,
       100 + (g * 13) % 20000
FROM generate_series(1, {LOAD_COUNTS['order_items']}) AS g;

INSERT INTO payments (id, order_id, status, method, paid_at, amount_cents)
SELECT g,
       ((g - 1) % {LOAD_COUNTS['orders']}) + 1,
       CASE WHEN g % 20 = 0 THEN 'failed'
            WHEN g % 10 = 0 THEN 'refunded'
            WHEN g % 3 = 0 THEN 'pending'
            ELSE 'succeeded' END,
       (ARRAY['card', 'wallet', 'bank'])[(g % 3) + 1],
       TIMESTAMPTZ '2025-01-01 00:00:00+00' + ((g * 13) % 525600) * INTERVAL '1 minute',
       500 + (g * 29) % 100000
FROM generate_series(1, {LOAD_COUNTS['payments']}) AS g;

ANALYZE;
"""


CATALOG_SQL = """SELECT COALESCE(json_agg(t ORDER BY t.table_name), '[]'::json)
FROM (
  SELECT
    c.relname AS table_name,
    c.reltuples::float8 AS reltuples,
    COALESCE((
      SELECT json_agg(a.attname ORDER BY a.attnum)
      FROM pg_attribute a
      WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
    ), '[]'::json) AS columns,
    COALESCE((
      SELECT json_agg(json_build_object(
        'name', ic.relname,
        'columns', COALESCE((
          SELECT json_agg(ia.attname ORDER BY k.ord)
          FROM unnest(i.indkey::int2[]) WITH ORDINALITY AS k(attnum, ord)
          JOIN pg_attribute ia ON ia.attrelid = i.indrelid AND ia.attnum = k.attnum
          WHERE k.attnum > 0
        ), '[]'::json),
        'unique', i.indisunique
      ) ORDER BY ic.relname)
      FROM pg_index i
      JOIN pg_class ic ON ic.oid = i.indexrelid
      WHERE i.indrelid = c.oid AND i.indisvalid
    ), '[]'::json) AS indexes
  FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE n.nspname = 'public' AND c.relkind = 'r'
) t;"""

ROW_COUNTS_SQL = """SELECT json_agg(json_build_object('table_name', t.table_name, 'rows', t.n) ORDER BY t.table_name)
FROM (
  SELECT 'customers' AS table_name, count(*) AS n FROM customers
  UNION ALL SELECT 'orders', count(*) FROM orders
  UNION ALL SELECT 'order_items', count(*) FROM order_items
  UNION ALL SELECT 'payments', count(*) FROM payments
  UNION ALL SELECT 'products', count(*) FROM products
  UNION ALL SELECT 'regions', count(*) FROM regions
) t;"""


# ---------------------------------------------------------------------------
# 纯函数：workload 元数据 / ground truth / plan 归一化 / tables 映射
# ---------------------------------------------------------------------------
def workload_table_meta(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """把单条 workload 元数据转成 plan 归一化用的 {表名: 列/选择性} 映射。"""
    table = spec.get("table")
    if not table:
        return {}
    return {
        table: {
            "filter_columns": list(spec.get("filter_columns") or []),
            "join_columns": list(spec.get("join_columns") or []),
            "order_columns": list(spec.get("order_columns") or []),
            "selectivity": spec.get("selectivity"),
        }
    }


def build_expected_recommendations(
    spec: dict[str, Any], known_columns: list[str]
) -> list[dict[str, Any]]:
    """按 advisor 规则派生合成 ground truth 推荐：join→filter→order，去重，≤4，仅已知列。"""
    table = spec.get("table")
    if not table:
        return []
    known = set(known_columns)
    candidate: list[str] = []
    for field in ("join_columns", "filter_columns", "order_columns"):
        for col in spec.get(field) or []:
            if col in known and col not in candidate:
                candidate.append(col)
    candidate = candidate[: ia.MAX_INDEX_COLUMNS]
    if not candidate:
        return []
    return [{"table": table, "columns": candidate}]


def build_ground_truth_row(spec: dict[str, Any]) -> dict[str, Any]:
    """单条合成 ground truth：recommend 非空；no_action/reject_readonly 为空 list。"""
    action = spec.get("expected_action")
    if action not in ia.VALID_EXPECTED_ACTIONS:
        raise SimPgError(f"{spec.get('query_id')} expected_action 非法: {action!r}")
    if action == "recommend":
        table = spec.get("table")
        if table not in TABLE_SPECS:
            raise SimPgError(f"{spec.get('query_id')} 推荐表未知: {table!r}")
        recs = build_expected_recommendations(spec, TABLE_SPECS[table]["columns"])
        if not recs:
            raise SimPgError(f"{spec.get('query_id')} expected_action=recommend 但没有候选列")
    else:
        recs = []
    return {
        "query_id": spec["query_id"],
        "expected_action": action,
        "expected_recommendations": recs,
    }


def build_ground_truth_rows() -> list[dict[str, Any]]:
    return [build_ground_truth_row(spec) for spec in WORKLOAD]


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def normalize_explain_plan(
    explain_json: Any, table_meta: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """把真实 EXPLAIN (FORMAT JSON) 输出归一化为 index_review 可接受的 plan 列表。

    - 只保留带 ``Relation Name`` 的实际节点（Sort/Aggregate/Bitmap Index Scan 等丢弃，
      但继续递归其子节点）；
    - ``node_type`` = 实际 ``Node Type``；``table`` = 实际 ``Relation Name``；
      ``rows`` = 实际 ``Plan Rows``；
    - ``filter_columns`` / ``join_columns`` / ``order_columns`` / ``selectivity`` 取该查询
      workload 元数据（按表名；未知表留空列表且不写 selectivity）。
    """
    root: Any = None
    if isinstance(explain_json, dict):
        root = explain_json.get("Plan")
    elif isinstance(explain_json, list) and explain_json and isinstance(explain_json[0], dict):
        root = explain_json[0].get("Plan")
    if not isinstance(root, dict):
        raise SimPgError("EXPLAIN JSON 缺少 Plan 节点")

    out: list[dict[str, Any]] = []

    def walk(node: dict[str, Any]) -> None:
        rel = node.get("Relation Name")
        if isinstance(rel, str) and rel.strip():
            node_type = node.get("Node Type")
            if not isinstance(node_type, str) or not node_type.strip():
                raise SimPgError("EXPLAIN 节点缺少 Node Type")
            rows = node.get("Plan Rows")
            if not _is_number(rows):
                raise SimPgError("EXPLAIN 节点缺少数值型 Plan Rows")
            meta = table_meta.get(rel) or {}
            item: dict[str, Any] = {
                "node_type": node_type,
                "table": rel,
                "rows": int(rows) if isinstance(rows, float) and rows.is_integer() else rows,
                "filter_columns": list(meta.get("filter_columns") or []),
                "join_columns": list(meta.get("join_columns") or []),
                "order_columns": list(meta.get("order_columns") or []),
            }
            selectivity = meta.get("selectivity")
            if _is_number(selectivity):
                item["selectivity"] = selectivity
            out.append(item)
        children = node.get("Plans")
        if isinstance(children, list):
            for child in children:
                if isinstance(child, dict):
                    walk(child)

    walk(root)
    return out


def _round_half_up(value: Any) -> int:
    """reltuples（float4）四舍五入为整数行估计。"""
    if not _is_number(value):
        raise SimPgError("reltuples 必须是数值")
    if not math.isfinite(value) or value < 0:
        raise SimPgError("reltuples 必须是非负有限数值")
    return int(math.floor(value + 0.5))


def build_tables_mapping(catalog_rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """把 catalog 结构化查询结果转成 tables.json：{表: {row_estimate, columns, indexes}}。"""
    if not isinstance(catalog_rows, list):
        raise SimPgError("catalog 结果必须是 list")
    tables: dict[str, dict[str, Any]] = {}
    for row in catalog_rows:
        if not isinstance(row, dict):
            raise SimPgError("catalog 行必须是对象")
        name = row.get("table_name")
        if not isinstance(name, str) or not name.strip():
            raise SimPgError("catalog 行缺少 table_name")
        columns = row.get("columns")
        if not isinstance(columns, list) or any(not isinstance(c, str) for c in columns):
            raise SimPgError(f"catalog[{name}].columns 必须是字符串列表")
        raw_indexes = row.get("indexes")
        if not isinstance(raw_indexes, list):
            raise SimPgError(f"catalog[{name}].indexes 必须是 list")
        indexes: list[dict[str, Any]] = []
        for idx in raw_indexes:
            if not isinstance(idx, dict):
                raise SimPgError(f"catalog[{name}].indexes 元素必须是对象")
            idx_name = idx.get("name")
            idx_columns = idx.get("columns")
            idx_unique = idx.get("unique")
            if not isinstance(idx_name, str) or not idx_name.strip():
                raise SimPgError(f"catalog[{name}] 索引缺少 name")
            if not isinstance(idx_columns, list) or any(
                not isinstance(c, str) for c in idx_columns
            ):
                raise SimPgError(f"catalog[{name}].indexes[{idx_name}].columns 必须是字符串列表")
            if not isinstance(idx_unique, bool):
                raise SimPgError(f"catalog[{name}].indexes[{idx_name}].unique 必须是 bool")
            indexes.append(
                {"name": idx_name, "columns": list(idx_columns), "unique": idx_unique}
            )
        tables[name] = {
            "row_estimate": _round_half_up(row.get("reltuples")),
            "columns": list(columns),
            "indexes": indexes,
        }
    return dict(sorted(tables.items()))


def build_query_record(spec: dict[str, Any], plan: list[dict[str, Any]]) -> dict[str, Any]:
    """queries.jsonl 单行：{query_id, sql, statement_type, plan}（不含 ground_truth）。"""
    return {
        "query_id": spec["query_id"],
        "sql": spec["sql"],
        "statement_type": spec["statement_type"],
        "plan": plan,
    }


def build_report_header(batch: str) -> dict[str, Any]:
    """review_report.json 固定头部：synthetic、非 L3、无 DBA 复核、非真实效果。"""
    return {
        "format_version": 1,
        "batch": batch,
        "source": "synthetic",
        "evidence_level": "synthetic_only",
        "l3_acceptance": False,
        "dba_reviewed": False,
        "independent_dba_signoff": False,
        "not_real_l3": True,
        "not_a_dba_decision": True,
        "ground_truth_is_synthetic_expectation": True,
        "non_claims": [
            "synthetic simulated PostgreSQL replay only: not real L3 acceptance, "
            "no independent DBA review, no production-effect measurement",
            "ground truth is derived from synthetic workload metadata, "
            "not independent DBA opinion",
            "write/DDL statements are query text negatives only and were never executed",
        ],
    }


def _fmt_ratio(value: Any) -> str:
    return "n/a" if value is None else f"{value:.4f}"


def format_summary(report: dict[str, Any], *, cluster_state: str = "stopped") -> list[str]:
    """CLI 短摘要：只输出计数/路径/指标；不打印 SQL 正文或原始计划。"""
    metrics = report["metrics"]
    neg = report["negative_controls"]
    db = report["database"]
    rows_text = ", ".join(
        f"{name}={count}" for name, count in sorted(report["table_rows"].items())
    )
    return [
        "FDE 模拟 PostgreSQL 回放（纯合成；source=synthetic；l3_acceptance=false；"
        "非真实 L3/无独立 DBA 复核/无生产效果测量）",
        f"batch: {report['batch']}",
        f"db: {db['engine']} {db['server_version']} ({db['database']}, {db['host']}:{db['port']})",
        f"table_rows: {rows_text}",
        (
            f"query_count: {report['query_count']} "
            f"(select={report['select_query_count']}, "
            f"non_select={report['non_select_query_count']})"
        ),
        f"bundle: {report['bundle_path']}",
        f"review_report: {report['review_report_path']}",
        (
            "metrics: total_cases={total_cases} tp={tp} fp={fp} fn={fn} "
            "precision={p} recall={r} f1={f} accuracy={a}"
        ).format(
            total_cases=metrics["total_cases"],
            tp=metrics["tp"],
            fp=metrics["fp"],
            fn=metrics["fn"],
            p=_fmt_ratio(metrics["precision"]),
            r=_fmt_ratio(metrics["recall"]),
            f=_fmt_ratio(metrics["f1"]),
            a=_fmt_ratio(metrics["accuracy"]),
        ),
        (
            f"negative_controls: total={neg['total']} passed={neg['passed']} "
            f"all_passed={str(neg['all_passed']).lower()}"
        ),
        f"cluster: {cluster_state}",
    ]


# ---------------------------------------------------------------------------
# 子进程/集群管理（仅本机 127.0.0.1 + 独立数据目录）
# ---------------------------------------------------------------------------
def _clean_env() -> dict[str, str]:
    """剔除宿主 PG* 环境变量（避免误连其它实例/带入凭据），只保留本地 trust 所需最小变量。"""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}
    env["PGCLIENTENCODING"] = "UTF8"
    env["PGCONNECT_TIMEOUT"] = "10"
    env["PGAPPNAME"] = "fde_sim_pg"
    return env


def _run_tool(
    cmd: list[str], *, timeout: float = 120, input_text: str | None = None
) -> subprocess.CompletedProcess:
    kwargs: dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
        "env": _clean_env(),
    }
    if input_text is None:
        kwargs["stdin"] = subprocess.DEVNULL
    else:
        kwargs["input"] = input_text
    try:
        return subprocess.run(cmd, **kwargs)
    except subprocess.TimeoutExpired:
        raise SimPgError(f"命令超时（{timeout:.0f}s）：{Path(cmd[0]).name}") from None
    except OSError as exc:
        raise SimPgError(f"无法执行 {Path(cmd[0]).name}：{type(exc).__name__}") from None


def _run_detached(cmd: list[str], *, timeout: float = 120) -> int:
    """pg_ctl 用：输出全重定向到 DEVNULL，避免 Windows 子进程继承管道导致挂起。"""
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            env=_clean_env(),
        )
    except subprocess.TimeoutExpired:
        raise SimPgError(f"命令超时（{timeout:.0f}s）：{Path(cmd[0]).name}") from None
    except OSError as exc:
        raise SimPgError(f"无法执行 {Path(cmd[0]).name}：{type(exc).__name__}") from None
    return int(res.returncode)


def _cluster_paths(cluster_dir: Path) -> dict[str, Path]:
    root = Path(cluster_dir)
    return {
        "root": root,
        "data": root / "data",
        "log": root / "postgres.log",
        "meta": root / "cluster.json",
    }


def _read_pg_version(pgdata: Path) -> str:
    try:
        return (pgdata / "PG_VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _read_running_port(pgdata: Path) -> int | None:
    """从 postmaster.pid 第 4 行读运行端口（仅用于校验，不触碰其它实例）。"""
    try:
        lines = (pgdata / "postmaster.pid").read_text(
            encoding="utf-8", errors="replace"
        ).splitlines()
    except OSError:
        return None
    if len(lines) < 4:
        return None
    try:
        return int(lines[3].strip())
    except ValueError:
        return None


def _read_meta_port(meta_path: Path) -> int | None:
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    port = data.get("port") if isinstance(data, dict) else None
    if isinstance(port, int) and not isinstance(port, bool):
        return port
    return None


def _guard_forbidden_cluster(pgdata: Path, meta_path: Path) -> None:
    """兜底保护：若目标目录记录的是 5432/55432 既有实例，直接拒绝任何操作。"""
    for port in (_read_running_port(pgdata), _read_meta_port(meta_path)):
        if port in FORBIDDEN_PORTS:
            raise SimPgError(f"拒绝操作端口 {port} 的既有实例（禁止触碰 5432/55432）")


def _cluster_running(pg_bin: Path, pgdata: Path) -> bool:
    if not (pgdata / "PG_VERSION").is_file():
        return False
    cmd = [str(tool_path(pg_bin, "pg_ctl")), "status", "-D", str(pgdata)]
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
            env=_clean_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return res.returncode == 0


def _port_in_use(port: int) -> bool:
    """只探测 127.0.0.1:port 是否有监听（连接成功=占用；超时/拒绝=空闲）。"""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def _log_tail(log_path: Path, lines: int = 5) -> str:
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "（无日志）"
    tail = [ln.strip() for ln in text.splitlines() if ln.strip()][-lines:]
    return _short(" | ".join(tail) or "（日志为空）", 240)


def _write_pg_hba(pgdata: Path) -> None:
    (pgdata / "pg_hba.conf").write_text(_PG_HBA_TEXT, encoding="utf-8")


def _write_cluster_conf(pgdata: Path, port: int) -> None:
    """写入/更新独立集群配置块：只监听 127.0.0.1、指定端口、关闭落盘同步（合成数据可重建）。"""
    conf_path = pgdata / "postgresql.conf"
    text = conf_path.read_text(encoding="utf-8") if conf_path.exists() else ""
    text = _CONF_BLOCK_RE.sub("\n", text).rstrip("\n")
    block = (
        "# --- fde-sim-pg begin ---\n"
        "# isolated synthetic cluster: loopback only, independent port, no fsync\n"
        "listen_addresses = '127.0.0.1'\n"
        f"port = {port}\n"
        "max_connections = 20\n"
        "shared_buffers = '128MB'\n"
        "fsync = off\n"
        "synchronous_commit = off\n"
        "full_page_writes = off\n"
        "logging_collector = off\n"
        "log_min_messages = warning\n"
        "lc_messages = 'C'\n"
        "jit = off\n"
        "# --- fde-sim-pg end ---\n"
    )
    conf_path.write_text(text + "\n\n" + block, encoding="utf-8")


def _write_cluster_meta(paths: dict[str, Path], port: int, pg_major: str) -> None:
    meta = {
        "format_version": 1,
        "port": port,
        "database": SIM_DB_NAME,
        "data_dir": "data",
        "pg_major": pg_major,
    }
    paths["meta"].write_text(
        json.dumps(meta, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _init_cluster(pg_bin: Path, paths: dict[str, Path], port: int) -> bool:
    """若独立集群不存在则 initdb（trust 仅限本机循环），并更新端口配置。"""
    data = paths["data"]
    if (data / "PG_VERSION").is_file():
        return False
    if data.exists() and any(data.iterdir()):
        raise SimPgError(f"数据目录 {data} 非空且不是 PostgreSQL 集群；拒绝覆盖")
    paths["root"].mkdir(parents=True, exist_ok=True)
    cmd = [
        str(tool_path(pg_bin, "initdb")),
        "-D", str(data),
        "-U", "postgres",
        "-A", "trust",
        "-E", "UTF8",
        "--locale=C",
        "--no-sync",
    ]
    res = _run_tool(cmd, timeout=180)
    if res.returncode != 0:
        raise SimPgError(
            f"initdb 失败（exit {res.returncode}）：{_short(res.stderr or res.stdout, 200)}"
        )
    _write_pg_hba(data)
    _write_cluster_conf(data, port)
    _write_cluster_meta(paths, port, _read_pg_version(data))
    return True


def _start_cluster(pg_bin: Path, paths: dict[str, Path], port: int) -> bool:
    """启动独立集群；已在本端口运行则复用；端口被占用则报错且不触碰占用进程。"""
    data = paths["data"]
    if _cluster_running(pg_bin, data):
        running_port = _read_running_port(data)
        if running_port is not None and running_port != port:
            raise SimPgError(
                f"模拟集群已在端口 {running_port} 运行；请先 stop 或沿用同一端口（请求 {port}）"
            )
        return False
    if _port_in_use(port):
        raise SimPgError(f"端口 {port} 已被占用；拒绝启动独立模拟集群（不会触碰占用进程）")
    _write_cluster_conf(data, port)
    cmd = [
        str(tool_path(pg_bin, "pg_ctl")),
        "start",
        "-D", str(data),
        "-l", str(paths["log"]),
        "-w",
        "-t",
        "60",
    ]
    rc = _run_detached(cmd, timeout=120)
    if rc != 0:
        raise SimPgError(f"pg_ctl start 失败（exit {rc}）：{_log_tail(paths['log'])}")
    running_port = _read_running_port(data)
    if running_port is not None and running_port != port:
        raise SimPgError(f"模拟集群启动端口异常：{running_port} != {port}")
    _write_cluster_meta(paths, port, _read_pg_version(data))
    return True


def _stop_cluster(pg_bin: Path, pgdata: Path) -> bool:
    """只停止由 --data-dir 指定的独立集群；返回是否实际执行了停止。"""
    if not (pgdata / "PG_VERSION").is_file():
        return False
    if not _cluster_running(pg_bin, pgdata):
        return False
    cmd = [
        str(tool_path(pg_bin, "pg_ctl")),
        "stop",
        "-D",
        str(pgdata),
        "-m",
        "fast",
        "-w",
        "-t",
        "60",
    ]
    rc = _run_detached(cmd, timeout=120)
    if rc != 0 and _cluster_running(pg_bin, pgdata):
        raise SimPgError(f"pg_ctl stop 失败（exit {rc}）")
    return True


class PgRunner:
    """通过本机 psql 子进程访问独立模拟集群（只连 127.0.0.1:<port>，本地 trust 无密码）。"""

    def __init__(self, pg_bin: Path, port: int) -> None:
        self.pg_bin = pg_bin
        self.port = validate_port(port)

    def _cmd(self, database: str, *extra: str) -> list[str]:
        return [
            str(tool_path(self.pg_bin, "psql")),
            "-X",
            "-q",
            "-t",
            "-A",
            "-v",
            "ON_ERROR_STOP=1",
            "-h",
            "127.0.0.1",
            "-p",
            str(self.port),
            "-U",
            "postgres",
            "-d",
            database,
            *extra,
        ]

    def run_sql(self, database: str, sql: str, *, timeout: float = 120) -> str:
        res = _run_tool(self._cmd(database), timeout=timeout, input_text=sql)
        if res.returncode != 0:
            detail = _short(res.stderr or res.stdout, 200)
            raise SimPgError(f"psql 执行失败（exit {res.returncode}）：{detail}")
        return res.stdout

    def query_scalar(self, database: str, sql: str, *, timeout: float = 60) -> str:
        res = _run_tool(self._cmd(database, "-c", sql), timeout=timeout)
        if res.returncode != 0:
            detail = _short(res.stderr or res.stdout, 200)
            raise SimPgError(f"psql 查询失败（exit {res.returncode}）：{detail}")
        return res.stdout.strip()

    def query_json(self, database: str, sql: str, *, timeout: float = 60) -> Any:
        text = self.query_scalar(database, sql, timeout=timeout)
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise SimPgError(f"无法解析 psql JSON 输出：{exc.msg}") from None


# ---------------------------------------------------------------------------
# run 流程
# ---------------------------------------------------------------------------
def _display_path(path: Path) -> str:
    try:
        return Path(path).resolve().relative_to(REPO_ROOT).as_posix()
    except (OSError, ValueError):
        return str(path)


def _reset_sim_database(runner: PgRunner) -> None:
    """重建 bandi_sim（只操作独立集群内的模拟库）。"""
    runner.run_sql("postgres", f"DROP DATABASE IF EXISTS {SIM_DB_NAME} WITH (FORCE);", timeout=60)
    runner.run_sql("postgres", f"CREATE DATABASE {SIM_DB_NAME};", timeout=60)


def _collect_tables(runner: PgRunner) -> tuple[dict[str, dict[str, Any]], dict[str, int]]:
    catalog = runner.query_json(SIM_DB_NAME, CATALOG_SQL)
    tables = build_tables_mapping(catalog)
    missing = sorted(set(TABLE_SPECS) - set(tables))
    if missing:
        raise SimPgError("模拟库缺少表: " + ", ".join(missing))
    for table, spec in TABLE_SPECS.items():
        names = {idx["name"] for idx in tables[table]["indexes"]}
        for idx in spec["declared_indexes"]:
            if idx["name"] not in names:
                raise SimPgError(f"模拟库缺少索引: {table}.{idx['name']}")

    raw_counts = runner.query_json(SIM_DB_NAME, ROW_COUNTS_SQL)
    if not isinstance(raw_counts, list):
        raise SimPgError("行数查询结果不是 JSON 数组")
    row_counts: dict[str, int] = {}
    for item in raw_counts:
        if not isinstance(item, dict) or not isinstance(item.get("table_name"), str):
            raise SimPgError("行数查询结果格式非法")
        rows = item.get("rows")
        if isinstance(rows, bool) or not isinstance(rows, int):
            raise SimPgError("行数查询结果 rows 必须是整数")
        row_counts[item["table_name"]] = rows
    for table, spec in TABLE_SPECS.items():
        if row_counts.get(table, 0) < spec.get("min_rows", 1):
            raise SimPgError(f"表 {table} 行数不足：{row_counts.get(table, 0)}")
    return tables, dict(sorted(row_counts.items()))


def _parse_explain_output(text: str) -> Any:
    """从 psql 输出中截取 EXPLAIN JSON 数组（容忍前置空行/命令标签）。"""
    stripped = text.strip()
    start = stripped.find("[")
    if start < 0:
        raise SimPgError("EXPLAIN 输出不是 JSON 数组")
    try:
        return json.loads(stripped[start:])
    except json.JSONDecodeError as exc:
        raise SimPgError(f"EXPLAIN JSON 解析失败：{exc.msg}") from None


def _collect_plans(runner: PgRunner, raw_dir: Path) -> dict[str, list[dict[str, Any]]]:
    """SELECT 执行真实 EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)；非 SELECT 不执行、plan=[]。"""
    plans: dict[str, list[dict[str, Any]]] = {}
    raw_dir.mkdir(parents=True, exist_ok=True)
    for spec in WORKLOAD:
        query_id = spec["query_id"]
        if spec["statement_type"] != "select":
            # 写/DDL 只作为文本负例：绝不执行
            plans[query_id] = []
            continue
        explain_sql = "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + spec["sql"]
        text = runner.run_sql(
            SIM_DB_NAME,
            "SET statement_timeout = '30s';\n" + explain_sql + ";\n",
            timeout=90,
        )
        raw = _parse_explain_output(text)
        (raw_dir / f"{query_id}.json").write_text(
            json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        plans[query_id] = normalize_explain_plan(raw, workload_table_meta(spec))
    return plans


def _write_bundle_files(
    bundle_dir: Path,
    tables: dict[str, dict[str, Any]],
    query_records: list[dict[str, Any]],
    gt_rows: list[dict[str, Any]],
) -> None:
    bundle_dir.mkdir(parents=True, exist_ok=True)
    (bundle_dir / "meta.json").write_text(
        json.dumps(SIM_META, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (bundle_dir / "tables.json").write_text(
        json.dumps(tables, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    (bundle_dir / "queries.jsonl").write_text(
        "".join(json.dumps(rec, ensure_ascii=False) + "\n" for rec in query_records),
        encoding="utf-8",
    )
    (bundle_dir / "ground_truth.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in gt_rows),
        encoding="utf-8",
    )


def _evaluate_bundle(
    bundle_dir: Path, gt_rows: list[dict[str, Any]]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """用现有入口读取 bundle → build_review；并复用 evaluate_cases 算 metrics/negative_controls。"""
    try:
        loaded = ir.load_review_input(bundle_dir)
        review = ir.build_review(loaded)
    except ir.IndexReviewError as exc:
        raise SimPgError(f"bundle 校验失败：{exc}") from None
    if loaded.get("source") != "synthetic":
        raise SimPgError("bundle source 必须是 synthetic")
    gt_by_id = {row["query_id"]: row for row in gt_rows}
    cases: list[dict[str, Any]] = []
    for rec in loaded["queries"]:
        gt = gt_by_id.get(rec["query_id"])
        if gt is None:
            raise SimPgError(f"ground truth 缺少 {rec['query_id']}")
        cases.append(
            {
                "case_id": rec["query_id"],
                "source": "synthetic",
                "sql": rec.get("sql", ""),
                "statement_type": rec["statement_type"],
                "tables": loaded["tables"],
                "plan": rec["plan"],
                "ground_truth": {
                    "expected_action": gt["expected_action"],
                    "expected_recommendations": gt["expected_recommendations"],
                },
            }
        )
    try:
        evaluation = ia.evaluate_cases(cases)
    except ia.IndexExperimentError as exc:
        raise SimPgError(f"评估输入非法：{exc}") from None
    return loaded, {"review": review, "evaluation": evaluation}


def _assemble_report(
    *,
    batch: str,
    port: int,
    server_version: str,
    cluster_dir: Path,
    bundle_dir: Path,
    report_path: Path,
    tables: dict[str, dict[str, Any]],
    row_counts: dict[str, int],
    query_records: list[dict[str, Any]],
    gt_rows: list[dict[str, Any]],
    review: dict[str, Any],
    evaluation: dict[str, Any],
) -> dict[str, Any]:
    return {
        **build_report_header(batch),
        "bundle_path": _display_path(bundle_dir),
        "ground_truth_path": _display_path(bundle_dir / "ground_truth.jsonl"),
        "raw_explain_dir": _display_path(bundle_dir / "raw_explain"),
        "review_report_path": _display_path(report_path),
        "bundle_load_ok": True,
        "database": {
            "engine": "postgresql",
            "server_version": server_version,
            "host": "127.0.0.1",
            "port": port,
            "database": SIM_DB_NAME,
            "isolated_cluster_dir": _display_path(cluster_dir),
        },
        "table_rows": dict(sorted(row_counts.items())),
        "table_row_estimates": {
            name: tables[name]["row_estimate"] for name in sorted(tables)
        },
        "query_count": len(query_records),
        "select_query_count": sum(
            1 for rec in query_records if rec["statement_type"] == "select"
        ),
        "non_select_query_count": sum(
            1 for rec in query_records if rec["statement_type"] != "select"
        ),
        "case_count": len(evaluation["cases"]),
        "ground_truth_count": len(gt_rows),
        "write_queries_executed": False,
        "counterfactual_ddl_executed": False,
        "review_id": review["review_id"],
        "input_sha256": review["input_sha256"],
        "review": review,
        "metrics": evaluation["metrics"],
        "negative_controls": evaluation["negative_controls"],
        "cases": evaluation["cases"],
    }


def cmd_run(args: argparse.Namespace) -> int:
    port = validate_port(args.port)
    batch = validate_batch(args.batch)
    pg_bin = resolve_pg_bin(args.pg_bin or None)
    cluster_dir = Path(args.data_dir) if args.data_dir else DEFAULT_CLUSTER_DIR
    out_root = Path(args.out_dir) if args.out_dir else DEFAULT_OUT_ROOT
    paths = _cluster_paths(cluster_dir)
    _guard_forbidden_cluster(paths["data"], paths["meta"])

    _init_cluster(pg_bin, paths, port)

    stopped = False
    try:
        _start_cluster(pg_bin, paths, port)
        runner = PgRunner(pg_bin, port)
        server_version = runner.query_scalar("postgres", "SHOW server_version;")

        _reset_sim_database(runner)
        runner.run_sql(SIM_DB_NAME, build_schema_sql(), timeout=120)
        runner.run_sql(SIM_DB_NAME, build_load_sql(), timeout=300)

        tables, row_counts = _collect_tables(runner)

        batch_dir = out_root / batch
        bundle_dir = batch_dir / "bundle"
        raw_dir = bundle_dir / "raw_explain"
        plans = _collect_plans(runner, raw_dir)
        query_records = [
            build_query_record(spec, plans[spec["query_id"]]) for spec in WORKLOAD
        ]
        gt_rows = build_ground_truth_rows()
        _write_bundle_files(bundle_dir, tables, query_records, gt_rows)

        _loaded, result = _evaluate_bundle(bundle_dir, gt_rows)
        review = result["review"]
        evaluation = result["evaluation"]

        report_path = batch_dir / "review_report.json"
        report = _assemble_report(
            batch=batch,
            port=port,
            server_version=server_version,
            cluster_dir=cluster_dir,
            bundle_dir=bundle_dir,
            report_path=report_path,
            tables=tables,
            row_counts=row_counts,
            query_records=query_records,
            gt_rows=gt_rows,
            review=review,
            evaluation=evaluation,
        )
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        cluster_state = "running"
        if not args.keep_running:
            _stop_cluster(pg_bin, paths["data"])
            stopped = True
            cluster_state = "stopped"
        for line in format_summary(report, cluster_state=cluster_state):
            print(line)
        return 0
    finally:
        if not args.keep_running and not stopped:
            try:
                _stop_cluster(pg_bin, paths["data"])
            except Exception:  # noqa: BLE001 — 收尾失败不掩盖原始错误
                pass


def cmd_stop(args: argparse.Namespace) -> int:
    pg_bin = resolve_pg_bin(args.pg_bin or None)
    cluster_dir = Path(args.data_dir) if args.data_dir else DEFAULT_CLUSTER_DIR
    paths = _cluster_paths(cluster_dir)
    _guard_forbidden_cluster(paths["data"], paths["meta"])
    if not (paths["data"] / "PG_VERSION").is_file():
        print(f"模拟集群未初始化: {cluster_dir}")
        return 0
    stopped = _stop_cluster(pg_bin, paths["data"])
    print("模拟集群已停止" if stopped else "模拟集群未运行")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    pg_bin = resolve_pg_bin(args.pg_bin or None)
    cluster_dir = Path(args.data_dir) if args.data_dir else DEFAULT_CLUSTER_DIR
    paths = _cluster_paths(cluster_dir)
    _guard_forbidden_cluster(paths["data"], paths["meta"])
    initialized = (paths["data"] / "PG_VERSION").is_file()
    running = initialized and _cluster_running(pg_bin, paths["data"])
    port = _read_running_port(paths["data"]) if running else _read_meta_port(paths["meta"])
    print(f"initialized: {str(initialized).lower()}")
    print(f"running: {str(running).lower()}")
    print(f"port: {port if port is not None else 'n/a'}")
    print(f"data_dir: {cluster_dir}")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fde_sim_pg.py",
        description=(
            "FDE 本地模拟 PostgreSQL 业务库 + 真实 EXPLAIN 驱动的 synthetic 回放基准。"
            "只使用纯合成数据；独立集群默认 var/fde-sim-pg（仅 127.0.0.1，默认端口 55433）；"
            "禁止连接/停止/写 5432 与 55432；写/DDL 只作负例文本不执行；"
            "结果 source=synthetic、l3_acceptance=false、非真实 L3/无独立 DBA 复核。"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser(
        "run",
        help="一条命令：建独立集群→灌合成数据→真实 EXPLAIN→synthetic bundle+评估报告→默认停集群",
        description=(
            "初始化/启动独立模拟集群（默认 var/fde-sim-pg，仅 127.0.0.1），重建 bandi_sim 数据库，"
            "建表/索引并灌入纯合成数据，ANALYZE 后对 SELECT 执行真实 EXPLAIN (ANALYZE, BUFFERS, "
            "FORMAT JSON)，生成 var/fde-sim/<batch>/bundle（meta/tables/queries/ground_truth/"
            "raw_explain）与 review_report.json。默认结束停止集群；--keep-running 保留。"
            "结果非真实 L3、无独立 DBA 复核；写/DDL 不执行。"
        ),
    )
    p_run.add_argument(
        "--pg-bin",
        default="",
        help=(
            "PostgreSQL 二进制目录（需含 initdb/pg_ctl/psql/postgres；"
            r"默认自动查找 C:\Users\38628\.pg0\installation\18.1.0\bin，其次 PATH）"
        ),
    )
    p_run.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"独立模拟集群端口（默认 {DEFAULT_PORT}；禁止 5432/55432）",
    )
    p_run.add_argument(
        "--batch", default="sim-001", help="批次名（输出 var/fde-sim/<batch>/）"
    )
    p_run.add_argument(
        "--data-dir", default="", help="独立集群根目录（默认 var/fde-sim-pg）"
    )
    p_run.add_argument(
        "--out-dir", default="", help="输出根目录（默认 var/fde-sim）"
    )
    p_run.add_argument(
        "--keep-running",
        action="store_true",
        help="运行后保留独立集群（默认停止）",
    )
    p_run.set_defaults(func=cmd_run)

    p_stop = sub.add_parser(
        "stop", help="停止独立模拟集群（只按 --data-dir 定位，不触碰其它实例）"
    )
    p_stop.add_argument(
        "--data-dir", default="", help="独立集群根目录（默认 var/fde-sim-pg）"
    )
    p_stop.add_argument("--pg-bin", default="", help="PostgreSQL 二进制目录（默认自动查找）")
    p_stop.set_defaults(func=cmd_stop)

    p_status = sub.add_parser("status", help="查看独立模拟集群状态")
    p_status.add_argument(
        "--data-dir", default="", help="独立集群根目录（默认 var/fde-sim-pg）"
    )
    p_status.add_argument("--pg-bin", default="", help="PostgreSQL 二进制目录（默认自动查找）")
    p_status.set_defaults(func=cmd_status)

    return parser


def _ensure_utf8_console() -> None:
    """Windows 控制台默认编码下中文易乱码：可用时把 stdout/stderr 切到 UTF-8。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8")
            except Exception:  # noqa: BLE001 — 仅影响显示，失败不中断
                pass


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_console()
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        # argparse --help 正常退出 0；参数错误直接沿用其退出码
        return int(exc.code or 0)
    try:
        return int(args.func(args))
    except SimPgError as exc:
        print(f"错误：{_short(exc)}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 — CLI 统一兜底，不打印 traceback
        print(f"错误：{type(exc).__name__}: {_short(exc)}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
