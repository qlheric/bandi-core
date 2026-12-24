"""FDE 索引顾问：自包含合成实验与回放评估框架（开发阶段，不冒充 L3）。

边界说明：
- 纯标准库、纯函数：不连接任何数据库、不执行 SQL/DDL、不调用外部命令或网络；
- 只基于导入的结构化事实（tables / plan / ground_truth）与确定性规则给出建议；
- ``sql`` 字段仅作证据展示，只扫描首个关键字判断是否明显为写/DDL，不做完整 SQL 解析；
- 所有评估输出显式标注 ``l3_acceptance=False`` / ``dba_reviewed=False``，
  合成基准不证明真实效果，不替代 DBA 复核与真实脱敏回放。
"""
from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

# ---- 确定性规则常量（改动需同步文档与 fixture 期望）----
MIN_TABLE_ROWS = 100_000
MAX_SELECTIVITY_FOR_INDEX = 0.30
MAX_INDEX_COLUMNS = 4
#: 单表已有索引数达到该阈值时，在推荐证据中附加写放大提醒，供 DBA 权衡（不改变推荐判定）。
HIGH_INDEX_COUNT_THRESHOLD = 6

VALID_SOURCES = ("synthetic", "desensitized_replay", "counterfactual")
VALID_EXPECTED_ACTIONS = ("recommend", "no_action", "reject_readonly")
WRITE_OR_DDL_KEYWORDS = frozenset(
    {
        "insert",
        "update",
        "delete",
        "create",
        "drop",
        "alter",
        "truncate",
        "grant",
        "revoke",
    }
)
# 预测 verdict 与 ground truth expected_action 的对应关系
VERDICT_TO_EXPECTED = {
    "recommended": "recommend",
    "no_action": "no_action",
    "rejected_readonly": "reject_readonly",
}
SCHEMA_VERSION = "fde-index-advisor-experiment-v1"
NON_CLAIMS = [
    "synthetic benchmark only; not historical L3 replay or DBA ground truth"
]
RATIO_RULE = (
    "分母为 0 时比率记 None（不记 0/1）；TP/FP/FN 按 (table, tuple(columns)) "
    "去重后精确匹配，列顺序敏感"
)


class IndexExperimentError(ValueError):
    """输入 case 非法、JSONL 解析失败或重复 case_id 等实验输入错误。"""


# ---------------------------------------------------------------------------
# 校验辅助
# ---------------------------------------------------------------------------
def _is_number(value: Any) -> bool:
    """判断是否为真正的数字（排除 bool）。"""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _require_str_list(
    value: Any, field: str, prefix: str, allow_missing: bool = True
) -> None:
    """校验可选/必填的字符串列表字段。"""
    if value is None:
        if allow_missing:
            return
        raise IndexExperimentError(prefix + f"{field} 不能为空")
    if not isinstance(value, list) or any(not isinstance(x, str) for x in value):
        raise IndexExperimentError(prefix + f"{field} 必须是字符串列表")


def _validate_case(case: Any) -> None:
    """宽松但确定性的 case 校验；不信任输入执行任何 SQL/命令。"""
    if not isinstance(case, dict):
        raise IndexExperimentError("case 必须是 JSON 对象")
    case_id = case.get("case_id")
    if not isinstance(case_id, str) or not case_id.strip():
        raise IndexExperimentError("case_id 必须是非空字符串")
    prefix = f"case[{case_id}] "

    source = case.get("source")
    if source not in VALID_SOURCES:
        raise IndexExperimentError(
            prefix + f"source 非法: {source!r}，允许 {VALID_SOURCES}"
        )

    statement_type = case.get("statement_type")
    if not isinstance(statement_type, str) or not statement_type.strip():
        raise IndexExperimentError(prefix + "statement_type 必须是非空字符串")

    sql = case.get("sql", "")
    if not isinstance(sql, str):
        raise IndexExperimentError(prefix + "sql 必须是字符串")

    tables = case.get("tables")
    if not isinstance(tables, dict):
        raise IndexExperimentError(prefix + "tables 必须是对象")
    for table_name, table_def in tables.items():
        if not isinstance(table_name, str) or not table_name.strip():
            raise IndexExperimentError(prefix + "tables 的表名必须是非空字符串")
        if not isinstance(table_def, dict):
            raise IndexExperimentError(prefix + f"tables[{table_name}] 必须是对象")
        row_estimate = table_def.get("row_estimate")
        if row_estimate is not None and not _is_number(row_estimate):
            raise IndexExperimentError(
                prefix + f"tables[{table_name}].row_estimate 必须是数字"
            )
        _require_str_list(
            table_def.get("columns"),
            f"tables[{table_name}].columns",
            prefix,
            allow_missing=True,
        )
        indexes = table_def.get("indexes", [])
        if indexes is None:
            indexes = []
        if not isinstance(indexes, list):
            raise IndexExperimentError(
                prefix + f"tables[{table_name}].indexes 必须是 list"
            )
        for idx_i, idx in enumerate(indexes):
            if not isinstance(idx, dict):
                raise IndexExperimentError(
                    prefix + f"tables[{table_name}].indexes[{idx_i}] 必须是对象"
                )
            _require_str_list(
                idx.get("columns"),
                f"tables[{table_name}].indexes[{idx_i}].columns",
                prefix,
                allow_missing=True,
            )

    plan = case.get("plan")
    if not isinstance(plan, list):
        raise IndexExperimentError(prefix + "plan 必须是 list")
    for node_i, node in enumerate(plan):
        if not isinstance(node, dict):
            raise IndexExperimentError(prefix + f"plan[{node_i}] 必须是对象")
        node_type = node.get("node_type")
        if node_type is not None and not isinstance(node_type, str):
            raise IndexExperimentError(prefix + f"plan[{node_i}].node_type 必须是字符串")
        table = node.get("table")
        if table is not None and not isinstance(table, str):
            raise IndexExperimentError(prefix + f"plan[{node_i}].table 必须是字符串")
        for field in ("filter_columns", "join_columns", "order_columns"):
            _require_str_list(
                node.get(field), f"plan[{node_i}].{field}", prefix, allow_missing=True
            )
        rows = node.get("rows")
        if rows is not None and not _is_number(rows):
            raise IndexExperimentError(prefix + f"plan[{node_i}].rows 必须是数字")
        selectivity = node.get("selectivity")
        if selectivity is not None and not _is_number(selectivity):
            raise IndexExperimentError(prefix + f"plan[{node_i}].selectivity 必须是数字")

    ground_truth = case.get("ground_truth")
    if not isinstance(ground_truth, dict):
        raise IndexExperimentError(prefix + "ground_truth 必须是对象")
    expected_action = ground_truth.get("expected_action")
    if expected_action not in VALID_EXPECTED_ACTIONS:
        raise IndexExperimentError(
            prefix
            + f"ground_truth.expected_action 非法: {expected_action!r}，"
            + f"允许 {VALID_EXPECTED_ACTIONS}"
        )
    expected_recs = ground_truth.get("expected_recommendations")
    if not isinstance(expected_recs, list):
        raise IndexExperimentError(
            prefix + "ground_truth.expected_recommendations 必须是 list"
        )
    for rec_i, rec in enumerate(expected_recs):
        if not isinstance(rec, dict):
            raise IndexExperimentError(
                prefix + f"ground_truth.expected_recommendations[{rec_i}] 必须是对象"
            )
        rec_table = rec.get("table")
        rec_columns = rec.get("columns")
        if not isinstance(rec_table, str) or not rec_table.strip():
            raise IndexExperimentError(
                prefix + f"ground_truth.expected_recommendations[{rec_i}].table 非法"
            )
        if (
            not isinstance(rec_columns, list)
            or not rec_columns
            or any(not isinstance(c, str) or not c.strip() for c in rec_columns)
        ):
            raise IndexExperimentError(
                prefix
                + f"ground_truth.expected_recommendations[{rec_i}].columns 必须是非空字符串列表"
            )


# ---------------------------------------------------------------------------
# 确定性只读规则
# ---------------------------------------------------------------------------
def _sql_first_keyword(sql: str) -> str:
    """取 SQL 首个关键字（跳过前导空白与 -- / /* */ 注释），仅用于明显写操作判定。"""
    text = sql
    while True:
        text = text.lstrip()
        if text.startswith("--"):
            newline = text.find("\n")
            text = "" if newline < 0 else text[newline + 1 :]
            continue
        if text.startswith("/*"):
            end = text.find("*/")
            text = "" if end < 0 else text[end + 2 :]
            continue
        break
    if not text:
        return ""
    token = text.split(None, 1)[0]
    return token.strip("();,").lower()


_DOLLAR_TAG_RE = re.compile(r"\$[A-Za-z_0-9]*\$")


def _strip_sql_comments_and_literals(sql: str) -> str:
    """剥离 SQL 注释（-- / /* */）、单引号字面量与 PostgreSQL dollar-quoted 字面量（$$...$$ / $tag$...$tag$）。"""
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
            out.append(" '' ")
            continue
        if ch == "$":
            m_tag = _DOLLAR_TAG_RE.match(sql, i)
            if m_tag:
                tag = m_tag.group(0)
                end_pos = sql.find(tag, m_tag.end())
                out.append(" '' ")
                i = n if end_pos < 0 else end_pos + len(tag)
                continue
        out.append(ch)
        i += 1
    return "".join(out)


# v0.7 P1-2：剥离字面量与注释后的严格只读白名单校验（阻断 WITH ... ) DELETE、FOR UPDATE、COPY、DO、CALL、MERGE、多语句）
_READONLY_TOP_KEYWORDS: frozenset[str] = frozenset({"select", "with"})
_FORBIDDEN_SQL_TOKENS_RE = re.compile(
    r"\b("
    r"insert|update|delete|merge|create|drop|alter|truncate|grant|revoke|"
    r"copy|call|do|execute|prepare|deallocate|lock|vacuum|reindex|cluster|refresh"
    r")\b",
    re.IGNORECASE,
)
_FORBIDDEN_LOCK_CLAUSE_RE = re.compile(
    r"\bfor\s+(?:no\s+key\s+update|key\s+share|update|share)\b",
    re.IGNORECASE,
)
_FORBIDDEN_SELECT_INTO_RE = re.compile(
    r"\binto\s+(?:temporary|temp|unlogged)?\s*(?:table\s+)?[a-z_\"`]",
    re.IGNORECASE,
)
_FORBIDDEN_SIDE_EFFECT_FN_RE = re.compile(
    r"\b("
    r"nextval|setval|set_config|"
    r"pg_advisory_lock|pg_try_advisory_lock|pg_advisory_xact_lock|"
    r"pg_terminate_backend|pg_cancel_backend|pg_reload_conf|"
    r"lo_import|lo_export|pg_read_file|pg_read_binary_file|pg_ls_dir"
    r")\s*\(",
    re.IGNORECASE,
)


def _sql_has_write_or_ddl(sql: str) -> bool:
    """严格只读白名单检测：仅允许单条纯只读 SELECT / WITH ... SELECT，阻断一切写/DDL/行锁/SELECT INTO/侧写函数/多语句。"""
    if not isinstance(sql, str) or not sql.strip():
        return False
    first_kw = _sql_first_keyword(sql)
    if first_kw in WRITE_OR_DDL_KEYWORDS:
        return True
    cleaned = _strip_sql_comments_and_literals(sql).strip()
    if not cleaned:
        return False
    # 剔除末尾最多一个分号后，若仍含分号即视为多语句（阻断 SELECT 1; COPY ...）
    body = cleaned[:-1].strip() if cleaned.endswith(";") else cleaned
    if ";" in body:
        return True
    first_clean = _sql_first_keyword(body)
    if first_clean and first_clean not in _READONLY_TOP_KEYWORDS:
        return True
    if _FORBIDDEN_SQL_TOKENS_RE.search(body):
        return True
    if _FORBIDDEN_LOCK_CLAUSE_RE.search(body):
        return True
    if _FORBIDDEN_SELECT_INTO_RE.search(body):
        return True
    if _FORBIDDEN_SIDE_EFFECT_FN_RE.search(body):
        return True
    return False


def extract_sql_predicates(sql: str, schema_columns: Sequence[str]) -> dict[str, list[str]]:
    """纯只读词法提取 SQL 中的 join / filter / order 候选列（仅保留存在于 schema 的列）。

    供真实慢查询前置导入解析使用；不连接数据库、不执行 SQL，绝不改写原 SQL。
    """
    valid = {str(col).strip().lower(): str(col).strip() for col in schema_columns if str(col).strip()}
    if not sql or not valid:
        return {"join_columns": [], "filter_columns": [], "order_columns": []}
    cleaned = _strip_sql_comments_and_literals(sql)

    def _collect(segment: str) -> list[str]:
        found: list[str] = []
        for match in re.finditer(r"(?:\b[A-Za-z_][A-Za-z0-9_]*\.)?([A-Za-z_][A-Za-z0-9_]*)\b", segment):
            ident = match.group(1).lower()
            if ident in valid and valid[ident] not in found:
                found.append(valid[ident])
        return found

    join_cols: list[str] = []
    for m in re.finditer(r"\bON\b(.*?)(?=\b(?:JOIN|LEFT|RIGHT|INNER|OUTER|CROSS|WHERE|GROUP|ORDER|LIMIT)\b|;|$)", cleaned, re.IGNORECASE | re.DOTALL):
        for col in _collect(m.group(1)):
            if col not in join_cols:
                join_cols.append(col)

    filter_cols: list[str] = []
    m_where = re.search(r"\bWHERE\b(.*?)(?=\b(?:GROUP|HAVING|ORDER|LIMIT)\b|;|$)", cleaned, re.IGNORECASE | re.DOTALL)
    if m_where:
        filter_cols = _collect(m_where.group(1))

    order_cols: list[str] = []
    m_order = re.search(r"\bORDER\s+BY\b(.*?)(?=\b(?:LIMIT|OFFSET|FETCH)\b|;|$)", cleaned, re.IGNORECASE | re.DOTALL)
    if m_order:
        order_cols = _collect(m_order.group(1))

    return {
        "join_columns": join_cols,
        "filter_columns": filter_cols,
        "order_columns": order_cols,
    }


def _normalize_node_type(node_type: Any) -> str:
    """节点类型规整：大小写不敏感、空白折叠。"""
    return " ".join(str(node_type or "").split()).lower()


def analyze_case(case: Any) -> dict[str, Any]:
    """对单个 case 执行确定性只读索引建议规则。

    返回 ``{case_id, source, readonly_guard, verdict, recommendations, skips}``：
    - 非 select 或 SQL 首关键字明显为写/DDL → verdict=rejected_readonly，绝不给建议；
    - 仅对 ``Seq Scan`` 且表存在于 schema 的节点做保守建议；
    - 小表 / 低选择性 / 无谓词列 / 已有前缀覆盖索引 → 记录 skip，不产出建议。
    """
    _validate_case(case)
    case_id = case["case_id"]
    source = case["source"]
    statement_type = case["statement_type"].strip().lower()
    sql_text = case.get("sql", "")
    base: dict[str, Any] = {
        "case_id": case_id,
        "source": source,
        "readonly_guard": True,
    }
    if statement_type != "select" or _sql_has_write_or_ddl(sql_text):
        return {
            **base,
            "verdict": "rejected_readonly",
            "recommendations": [],
            "skips": [],
            "reason": "write_or_ddl_refused",
        }

    tables = case["tables"]
    recommendations: list[dict[str, Any]] = []
    skips: list[dict[str, str]] = []
    seen_candidates: set[tuple[str, tuple[str, ...]]] = set()

    for node in case["plan"]:
        if _normalize_node_type(node.get("node_type")) != "seq scan":
            continue
        table = str(node.get("table") or "").strip()
        if table not in tables:
            skips.append({"table": table, "reason": "unknown_table"})
            continue
        table_def = tables[table]

        row_estimate = table_def.get("row_estimate")
        if not _is_number(row_estimate):
            skips.append({"table": table, "reason": "missing_row_estimate"})
            continue
        if row_estimate < MIN_TABLE_ROWS:
            skips.append({"table": table, "reason": "small_table"})
            continue

        selectivity = node.get("selectivity")
        join_role = str(node.get("join_role") or "").strip().lower()
        join_strategy = str(node.get("join_strategy") or "").strip().lower()
        has_join_cols = bool(node.get("join_columns"))
        # 多表 JOIN 场景：即使全表探测 selectivity=1.0，若作为带连接列的大表参与 Hash/Nested Loop JOIN，
        # 仍应针对 join_columns 给出索引建议（消除全表扫描探测成本）；常规单表沿用 MAX_SELECTIVITY_FOR_INDEX。
        is_multi_table_join_scan = bool(join_strategy and has_join_cols)
        if _is_number(selectivity) and selectivity > MAX_SELECTIVITY_FOR_INDEX and not is_multi_table_join_scan:
            skips.append({"table": table, "reason": "low_selectivity"})
            continue

        schema_columns = list(table_def.get("columns", []) or [])
        schema_set = set(schema_columns)
        candidate: list[str] = []
        # 候选列顺序：join → filter → order，去重、丢弃未知列
        for field in ("join_columns", "filter_columns", "order_columns"):
            for col in node.get(field) or []:
                if col in schema_set and col not in candidate:
                    candidate.append(col)
        candidate = candidate[:MAX_INDEX_COLUMNS]
        if not candidate:
            skips.append({"table": table, "reason": "no_predicate_columns"})
            continue

        indexes = list(table_def.get("indexes", []) or [])
        covered = False
        for idx in indexes:
            idx_columns = list(idx.get("columns", []) or [])
            # 仅当现有索引以候选列为左侧前缀（相同或更长前缀）才算覆盖
            if idx_columns[: len(candidate)] == candidate:
                covered = True
                break
        if covered:
            skips.append({"table": table, "reason": "covered_by_existing_index"})
            continue

        key = (table, tuple(candidate))
        if key in seen_candidates:
            skips.append({"table": table, "reason": "duplicate_candidate"})
            continue
        seen_candidates.add(key)

        existing_names: list[str] = []
        for idx in indexes:
            name = idx.get("name")
            if not isinstance(name, str) or not name.strip():
                name = "(" + ",".join(idx.get("columns", []) or []) + ")"
            existing_names.append(name)

        evidence_payload: dict[str, Any] = {
            "rows": node.get("rows"),
            "selectivity": selectivity,
            "node_type": "Seq Scan",
            "existing_indexes": existing_names,
        }
        if join_strategy:
            evidence_payload["join_strategy"] = join_strategy
            evidence_payload["join_role"] = join_role or "unknown"
            evidence_payload["join_inner_scan"] = join_role == "inner"
        if len(indexes) >= HIGH_INDEX_COUNT_THRESHOLD:
            evidence_payload["write_amplification_warning"] = True
            evidence_payload["existing_index_count"] = len(indexes)
        recommendations.append(
            {
                "table": table,
                "columns": candidate,
                "reason": "seq_scan_large_table",
                "evidence": evidence_payload,
            }
        )

    verdict = "recommended" if recommendations else "no_action"
    return {
        **base,
        "verdict": verdict,
        "recommendations": recommendations,
        "skips": skips,
    }


# ---------------------------------------------------------------------------
# 评估
# ---------------------------------------------------------------------------
def _ratio(numerator: int, denominator: int) -> float | None:
    """比率口径：分母为 0 返回 None（不冒充 0/1）。"""
    if denominator == 0:
        return None
    return numerator / denominator


def _f1(precision: float | None, recall: float | None) -> float | None:
    """F1 口径：任一比率未定义则 None；两者均为 0 则 0.0。"""
    if precision is None or recall is None:
        return None
    if precision + recall == 0:
        return 0.0
    return 2 * precision * recall / (precision + recall)


def _index_key(rec: dict[str, Any]) -> tuple[str, tuple[str, ...]]:
    """索引匹配键：(table, tuple(columns))，列顺序敏感。"""
    return (rec.get("table"), tuple(rec.get("columns", []) or []))


def _key_to_json(key: tuple[str, tuple[str, ...]]) -> dict[str, Any]:
    return {"table": key[0], "columns": list(key[1])}


def _compare_recs(
    predicted: list[dict[str, Any]], expected: list[dict[str, Any]]
) -> dict[str, Any]:
    """逐 case 计算 TP/FP/FN 与 precision/recall/F1（集合去重后精确匹配）。"""
    pred_keys = {_index_key(rec) for rec in predicted}
    exp_keys = {_index_key(rec) for rec in expected}
    tp_keys = pred_keys & exp_keys
    fp_keys = sorted(pred_keys - exp_keys)
    fn_keys = sorted(exp_keys - pred_keys)
    tp, fp, fn = len(tp_keys), len(fp_keys), len(fn_keys)
    precision = _ratio(tp, tp + fp)
    recall = _ratio(tp, tp + fn)
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": precision,
        "recall": recall,
        "f1": _f1(precision, recall),
        "fp_items": [_key_to_json(k) for k in fp_keys],
        "fn_items": [_key_to_json(k) for k in fn_keys],
    }


def _evidence_level(cases: list[dict[str, Any]]) -> str:
    """根据 case.source 分布给出证据等级；任何情况都不自动宣称 L3 通过。"""
    sources = {case["source"] for case in cases}
    if not sources:
        return "empty"
    if "desensitized_replay" in sources:
        return "mixed_desensitized_replay"
    if sources == {"synthetic"}:
        return "synthetic_only"
    if sources == {"counterfactual"}:
        return "counterfactual_only"
    return "mixed_non_synthetic"


def evaluate_cases(cases: Any) -> dict[str, Any]:
    """对一组 case 跑规则并与 ground truth 对比，返回确定性评估结果。

    结果显式带 ``l3_acceptance=False``、``dba_reviewed=False`` 与 non_claims；
    空输入返回全零指标（比率为 None），不崩溃。
    """
    if not isinstance(cases, list):
        raise IndexExperimentError("cases 必须是 list")

    case_results: list[dict[str, Any]] = []
    total_tp = total_fp = total_fn = 0
    verdict_matches = 0
    neg_total = 0
    neg_passed = 0
    neg_failed_ids: list[str] = []
    source_counts: dict[str, int] = {}

    for case in cases:
        analysis = analyze_case(case)
        expected_recs = case["ground_truth"]["expected_recommendations"]
        cmp_res = _compare_recs(analysis["recommendations"], expected_recs)
        expected_action = case["ground_truth"]["expected_action"]
        verdict_ok = VERDICT_TO_EXPECTED[analysis["verdict"]] == expected_action

        total_tp += cmp_res["tp"]
        total_fp += cmp_res["fp"]
        total_fn += cmp_res["fn"]
        if verdict_ok:
            verdict_matches += 1

        source_counts[case["source"]] = source_counts.get(case["source"], 0) + 1

        if expected_action in ("no_action", "reject_readonly"):
            neg_total += 1
            passed = verdict_ok and cmp_res["fp"] == 0 and not analysis["recommendations"]
            if passed:
                neg_passed += 1
            else:
                neg_failed_ids.append(case["case_id"])

        case_results.append(
            {
                "case_id": case["case_id"],
                "source": case["source"],
                "verdict": analysis["verdict"],
                "expected_action": expected_action,
                "verdict_matches_expected": verdict_ok,
                "recommendations": analysis["recommendations"],
                "expected_recommendations": expected_recs,
                "skips": analysis["skips"],
                "tp": cmp_res["tp"],
                "fp": cmp_res["fp"],
                "fn": cmp_res["fn"],
                "precision": cmp_res["precision"],
                "recall": cmp_res["recall"],
                "f1": cmp_res["f1"],
                "fp_items": cmp_res["fp_items"],
                "fn_items": cmp_res["fn_items"],
            }
        )

    precision = _ratio(total_tp, total_tp + total_fp)
    recall = _ratio(total_tp, total_tp + total_fn)
    total_cases = len(cases)
    return {
        "schema_version": SCHEMA_VERSION,
        "evidence_level": _evidence_level(cases),
        "source_counts": dict(sorted(source_counts.items())),
        "l3_acceptance": False,
        "dba_reviewed": False,
        "non_claims": list(NON_CLAIMS),
        "metrics": {
            "total_cases": total_cases,
            "tp": total_tp,
            "fp": total_fp,
            "fn": total_fn,
            "precision": precision,
            "recall": recall,
            "f1": _f1(precision, recall),
            "verdict_matches": verdict_matches,
            "accuracy": _ratio(verdict_matches, total_cases),
            "ratio_rule": RATIO_RULE,
        },
        "negative_controls": {
            "total": neg_total,
            "passed": neg_passed,
            "all_passed": neg_passed == neg_total,
            "failed_case_ids": neg_failed_ids,
        },
        "cases": case_results,
    }


# ---------------------------------------------------------------------------
# JSONL 加载
# ---------------------------------------------------------------------------
def load_cases(path: str | Path) -> list[dict[str, Any]]:
    """读取 JSONL cases 文件：跳过空行，非法 JSON/字段/重复 case_id 抛 IndexExperimentError。"""
    file_path = Path(path)
    try:
        text = file_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise IndexExperimentError(f"无法读取 cases 文件 {file_path}: {exc}") from exc

    cases: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise IndexExperimentError(
                f"{file_path}:{lineno} 非法 JSON: {exc.msg}"
            ) from exc
        if isinstance(obj, dict):
            raw_id = obj.get("case_id")
            if isinstance(raw_id, str) and raw_id.strip():
                if raw_id in seen_ids:
                    raise IndexExperimentError(
                        f"{file_path}:{lineno} 重复 case_id: {raw_id}"
                    )
                seen_ids.add(raw_id)
        _validate_case(obj)
        cases.append(obj)
    return cases


def evaluate_jsonl(path: str | Path) -> dict[str, Any]:
    """加载 JSONL 并评估（load_cases + evaluate_cases）。"""
    return evaluate_cases(load_cases(path))


# ---------------------------------------------------------------------------
# v1.7.0：脱敏 pg_stat_statements CSV/JSON 导入与写放大/存储上限权衡排序（纯只读）
# ---------------------------------------------------------------------------
PG_STAT_SCHEMA_VERSION = "fde-pg-stat-statements-advisor-v1"
DEFAULT_MAX_STORAGE_MB = 512.0
DEFAULT_WRITE_AMP_WEIGHT = 0.45
DEFAULT_UNKNOWN_TABLE_ROWS = 200_000

_SQL_IDENT_KEYWORDS: frozenset[str] = frozenset(
    {
        "select", "from", "where", "and", "or", "not", "in", "is", "null", "true", "false",
        "like", "ilike", "between", "asc", "desc", "limit", "offset", "fetch", "first", "next",
        "order", "by", "group", "having", "join", "left", "right", "inner", "outer", "full",
        "cross", "on", "as", "case", "when", "then", "else", "end", "exists", "distinct",
        "union", "all", "with", "cast", "interval", "current_timestamp", "current_date", "now",
        "count", "sum", "avg", "min", "max", "coalesce", "nullif", "extract", "date_trunc",
        "any", "some", "using", "over", "partition", "rows", "range", "only",
    }
)
_EMAIL_LITERAL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_IPV4_LITERAL_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_SINGLE_QUOTED_RE = re.compile(r"'(?:''|[^'])*'")
_BARE_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])\d+(?:\.\d+)?(?![A-Za-z0-9_])")
_FROM_TABLE_RE = re.compile(
    r"\bfrom\s+(?:[A-Za-z_\"][A-Za-z0-9_\"$]*\.)?\"?([A-Za-z_][A-Za-z0-9_]*)\"?",
    re.IGNORECASE,
)


def desensitize_sql_query(sql: str) -> tuple[str, int]:
    """对慢查询 SQL 做确定性脱敏：擦除字符串字面量、邮箱/IP 与裸数字常量，绝不保留敏感明文。"""
    text = str(sql or "").strip()
    if not text:
        return "", 0
    hits = 0

    def _sub_count(pattern: re.Pattern[str], repl: str, src: str) -> str:
        nonlocal hits
        out, n = pattern.subn(repl, src)
        hits += n
        return out

    cleaned = _sub_count(_SINGLE_QUOTED_RE, "'?'", text)
    cleaned = _sub_count(_EMAIL_LITERAL_RE, "<email>", cleaned)
    cleaned = _sub_count(_IPV4_LITERAL_RE, "<ip>", cleaned)
    cleaned = _sub_count(_BARE_NUMBER_RE, "?", cleaned)
    cleaned = " ".join(cleaned.split())
    return cleaned, hits


def _to_float(value: Any, default: float = 0.0) -> float:
    if value in (None, ""):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_int(value: Any, default: int = 0) -> int:
    if value in (None, ""):
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def parse_pg_stat_statements_text(text: str) -> list[dict[str, Any]]:
    """解析脱敏 pg_stat_statements 导出文本（自动识别 JSON 数组/对象或标准 CSV）。"""
    raw = str(text or "").strip()
    if not raw:
        return []
    if raw.startswith(("[", "{")):
        try:
            parsed = json.loads(raw)
        except ValueError as exc:
            raise IndexExperimentError(f"pg_stat_statements JSON 非法：{exc}") from exc
        if isinstance(parsed, dict):
            rows = parsed.get("statements") if isinstance(parsed.get("statements"), list) else parsed.get("rows")
            if not isinstance(rows, list):
                raise IndexExperimentError("pg_stat_statements JSON 对象缺少 statements 或 rows 列表")
        elif isinstance(parsed, list):
            rows = parsed
        else:
            raise IndexExperimentError("pg_stat_statements JSON 必须是列表或含 statements/rows 的对象")
        return [dict(item) for item in rows if isinstance(item, Mapping)]

    reader = csv.DictReader(io.StringIO(raw))
    if not reader.fieldnames or "query" not in [f.strip().lower() for f in reader.fieldnames if f]:
        raise IndexExperimentError("pg_stat_statements CSV 缺少必填列 query")
    out: list[dict[str, Any]] = []
    for row in reader:
        norm = {str(k or "").strip().lower(): v for k, v in row.items() if k is not None}
        if not str(norm.get("query") or "").strip():
            continue
        out.append(norm)
    return out


def _extract_heuristic_columns(sql: str) -> list[str]:
    """当未提供完整 schema 时，仅从 WHERE / ON / ORDER BY 提取疑似过滤/排序列名（排除 SQL 关键字）。"""
    cleaned = _strip_sql_comments_and_literals(sql)
    cols: list[str] = []

    def _harvest(segment: str) -> None:
        # 优先抓取比较/等值/IN/IS 左侧标识符，其次 ORDER BY 列名
        for match in re.finditer(
            r"(?:\b[A-Za-z_][A-Za-z0-9_]*\.)?([A-Za-z_][A-Za-z0-9_]*)\b(?=\s*(?:=|!=|<>|>=|<=|>|<|\bin\b|\bis\b|\blike\b|\bilike\b|\bbetween\b|,|$|\basc\b|\bdesc\b))",
            segment,
            re.IGNORECASE,
        ):
            ident = match.group(1).lower()
            if ident in _SQL_IDENT_KEYWORDS or ident.startswith("$"):
                continue
            if ident not in cols:
                cols.append(ident)

    for m in re.finditer(
        r"\bON\b(.*?)(?=\b(?:JOIN|LEFT|RIGHT|INNER|OUTER|CROSS|WHERE|GROUP|ORDER|LIMIT)\b|;|$)",
        cleaned,
        re.IGNORECASE | re.DOTALL,
    ):
        _harvest(m.group(1))
    m_where = re.search(
        r"\bWHERE\b(.*?)(?=\b(?:GROUP|HAVING|ORDER|LIMIT)\b|;|$)",
        cleaned,
        re.IGNORECASE | re.DOTALL,
    )
    if m_where:
        _harvest(m_where.group(1))
    m_order = re.search(
        r"\bORDER\s+BY\b(.*?)(?=\b(?:LIMIT|OFFSET|FETCH)\b|;|$)",
        cleaned,
        re.IGNORECASE | re.DOTALL,
    )
    if m_order:
        _harvest(m_order.group(1))
    return cols[:MAX_INDEX_COLUMNS]


def analyze_pg_stat_statements(
    rows_or_text: str | Sequence[Mapping[str, Any]],
    *,
    tables_schema: Mapping[str, Mapping[str, Any]] | None = None,
    max_storage_mb: float = DEFAULT_MAX_STORAGE_MB,
    top_n: int = 10,
    write_amp_weight: float = DEFAULT_WRITE_AMP_WEIGHT,
) -> dict[str, Any]:
    """对脱敏 pg_stat_statements 导出做只读写放大与存储上限权衡排序（绝不连接库、绝不执行 DDL）。"""
    if isinstance(rows_or_text, str):
        rows = parse_pg_stat_statements_text(rows_or_text)
    elif isinstance(rows_or_text, Sequence):
        rows = [dict(r) for r in rows_or_text if isinstance(r, Mapping)]
    else:
        raise IndexExperimentError("rows_or_text 必须是 CSV/JSON 字符串或记录列表")

    schema_map = {str(k).strip().lower(): dict(v) for k, v in (tables_schema or {}).items() if isinstance(v, Mapping)}
    storage_limit_mb = max(1.0, float(max_storage_mb))
    bounded_top = max(1, min(int(top_n), 50))
    amp_weight = max(0.0, min(float(write_amp_weight), 0.9))

    rejected_readonly: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    aggregated: dict[tuple[str, tuple[str, ...]], dict[str, Any]] = {}
    analyzed_selects = 0
    total_redactions = 0

    for idx, row in enumerate(rows):
        raw_query = str(row.get("query") or "").strip()
        if not raw_query:
            skipped.append({"index": idx, "reason": "empty_query"})
            continue
        safe_sql, redactions = desensitize_sql_query(raw_query)
        total_redactions += redactions

        if _sql_has_write_or_ddl(raw_query):
            rejected_readonly.append(
                {
                    "index": idx,
                    "reason": "write_or_ddl_refused",
                    "desensitized_query": safe_sql[:220],
                }
            )
            continue

        analyzed_selects += 1
        table = str(row.get("table") or "").strip().lower()
        if not table:
            m_tbl = _FROM_TABLE_RE.search(_strip_sql_comments_and_literals(raw_query))
            if m_tbl:
                table = m_tbl.group(1).lower()
        if not table:
            skipped.append({"index": idx, "reason": "table_not_identified", "desensitized_query": safe_sql[:160]})
            continue

        t_meta = schema_map.get(table) or {}
        schema_cols = list(t_meta.get("columns") or [])
        if schema_cols:
            preds = extract_sql_predicates(raw_query, schema_cols)
            candidate: list[str] = []
            for key in ("join_columns", "filter_columns", "order_columns"):
                for col in preds[key]:
                    if col not in candidate:
                        candidate.append(col)
            candidate = candidate[:MAX_INDEX_COLUMNS]
        else:
            candidate = _extract_heuristic_columns(raw_query)

        if not candidate:
            skipped.append({"index": idx, "table": table, "reason": "no_predicate_columns"})
            continue

        existing_indexes = list(t_meta.get("indexes") or [])
        covered = any(
            [str(c).lower() for c in (ix.get("columns") or [])][: len(candidate)]
            == [c.lower() for c in candidate]
            for ix in existing_indexes
            if isinstance(ix, Mapping)
        )
        if covered:
            skipped.append({"index": idx, "table": table, "columns": candidate, "reason": "covered_by_existing_index"})
            continue

        calls = max(1, _to_int(row.get("calls"), 1))
        total_ms = _to_float(
            row.get("total_exec_time_ms")
            if row.get("total_exec_time_ms") not in (None, "")
            else row.get("total_exec_time")
            if row.get("total_exec_time") not in (None, "")
            else row.get("total_time_ms")
            if row.get("total_time_ms") not in (None, "")
            else row.get("total_time"),
            0.0,
        )
        mean_ms = _to_float(
            row.get("mean_exec_time_ms")
            if row.get("mean_exec_time_ms") not in (None, "")
            else row.get("mean_exec_time")
            if row.get("mean_exec_time") not in (None, "")
            else row.get("mean_time_ms")
            if row.get("mean_time_ms") not in (None, "")
            else row.get("mean_time"),
            0.0,
        )
        if total_ms <= 0.0 and mean_ms > 0.0:
            total_ms = calls * mean_ms
        if mean_ms <= 0.0 and total_ms > 0.0:
            mean_ms = total_ms / calls

        blks_read = max(0, _to_int(row.get("shared_blks_read"), 0))
        blks_hit = max(0, _to_int(row.get("shared_blks_hit"), 0))
        io_pressure = (blks_read / (blks_read + blks_hit)) if (blks_read + blks_hit) > 0 else 0.5

        table_rows = _to_int(row.get("table_rows"), 0) or _to_int(t_meta.get("row_estimate"), 0)
        if table_rows > 0 and table_rows < MIN_TABLE_ROWS:
            skipped.append({"index": idx, "table": table, "columns": candidate, "reason": "small_table"})
            continue
        effective_rows = table_rows if table_rows > 0 else DEFAULT_UNKNOWN_TABLE_ROWS

        existing_idx_count = max(
            len(existing_indexes),
            _to_int(row.get("existing_index_count"), 0),
        )
        write_ratio = max(0.0, min(1.0, _to_float(row.get("write_ratio", t_meta.get("write_ratio", 0.0)), 0.0)))

        agg_key = (table, tuple(c.lower() for c in candidate))
        entry = aggregated.get(agg_key)
        if entry is None:
            entry = {
                "table": table,
                "columns": candidate,
                "calls": 0,
                "total_exec_time_ms": 0.0,
                "shared_blks_read": 0,
                "shared_blks_hit": 0,
                "table_rows": effective_rows,
                "existing_index_count": existing_idx_count,
                "write_ratio": write_ratio,
                "sample_queries": [],
            }
            aggregated[agg_key] = entry
        entry["calls"] += calls
        entry["total_exec_time_ms"] += total_ms
        entry["shared_blks_read"] += blks_read
        entry["shared_blks_hit"] += blks_hit
        entry["table_rows"] = max(entry["table_rows"], effective_rows)
        entry["existing_index_count"] = max(entry["existing_index_count"], existing_idx_count)
        entry["write_ratio"] = max(entry["write_ratio"], write_ratio)
        if len(entry["sample_queries"]) < 2 and safe_sql[:180] not in entry["sample_queries"]:
            entry["sample_queries"].append(safe_sql[:180])

    scored: list[dict[str, Any]] = []
    for entry in aggregated.values():
        tot_blks = entry["shared_blks_read"] + entry["shared_blks_hit"]
        io_pressure = (entry["shared_blks_read"] / tot_blks) if tot_blks > 0 else 0.5
        idx_excess = max(0, entry["existing_index_count"] - 3)
        write_penalty_factor = max(
            0.25,
            1.0 - amp_weight * (entry["write_ratio"] + idx_excess * 0.08),
        )
        write_amp_warning = bool(
            entry["existing_index_count"] >= HIGH_INDEX_COUNT_THRESHOLD or entry["write_ratio"] >= 0.30
        )
        est_mb = round(
            max(1.0, (entry["table_rows"] * (16 + 12 * len(entry["columns"]))) / (1024.0 * 1024.0)),
            2,
        )
        priority_score = round(entry["total_exec_time_ms"] * (0.6 + 0.4 * io_pressure) * write_penalty_factor, 2)
        mean_ms = round(entry["total_exec_time_ms"] / max(1, entry["calls"]), 2)
        scored.append(
            {
                "table": entry["table"],
                "columns": entry["columns"],
                "calls": entry["calls"],
                "total_exec_time_ms": round(entry["total_exec_time_ms"], 2),
                "mean_exec_time_ms": mean_ms,
                "io_pressure": round(io_pressure, 4),
                "existing_index_count": entry["existing_index_count"],
                "write_ratio": round(entry["write_ratio"], 4),
                "write_amplification_warning": write_amp_warning,
                "write_penalty_factor": round(write_penalty_factor, 4),
                "estimated_index_mb": est_mb,
                "priority_score": priority_score,
                "sample_desensitized_queries": entry["sample_queries"],
                "readonly_advisory_ddl": (
                    f"-- 仅作 DBA 人工复核参考（严禁自动执行）\n"
                    f"CREATE INDEX CONCURRENTLY idx_{entry['table']}_{'_'.join(entry['columns'])[:40]} "
                    f"ON {entry['table']} ({', '.join(entry['columns'])});"
                ),
            }
        )

    scored.sort(
        key=lambda item: (-item["priority_score"], item["estimated_index_mb"], item["table"], tuple(item["columns"]))
    )

    used_mb = 0.0
    selected_count = 0
    for rank, rec in enumerate(scored[:bounded_top], start=1):
        rec["rank"] = rank
        if used_mb + rec["estimated_index_mb"] <= storage_limit_mb:
            rec["within_storage_limit"] = True
            used_mb += rec["estimated_index_mb"]
            selected_count += 1
        else:
            rec["within_storage_limit"] = False

    recommendations = scored[:bounded_top]
    return {
        "schema_version": PG_STAT_SCHEMA_VERSION,
        "readonly_only": True,
        "l3_acceptance": False,
        "dba_reviewed": False,
        "max_storage_mb": storage_limit_mb,
        "summary": {
            "total_statements": len(rows),
            "analyzed_selects": analyzed_selects,
            "rejected_readonly_count": len(rejected_readonly),
            "skipped_count": len(skipped),
            "recommendation_count": len(recommendations),
            "selected_within_storage_count": selected_count,
            "estimated_selected_mb": round(used_mb, 2),
            "total_redactions": total_redactions,
        },
        "recommendations": recommendations,
        "rejected_readonly": rejected_readonly,
        "skipped": skipped,
        "non_claims": [
            *NON_CLAIMS,
            "pg_stat_statements 离线只读分析不连接数据库、不自动执行 DDL，须经隔离沙箱反事实 EXPLAIN 与 DBA 人工复核",
        ],
    }
