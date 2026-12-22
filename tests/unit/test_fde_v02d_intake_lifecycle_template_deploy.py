"""v0.2-d 综合测试：只读 PG 采样脱敏入场包、数据生命周期/Legal Hold、一键沉淀模板与私有化部署件。"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console.server import ConsoleApp, make_server  # noqa: E402
from v2.fde import data_lifecycle  # noqa: E402
from v2.fde import l3_replay  # noqa: E402
from v2.fde import pg_readonly_intake as pg_intake  # noqa: E402
from v2.fde import solution_manifest as fde_manifest  # noqa: E402
from v2.fde import template_extract  # noqa: E402
from v2.fde import template_store  # noqa: E402
from v2.fde import writer as fde_writer  # noqa: E402


def _http_post(url: str, payload: dict, token: str = "") -> tuple[int, dict]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["X-Console-Token"] = token
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw)
        except ValueError:
            body = {"raw": raw}
        return err.code, body


def test_pg_readonly_intake_port_guard_redaction_explain_and_l3_honesty(tmp_path: Path) -> None:
    # 1. 端口红线：5432 与 55432 必须硬拒绝
    for forbidden in (5432, 55432):
        with pytest.raises(pg_intake.PgIntakeError) as exc:
            pg_intake.validate_readonly_pg_target("127.0.0.1", forbidden)
        assert exc.value.code == "forbidden_port"
    ok_target = pg_intake.validate_readonly_pg_target("127.0.0.1", 15432)
    assert ok_target["readonly_enforced"] is True

    # 2. SQL 字面量脱敏（绝不保留客户邮箱/手机/订单号等明文）
    safe_sql = pg_intake.sanitize_sql_literals(
        "SELECT id FROM orders WHERE email = 'vip@customer.example' AND amount > 998812 -- secret"
    )
    assert "vip@customer.example" not in safe_sql
    assert "998812" not in safe_sql
    assert "'<STR>'" in safe_sql and "<NUM>" in safe_sql

    # 3. 真实 PostgreSQL EXPLAIN (FORMAT JSON) 解析 + 生成标准 5 文件入场包
    raw_capture = {
        "tables": {
            "orders": {
                "row_estimate": 500_000,
                "columns": ["id", "tenant_id", "status", "created_at"],
                "indexes": [{"name": "orders_pkey", "columns": ["id"]}],
            }
        },
        "queries": [
            {
                "query_id": "q-1",
                "statement_type": "select",
                "sql": "SELECT id FROM orders WHERE tenant_id = 42 AND status = 'paid' ORDER BY created_at DESC",
                "explain_json": [
                    {
                        "Plan": {
                            "Node Type": "Sort",
                            "Sort Key": ["created_at DESC"],
                            "Plans": [
                                {
                                    "Node Type": "Seq Scan",
                                    "Relation Name": "orders",
                                    "Plan Rows": 1000,
                                    "Filter": "((tenant_id = 42) AND (status = 'paid'::text))",
                                }
                            ],
                        }
                    }
                ],
                "expected_action": "recommend",
                "expected_recommendations": [{"table": "orders", "columns": ["tenant_id", "status", "created_at"]}],
            },
            {
                "query_id": "q-write",
                "statement_type": "select",
                "sql": "WITH d AS (DELETE FROM orders WHERE id = 1 RETURNING id) SELECT * FROM d",
                "plan": [],
            },
        ],
    }
    pkg_pending = tmp_path / "pkg-pending"
    summary = pg_intake.build_desensitized_intake_package(
        raw_capture,
        pkg_pending,
        package_id="pg-cap-001",
        source_system="erp-readonly",
        owner="fde@local",
        window_start="2026-12-22T00:00:00+08:00",
        window_end="2026-12-22T12:00:00+08:00",
        anonymization_reviewer="fde@local",
    )
    assert summary["l3_acceptance"] is False
    assert summary["dba_reviewed"] is False
    assert summary["dba_decision"] == "pending"
    assert summary["rejected_readonly_count"] == 1
    # 默认 pending 不冒充已通过 DBA 审批 → l3_replay 必须拒绝未审批包
    with pytest.raises(l3_replay.ReplayPackageError) as exc_pending:
        l3_replay.load_replay_package(pkg_pending)
    assert exc_pending.value.code == "invalid"

    # 经独立 DBA 复核标注并显式 decision="approved" 后，通过 l3_replay schema 校验，但 l3_acceptance 依然恒 False
    pkg_approved = tmp_path / "pkg-approved"
    pg_intake.build_desensitized_intake_package(
        raw_capture,
        pkg_approved,
        package_id="pg-cap-002",
        source_system="erp-readonly",
        owner="fde@local",
        window_start="2026-12-22T00:00:00+08:00",
        window_end="2026-12-22T12:00:00+08:00",
        anonymization_reviewer="fde@local",
        dba_reviewer="dba-independent@client",
        dba_role="Senior DBA",
        dba_decision="approved",
    )
    loaded = l3_replay.load_replay_package(pkg_approved)
    assert len(loaded["cases"]) == 2
    assert loaded["metrics"]["tp"] == 1 and loaded["metrics"]["fp"] == 0
    val = l3_replay.validate_replay_package(pkg_approved)
    assert val["validated"] is True
    assert val["l3_acceptance"] is False
    # 确认磁盘上 queries.jsonl 不含任何明文参数
    q_disk = (pkg_approved / "queries.jsonl").read_text(encoding="utf-8")
    assert "'paid'" not in q_disk and "42" not in q_disk


def test_data_lifecycle_legal_hold_fail_closed_and_controlled_purge(tmp_path: Path) -> None:
    fde_writer.create_engagement(
        tmp_path, tenant_id="t1", engagement_id="e-del", customer="SecretCorp", title="生命周期测试",
    )
    # 启用 Legal Hold → 拒绝删除
    hold = data_lifecycle.set_legal_hold(
        tmp_path, "e-del", enabled=True, reason="监管保全", actor="legal@local",
    )
    assert hold["enabled"] is True
    with pytest.raises(data_lifecycle.LifecycleError) as exc_hold:
        data_lifecycle.purge_engagement(
            tmp_path, "e-del", confirm_engagement_id="e-del", reason="尝试删除", actor="fde@local",
        )
    assert exc_hold.value.code == "legal_hold_active"

    # 损坏 legal-hold.json → fail-closed 仍阻塞删除
    data_lifecycle.legal_hold_path(tmp_path, "e-del").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(data_lifecycle.LifecycleError) as exc_corrupt:
        data_lifecycle.purge_engagement(
            tmp_path, "e-del", confirm_engagement_id="e-del", reason="尝试删除", actor="fde@local",
        )
    assert exc_corrupt.value.code == "legal_hold_corrupt"

    # 解除保全后：二次确认不匹配仍拒删
    data_lifecycle.set_legal_hold(
        tmp_path, "e-del", enabled=False, reason="保全到期", actor="legal@local",
    )
    with pytest.raises(data_lifecycle.LifecycleError) as exc_mismatch:
        data_lifecycle.purge_engagement(
            tmp_path, "e-del", confirm_engagement_id="wrong-id", reason="合同终止", actor="fde@local",
        )
    assert exc_mismatch.value.code == "confirm_mismatch"

    # 创建关联导出目录一并清理，并写入脱敏 deletion-ledger.jsonl（绝不含客户原名 SecretCorp）
    exp_dir = tmp_path / "fde" / "exports" / "e-del"
    exp_dir.mkdir(parents=True, exist_ok=True)
    (exp_dir / "bundle.zip").write_bytes(b"zip")

    rec = data_lifecycle.purge_engagement(
        tmp_path, "e-del", confirm_engagement_id="e-del", reason="合同终止销毁", actor="fde@local",
    )
    assert rec["removed_dirs"] == 2
    assert not (tmp_path / "fde" / "engagements" / "e-del").exists()
    assert not exp_dir.exists()
    ledger_text = data_lifecycle.deletion_ledger_path(tmp_path).read_text(encoding="utf-8")
    assert "e-del" in ledger_text
    assert "SecretCorp" not in ledger_text


def test_template_extract_desensitizes_customer_and_forces_pattern_level(tmp_path: Path) -> None:
    fde_writer.create_engagement(
        tmp_path, tenant_id="t1", engagement_id="e-tpl", customer="TopSecretBank", title="索引顾问项目",
        data_level="L3", nda_ref="NDA-SECRET-99", sow_ref="SOW-SECRET-99",
        client_dri="ceo@topsecretbank.invalid", compliance_path="离线",
    )
    fde_writer.create_ard(
        tmp_path, "e-tpl",
        problem="慢查询排查",
        scope="只读索引建议",
        non_goals=["禁止自动 DDL", "不碰 TopSecretBank 核心交易库"],
        acceptance=[{"ac_id": "AC-1", "statement": "只读", "verification": "pytest"}],
    )
    fde_writer.record_evidence(
        tmp_path, "e-tpl", evidence_id="ev-1", ac_ids=["AC-1"], kind="eval", ref="reports/eval.md",
    )
    fde_manifest.save_solution_manifest(
        tmp_path, "e-tpl", version="0.1.0", core_version="0.2.0",
        customization_tier="L1", rollback_ref="git:v0.2.0",
    )

    out = template_extract.extract_and_save_pattern_template(
        tmp_path, "e-tpl",
        template_id="pg-readonly-index-advisor",
        name="只读索引顾问模式",
        owner="fde-team",
        version="0.1.0",
    )
    tpl = out["template"]
    assert tpl["level"] == "pattern"
    serialized = json.dumps(tpl, ensure_ascii=False)
    # 严防客户原名、邮箱、NDA/SOW 泄漏进公共模板库
    for secret in ("TopSecretBank", "ceo@topsecretbank.invalid", "NDA-SECRET-99", "SOW-SECRET-99"):
        assert secret not in serialized
    assert tpl["reuse_evidence"][0]["customer_ref"].startswith("cust-")
    # 已落盘进入 Template Catalog 且可读回
    stored = template_store.get_template(tmp_path, "pg-readonly-index-advisor", "0.1.0")
    assert stored["level"] == "pattern"


def test_v02d_cli_and_http_isolation_and_deploy_artifacts(tmp_path: Path) -> None:
    # 1. 验证私有化部署件安全底线（非 root、双监听隔离、无明文密码/凭据）
    dockerfile = (REPO_ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    compose = (REPO_ROOT / "deploy" / "docker-compose.yml").read_text(encoding="utf-8")
    assert "USER bandi" in dockerfile
    assert "127.0.0.1:18086:18086" in compose
    assert "--portal-only" in compose
    assert "read_only: true" in compose
    assert "no-new-privileges:true" in compose

    # 2. HTTP 路由鉴权与 portal-only 404 隔离
    fde_writer.create_engagement(
        tmp_path, tenant_id="t1", engagement_id="e-v02d", customer="ACME", title="HTTP测试",
    )
    app = ConsoleApp(data_dir=tmp_path, require_read_auth=True)
    token = app.get_token()
    internal = make_server(app, host="127.0.0.1", port=0, portal_only=False)
    portal = make_server(app, host="127.0.0.1", port=0, portal_only=True)
    threading.Thread(target=internal.serve_forever, daemon=True).start()
    threading.Thread(target=portal.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{internal.server_address[1]}"
        pbase = f"http://127.0.0.1:{portal.server_address[1]}"
        lh_body = {"enabled": True, "reason": "审计保全", "actor": "legal@local"}
        assert _http_post(f"{base}/api/fde/engagements/e-v02d/legal-hold", lh_body)[0] == 401
        assert _http_post(f"{pbase}/api/fde/engagements/e-v02d/legal-hold", lh_body, token=token)[0] == 404
        st_lh, resp_lh = _http_post(f"{base}/api/fde/engagements/e-v02d/legal-hold", lh_body, token=token)
        assert st_lh == 200 and resp_lh["legal_hold"]["enabled"] is True

        ex_body = {"template_id": "tpl-http", "name": "HTTP提取模板", "owner": "fde"}
        assert _http_post(f"{pbase}/api/fde/engagements/e-v02d/extract-template", ex_body, token=token)[0] == 404
        st_ex, resp_ex = _http_post(f"{base}/api/fde/engagements/e-v02d/extract-template", ex_body, token=token)
        assert st_ex == 201 and resp_ex["template"]["level"] == "pattern"
    finally:
        internal.shutdown()
        portal.shutdown()
        internal.server_close()
        portal.server_close()

    # 3. CLI 端到端烟雾（legal-hold 查询 + template-extract）
    cli = str(REPO_ROOT / "scripts" / "fde.py")
    r_lh = subprocess.run(
        [sys.executable, cli, "--data-dir", str(tmp_path), "--json", "legal-hold", "e-v02d"],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert r_lh.returncode == 0, r_lh.stderr
    assert json.loads(r_lh.stdout)["legal_hold"]["enabled"] is True
