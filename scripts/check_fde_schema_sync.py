"""v1.6.0 三方 API Schema 契约一致性守卫（纯标准库，离线可跑）。

核验目标：
1. `openspec/contracts/fde-api-v1.0.schema.json`（机读 JSON Schema 真源）顶层 required 字段及关键子对象必填字段；
2. `fde-ui/src/types.ts`（`EngagementDetail`、`Engagement`、`DeliveryGates`、`Evidence` 等接口）与 `fde-portal/src/types.ts`（`EngagementView`）声明的字段；
3. 在隔离临时目录中真实调用 `v2/fde/writer.py` + `v2/fde/api.py:get_engagement_detail` 生成的实际返回字典键集合。

退出码：0 = 三方一致；2 = 检测到字段漂移或缺失。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
import tempfile
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import api as fde_api  # noqa: E402
from v2.fde import writer as fde_writer  # noqa: E402


def _extract_ts_interface_fields(ts_text: str, interface_name: str) -> set[str]:
    """提取 TypeScript interface 的顶层字段名（支持可选 `?`）。"""
    m = re.search(rf"export\s+interface\s+{re.escape(interface_name)}\s*(?:extends[^{{]+)?\{{", ts_text)
    if not m:
        return set()
    start = m.end()
    depth = 1
    end = start
    while end < len(ts_text) and depth > 0:
        ch = ts_text[end]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        end += 1
    body = ts_text[start : end - 1]
    fields: set[str] = set()
    brace_depth = 0
    for raw_line in body.splitlines():
        line = re.sub(r"//.*$", "", raw_line).strip()
        if brace_depth == 0:
            fm = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\??\s*:", line)
            if fm:
                fields.add(fm.group(1))
        brace_depth += line.count("{") - line.count("}")
    return fields


def check_schema_sync(repo_root: Path) -> dict[str, Any]:
    root = Path(repo_root)
    schema_path = root / "openspec" / "contracts" / "fde-api-v1.0.schema.json"
    ui_types_path = root / "fde-ui" / "src" / "types.ts"
    portal_types_path = root / "fde-portal" / "src" / "types.ts"

    findings: list[dict[str, str]] = []
    if not schema_path.is_file():
        return {"ok": False, "findings": [{"scope": "schema", "detail": "缺少 fde-api-v1.0.schema.json"}]}

    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    schema_required = set(schema.get("required") or [])
    props = schema.get("properties") or {}

    ui_types_text = ui_types_path.read_text(encoding="utf-8")
    portal_types_text = portal_types_path.read_text(encoding="utf-8")

    # 1) Schema 顶层 required vs fde-ui EngagementDetail
    ui_detail_fields = _extract_ts_interface_fields(ui_types_text, "EngagementDetail")
    missing_in_ui = sorted(schema_required - ui_detail_fields)
    if missing_in_ui:
        findings.append({
            "scope": "schema_vs_fde_ui_detail",
            "detail": f"fde-ui EngagementDetail 缺失 Schema 必填字段：{', '.join(missing_in_ui)}",
        })

    # 2) Schema 关键子对象 vs fde-ui 对应接口
    sub_checks = [
        ("engagement", "EngagementSummary"),
        ("delivery_gates", "DeliveryGates"),
        ("readiness", "Readiness"),
    ]
    for prop_key, ts_iface in sub_checks:
        sub_req = set((props.get(prop_key) or {}).get("required") or [])
        ts_fields = _extract_ts_interface_fields(ui_types_text, ts_iface)
        if not ts_fields:
            findings.append({"scope": f"ts_{ts_iface}", "detail": f"fde-ui/src/types.ts 缺少 interface {ts_iface}"})
        else:
            miss = sorted(sub_req - ts_fields)
            if miss:
                findings.append({
                    "scope": f"schema_vs_ui_{ts_iface}",
                    "detail": f"fde-ui {ts_iface} 缺失字段：{', '.join(miss)}",
                })

    # 3) fde-portal EngagementView 关键安全契约字段 + P0-4 严禁向客户 Portal 泄露内部供应商/盲测域
    portal_view_fields = _extract_ts_interface_fields(portal_types_text, "EngagementView")
    portal_must_have = {
        "engagement",
        "ard",
        "acceptance",
        "evidence",
        "approvals",
        "change_requests",
        "uploads",
        "lifecycle",
        "snapshot_sha256",
        "smtp_ready",
    }
    miss_portal = sorted(portal_must_have - portal_view_fields)
    if miss_portal:
        findings.append({
            "scope": "portal_EngagementView",
            "detail": f"fde-portal EngagementView 缺失关键字段：{', '.join(miss_portal)}",
        })
    portal_forbidden = {
        "vendor_governance",
        "external_receipts_summary",
        "trusted_benchmarks",
        "context_ledger",
        "ac_runs_summary",
        "plugin_mount",
        "fidelity_summary",
    }
    leaked_portal = sorted(portal_forbidden & portal_view_fields)
    if leaked_portal:
        findings.append({
            "scope": "portal_isolation_leak",
            "detail": f"fde-portal EngagementView 违规包含内部供应商治理字段：{', '.join(leaked_portal)}",
        })

    # 3.5) v1.8.0 / v2.0.0 / v2.2 可选子域三方一致性守卫（绝不进 required，但在 Schema properties / fde-ui / 后端必须三方对齐）
    optional_subdomains = {
        "operating_profile": "OperatingProfile",
        "external_receipts_summary": "ExternalReceiptsSummary",
        "vendor_governance": "VendorGovernanceSummary",
        "context_ledger": "ContextLedgerSummary",
        "ac_runs_summary": "AcRunsSummary",
        "plugin_mount": "PluginMountSummary",
        "fidelity_summary": "FidelitySummary",
    }
    leaked_into_required = sorted(set(optional_subdomains.keys()) & schema_required)
    if leaked_into_required:
        findings.append({
            "scope": "schema_optional_in_required",
            "detail": f"v1.8 可选子域禁止加入 Schema required（破坏 23 项旧契约）：{', '.join(leaked_into_required)}",
        })
    schema_prop_keys = set(props.keys())
    for opt_key, ts_iface in optional_subdomains.items():
        if opt_key not in schema_prop_keys:
            findings.append({
                "scope": "schema_optional_subdomains",
                "detail": f"fde-api-v1.0.schema.json properties 缺少可选子域：{opt_key}",
            })
        if opt_key not in ui_detail_fields:
            findings.append({
                "scope": "ui_optional_subdomains",
                "detail": f"fde-ui EngagementDetail 缺少可选子域：{opt_key}",
            })
        if not _extract_ts_interface_fields(ui_types_text, ts_iface):
            findings.append({
                "scope": f"ts_{ts_iface}",
                "detail": f"fde-ui/src/types.ts 缺少 interface {ts_iface}",
            })
    dg_schema_props = set(((props.get("delivery_gates") or {}).get("properties") or {}).keys())
    dg_ui_fields = _extract_ts_interface_fields(ui_types_text, "DeliveryGates")
    for dg_opt in ("vendor_gate_required", "vendor_admitted", "vendor_blockers"):
        if dg_opt not in dg_schema_props:
            findings.append({
                "scope": "schema_delivery_gates",
                "detail": f"delivery_gates.properties 缺少可选字段：{dg_opt}",
            })
        if dg_opt not in dg_ui_fields:
            findings.append({
                "scope": "ts_DeliveryGates",
                "detail": f"fde-ui DeliveryGates 缺少可选字段：{dg_opt}",
            })

    # 4) 隔离临时目录实跑后端 get_engagement_detail 与 Schema required + 可选子域比对
    with tempfile.TemporaryDirectory(prefix="bandi-schema-sync-") as td:
        dd = Path(td)
        fde_writer.create_engagement(
            dd,
            tenant_id="t-sync",
            engagement_id="e-sync",
            customer="契约核对样本",
            title="Schema 一致性校验",
            data_level="L2",
        )
        detail = fde_api.engagement_detail(dd, "e-sync")
        backend_keys = set(detail.keys()) if isinstance(detail, dict) else set()
        miss_backend = sorted(schema_required - backend_keys)
        if miss_backend:
            findings.append({
                "scope": "schema_vs_backend_detail",
                "detail": f"后端 get_engagement_detail 缺失 Schema 必填字段：{', '.join(miss_backend)}",
            })
        miss_backend_opt = sorted(set(optional_subdomains.keys()) - backend_keys)
        if miss_backend_opt:
            findings.append({
                "scope": "backend_optional_subdomains",
                "detail": f"后端 get_engagement_detail 缺失可选子域：{', '.join(miss_backend_opt)}",
            })
        # DSH P2-14：校验 v2.0 可选子域 required 子字段在 Schema / 前端 TS / 后端真实返回三方一致
        for sub_key, ts_iface in (("context_ledger", "ContextLedgerSummary"), ("ac_runs_summary", "AcRunsSummary")):
            sub_req = set((props.get(sub_key) or {}).get("required") or [])
            ts_sub_fields = _extract_ts_interface_fields(ui_types_text, ts_iface)
            miss_ts_sub = sorted(sub_req - ts_sub_fields)
            if miss_ts_sub:
                findings.append({
                    "scope": f"schema_vs_ui_{sub_key}",
                    "detail": f"fde-ui {ts_iface} 缺失 {sub_key} 必填字段：{', '.join(miss_ts_sub)}",
                })
            backend_sub = detail.get(sub_key) if isinstance(detail, dict) else None
            backend_sub_keys = set(backend_sub.keys()) if isinstance(backend_sub, dict) else set()
            miss_be_sub = sorted(sub_req - backend_sub_keys)
            if miss_be_sub:
                findings.append({
                    "scope": f"schema_vs_backend_{sub_key}",
                    "detail": f"后端 {sub_key} 缺失必填字段：{', '.join(miss_be_sub)}",
                })

    return {
        "ok": len(findings) == 0,
        "schema_required_count": len(schema_required),
        "optional_subdomains_checked": len(optional_subdomains),
        "ui_detail_field_count": len(ui_detail_fields),
        "portal_view_field_count": len(portal_view_fields),
        "findings": findings,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验 FDE API Schema、前端 TS 类型与后端真实返回的三方一致性")
    parser.add_argument("--json", dest="as_json", action="store_true", default=False)
    args = parser.parse_args(argv)
    report = check_schema_sync(REPO_ROOT)
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        if report["ok"]:
            print(
                f"OK: 三方契约一致（Schema required={report['schema_required_count']}、"
                f"fde-ui EngagementDetail={report['ui_detail_field_count']}、"
                f"fde-portal EngagementView={report['portal_view_field_count']}，0 漂移）"
            )
        else:
            print(f"FAIL: 发现 {len(report['findings'])} 处契约漂移：")
            for item in report["findings"]:
                print(f"  - [{item['scope']}] {item['detail']}")
    return 0 if report["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
