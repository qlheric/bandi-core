"""v1.4.0 零外部客户数据一键 Demo 沙箱生成器。

用途：
- 在隔离空沙箱目录中一键运行 15 步内部 Shadow Dogfooding 全链路自举，
  生成可立即打开审阅的离线 HTML 交付报告、可离线验真的交接 ZIP 包、
  D-031 只读索引、双只读内置模板、Portal 已发布快照与 Operate 巡检账本；
- 可选导出零路径/零邮箱/零密钥的脱敏演示摘要 JSON（供演示脚本与静态展示页校对）；
- 严禁覆盖非空目录（fail-closed），始终保持 zero_external_customer_data=true、
  l3_acceptance=false、dba_reviewed=false、l3_real_acceptance_count=0。
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import handover_bundle, handover_report, shadow_dogfood, template_store  # noqa: E402


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _rel_posix(base: Path, target: Path) -> str:
    try:
        return target.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return target.name


def prepare_demo_sandbox(
    repo_root: Path,
    sandbox_dir: Path,
    *,
    summary_out: Path | None = None,
) -> dict[str, Any]:
    """在隔离空沙箱中准备 5 分钟零外部客户数据现场 Demo 产物。"""
    sandbox = Path(sandbox_dir)
    report = shadow_dogfood.run_internal_shadow_dogfood(repo_root, sandbox)

    html_path = Path(report["artifacts"]["html_report"])
    zip_path = Path(report["artifacts"]["handover_bundle"])
    backup_path = Path(report["artifacts"]["backup_zip"])

    html_verify = handover_report.verify_handover_report_html(html_path.read_text(encoding="utf-8"))
    zip_verify = handover_bundle.verify_handover_bundle(zip_path)
    if not html_verify.get("verified") or not zip_verify.get("valid"):
        raise shadow_dogfood.DogfoodError("artifact_verify_failed", "Demo 沙箱产物离线独立验真未通过")

    # v1.9.0：同步生成并离线验真 ALCOA+ 合规证据包与框架无关知识资产包（零外部客户数据）
    data_dir = sandbox / "data"
    eid = str(report["engagement_id"])
    compliance_zip = sandbox / "artifacts" / f"compliance-pack-{eid}.zip"
    compliance_meta = handover_bundle.export_compliance_pack(
        data_dir, eid, compliance_zip, profile="alcoa_plus", audience="client",
    )
    compliance_verify = handover_bundle.verify_compliance_pack(compliance_zip)
    if not compliance_verify.get("valid"):
        raise shadow_dogfood.DogfoodError("artifact_verify_failed", "Demo ALCOA+ 合规证据包离线验真未通过")

    template_zip = sandbox / "artifacts" / "template-pack-builtins.zip"
    template_meta = template_store.export_template_pack(data_dir, template_zip)

    # 严格脱敏摘要：不含本机绝对路径、不含邮箱、不含密钥
    sanitized_summary: dict[str, Any] = {
        "schema_version": "fde-demo-sandbox-v1",
        "release_version": "1.9.0",
        "executed_at": report["executed_at"],
        "engagement_id": eid,
        "passed": bool(report["passed"]),
        "steps_passed": int(report["steps_passed"]),
        "steps_total": int(report["steps_total"]),
        "zero_external_customer_data": True,
        "l3_acceptance": False,
        "dba_reviewed": False,
        "l3_real_acceptance_count": 0,
        "artifacts_relative": {
            "html_report": _rel_posix(sandbox, html_path),
            "handover_bundle": _rel_posix(sandbox, zip_path),
            "backup_zip": _rel_posix(sandbox, backup_path),
            "compliance_pack": _rel_posix(sandbox, compliance_zip),
            "template_pack": _rel_posix(sandbox, template_zip),
        },
        "verification": {
            "html_report_verified": True,
            "html_report_sha256": html_verify.get("report_sha256", ""),
            "handover_bundle_valid": True,
            "handover_bundle_sha256": _sha256_file(zip_path),
            "handover_bundle_files": int(zip_verify.get("file_count", 0)),
            "compliance_pack_valid": True,
            "compliance_pack_sha256": str(compliance_meta.get("bundle_sha256") or ""),
            "template_pack_sha256": str(template_meta.get("pack_sha256") or ""),
            "template_pack_count": int(template_meta.get("template_count") or 0),
        },
        "steps": [
            {
                "step": str(s.get("step", "")),
                "ok": bool(s.get("ok")),
                "detail": str(s.get("detail", "")),
            }
            for s in report.get("steps", [])
        ],
        "next_commands": [
            "uv run python scripts/fde_server.py --data-dir <SANDBOX_DATA_DIR> --no-open",
            "uv run python scripts/fde_server.py --data-dir <SANDBOX_DATA_DIR> --portal-only --port 18087 --no-open",
            "uv run python scripts/fde.py handover-report-verify <SANDBOX_HTML_REPORT> --json",
            "uv run python scripts/fde.py compliance-pack-verify <SANDBOX_COMPLIANCE_PACK> --json",
            "uv run python scripts/fde.py --data-dir <SANDBOX_DATA_DIR> preflight --json",
        ],
    }

    if summary_out is not None:
        out_path = Path(summary_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(sanitized_summary, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    return {
        "summary": sanitized_summary,
        "local_paths": {
            "sandbox_dir": str(sandbox.resolve()),
            "data_dir": str(data_dir.resolve()),
            "html_report": str(html_path.resolve()),
            "handover_bundle": str(zip_path.resolve()),
            "backup_zip": str(backup_path.resolve()),
            "compliance_pack": str(compliance_zip.resolve()),
            "template_pack": str(template_zip.resolve()),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="准备零外部客户数据的 5 分钟隔离 Demo 沙箱（基于 15 步内部 Shadow Dogfooding）",
    )
    parser.add_argument(
        "--sandbox",
        default="",
        help="保留 Demo 产物的空沙箱目录（留空则使用临时目录执行一次验证并自动清理）",
    )
    parser.add_argument(
        "--summary-out",
        default="",
        help="可选：将零本机路径的脱敏摘要 JSON 写入指定文件",
    )
    args = parser.parse_args(argv)
    summary_out = Path(args.summary_out) if args.summary_out else None

    try:
        if args.sandbox:
            result = prepare_demo_sandbox(REPO_ROOT, Path(args.sandbox), summary_out=summary_out)
        else:
            with tempfile.TemporaryDirectory(prefix="bandi-fde-demo-") as td:
                result = prepare_demo_sandbox(REPO_ROOT, Path(td) / "demo", summary_out=summary_out)
    except shadow_dogfood.DogfoodError as exc:
        print(json.dumps({"error": exc.code, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2

    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    return 0 if result["summary"]["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
