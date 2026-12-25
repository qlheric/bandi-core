"""v1.9.0 专项测试：ALCOA+ 离线合规证据包、框架无关知识资产包导出/防伪造导入、备份演练回执校验与 Demo 集成。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import demo_v14_sandbox  # noqa: E402
from v2.fde import airgap_ops  # noqa: E402
from v2.fde import external_receipts  # noqa: E402
from v2.fde import handover_bundle  # noqa: E402
from v2.fde import sla_triage_accelerator  # noqa: E402
from v2.fde import template_store  # noqa: E402
from v2.fde import vendor_governance  # noqa: E402
from v2.fde import writer as fde_writer  # noqa: E402
from v2.portal import admin as portal_admin  # noqa: E402


def _seed_rich_engagement(data_dir: Path, eid: str = "eng-v19") -> None:
    fde_writer.create_engagement(
        data_dir,
        tenant_id="t-reg",
        engagement_id=eid,
        customer="受监管医药企业 <script>x</script>",
        title="ALCOA+ 交付与盲测验收",
        data_level="L3",
    )
    fde_writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-V19",
        sow_ref="SOW-V19",
        client_dri="confidential-dri@pharma.local",
        compliance_path="alcoa_plus_airgap",
    )
    ard = fde_writer.create_ard(
        data_dir,
        eid,
        problem="建立可离线核验的合规证据链",
        scope="全链路证据归档与验真",
        non_goals=["联网外发"],
        acceptance=[{"ac_id": "AC-1", "statement": "离线验真通过", "verification": "SHA-256 核对"}],
    )
    fde_writer.lock_ard(data_dir, eid, version=ard.version)
    fde_writer.record_evidence(
        data_dir,
        eid,
        evidence_id="ev-internal-only",
        ac_ids=["AC-1"],
        kind="eval",
        ref="C:/internal/secret-trace.log",
        sha256="a" * 64,
    )
    fde_writer.record_evidence(
        data_dir,
        eid,
        evidence_id="ev-client-visible",
        ac_ids=["AC-1"],
        kind="verification",
        ref="C:/internal/public-report.md",
        sha256="b" * 64,
    )
    portal_admin.set_evidence_visibility(
        data_dir,
        engagement_id=eid,
        evidence_id="ev-client-visible",
        visibility="client",
        actor_email="fde@local",
    )
    vendor_governance.save_operating_profile(
        data_dir,
        eid,
        operating_mode="buyer_governance",
        compliance_profile="alcoa_plus",
        vendor_gate_required=False,
        actor="lead@local",
    )
    dq_bytes = json.dumps(
        {
            "schema_version": "1.0",
            "receipt_type": "DataQualityReceipt",
            "tool": {"name": "zhclean", "version": "2.0.0"},
            "generated_at": "2026-12-25T04:00:00Z",
            "policy": {"preset": "pharma_gxp", "strict_compliance": True, "auto_fix_threshold": 0.95},
            "input": {"path": "C:/secret/in.csv", "format": "csv", "sha256": "1" * 64, "rows": 10, "columns": 4},
            "output": {"path": "C:/secret/out.csv", "sha256": "2" * 64, "dry_run": False, "backup_checksum": "3" * 64},
            "counts": {
                "green": 40, "yellow": 0, "red": 0, "total_cells": 40,
                "auto_fixed": 2, "flagged": 0, "blocked": 0, "cross_column_violations": 0,
            },
            "verdict": "PASS",
            "profile_summary": [],
            "cross_column_findings": [],
            "rollback_commands": ["zhclean rollback --cleaned C:/secret/out.csv"],
        },
        ensure_ascii=False,
    ).encode("utf-8")
    external_receipts.import_data_quality_receipt(data_dir, eid, dq_bytes, imported_by="fde@local")


# ---------------------------------------------------------------------------
# 1. ALCOA+ 离线合规证据包：导出、受众隔离、全量 HTML/JSON/事件链验真与篡改必红
# ---------------------------------------------------------------------------
def test_v19_compliance_pack_export_audience_isolation_verify_and_tamper_guards(tmp_path: Path) -> None:
    _seed_rich_engagement(tmp_path)
    out_zip = tmp_path / "out" / "alcoa-client.zip"
    out_html = tmp_path / "out" / "alcoa-client.html"

    meta = handover_bundle.export_compliance_pack(
        tmp_path, "eng-v19", out_zip, profile="alcoa_plus", audience="client", html_out=out_html,
    )
    assert meta["regulatory_certification"] is False
    assert meta["l3_acceptance"] is False and meta["dba_reviewed"] is False
    assert out_zip.is_file() and out_html.is_file()
    assert hashlib.sha256(out_html.read_bytes()).hexdigest() == meta["html_sha256"]

    ver = handover_bundle.verify_compliance_pack(out_zip)
    assert ver["valid"] is True
    assert ver["events_verified"] is True
    assert ver["compliance_profile"] == "alcoa_plus"
    assert ver["audience"] == "client"
    assert ver["regulatory_certification"] is False

    # client 受众：全包所有成员（HTML + JSON + events-summary.json）严禁包含内部证据、原样 events.jsonl、明文邮箱、宿主机绝对路径或未转义 XSS
    html_text = out_html.read_text(encoding="utf-8")
    assert "http://" not in html_text and "https://" not in html_text
    assert "<script>" not in html_text
    assert "&lt;script&gt;" in html_text
    assert "ev-internal-only" not in html_text
    assert "ev-client-visible" in html_text
    assert "confidential-dri@pharma.local" not in html_text
    assert "C:/secret/" not in html_text
    assert "regulatory_certification=false" in html_text

    with zipfile.ZipFile(out_zip, "r") as zf:
        client_names = set(zf.namelist())
        assert "events.jsonl" not in client_names  # P0-1：client 受众绝不原样导出内部 events.jsonl
        assert "events-summary.json" in client_names
        for member_name in client_names:
            member_text = zf.read(member_name).decode("utf-8")
            assert "confidential-dri@pharma.local" not in member_text, member_name
            assert "fde@local" not in member_text, member_name
            assert "lead@local" not in member_text, member_name
            assert "ev-internal-only" not in member_text, member_name
            assert "C:/internal/" not in member_text, member_name
            assert "C:/secret/" not in member_text, member_name

    # internal_review 受众：可见内部证据与完整 events.jsonl，仍保持零外链与 regulatory_certification=false
    out_int = tmp_path / "out" / "alcoa-internal.zip"
    handover_bundle.export_compliance_pack(
        tmp_path, "eng-v19", out_int, profile="alcoa_plus", audience="internal_review",
    )
    with zipfile.ZipFile(out_int, "r") as zf:
        assert "events.jsonl" in set(zf.namelist())
        int_html = zf.read("compliance-report.html").decode("utf-8")
        assert "ev-internal-only" in int_html and "ev-client-visible" in int_html
    assert handover_bundle.verify_compliance_pack(out_int)["valid"] is True

    # 阴性对照 0：伪造自洽 client 合规包夹带原样 events.jsonl 或畸形 JSON → 必抛 BundleError（不泄漏原生异常）
    forged_client_zip = tmp_path / "out" / "forged-client-with-events.zip"
    with zipfile.ZipFile(out_int, "r") as zin:
        raw_ev_bytes = zin.read("events.jsonl")
        raw_html = zin.read("compliance-report.html")
        raw_ce = zin.read("compliance-evidence.json")
    forged_members = {
        "compliance-evidence.json": raw_ce,
        "compliance-report.html": raw_html,
        "events.jsonl": raw_ev_bytes,
    }
    f_entries = [
        {"path": k, "sha256": hashlib.sha256(v).hexdigest(), "bytes": len(v)}
        for k, v in sorted(forged_members.items())
    ]
    f_manifest = {
        "schema_version": handover_bundle.COMPLIANCE_PACK_SCHEMA_VERSION,
        "engagement_id": "eng-v19",
        "compliance_profile": "alcoa_plus",
        "audience": "client",
        "exported_at": "2026-12-25T00:00:00+00:00",
        "include_internal": False,
        "events_count": 1,
        "file_count": len(f_entries),
        "files": f_entries,
        "html_sha256": hashlib.sha256(raw_html).hexdigest(),
        "bundle_sha256": handover_bundle._compute_bundle_sha256(f_entries),
        "regulatory_certification": False,
        "l3_acceptance": False,
        "dba_reviewed": False,
    }
    with zipfile.ZipFile(forged_client_zip, "w") as zout:
        for k, v in forged_members.items():
            zout.writestr(k, v)
        zout.writestr(handover_bundle.MANIFEST_FILENAME, json.dumps(f_manifest).encode("utf-8"))
    with pytest.raises(handover_bundle.BundleError) as ei_fc:
        handover_bundle.verify_compliance_pack(forged_client_zip)
    assert ei_fc.value.code == "integrity_error"

    # 阴性对照 1：篡改 HTML 页脚任意 1 字节（闭合原仅哈希正文区的盲区）→ 必红
    tampered_html_zip = tmp_path / "out" / "tampered-html.zip"
    with zipfile.ZipFile(out_zip, "r") as zin, zipfile.ZipFile(tampered_html_zip, "w") as zout:
        for info in zin.infolist():
            raw = zin.read(info.filename)
            if info.filename == "compliance-report.html":
                raw = raw.replace(b"</html>", b"<!-- tampered --></html>")
            zout.writestr(info.filename, raw)
    with pytest.raises(handover_bundle.BundleError) as ei_t:
        handover_bundle.verify_compliance_pack(tampered_html_zip)
    assert ei_t.value.code == "integrity_error"

    # 阴性对照 2：夹带额外未声明文件 → 必红
    extra_zip = tmp_path / "out" / "extra-member.zip"
    with zipfile.ZipFile(out_zip, "r") as zin, zipfile.ZipFile(extra_zip, "w") as zout:
        for info in zin.infolist():
            zout.writestr(info.filename, zin.read(info.filename))
        zout.writestr("sneaky.txt", b"surprise")
    with pytest.raises(handover_bundle.BundleError) as ei_e:
        handover_bundle.verify_compliance_pack(extra_zip)
    assert ei_e.value.code == "integrity_error"

    # 阴性对照 3：CLI export-compliance-pack 别名与 compliance-pack-verify 全通
    cli_zip = tmp_path / "out" / "cli-compliance.zip"
    p_exp = subprocess.run(
        [
            sys.executable, str(REPO_ROOT / "scripts" / "fde.py"),
            "--data-dir", str(tmp_path), "--json",
            "export-compliance-pack", "eng-v19", "--out", str(cli_zip), "--profile", "alcoa_plus",
        ],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert p_exp.returncode == 0, p_exp.stderr
    p_ver = subprocess.run(
        [
            sys.executable, str(REPO_ROOT / "scripts" / "fde.py"),
            "--json", "compliance-pack-verify", str(cli_zip),
        ],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert p_ver.returncode == 0, p_ver.stderr
    assert json.loads(p_ver.stdout)["verification"]["valid"] is True


# ---------------------------------------------------------------------------
# 2. 框架无关知识资产包：导出、防伪造降级 pattern、PII 拦截、不可变冲突与 CLI
# ---------------------------------------------------------------------------
def test_v19_portable_template_asset_pack_export_anti_forgery_pii_and_conflict(tmp_path: Path) -> None:
    src_dir = tmp_path / "src_data"
    dst_dir = tmp_path / "dst_data"

    # 在源库写入两份内置 pattern 模板 + 一份模拟高级别模板（用于验证导入时强制降级）
    sla_triage_accelerator.seed_builtin_templates(src_dir)
    forged_high = {
        "format_version": 1,
        "template_id": "claimed-certified-pack",
        "name": "声称已认证的外部模板",
        "level": "certified_solution",
        "owner": "external-vendor",
        "version": "1.0.0",
        "measured_at": "2026-12-25T04:00:00Z",
        "evaluation_ref": "eval/external-ref.json",
        "upgrade_policy": "semver",
        "deprecation_policy": "90d",
        "limitations": ["仅作演示"],
        "product_feedback": {
            "knowledge_refs": ["k1"],
            "component_refs": ["c1"],
            "lesson_refs": ["l1"],
        },
        "reuse_evidence": [
            {"engagement_id": "ext-1", "customer_ref": "cust-ext-01", "success": True, "evidence_ref": "e1", "verified_by": "v1"},
            {"engagement_id": "ext-2", "customer_ref": "cust-ext-02", "success": True, "evidence_ref": "e2", "verified_by": "v2"},
        ],
    }
    template_store.save_template(src_dir, forged_high)

    pack_zip = tmp_path / "packs" / "templates-portable.zip"
    exp = template_store.export_template_pack(src_dir, pack_zip)
    assert exp["framework_binding"] == "none"
    assert exp["template_count"] == 3
    with zipfile.ZipFile(pack_zip, "r") as zf:
        names = set(zf.namelist())
        assert "pack-manifest.json" in names
        assert "reuse-evidence.jsonl" in names
        assert any(n.endswith(".md") for n in names)
        assert any(n.endswith(".json") and n.startswith("templates/") for n in names)

    # 导入目标目录：真实带 verified_by 邮箱的外部模板包应可正常导入（先清外部 reuse_evidence 再扫 PII），并强制降级 pattern
    imp = template_store.import_template_pack(dst_dir, pack_zip, imported_by="buyer-fde@corp.com")
    assert imp["imported_count"] == 3
    imported_high = template_store.get_template(dst_dir, "claimed-certified-pack", "1.0.0")
    assert imported_high["level"] == "pattern"
    assert imported_high["reuse_evidence"] == []
    assert imported_high["imported_provenance"]["claimed_level"] == "certified_solution"
    assert imported_high["imported_provenance"]["downgraded_to_pattern"] is True
    assert imported_high["imported_provenance"]["external_reuse_count_excluded"] == 2
    assert "@" not in imported_high["imported_provenance"]["imported_by_ref"]

    # 幂等重放：重复导入同一资产包必须命中 already_present=True（不再因时间戳触发 version_conflict）
    imp_again = template_store.import_template_pack(dst_dir, pack_zip, imported_by="buyer-fde@corp.com")
    assert imp_again["imported_count"] == 3
    assert all(t["already_present"] is True for t in imp_again["templates"])

    # 阴性对照 1：NFKC / 带横杠手机号 / 全角邮箱 / 键名 PII / 宿主机路径 → 整包拒收，零文件写入干净目标目录
    pii_variants = [
        {"limitations": ["手机 138-0013-8000"]},
        {"limitations": ["联系 user＠evil.com"]},
        {"product_feedback": {"knowledge_refs": ["k-1"], "component_refs": ["c-1"], "lesson_refs": ["l-1"], "13800138000": "hidden-in-key"}},
        {"limitations": ["文件路径 C:/Users/secret/dump.csv"]},
    ]
    for idx_v, extra_fields in enumerate(pii_variants):
        pii_dir = tmp_path / f"pii_src_{idx_v}"
        pii_target = tmp_path / f"pii_dst_{idx_v}"
        pii_tpl = {
            **forged_high,
            "template_id": f"pii-leak-tpl-{idx_v}",
            "level": "pattern",
            "reuse_evidence": [],
            **extra_fields,
        }
        template_store.save_template(pii_dir, pii_tpl)
        pii_zip = tmp_path / "packs" / f"pii-pack-{idx_v}.zip"
        template_store.export_template_pack(pii_dir, pii_zip)
        with pytest.raises(template_store.TemplateStoreError) as ei_pii:
            template_store.import_template_pack(pii_target, pii_zip, imported_by="buyer-fde@local")
        assert ei_pii.value.code == template_store.ERR_INVALID
        assert not pii_target.exists()

    # 阴性对照 2：多模板包中途 version_conflict → 整包原子拒绝，第一个新模板绝不可落盘留半成品！
    conflict_dir = tmp_path / "conflict_src"
    template_store.save_template(
        conflict_dir,
        {**forged_high, "template_id": "aaa-brand-new-should-not-persist", "name": "应被整包回滚的新模板", "level": "pattern", "reuse_evidence": []},
    )
    template_store.save_template(
        conflict_dir,
        {**forged_high, "name": "被修改过的同版本模板", "level": "pattern", "reuse_evidence": []},
    )
    conflict_zip = tmp_path / "packs" / "conflict.zip"
    template_store.export_template_pack(conflict_dir, conflict_zip)
    with pytest.raises(template_store.TemplateStoreError) as ei_conf:
        template_store.import_template_pack(dst_dir, conflict_zip, imported_by="buyer-fde@local")
    assert ei_conf.value.code == template_store.ERR_VERSION_CONFLICT
    assert not any(e["template_id"] == "aaa-brand-new-should-not-persist" for e in template_store.list_templates(dst_dir))

    # CLI template-export / template-import 实跑
    cli_pack = tmp_path / "packs" / "cli-pack.zip"
    cli_dst = tmp_path / "cli_dst"
    p1 = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "fde.py"), "--data-dir", str(src_dir), "--json", "template-export", "--out", str(cli_pack)],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert p1.returncode == 0, p1.stderr
    p2 = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "fde.py"), "--data-dir", str(cli_dst), "--json", "template-import", str(cli_pack)],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert p2.returncode == 0, p2.stderr
    assert json.loads(p2.stdout)["import_result"]["imported_count"] == 3


# ---------------------------------------------------------------------------
# 3. 备份恢复演练覆盖外部回执原始字节哈希 + 5 分钟 Demo 沙箱含合规包与模板资产包
# ---------------------------------------------------------------------------
def test_v19_backup_drill_verifies_external_receipts_and_demo_includes_v19_packs(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    _seed_rich_engagement(data_dir)
    backup_zip = tmp_path / "backup.zip"
    airgap_ops.create_data_backup(data_dir, backup_zip)

    # 正常演练通过
    drill_ok = airgap_ops.verify_and_restore_drill(backup_zip, tmp_path / "sandbox_ok")
    assert drill_ok["drill_passed"] is True
    assert drill_ok["corrupt_items"] == []

    # 阴性对照 A：仅篡改外部回执摘要（raw 字节不动）→ 演练必检出 corrupt
    sum_files = list((data_dir / "fde" / "engagements" / "eng-v19" / "external-receipts" / "summaries").glob("*.json"))
    assert len(sum_files) == 1
    orig_sum = sum_files[0].read_bytes()
    t_sum = json.loads(orig_sum.decode("utf-8"))
    t_sum["verdict"] = "BLOCK"
    sum_files[0].write_text(json.dumps(t_sum, ensure_ascii=False), encoding="utf-8")
    bad_sum_backup = tmp_path / "backup_corrupt_summary.zip"
    airgap_ops.create_data_backup(data_dir, bad_sum_backup)
    drill_bad_sum = airgap_ops.verify_and_restore_drill(bad_sum_backup, tmp_path / "sandbox_bad_sum")
    assert drill_bad_sum["drill_passed"] is False
    assert any(it.get("item") == "external-receipts" for it in drill_bad_sum["corrupt_items"])
    sum_files[0].write_bytes(orig_sum)

    # 阴性对照 B：篡改备份源中的外部回执原始字节后再打备份 → 演练必检出 external_receipt_sha_mismatch
    raw_files = list((data_dir / "fde" / "engagements" / "eng-v19" / "external-receipts" / "raw").glob("*.json"))
    assert len(raw_files) == 1
    raw_files[0].write_bytes(raw_files[0].read_bytes() + b" ")
    bad_backup = tmp_path / "backup_corrupt_receipt.zip"
    airgap_ops.create_data_backup(data_dir, bad_backup)
    drill_bad = airgap_ops.verify_and_restore_drill(bad_backup, tmp_path / "sandbox_bad")
    assert drill_bad["drill_passed"] is False
    assert any(it.get("error") == "external_receipt_sha_mismatch" for it in drill_bad["corrupt_items"])

    # 5 分钟 Demo 沙箱同步生成并离线验真 ALCOA+ 合规包与模板资产包
    demo_res = demo_v14_sandbox.prepare_demo_sandbox(REPO_ROOT, tmp_path / "demo_v19")
    s = demo_res["summary"]
    assert s["passed"] is True
    assert s["steps_passed"] == s["steps_total"] == 15
    assert s["verification"]["compliance_pack_valid"] is True
    assert len(s["verification"]["compliance_pack_sha256"]) == 64
    assert len(s["verification"]["template_pack_sha256"]) == 64
    assert s["verification"]["template_pack_count"] == 2
    assert s["l3_acceptance"] is False and s["dba_reviewed"] is False
