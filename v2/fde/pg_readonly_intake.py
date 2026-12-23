"""只读 PostgreSQL 采样脱敏转换与 L3 入场包生成器（v0.2-d / D-027）。

安全与诚实边界：
- 纯标准库、零数据库写入：默认仅提供离线转换内核，绝不连接未授权数据库；
- 端口红线：`FORBIDDEN_PG_PORTS = frozenset({5432, 55432})`（严禁触碰常见生产/本机主库端口）；
- SQL 脱敏：`sanitize_sql_literals` 将单引号字面量替换为 `'<STR>'`、纯数字常量替换为 `<NUM>`，
  严防原始客户数据进入回放包；
- 只读护栏：复用 `v2.fde.index_advisor._sql_has_write_or_ddl` 识别并标记写/DDL（绝不跳过或伪造）；
- 严守 L3 诚实口径：生成的 `manifest.json` 默认 `dba_review.decision="pending"`、
  `contains_raw_customer_data=False`，产物汇总显式返回 `l3_acceptance=False`、`dba_reviewed=False`；
  只有经独立 DBA 离线复核标注 `ground_truth.jsonl` 并签认 `decision="approved"` 后，
  才能通过 `v2.fde.l3_replay.load_replay_package` 入场校验。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import index_advisor as ia
from . import l3_replay
from .fs_lock import atomic_write_json

#: 禁止自动连接的 PostgreSQL 敏感端口（常见生产/本机主库端口，与 scripts/fde_sim_pg.py 同口径）
FORBIDDEN_PG_PORTS: frozenset[int] = frozenset({5432, 55432})

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_NUM_LITERAL_RE = re.compile(r"(?<![A-Za-z0-9_])(\d+(?:\.\d+)?)(?![A-Za-z0-9_])")
_IDENT_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\b")


class PgIntakeError(ValueError):
    """只读 PG 采样校验或脱敏转换错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def validate_readonly_pg_target(host: str, port: int) -> dict[str, Any]:
    """校验只读采样目标地址（硬拒绝 5432/55432 端口与非法主机）。"""
    clean_host = str(host or "").strip()
    if not clean_host or any(ch.isspace() for ch in clean_host):
        raise PgIntakeError("invalid_target", "host 不能为空或包含空白")
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise PgIntakeError("invalid_target", "port 必须是 1..65535 的整数")
    if port in FORBIDDEN_PG_PORTS:
        raise PgIntakeError(
            "forbidden_port",
            f"端口 {port} 在禁止触碰名单 {sorted(FORBIDDEN_PG_PORTS)} 内，必须使用隔离只读实例端口",
        )
    return {"host": clean_host, "port": port, "readonly_enforced": True}


_DOLLAR_TAG_RE = re.compile(r"\$[A-Za-z_0-9]*\$")


def sanitize_sql_literals(sql: str) -> str:
    """脱敏 SQL 中的单引号、PostgreSQL dollar-quoted（$$...$$ / $tag$...$tag$）与数字字面量。"""
    if not isinstance(sql, str):
        raise PgIntakeError("invalid", "sql 必须是字符串")
    out: list[str] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if ch == "-" and nxt == "-":
            nl = sql.find("\n", i + 2)
            out.append(" ")
            i = n if nl < 0 else nl + 1
            continue
        if ch == "/" and nxt == "*":
            end = sql.find("*/", i + 2)
            out.append(" ")
            i = n if end < 0 else end + 2
            continue
        if ch == "'":
            i += 1
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            out.append("'<STR>'")
            continue
        if ch == "$":
            m_tag = _DOLLAR_TAG_RE.match(sql, i)
            if m_tag:
                tag = m_tag.group(0)
                end_pos = sql.find(tag, m_tag.end())
                out.append("'<STR>'")
                i = n if end_pos < 0 else end_pos + len(tag)
                continue
        out.append(ch)
        i += 1
    no_str = "".join(out)
    return _NUM_LITERAL_RE.sub("<NUM>", no_str).strip()


def _extract_columns_from_expr(expr: Any, schema_cols: Sequence[str]) -> list[str]:
    if not isinstance(expr, str) or not expr.strip():
        return []
    valid = {str(c).lower(): str(c) for c in schema_cols}
    found: list[str] = []
    for match in _IDENT_RE.finditer(expr):
        key = match.group(1).lower()
        if key in valid and valid[key] not in found:
            found.append(valid[key])
    return found


_QUALIFIED_IDENT_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\b")
_JOIN_NODE_STRATEGIES: dict[str, str] = {
    "nested loop": "nested_loop",
    "hash join": "hash_join",
    "merge join": "merge_join",
}


def _collect_alias_map(root_node: Mapping[str, Any]) -> dict[str, str]:
    """收集 EXPLAIN 树中 Alias → Relation Name 映射（供多表 JOIN 条件列精准归属）。"""
    aliases: dict[str, str] = {}

    def _scan(node: Mapping[str, Any]) -> None:
        rel = str(node.get("Relation Name") or "").strip()
        alias = str(node.get("Alias") or "").strip()
        if rel:
            aliases[rel.lower()] = rel
            if alias:
                aliases[alias.lower()] = rel
        children = node.get("Plans")
        if isinstance(children, list):
            for child in children:
                if isinstance(child, Mapping):
                    _scan(child)

    _scan(root_node)
    return aliases


def _extract_join_cols_for_table(
    exprs: Sequence[str],
    table_name: str,
    schema_cols: Sequence[str],
    alias_map: Mapping[str, str],
    *,
    node_alias: str = "",
) -> list[str]:
    """从父节点 Hash Cond / Merge Cond / Join Filter 精准提取属于目标表的连接列。

    v0.7 P2-3：
    - 若表达式包含任何限定列（`alias.col`），绝不回退裸列名匹配（避免三表同名列串表）；
    - 若当前扫描节点有明确 `node_alias`，自连接时仅归属匹配该别名的列。
    """
    valid = {str(c).lower(): str(c) for c in schema_cols}
    alias_low = str(node_alias or "").strip().lower()
    table_low = str(table_name or "").strip().lower()
    found: list[str] = []
    for expr in exprs:
        if not isinstance(expr, str) or not expr.strip():
            continue
        qualified_matches = list(_QUALIFIED_IDENT_RE.finditer(expr))
        if qualified_matches:
            for m in qualified_matches:
                prefix = m.group(1).lower()
                col_key = m.group(2).lower()
                if col_key not in valid:
                    continue
                if alias_low:
                    belongs = prefix == alias_low or (alias_low == table_low and alias_map.get(prefix, "") == table_name)
                else:
                    belongs = alias_map.get(prefix, "") == table_name
                if belongs and valid[col_key] not in found:
                    found.append(valid[col_key])
            continue
        # 仅当表达式完全没有限定别名时，才对裸列名做单表兜底匹配
        for m in _IDENT_RE.finditer(expr):
            col_key = m.group(1).lower()
            if col_key in valid and valid[col_key] not in found:
                found.append(valid[col_key])
    return found


def parse_pg_explain_plan(
    explain_json: Any,
    tables: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """将 PostgreSQL `EXPLAIN (FORMAT JSON)` 计划树转换为 `index_advisor` 标准节点列表（支持多表 JOIN 下推）。"""
    root_node: Any = explain_json
    if isinstance(root_node, list) and root_node:
        root_node = root_node[0]
    if isinstance(root_node, dict) and isinstance(root_node.get("Plan"), dict):
        root_node = root_node["Plan"]
    if not isinstance(root_node, dict):
        raise PgIntakeError("invalid_explain", "explain_json 必须是 PostgreSQL EXPLAIN JSON 对象或单元素数组")

    alias_map = _collect_alias_map(root_node)
    nodes: list[dict[str, Any]] = []

    def _walk(
        node: Mapping[str, Any],
        inherited_sort: list[str],
        inherited_join_exprs: list[str],
        join_role: str,
        join_strategy: str,
    ) -> None:
        node_type = str(node.get("Node Type") or "").strip()
        node_type_low = node_type.lower()
        sort_keys = list(inherited_sort)
        if node_type_low == "sort" and isinstance(node.get("Sort Key"), list):
            sort_keys = [str(k) for k in node["Sort Key"] if isinstance(k, str)]

        next_join_exprs = list(inherited_join_exprs)
        next_strategy = join_strategy
        if node_type_low in _JOIN_NODE_STRATEGIES:
            next_strategy = _JOIN_NODE_STRATEGIES[node_type_low]
            for cond_key in ("Hash Cond", "Merge Cond", "Join Filter"):
                cond_val = node.get(cond_key)
                if isinstance(cond_val, str) and cond_val.strip():
                    next_join_exprs.append(cond_val.strip())

        rel = str(node.get("Relation Name") or "").strip()
        if rel:
            tdef = tables.get(rel) or {}
            schema_cols = list(tdef.get("columns") or [])
            row_est = tdef.get("row_estimate")
            plan_rows = node.get("Plan Rows")
            rows_val = int(plan_rows) if isinstance(plan_rows, (int, float)) and not isinstance(plan_rows, bool) else None
            selectivity: float | None = None
            if (
                rows_val is not None
                and isinstance(row_est, (int, float))
                and not isinstance(row_est, bool)
                and row_est > 0
            ):
                selectivity = round(min(1.0, max(0.0, rows_val / float(row_est))), 6)

            filter_cols = _extract_columns_from_expr(node.get("Filter"), schema_cols)
            local_join_exprs = [
                str(node.get(k))
                for k in ("Index Cond", "Hash Cond", "Merge Cond", "Recheck Cond")
                if isinstance(node.get(k), str) and str(node.get(k)).strip()
            ]
            node_alias = str(node.get("Alias") or "").strip()
            join_cols = _extract_join_cols_for_table(
                [*next_join_exprs, *local_join_exprs],
                rel,
                schema_cols,
                alias_map,
                node_alias=node_alias,
            )
            order_cols: list[str] = []
            for sk in sort_keys:
                for col in _extract_columns_from_expr(sk, schema_cols):
                    if col not in order_cols:
                        order_cols.append(col)

            item: dict[str, Any] = {
                "node_type": node_type or "Seq Scan",
                "table": rel,
                "filter_columns": filter_cols,
                "join_columns": join_cols,
                "order_columns": order_cols,
            }
            if rows_val is not None:
                item["rows"] = rows_val
            if selectivity is not None:
                item["selectivity"] = selectivity
            if join_role in ("outer", "inner"):
                item["join_role"] = join_role
            if next_strategy:
                item["join_strategy"] = next_strategy
            nodes.append(item)

        children = node.get("Plans")
        if isinstance(children, list):
            for child in children:
                if isinstance(child, Mapping):
                    child_rel = str(child.get("Parent Relationship") or "").strip().lower()
                    child_role = child_rel if child_rel in ("outer", "inner") else join_role
                    _walk(child, sort_keys, next_join_exprs, child_role, next_strategy)

    _walk(root_node, [], [], "", "")
    return nodes


def _sha256_file(path: Path) -> tuple[str, int]:
    raw = path.read_bytes()
    return hashlib.sha256(raw).hexdigest(), len(raw)


def build_desensitized_intake_package(
    raw_capture: Mapping[str, Any],
    out_dir: Path,
    *,
    package_id: str,
    source_system: str,
    owner: str,
    window_start: str,
    window_end: str,
    anonymization_method: str = "sql_literal_redaction_v1",
    anonymization_reviewer: str,
    dba_reviewer: str = "TBD",
    dba_role: str = "DBA",
    dba_decision: str = "pending",
    engine: str = "postgresql",
) -> dict[str, Any]:
    """将只读 PG 采样数据转换为标准 5 文件脱敏回放入场包。

    raw_capture 结构：
    - ``tables``: ``{table_name: {row_estimate, columns, indexes}}``
    - ``queries``: ``[{query_id, statement_type, sql, explain_json? , plan?, expected_action?, expected_recommendations?}]``

    诚实口径：
    - 默认 ``dba_decision="pending"``（待独立 DBA 复核签认），绝不自动写 ``approved``；
    - 恒返回 ``l3_acceptance=False``、``dba_reviewed=False``。
    """
    pid = str(package_id or "").strip()
    if not pid or not _SAFE_ID_RE.match(pid):
        raise PgIntakeError("invalid", "package_id 必须是合法标识")
    if dba_decision not in ("pending", "approved", "rejected"):
        raise PgIntakeError("invalid", "dba_decision 必须是 pending / approved / rejected")
    if not isinstance(raw_capture, Mapping):
        raise PgIntakeError("invalid", "raw_capture 必须是对象")

    tables = raw_capture.get("tables")
    raw_queries = raw_capture.get("queries")
    if not isinstance(tables, Mapping) or not tables:
        raise PgIntakeError("invalid", "raw_capture.tables 必须是非空对象")
    if not isinstance(raw_queries, Sequence) or isinstance(raw_queries, (str, bytes)) or not raw_queries:
        raise PgIntakeError("invalid", "raw_capture.queries 必须是非空列表")

    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)

    meta = {
        "format_version": 1,
        "source": l3_replay.REPLAY_SOURCE,
        "engine": str(engine or "postgresql").strip() or "postgresql",
    }
    atomic_write_json(dest / "meta.json", meta, ensure_ascii=False, indent=2)
    atomic_write_json(dest / "tables.json", dict(tables), ensure_ascii=False, indent=2)

    q_lines: list[str] = []
    gt_lines: list[str] = []
    seen_qids: set[str] = set()
    rejected_readonly_count = 0

    for idx, q in enumerate(raw_queries):
        if not isinstance(q, Mapping):
            raise PgIntakeError("invalid", f"queries[{idx}] 必须是对象")
        qid = str(q.get("query_id") or "").strip()
        if not qid or qid in seen_qids:
            raise PgIntakeError("invalid", f"queries[{idx}].query_id 缺失或重复")
        seen_qids.add(qid)
        raw_sql = str(q.get("sql") or "")
        safe_sql = sanitize_sql_literals(raw_sql)
        stmt_type = str(q.get("statement_type") or "select").strip().lower()
        is_write = stmt_type != "select" or ia._sql_has_write_or_ddl(raw_sql)
        if is_write:
            rejected_readonly_count += 1

        if isinstance(q.get("plan"), list):
            plan_nodes = list(q["plan"])
        elif q.get("explain_json") is not None:
            plan_nodes = parse_pg_explain_plan(q["explain_json"], tables)
        else:
            plan_nodes = []

        # 若 EXPLAIN 未提取到列且是合法只读 SELECT，用纯词法提取器补充到第一张匹配表（不覆盖显式 plan 列）
        if not is_write and safe_sql and plan_nodes:
            for node in plan_nodes:
                if (
                    not node.get("filter_columns")
                    and not node.get("join_columns")
                    and not node.get("order_columns")
                    and node.get("table") in tables
                ):
                    cols = list((tables[node["table"]] or {}).get("columns") or [])
                    extracted = ia.extract_sql_predicates(safe_sql, cols)
                    node["join_columns"] = extracted["join_columns"]
                    node["filter_columns"] = extracted["filter_columns"]
                    node["order_columns"] = extracted["order_columns"]

        q_record = {
            "query_id": qid,
            "statement_type": stmt_type,
            "sql": safe_sql,
            "plan": plan_nodes,
        }
        q_lines.append(json.dumps(q_record, ensure_ascii=False, sort_keys=True))

        # Ground truth 默认需独立 DBA 填写；写操作默认预期 reject_readonly
        expected_action = str(q.get("expected_action") or ("reject_readonly" if is_write else "no_action"))
        if expected_action not in l3_replay.VALID_EXPECTED_ACTIONS:
            raise PgIntakeError("invalid", f"queries[{idx}].expected_action 非法")
        expected_recs = list(q.get("expected_recommendations") or [])
        gt_record = {
            "query_id": qid,
            "expected_action": expected_action,
            "expected_recommendations": expected_recs,
        }
        gt_lines.append(json.dumps(gt_record, ensure_ascii=False, sort_keys=True))

    (dest / "queries.jsonl").write_text("\n".join(q_lines) + "\n", encoding="utf-8", newline="\n")
    (dest / "ground_truth.jsonl").write_text("\n".join(gt_lines) + "\n", encoding="utf-8", newline="\n")

    files_meta: dict[str, dict[str, Any]] = {}
    for fname in l3_replay.DATA_FILES:
        sha, size = _sha256_file(dest / fname)
        files_meta[fname] = {"sha256": sha, "bytes": size}

    now = _now_iso()
    manifest = {
        "format_version": l3_replay.L3_REPLAY_FORMAT_VERSION,
        "package_id": pid,
        "source_kind": l3_replay.REPLAY_SOURCE,
        "source_system": str(source_system or "").strip() or "pg-readonly",
        "owner": str(owner or "").strip() or "fde@local",
        "window": {"start": window_start, "end": window_end},
        "anonymization": {
            "method": anonymization_method,
            "reviewed_by": str(anonymization_reviewer or "").strip() or "fde@local",
            "reviewed_at": now,
        },
        "dba_review": {
            "reviewer": str(dba_reviewer or "TBD").strip() or "TBD",
            "role": str(dba_role or "DBA").strip() or "DBA",
            "reviewed_at": now,
            "decision": dba_decision,
        },
        "contains_raw_customer_data": False,
        "files": files_meta,
    }
    atomic_write_json(dest / l3_replay.MANIFEST_FILE, manifest, ensure_ascii=False, indent=2)

    return {
        "package_id": pid,
        "output_dir": str(dest),
        "query_count": len(q_lines),
        "rejected_readonly_count": rejected_readonly_count,
        "dba_decision": dba_decision,
        "dba_reviewed": False,
        "l3_acceptance": False,
        "files": files_meta,
    }


__all__ = [
    "FORBIDDEN_PG_PORTS",
    "PgIntakeError",
    "validate_readonly_pg_target",
    "sanitize_sql_literals",
    "parse_pg_explain_plan",
    "build_desensitized_intake_package",
]
