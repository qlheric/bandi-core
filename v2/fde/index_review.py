"""FDE 索引顾问最小只读闭环：文件导入 → 聚合建议报告 → 可选内部 AC Evidence 存证。

边界说明（TASK-092，合成/只读）：
- 纯标准库、无 DB 连接、无网络、无子进程、不执行输入中的任何 SQL/DDL；
- 规则复用 ``v2.fde.index_advisor.analyze_case``，本模块只做输入校验、聚合与持久化；
- 报告只给 (table, columns) 建议，**不输出任何可执行 DDL 语句**；
- 报告显式标注 ``evidence_level``、``l3_acceptance=False``、``dba_reviewed=False``、
  ``ddl_executed=False``、``sql_executed=False``、``database_connections=0``、
  ``not_a_dba_decision=True``，绝不承诺真实效果百分比；
- 存证仅生成 ``visibility=internal`` 的内部 Evidence（不自动发布、不对客户可见、
  不改 ARD/GoLivePacket、不写 Portal 审计）。

输入形态（TASK-096）：
- 单 JSON bundle 文件（原有行为，不变）；
- 目录包：固定读取 ``meta.json`` + ``tables.json`` + ``queries.jsonl`` 三个直接子文件，
  组装为与单 JSON bundle 等价的 dict 后走同一校验；不跟随 ``$ref``、不读目录中其它文件、
  只读不写（不创建任何目录/文件/锁/缓存）。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from . import events as fde_events
from . import index_advisor as ia
from . import state_io as fde_state_io
from . import store as fde_store
from .models import Evidence, ac_content_digest

# ---- 常量（改动需同步文档与测试）----
REVIEW_FORMAT_VERSION = 1
MAX_REVIEW_QUERIES = 1000
VALID_SOURCES = ia.VALID_SOURCES

# 目录包（TASK-096）：只认这三个固定文件名，不读取 meta 里给出的任意路径
REVIEW_DIR_META_FILE = "meta.json"
REVIEW_DIR_TABLES_FILE = "tables.json"
REVIEW_DIR_QUERIES_FILE = "queries.jsonl"
REVIEW_DIR_FILES = (
    REVIEW_DIR_META_FILE,
    REVIEW_DIR_TABLES_FILE,
    REVIEW_DIR_QUERIES_FILE,
)
# 单个目录包文件的大小上限（20MB）：防误喂超大文件
MAX_REVIEW_DIR_FILE_BYTES = 20 * 1024 * 1024
_META_ALLOWED_KEYS = frozenset({"format_version", "source", "engine"})

# evidence_level 口径：无论哪种来源都不自动成为 L3 或 DBA 复核
EVIDENCE_LEVEL_BY_SOURCE = {
    "synthetic": "synthetic_only",
    "desensitized_replay": "contains_desensitized_replay_not_dba_reviewed",
    "counterfactual": "counterfactual_only",
}

NON_CLAIMS = [
    "local/synthetic file input only; not L3 acceptance, DBA review, or real-effect measurement",
    "no SQL/DDL executed; no database connection made; recommendations are draft-only",
]

# rows 口径写死：同一 (table, columns) 的多条证据里，主 evidence 取 evidence.rows 最大者
# （None 视为最小；并列取先出现者），existing_indexes/node_type 跟随该主 evidence。
ROWS_EVIDENCE_RULE = (
    "主 evidence 取同一建议中 evidence.rows 最大的推荐（None 视为最小，并列取先出现者）；"
    "existing_indexes 与 node_type 跟随该主 evidence"
)

_HEX_CHARS = frozenset("0123456789abcdef")


def _is_hex(value: Any, length: int) -> bool:
    """是否恰好 length 位小写十六进制字符串。"""
    return isinstance(value, str) and len(value) == length and all(c in _HEX_CHARS for c in value)


def _is_review_id(value: Any) -> bool:
    return isinstance(value, str) and value.startswith("ir_") and _is_hex(value[3:], 16)


class IndexReviewError(ValueError):
    """索引审查闭环的错误：坏输入/坏文件/坏 engagement/坏 report 等。

    ``code`` 为稳定错误码（例如 ``invalid_input`` / ``invalid_json`` / ``not_found``），
    ``str(exc)`` 为 ``"<code>: <message>"``（无 message 时仅 code）。
    """

    def __init__(self, code: str, message: str = "") -> None:
        self.code = str(code)
        self.message = str(message or "")
        super().__init__(f"{self.code}: {self.message}" if self.message else self.code)


# ---------------------------------------------------------------------------
# 输入校验（只做结构/类型校验，不执行输入中任何内容）
# ---------------------------------------------------------------------------
def _is_number(value: Any) -> bool:
    """真正的数字（排除 bool）。"""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_str_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(x, str) for x in value)


def _validate_tables(tables: Any) -> None:
    """校验顶层 tables：{表名: {row_estimate, columns, indexes}}。"""
    if not isinstance(tables, dict):
        raise IndexReviewError("invalid_input", "tables 必须是对象")
    for table_name, table_def in tables.items():
        if not isinstance(table_name, str) or not table_name.strip():
            raise IndexReviewError("invalid_input", "tables 的表名必须是非空字符串")
        if not isinstance(table_def, dict):
            raise IndexReviewError("invalid_input", f"tables[{table_name}] 必须是对象")
        row_estimate = table_def.get("row_estimate")
        if row_estimate is not None and not _is_number(row_estimate):
            raise IndexReviewError(
                "invalid_input", f"tables[{table_name}].row_estimate 必须是数字"
            )
        columns = table_def.get("columns")
        if columns is not None and not _is_str_list(columns):
            raise IndexReviewError(
                "invalid_input", f"tables[{table_name}].columns 必须是字符串列表"
            )
        indexes = table_def.get("indexes", [])
        if indexes is None:
            indexes = []
        if not isinstance(indexes, list):
            raise IndexReviewError(
                "invalid_input", f"tables[{table_name}].indexes 必须是 list"
            )
        for idx_i, idx in enumerate(indexes):
            if not isinstance(idx, dict):
                raise IndexReviewError(
                    "invalid_input",
                    f"tables[{table_name}].indexes[{idx_i}] 必须是对象",
                )
            idx_columns = idx.get("columns")
            if idx_columns is not None and not _is_str_list(idx_columns):
                raise IndexReviewError(
                    "invalid_input",
                    f"tables[{table_name}].indexes[{idx_i}].columns 必须是字符串列表",
                )


def _validate_plan(plan: Any, query_id: str) -> None:
    """校验单条 query 的 plan 节点结构（与 index_advisor 校验同口径）。"""
    prefix = f"query[{query_id}] "
    if not isinstance(plan, list):
        raise IndexReviewError("invalid_input", prefix + "plan 必须是 list")
    for node_i, node in enumerate(plan):
        if not isinstance(node, dict):
            raise IndexReviewError(
                "invalid_input", prefix + f"plan[{node_i}] 必须是对象"
            )
        node_type = node.get("node_type")
        if node_type is not None and not isinstance(node_type, str):
            raise IndexReviewError(
                "invalid_input", prefix + f"plan[{node_i}].node_type 必须是字符串"
            )
        table = node.get("table")
        if table is not None and not isinstance(table, str):
            raise IndexReviewError(
                "invalid_input", prefix + f"plan[{node_i}].table 必须是字符串"
            )
        for field in ("filter_columns", "join_columns", "order_columns"):
            value = node.get(field)
            if value is not None and not _is_str_list(value):
                raise IndexReviewError(
                    "invalid_input", prefix + f"plan[{node_i}].{field} 必须是字符串列表"
                )
        rows = node.get("rows")
        if rows is not None and not _is_number(rows):
            raise IndexReviewError(
                "invalid_input", prefix + f"plan[{node_i}].rows 必须是数字"
            )
        selectivity = node.get("selectivity")
        if selectivity is not None and not _is_number(selectivity):
            raise IndexReviewError(
                "invalid_input", prefix + f"plan[{node_i}].selectivity 必须是数字"
            )


def _validate_review_input(data: Any) -> None:
    """校验审查输入 JSON（format_version=1）；任何不合法抛出 IndexReviewError。"""
    if not isinstance(data, dict):
        raise IndexReviewError("invalid_input", "审查输入必须是 JSON 对象")

    format_version = data.get("format_version")
    if (
        isinstance(format_version, bool)
        or not isinstance(format_version, int)
        or format_version != REVIEW_FORMAT_VERSION
    ):
        raise IndexReviewError(
            "invalid_input",
            f"format_version 必须是 {REVIEW_FORMAT_VERSION}（收到 {format_version!r}）",
        )

    source = data.get("source")
    if source not in VALID_SOURCES:
        raise IndexReviewError(
            "invalid_input", f"source 非法: {source!r}，允许 {VALID_SOURCES}"
        )

    engine = data.get("engine")
    if engine is not None and not isinstance(engine, str):
        raise IndexReviewError("invalid_input", "engine 必须是字符串")

    _validate_tables(data.get("tables"))

    queries = data.get("queries")
    if not isinstance(queries, list) or not queries:
        raise IndexReviewError("invalid_input", "queries 必须是非空 list")
    if len(queries) > MAX_REVIEW_QUERIES:
        raise IndexReviewError(
            "invalid_input",
            f"queries 数量 {len(queries)} 超过上限 {MAX_REVIEW_QUERIES}",
        )

    seen_ids: set[str] = set()
    for i, query in enumerate(queries):
        if not isinstance(query, dict):
            raise IndexReviewError("invalid_input", f"queries[{i}] 必须是对象")
        query_id = query.get("query_id")
        if not isinstance(query_id, str) or not query_id.strip():
            raise IndexReviewError(
                "invalid_input", f"queries[{i}].query_id 必须是非空字符串"
            )
        if query_id in seen_ids:
            raise IndexReviewError("invalid_input", f"重复 query_id: {query_id}")
        seen_ids.add(query_id)

        statement_type = query.get("statement_type")
        if not isinstance(statement_type, str) or not statement_type.strip():
            raise IndexReviewError(
                "invalid_input", f"query[{query_id}] statement_type 必须是非空字符串"
            )
        # sql 缺失按空串处理；存在则必须是字符串
        if "sql" in query and not isinstance(query["sql"], str):
            raise IndexReviewError(
                "invalid_input", f"query[{query_id}] sql 必须是字符串"
            )
        if "plan" not in query:
            raise IndexReviewError("invalid_input", f"query[{query_id}] 缺少 plan")
        _validate_plan(query["plan"], query_id)


# ---------------------------------------------------------------------------
# 加载
# ---------------------------------------------------------------------------
def _read_dir_file(dir_path: Path, dir_resolved: Path, name: str) -> str:
    """读取目录包中的一个固定直接子文件（只读、不跟随越界 symlink、有大小上限）。"""
    child = dir_path / name
    # 缺文件（含悬空 symlink）→ invalid_input
    if not child.exists() and not child.is_symlink():
        raise IndexReviewError("invalid_input", f"目录包缺少必需文件 {name}")
    try:
        if child.is_symlink():
            target = child.resolve()
            # 不允许 symlink 指向目录包之外（目录内 symlink 视为普通成员）
            if not target.is_relative_to(dir_resolved):
                raise IndexReviewError(
                    "invalid_input", f"目录包文件 {name} 不允许是指向目录外的符号链接"
                )
        if not child.is_file():
            raise IndexReviewError("invalid_input", f"目录包成员 {name} 必须是普通文件")
        size = child.stat().st_size
    except OSError as exc:
        raise IndexReviewError(
            "invalid_input", f"无法读取目录包文件 {name}: {type(exc).__name__}"
        ) from exc
    if size > MAX_REVIEW_DIR_FILE_BYTES:
        raise IndexReviewError(
            "invalid_input",
            f"目录包文件 {name} 大小 {size} 字节超过上限 {MAX_REVIEW_DIR_FILE_BYTES}",
        )
    try:
        return child.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise IndexReviewError(
            "invalid_input", f"无法读取目录包文件 {name}: {type(exc).__name__}"
        ) from exc


def _load_json_object(text: str, name: str) -> dict[str, Any]:
    """解析目录包中的单个 JSON 文件并要求是 JSON 对象（错误消息不带原文）。"""
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise IndexReviewError(
            "invalid_input",
            f"目录包文件 {name} 非法 JSON: {exc.msg}（第 {exc.lineno} 行第 {exc.colno} 列）",
        ) from exc
    if not isinstance(obj, dict):
        raise IndexReviewError("invalid_input", f"目录包文件 {name} 必须是 JSON 对象")
    return obj


def _validate_meta(meta: dict[str, Any]) -> tuple[str, str]:
    """校验 meta.json 并返回 (source, engine)。"""
    unknown = sorted(str(k) for k in meta if k not in _META_ALLOWED_KEYS)
    if unknown:
        shown = ", ".join(k[:40] for k in unknown)[:200]
        raise IndexReviewError("invalid_input", f"目录包 meta.json 含未知字段: {shown}")
    format_version = meta.get("format_version")
    if (
        isinstance(format_version, bool)
        or not isinstance(format_version, int)
        or format_version != REVIEW_FORMAT_VERSION
    ):
        raise IndexReviewError(
            "invalid_input",
            f"目录包 meta.json format_version 必须是 {REVIEW_FORMAT_VERSION}"
            f"（收到 {format_version!r}）",
        )
    source = meta.get("source")
    if source not in VALID_SOURCES:
        raise IndexReviewError(
            "invalid_input",
            f"目录包 meta.json source 非法: {repr(source)[:80]}，允许 {VALID_SOURCES}",
        )
    if "engine" in meta:
        engine = meta["engine"]
        if not isinstance(engine, str):
            raise IndexReviewError("invalid_input", "目录包 meta.json engine 必须是字符串")
    else:
        engine = ""
    return source, engine


def _load_queries_jsonl(text: str) -> list[dict[str, Any]]:
    """按行解析 queries.jsonl：跳过空行，坏行报行号（不吐整行内容），非对象行拒。"""
    queries: list[dict[str, Any]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise IndexReviewError(
                "invalid_input",
                f"目录包文件 {REVIEW_DIR_QUERIES_FILE} 第 {lineno} 行非法 JSON: "
                f"{exc.msg}（第 {exc.colno} 列）",
            ) from exc
        if not isinstance(obj, dict):
            raise IndexReviewError(
                "invalid_input",
                f"目录包文件 {REVIEW_DIR_QUERIES_FILE} 第 {lineno} 行必须是 JSON 对象",
            )
        queries.append(obj)
        if len(queries) > MAX_REVIEW_QUERIES:
            raise IndexReviewError(
                "invalid_input",
                f"queries 数量超过上限 {MAX_REVIEW_QUERIES}"
                f"（{REVIEW_DIR_QUERIES_FILE} 第 {lineno} 行）",
            )
    if not queries:
        raise IndexReviewError(
            "invalid_input", f"目录包文件 {REVIEW_DIR_QUERIES_FILE} 不含任何查询"
        )
    return queries


def _load_review_dir(dir_path: Path) -> dict[str, Any]:
    """读取目录包（meta.json + tables.json + queries.jsonl）并校验；只读不写。

    组装为与单 JSON bundle 等价的 dict 后调用同一 ``_validate_review_input``，
    因此同内容得到相同 canonical JSON → 相同 input_sha256 / review_id。
    """
    try:
        dir_resolved = dir_path.resolve()
    except OSError as exc:
        raise IndexReviewError(
            "invalid_input", f"无法解析目录包路径 {dir_path}: {type(exc).__name__}"
        ) from exc
    texts: dict[str, str] = {}
    for name in REVIEW_DIR_FILES:
        texts[name] = _read_dir_file(dir_path, dir_resolved, name)

    meta = _load_json_object(texts[REVIEW_DIR_META_FILE], REVIEW_DIR_META_FILE)
    source, engine = _validate_meta(meta)
    tables = _load_json_object(texts[REVIEW_DIR_TABLES_FILE], REVIEW_DIR_TABLES_FILE)
    queries = _load_queries_jsonl(texts[REVIEW_DIR_QUERIES_FILE])

    assembled: dict[str, Any] = {
        "format_version": REVIEW_FORMAT_VERSION,
        "source": source,
        "engine": engine,
        "tables": tables,
        "queries": queries,
    }
    _validate_review_input(assembled)
    return assembled


def load_review_input(path: str | Path) -> dict[str, Any]:
    """读取 UTF-8 JSON 审查输入并校验；只读，不跟随任何引用、不执行 SQL。

    - ``path`` 为普通文件：按单 JSON bundle 读取（原有行为）；
    - ``path`` 为目录：按目录包读取固定三个文件
      （``meta.json`` + ``tables.json`` + ``queries.jsonl``）并组装校验。
    """
    file_path = Path(path)
    if file_path.is_dir():
        return _load_review_dir(file_path)
    try:
        text = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise IndexReviewError(
            "io_error", f"无法读取审查输入文件 {file_path}: {exc}"
        ) from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise IndexReviewError(
            "invalid_json", f"{file_path} 非法 JSON: {exc.msg}"
        ) from exc
    _validate_review_input(data)
    return data


# ---------------------------------------------------------------------------
# 聚合建议报告
# ---------------------------------------------------------------------------
def _unique_preserve(items: list[str]) -> list[str]:
    """去重保序。"""
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _canonical_json(data: Any) -> str:
    """稳定规范化 JSON：用于派生 input_sha256 / review_id。"""
    try:
        return json.dumps(
            data,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise IndexReviewError("invalid_input", f"输入无法规范化为 JSON：{exc}") from exc


def _evidence_from_rec(rec: dict[str, Any]) -> dict[str, Any]:
    """抽取单条推荐的主 evidence 字段（只保留可追溯的最小集合）。"""
    evidence = rec.get("evidence") or {}
    return {
        "rows": evidence.get("rows"),
        "node_type": evidence.get("node_type", "Seq Scan"),
        "existing_indexes": list(evidence.get("existing_indexes", []) or []),
    }


def _primary_rows_better(new_rows: Any, old_rows: Any) -> bool:
    """rows 口径：None 视为最小，数字大者胜；并列保持先出现者。"""
    if not _is_number(new_rows):
        return False
    if not _is_number(old_rows):
        return True
    return new_rows > old_rows


def build_review(data: Any) -> dict[str, Any]:
    """对已加载的审查输入做确定性规则分析并聚合为报告（只读、不写盘、不执行 SQL）。"""
    _validate_review_input(data)
    canonical = _canonical_json(data)
    input_sha256 = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    review_id = "ir_" + input_sha256[:16]

    source = data["source"]
    tables = data["tables"]
    queries = data["queries"]

    query_summaries: list[dict[str, Any]] = []
    rec_order: list[tuple[str, tuple[str, ...]]] = []
    rec_by_key: dict[tuple[str, tuple[str, ...]], dict[str, Any]] = {}
    skips: list[dict[str, str]] = []
    rejected_readonly: list[dict[str, str]] = []

    for query in queries:
        query_id = query["query_id"]
        # 构造单条 case 复用 index_advisor.analyze_case 的确定性规则（不重写规则）
        case = {
            "case_id": query_id,
            "source": source,
            "sql": query.get("sql", ""),
            "statement_type": query["statement_type"],
            "tables": tables,
            "plan": query["plan"],
            # analyze_case 需要 ground_truth 字段，但本闭环不做评估，填占位值
            "ground_truth": {"expected_action": "no_action", "expected_recommendations": []},
        }
        try:
            analysis = ia.analyze_case(case)
        except ia.IndexExperimentError as exc:
            raise IndexReviewError("invalid_input", str(exc)) from exc

        verdict = analysis["verdict"]
        recs = analysis.get("recommendations", [])
        analysis_skips = analysis.get("skips", [])

        for rec in recs:
            table = rec["table"]
            columns = list(rec["columns"])
            key = (table, tuple(columns))
            evidence = _evidence_from_rec(rec)
            if key not in rec_by_key:
                rec_order.append(key)
                rec_by_key[key] = {
                    "table": table,
                    "columns": columns,
                    "reason": rec.get("reason", "seq_scan_large_table"),
                    "evidence_query_ids": [query_id],
                    "occurrences": 1,
                    "evidence": evidence,
                    "draft_only": True,
                    "not_executed": True,
                }
            else:
                agg = rec_by_key[key]
                if query_id not in agg["evidence_query_ids"]:
                    agg["evidence_query_ids"].append(query_id)
                agg["occurrences"] += 1
                if _primary_rows_better(evidence["rows"], agg["evidence"]["rows"]):
                    agg["evidence"] = evidence

        for skip in analysis_skips:
            skips.append(
                {
                    "query_id": query_id,
                    "table": skip.get("table", ""),
                    "reason": skip.get("reason", ""),
                }
            )
        if verdict == "rejected_readonly":
            rejected_readonly.append(
                {
                    "query_id": query_id,
                    "reason": analysis.get("reason", "write_or_ddl_refused"),
                }
            )

        summary: dict[str, Any] = {
            "query_id": query_id,
            "verdict": verdict,
            "recommendation_count": len(recs),
            "skip_count": len(analysis_skips),
            "skip_reasons": _unique_preserve(
                [str(s.get("reason", "")) for s in analysis_skips]
            ),
        }
        if verdict == "rejected_readonly":
            summary["reason"] = analysis.get("reason", "write_or_ddl_refused")
        query_summaries.append(summary)

    recommendations = [rec_by_key[key] for key in rec_order]

    return {
        "format_version": REVIEW_FORMAT_VERSION,
        "review_id": review_id,
        "input_sha256": input_sha256,
        "source": source,
        "evidence_level": EVIDENCE_LEVEL_BY_SOURCE[source],
        "l3_acceptance": False,
        "dba_reviewed": False,
        "no_database_connection": True,
        "database_connections": 0,
        "ddl_executed": False,
        "sql_executed": False,
        "not_a_dba_decision": True,
        "non_claims": list(NON_CLAIMS),
        "rows_evidence_rule": ROWS_EVIDENCE_RULE,
        "queries": query_summaries,
        "recommendations": recommendations,
        "skips": skips,
        "rejected_readonly": rejected_readonly,
        "query_count": len(queries),
        "recommendation_count": len(recommendations),
    }


# ---------------------------------------------------------------------------
# 持久化 + 可选内部 Evidence 存证（仅显式调用）
# ---------------------------------------------------------------------------
def _validate_report_for_save(report: Any) -> tuple[str, str]:
    """保存前校验报告关键字段与 review_id/input_sha256 的一致性。"""
    if not isinstance(report, dict):
        raise IndexReviewError("invalid_report", "report 必须是 dict")
    review_id = report.get("review_id")
    if not _is_review_id(review_id):
        raise IndexReviewError("invalid_report", "report.review_id 缺失或格式非法")
    input_sha256 = report.get("input_sha256")
    if not _is_hex(input_sha256, 64):
        raise IndexReviewError("invalid_report", "report.input_sha256 缺失或格式非法")
    if review_id != "ir_" + input_sha256[:16]:
        raise IndexReviewError(
            "invalid_report", "report.review_id 与 input_sha256 不一致"
        )
    return review_id, input_sha256


def _normalize_ac_ids(ac_ids: Any) -> list[str]:
    """校验 ac_ids 为非空字符串序列（单个字符串拒绝），去重保序。"""
    if ac_ids is None:
        return []
    if isinstance(ac_ids, (str, bytes)):
        raise IndexReviewError(
            "invalid_ac_ids", "ac_ids 必须是字符串序列，不能是单个字符串"
        )
    try:
        items = list(ac_ids)
    except TypeError as exc:
        raise IndexReviewError("invalid_ac_ids", "ac_ids 必须是可迭代的字符串序列") from exc
    out: list[str] = []
    for item in items:
        if not isinstance(item, str) or not item.strip():
            raise IndexReviewError("invalid_ac_ids", "ac_ids 的元素必须是非空字符串")
        if item not in out:
            out.append(item)
    return out


def _coerce_now(now: Any) -> str | None:
    """now 允许 None / ISO 字符串 / datetime 类似物。"""
    if now is None:
        return None
    if isinstance(now, str) and now.strip():
        return now
    isoformat = getattr(now, "isoformat", None)
    if callable(isoformat):
        try:
            return isoformat(timespec="seconds")
        except TypeError:
            return isoformat()
    raise IndexReviewError("invalid_now", "now 必须是 ISO 字符串或 datetime")


def save_review(
    data_dir: str | Path,
    engagement_id: str,
    report: dict[str, Any],
    *,
    ac_ids: Any = (),
    now: Any = None,
) -> dict[str, Any]:
    """把报告写到 ``<data_dir>/fde/engagements/<eid>/index-reviews/<review_id>.json``。

    - 仅当 ``ac_ids`` 非空时额外创建一条 ``visibility=internal`` 的 Evidence
      （``kind="index_review"``、``ref="index-reviews/<review_id>.json"``）；
    - 不建 engagement、不改 ARD/packet/其它证据、不发布、不写审计；
    - 同 review_id 同内容幂等可覆盖；同 evidence_id 但内容不一致 → ``evidence_conflict``。
    """
    data_dir = Path(data_dir)
    review_id, input_sha256 = _validate_report_for_save(report)

    if not isinstance(engagement_id, str) or not engagement_id.strip():
        raise IndexReviewError("invalid_engagement_id", "engagement_id 必须是非空字符串")
    try:
        fde_store.engagement_dir(data_dir, engagement_id)
    except ValueError as exc:
        raise IndexReviewError("invalid_engagement_id", str(exc)) from exc
    try:
        engagement = fde_store.load_engagement(data_dir, engagement_id)
    except (OSError, ValueError, TypeError) as exc:
        raise IndexReviewError(
            "not_found", f"engagement 不存在或非法：{engagement_id}"
        ) from exc
    # 以已保存 engagement 的 id 为准（避免首尾空白等歧义）
    eid = engagement.engagement_id
    eng_dir = fde_store.engagement_dir(data_dir, eid)

    ac_list = _normalize_ac_ids(ac_ids)
    created_at = _coerce_now(now)

    try:
        text = (
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
            + "\n"
        )
    except (TypeError, ValueError) as exc:
        raise IndexReviewError("invalid_report", f"report 无法序列化为 JSON：{exc}") from exc
    payload_bytes = text.encode("utf-8")
    report_sha256 = hashlib.sha256(payload_bytes).hexdigest()

    report_path = eng_dir / "index-reviews" / f"{review_id}.json"
    if fde_state_io.is_ha_mode(data_dir):
        try:
            fde_state_io.write_raw_bytes_doc(
                data_dir,
                namespace="index_review_report",
                doc_key=f"{eid}:{review_id}",
                engagement_id=eid,
                file_path=report_path,
                raw_bytes=payload_bytes,
            )
        except fde_state_io.StateIoError as exc:
            raise IndexReviewError("io_error", f"写入报告失败：{exc}") from exc
    else:
        tmp_path = report_path.with_name(report_path.name + ".tmp")
        try:
            report_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path.write_bytes(payload_bytes)
            tmp_path.replace(report_path)  # 原子写：temp + replace
        except OSError as exc:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise IndexReviewError("io_error", f"写入报告失败 {report_path}: {exc}") from exc

    evidence_id = ""
    if ac_list:
        evidence_id = f"ev_{review_id}"
        ref = f"index-reviews/{review_id}.json"
        existing: Evidence | None = None
        try:
            existing = fde_store.load_evidence(data_dir, eid, evidence_id)
        except (OSError, ValueError, TypeError):
            existing = None
        if existing is not None:
            same = (
                tuple(existing.ac_ids) == tuple(ac_list)
                and existing.kind == "index_review"
                and existing.ref == ref
                and existing.sha256 == report_sha256
            )
            if not same:
                raise IndexReviewError(
                    "evidence_conflict",
                    f"Evidence {evidence_id} 已存在且内容不一致（不改写已有证据）",
                )
        else:
            kwargs: dict[str, Any] = {}
            if created_at is not None:
                kwargs["created_at"] = created_at
            # v0.7 P0-5 / P1-4：索引评审落盘证据同样锚定最新 ARD 摘要并同步事件账
            ard_ver = 0
            ac_digests: dict[str, str] = {}
            eng_dir = fde_store.engagement_dir(data_dir, eid)
            ha_repo = fde_state_io.active_repo(data_dir)
            ard_versions: list[int] = []
            if ha_repo is not None:
                for _dk, doc in ha_repo.list_documents("ard", engagement_id=eid, skip_corrupt=True):
                    v = doc.get("version")
                    if isinstance(v, int) and not isinstance(v, bool) and v >= 1:
                        ard_versions.append(v)
            else:
                for p in eng_dir.glob("ard-v*.json"):
                    try:
                        v = int(p.stem.split("-v", 1)[1])
                    except (IndexError, ValueError):
                        continue
                    if v >= 1:
                        ard_versions.append(v)
            if ard_versions:
                try:
                    latest_ard = fde_store.load_ard(data_dir, eid, max(ard_versions))
                    ard_ver = latest_ard.version
                    by_id = {ac.ac_id: ac for ac in latest_ard.acceptance}
                    ac_digests = {a: ac_content_digest(by_id[a]) for a in ac_list if a in by_id}
                except (OSError, ValueError):
                    ard_ver = 0
                    ac_digests = {}
            item = Evidence(
                evidence_id=evidence_id,
                engagement_id=eid,
                ac_ids=tuple(ac_list),
                kind="index_review",
                ref=ref,
                sha256=report_sha256,
                visibility="internal",  # 恒为内部证据，不自动对客户可见
                ard_version=ard_ver,
                ac_digests=ac_digests,
                **kwargs,
            )
            ev_path = eng_dir / "evidence" / f"{evidence_id}.json"
            try:
                with fde_store.process_file_lock(fde_store._fde_lock_path(ev_path)):
                    fde_store.save_evidence(data_dir, item)
                    has_events = (
                        bool(ha_repo.load_event_chain(eid))
                        if ha_repo is not None
                        else (eng_dir / "events.jsonl").is_file()
                    )
                    if has_events:
                        try:
                            ev_payload: dict[str, Any] = {
                                "evidence_id": item.evidence_id,
                                "ac_ids": list(item.ac_ids),
                                "kind": item.kind,
                                "ref": item.ref,
                                "visibility": item.visibility,
                            }
                            if item.sha256:
                                ev_payload["sha256"] = item.sha256
                            fde_events.append_event(
                                data_dir,
                                eid,
                                "evidence.recorded",
                                ev_payload,
                                actor="fde@local",
                            )
                        except fde_events.EventLogError as exc:
                            if ha_repo is not None:
                                ha_repo.delete_document("evidence", f"{eid}:{evidence_id}")
                            else:
                                ev_path.unlink(missing_ok=True)
                            raise IndexReviewError("io_error", f"事件账同步失败：{exc.code}") from exc
            except OSError as exc:
                raise IndexReviewError("io_error", f"写入 Evidence 失败：{exc}") from exc

    return {
        "report_path": str(report_path),
        "review_id": review_id,
        "input_sha256": input_sha256,
        "report_sha256": report_sha256,
        "evidence_id": evidence_id,
        "saved": True,
    }


__all__ = [
    "IndexReviewError",
    "load_review_input",
    "build_review",
    "save_review",
]
