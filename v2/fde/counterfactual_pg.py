"""隔离沙箱反事实 EXPLAIN 效果对比引擎（v0.6 / D-028）。

诚实与安全边界：
1. **绝不触碰生产数据库**：仅对比在**独立隔离临时沙箱**（严禁端口 `5432`/`55432`）内
   采集的基线 `EXPLAIN (FORMAT JSON)` 与加候选索引后的 `EXPLAIN (FORMAT JSON)`；
2. **纯函数量化对比** `evaluate_counterfactual_delta`：
   - 提取计划顶层 `Total Cost` / `Startup Cost` 与目标表上的实际扫描类型集合；
   - 判断目标表是否从 `Seq Scan` 切换为索引扫描（`Index Scan` / `Index Only Scan` / `Bitmap Index Scan`）；
   - 计算成本降幅百分比 `cost_reduction_pct` 与 `improved` 布尔判定；
3. **诚实声明（D-028）**：
   - 反事实对比仅代表隔离沙箱在当前样本统计下的优化器成本估算改善，**不等于真实生产延迟提升**；
   - 产物恒标 `source="counterfactual"`、`l3_acceptance=False`、`dba_reviewed=False`。
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from . import pg_readonly_intake

INDEX_SCAN_TYPES: frozenset[str] = frozenset(
    {"Index Scan", "Index Only Scan", "Bitmap Index Scan", "Bitmap Heap Scan"}
)

COUNTERFACTUAL_NON_CLAIMS: tuple[str, ...] = (
    "反事实 EXPLAIN 仅在隔离沙箱中评估优化器成本变化，不代表真实生产 QPS 或 P99 延迟承诺",
    "本结果未替代真实脱敏历史回放与独立 DBA 复核（l3_acceptance=false, dba_reviewed=false）",
)


class CounterfactualError(ValueError):
    """反事实 EXPLAIN 解析或参数错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def validate_counterfactual_target(host: str, port: int) -> dict[str, Any]:
    """校验隔离反事实沙箱端口（复用 D-027 端口红线，严禁 5432/55432）。"""
    try:
        info = pg_readonly_intake.validate_readonly_pg_target(host, port)
    except pg_readonly_intake.PgIntakeError as exc:
        raise CounterfactualError(exc.code, str(exc)) from exc
    return {**info, "sandbox_only": True}


def _extract_root_plan(explain_json: Any, label: str) -> dict[str, Any]:
    root: Any = explain_json
    if isinstance(root, list) and root:
        root = root[0]
    if isinstance(root, dict) and isinstance(root.get("Plan"), dict):
        root = root["Plan"]
    if not isinstance(root, dict) or "Node Type" not in root:
        raise CounterfactualError("invalid_explain", f"{label} 必须是合法 PostgreSQL EXPLAIN (FORMAT JSON)")
    return root


def _collect_table_scans(plan_root: Mapping[str, Any], target_table: str) -> list[str]:
    scans: list[str] = []

    def _walk(node: Mapping[str, Any]) -> None:
        rel = str(node.get("Relation Name") or "").strip()
        ntype = str(node.get("Node Type") or "").strip()
        if rel == target_table and ntype:
            scans.append(ntype)
        children = node.get("Plans")
        if isinstance(children, list):
            for child in children:
                if isinstance(child, Mapping):
                    _walk(child)

    _walk(plan_root)
    return scans


def _total_cost(plan_root: Mapping[str, Any], label: str) -> float:
    val = plan_root.get("Total Cost")
    if isinstance(val, bool) or not isinstance(val, (int, float)) or float(val) < 0:
        raise CounterfactualError("invalid_explain", f"{label} 缺少合法 Total Cost")
    return float(val)


def evaluate_counterfactual_delta(
    baseline_explain: Any,
    indexed_explain: Any,
    *,
    table: str,
    columns: Sequence[str],
    query_id: str = "",
) -> dict[str, Any]:
    """纯函数：对比隔离沙箱加候选索引前后的 EXPLAIN (FORMAT JSON) 成本与扫描计划变化。"""
    clean_table = str(table or "").strip()
    if not clean_table:
        raise CounterfactualError("invalid", "table 不能为空")
    clean_cols = [str(c).strip() for c in (columns or []) if str(c).strip()]
    if not clean_cols:
        raise CounterfactualError("invalid", "columns 至少需要 1 列")

    base_root = _extract_root_plan(baseline_explain, "baseline_explain")
    idx_root = _extract_root_plan(indexed_explain, "indexed_explain")

    base_cost = _total_cost(base_root, "baseline_explain")
    idx_cost = _total_cost(idx_root, "indexed_explain")

    base_scans = _collect_table_scans(base_root, clean_table)
    idx_scans = _collect_table_scans(idx_root, clean_table)

    had_seq_scan = "Seq Scan" in base_scans
    uses_index_after = any(s in INDEX_SCAN_TYPES for s in idx_scans)
    plan_switched_to_index = had_seq_scan and uses_index_after and ("Seq Scan" not in idx_scans)

    if base_cost > 0:
        cost_reduction_pct = round(((base_cost - idx_cost) / base_cost) * 100.0, 2)
    else:
        cost_reduction_pct = 0.0

    # 仅当优化器成本严格下降且确实启用索引扫描时判定 improved=True
    improved = (idx_cost < base_cost) and uses_index_after

    return {
        "source": "counterfactual",
        "query_id": str(query_id or ""),
        "table": clean_table,
        "columns": clean_cols,
        "baseline_total_cost": round(base_cost, 2),
        "indexed_total_cost": round(idx_cost, 2),
        "cost_reduction_pct": cost_reduction_pct,
        "baseline_scans": base_scans,
        "indexed_scans": idx_scans,
        "plan_switched_to_index": plan_switched_to_index,
        "improved": improved,
        "l3_acceptance": False,
        "dba_reviewed": False,
        "non_claims": list(COUNTERFACTUAL_NON_CLAIMS),
    }


__all__ = [
    "INDEX_SCAN_TYPES",
    "COUNTERFACTUAL_NON_CLAIMS",
    "CounterfactualError",
    "validate_counterfactual_target",
    "evaluate_counterfactual_delta",
]
