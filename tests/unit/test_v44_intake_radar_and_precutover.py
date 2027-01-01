"""Change 4 Group 3 回归测试：D-007 repo_intake 三盲区修复、拔雷净化版 intake_radar、Pre-Cutover 必答门禁卡与四行业 Rubric Skill。"""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import threading
import urllib.error
import urllib.request
from typing import Any
import zlib

import pytest

from v2 import bandi_cli
from v2.fde import (
    context_ledger,
    events as fde_events,
    field_discovery,
    http_app as fde_http_app,
    intake_radar,
    pg_repository,
    pg_snapshot,
    pre_cutover,
    preflight,
    repo_intake,
    repository as fde_repo,
    team_auth,
    writer as fde_writer,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _seed_eng(data_dir: Path, eid: str = "eng-c4-intake") -> str:
    fde_writer.create_engagement(
        data_dir,
        tenant_id="default",
        engagement_id=eid,
        customer="制造工厂客户",
        title="D007 与 PreCutover 测试",
        data_level="L2",
    )
    fde_writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-I",
        sow_ref="SOW-I",
        client_dri="boss@factory.local",
        compliance_path="standard",
    )
    return eid


def test_repo_intake_d007_balanced_symbols_agents_briefs_conflicts_and_code_routes(tmp_path: Path) -> None:
    """根治 D-007 三盲区：1200 个 Python 函数不饿死 React/TS 符号、AGENTS.md+briefs 冲突检出、FastAPI/Express 路由提取不绕过写门禁。"""
    data_dir = tmp_path / "data"
    eid = _seed_eng(data_dir, "eng-d007")
    repo = tmp_path / "mixed_repo"
    (repo / "backend").mkdir(parents=True)
    (repo / "frontend" / "src").mkdir(parents=True)
    (repo / "briefs").mkdir(parents=True)

    # 1) 制造 2200 个 Python 函数定义（超过 2000 总上限）+ 30 个写路由排在只读路由前（防 [:25] 饿死 GET 路由，Codex #2 / #27）
    py_lines = ["from fastapi import FastAPI, APIRouter", "app = FastAPI()", "router = APIRouter()"]
    for j in range(30):
        py_lines.append(f'@router.post("/api/orders/mutate_{j:02d}")')
        py_lines.append(f"def mutate_order_{j:02d}(): return {{'ok': True}}")
    py_lines.append('@router.post("/api/orders/approve")')
    py_lines.append("def approve_order(): return {'ok': True}")
    py_lines.append('@app.get("/api/orders")')
    py_lines.append("def list_orders(): return []")
    for i in range(2200):
        py_lines.append(f"def helper_fn_{i:04d}(): return {i}")
    (repo / "backend" / "api_server.py").write_text("\n".join(py_lines) + "\n", encoding="utf-8")

    # 2) 前端 React/TSX + Vue 组件与 Express 路由
    (repo / "frontend" / "src" / "OrderBoard.tsx").write_text(
        "\n".join(
            [
                "export interface OrderItem { id: string; }",
                "export function OrderBoard() { return null; }",
                "export const SummaryCard = () => null;",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (repo / "frontend" / "src" / "Panel.vue").write_text(
        '<template><div/></template>\n<script setup lang="ts">\nexport function loadPanel() { return 1; }\n</script>\n',
        encoding="utf-8",
    )
    (repo / "frontend" / "src" / "proxy.ts").write_text(
        'router.get("/health", () => "ok");\nrouter.delete("/api/cache", () => "wiped");\n',
        encoding="utf-8",
    )

    # 3) AGENTS.md 与 briefs/delivery-brief.md 跨文档 SLA 口径冲突
    (repo / "AGENTS.md").write_text("# 协作规则\n工单响应 SLA 必须在 4小时 内完成处置。\n", encoding="utf-8")
    (repo / "briefs" / "delivery-brief.md").write_text("# 交付简报\n工单响应 SLA 承诺为 24小时 内响应。\n", encoding="utf-8")

    res = repo_intake.intake_repo(data_dir, eid, repo, apply=True, actor="fde@corp.local")

    # 盲区 1 验证：2200 个 Python 函数绝不饿死 React/TSX/Vue 前端符号
    sym = res["code_symbols_summary"]
    assert sym["coverage_balanced"] is True
    assert sym["by_language_family"]["backend"] > 0
    assert sym["by_language_family"]["frontend"] >= 3
    assert ".tsx" in sym["by_extension"] and ".vue" in sym["by_extension"]

    # 盲区 2 验证：AGENTS.md 与 briefs/delivery-brief.md 均进入原始资料并检出 SLA 冲突
    raw_refs = {s["ref"] for s in res["raw_sources_draft"]}
    assert "AGENTS.md" in raw_refs
    assert "briefs/delivery-brief.md" in raw_refs
    assert any(c["topic"] == "sla_response" for c in res["conflict_signals"])

    # 盲区 3 验证：30+ 写路由不饿死 GET /api/orders，写路由绝不旁路写进 context_ledger，且带 contract_meta
    ifc_refs = {c["interface_ref"]: c for c in res["system_interface_candidates"]}
    assert "GET /api/orders" in ifc_refs and ifc_refs["GET /api/orders"]["detected_access_mode"] == "read_only"
    assert "POST /api/orders/approve" in ifc_refs and ifc_refs["POST /api/orders/approve"]["requires_approval_policy"] is True
    assert "GET /health" in ifc_refs
    assert "DELETE /api/cache" in ifc_refs and ifc_refs["DELETE /api/cache"]["requires_approval_policy"] is True

    ledger = context_ledger.load_context_ledger(data_dir, eid)
    assert ledger is not None
    stored_ifcs = {i["interface_ref"]: i for i in ledger["system_interfaces"]}
    assert "GET /api/orders" in stored_ifcs
    assert stored_ifcs["GET /api/orders"]["contract_meta"]["side_effect_level"] == "read_only"
    assert "POST /api/orders/approve" not in stored_ifcs
    assert "DELETE /api/cache" not in stored_ifcs
    assert any("POST /api/orders/mutate_00" in q["question"] for q in ledger["open_questions"])

    # field_discovery --apply 与离线预览同步验证：绝不把 POST/DELETE 写路由落为 read_only（DSH #2 / Codex #28）
    eid_fd = _seed_eng(data_dir, "eng-d007-fd")
    fd_res = field_discovery.run_field_discovery(repo, data_dir=data_dir, engagement_id=eid_fd, apply=True)
    assert fd_res["applied"] is True
    fd_ledger = context_ledger.load_context_ledger(data_dir, eid_fd)
    assert fd_ledger is not None
    fd_ifcs = {i["interface_ref"] for i in fd_ledger["system_interfaces"]}
    assert "GET /api/orders" in fd_ifcs
    assert not any(ref.startswith(("POST ", "DELETE ")) for ref in fd_ifcs)
    fd_standalone = field_discovery.run_field_discovery(repo, data_dir=None, engagement_id="", apply=False)
    assert any(c["interface_ref"] == "GET /api/orders" for c in fd_standalone["system_interface_candidates"])


def test_defused_intake_radar_no_sqlite_sampling_optional_zhclean_and_no_hardcoded_roi(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """验证净化版 intake_radar：SQLite 零行抽样、无 zhclean 平滑降级、4 类 SOP 隐患零明文 PII、多行业 5 件套无硬编码假 ROI。"""
    # 1) 构造含真实敏感明细行的 SQLite 库 + CSV（无 zhclean）
    data_src = tmp_path / "client_data"
    data_src.mkdir()
    db_path = data_src / "erp_prod.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE customers (id INTEGER PRIMARY KEY, full_name TEXT, mobile_phone TEXT, secret_note TEXT)")
    conn.execute("INSERT INTO customers VALUES (1, '张保密', '13987654321', 'TOP_SECRET_ROW_VALUE_999')")
    conn.commit()
    conn.close()
    (data_src / "orders.csv").write_text("order_id,amount,contact\nO1,100,buyer@client.example\n", encoding="utf-8")

    radar_out = tmp_path / "radar_out"
    data_card = intake_radar.run_radar_data(data_src, radar_out, preset="manufacturing_erp", zhclean_exe=None)
    assert data_card["sqlite_row_sampling_disabled"] is True
    assert data_card["zhclean_used"] is False
    assert "builtin_sqlite_schema_only" in data_card["engines_used"]
    assert "builtin_readonly" in data_card["engines_used"]
    # 验证 SQLite 字段对齐与 PII 列检出 WARN（Claude #2 / Codex #3 / DSH #10）
    sqlite_entry = [s for s in data_card["sources"] if s["format"] == "sqlite_schema_only"][0]
    assert sqlite_entry["verdict"] == "WARN"
    assert sqlite_entry["tables_count"] == 1
    assert sqlite_entry["pii_column_hits_count"] >= 1

    # 损坏 SQLite 文件必须判定为 BLOCK 且 overall_readiness == RED
    bad_db_dir = tmp_path / "bad_sqlite_dir"
    bad_db_dir.mkdir()
    (bad_db_dir / "broken.sqlite").write_bytes(b"NOT_A_VALID_SQLITE_FILE")
    bad_card = intake_radar.run_radar_data(bad_db_dir, tmp_path / "bad_radar_out", zhclean_exe=None)
    assert bad_card["overall_readiness"] == "RED"
    assert bad_card["sources"][0]["verdict"] == "BLOCK"

    card_json_txt = (radar_out / "data_radar_card.json").read_text(encoding="utf-8")
    assert "TOP_SECRET_ROW_VALUE_999" not in card_json_txt
    assert "13987654321" not in card_json_txt
    assert "buyer@client.example" not in card_json_txt
    assert not list(radar_out.rglob("*erp_prod*.csv"))

    # 2) 4 类 SOP 文档隐患体检（版本/作废混排、空白不可解析、缺元数据、PII 含文件名零明文输出、zlib 炸弹有界解压、空目录 UNSCANNED）
    docs_src = tmp_path / "client_docs"
    docs_src.mkdir()
    (docs_src / "SOP-01_v1_作废.md").write_text("旧版作废流程 2024-01-01 责任人:老王 密级 L2\n", encoding="utf-8")
    (docs_src / "SOP-01_v2.md").write_text("现行流程 生效日期:2026-01-01 责任人:李四 密级 L2\n联系 13800138000\n", encoding="utf-8")
    (docs_src / "回访_13811112222.md").write_text("回访记录 2026-01-02 责任人:王五 密级 L2\n", encoding="utf-8")
    (docs_src / "empty_scan.pdf").write_bytes(b"%PDF-1.4\n%%EOF")
    # 构造 4 MiB 高压缩比 zlib 流 PDF，验证有界流式解压绝不 OOM 且正常运行（Claude #7 / Codex #30）
    bomb_stream = zlib.compress(b"A" * (4 * 1024 * 1024))
    (docs_src / "zlib_bomb.pdf").write_bytes(b"%PDF-1.4\nstream\n" + bomb_stream + b"\nendstream\n%%EOF")
    (docs_src / "no_meta_guide.md").write_text("这是一份没有任何日期和责任人以及等级信息的普通说明文档。\n", encoding="utf-8")

    docs_out = tmp_path / "docs_out"
    docs_rep = intake_radar.run_radar_docs(docs_src, docs_out)
    assert docs_rep["overall_readiness"] == "RED"
    hz = docs_rep["hazards"]
    assert len(hz["version_conflicts"]) >= 1
    assert "empty_scan.pdf" in hz["unparseable_files"]
    assert any(m["ref"] == "no_meta_guide.md" for m in hz["missing_metadata_files"])
    assert any(p["ref"] == "SOP-01_v2.md" and "cn_phone" in p["categories"] for p in hz["pii_leak_files"])
    docs_json_txt = (docs_out / "docs_radar.json").read_text(encoding="utf-8")
    docs_md_txt = (docs_out / "docs_radar.md").read_text(encoding="utf-8")
    assert "13800138000" not in docs_json_txt
    assert "13811112222" not in docs_json_txt and "13811112222" not in docs_md_txt

    # 空目录必须报 UNSCANNED 而非伪造 GREEN（Codex #11 / DSH #11）
    empty_docs = tmp_path / "empty_docs_dir"
    empty_docs.mkdir()
    empty_rep = intake_radar.run_radar_docs(empty_docs, tmp_path / "empty_docs_out")
    assert empty_rep["overall_readiness"] == "UNSCANNED"

    # 3) 多行业立项 5 件套：零硬编码 $1200 / 假 ROI 占比，不自动锁 ARD
    iv = tmp_path / "interview.md"
    iv.write_text("- 老板痛点：原画分层命名混乱，外包交付规格反复打回。\n- 联系 boss@studio.example\n", encoding="utf-8")
    pack_out = tmp_path / "pack_out"
    pack = intake_radar.run_discover_pack(
        interview_path=iv,
        out_dir=pack_out,
        customer="星河原画工作室",
        project_title="原画资产质检交付台",
        engagement_id="eng-studio-1",
        industry="creative_studio",
        data_level="L2",
        data_radar_path=radar_out / "data_radar_card.json",
        docs_radar_path=docs_out / "docs_radar.json",
    )
    assert pack["requires_human_ard_lock"] is True and pack["hardcoded_roi_disabled"] is True
    assert len(pack["files"]) == 5
    tco_yaml = (pack_out / "03-tco-assumptions-template.yaml").read_text(encoding="utf-8")
    assert "monthly_infra_estimate_usd: 1200" not in tco_yaml
    assert "hardcoded_roi_disabled: true" in tco_yaml
    assert "boss@studio.example" not in (pack_out / "02-opportunity-brief.md").read_text(encoding="utf-8")

    # 4) CLI 冒烟：bandi radar data / docs / pack 与缺 --source 返回 2（DSH #18）
    capsys.readouterr()
    assert bandi_cli.main(["radar", "docs", "--json"]) == 2
    capsys.readouterr()
    assert bandi_cli.main(["radar", "docs", "--source", str(docs_src), "--json"]) == 0
    cli_rep = json.loads(capsys.readouterr().out)
    assert cli_rep["ok"] is True and cli_rep["radar"]["overall_readiness"] == "RED"


def test_pre_cutover_checklist_preflight_ha_cas_http_and_rubric_skill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """验证 Pre-Cutover 必答门禁卡（D-075/078/073/066）、权限/CAS/损坏 fail-closed、Preflight 集成及 4 行业 Skill 资产包。"""
    eid = _seed_eng(tmp_path, "eng-cutover")

    # 1) 默认未填：ready_for_cutover=False，列出 5 项必答
    d0 = pre_cutover.load_pre_cutover_checklist(tmp_path, eid)
    assert d0["ready_for_cutover"] is False and len(d0["missing_items"]) == 5

    # 2) 阴性对照：普通角色禁止签认、checked 缺 evidence_ref 拒收、waived 缺 waiver_reason 拒收
    with pytest.raises(pre_cutover.PreCutoverError) as exc_role:
        pre_cutover.save_pre_cutover_checklist(tmp_path, eid, [], actor="op@local", actor_role="fde")
    assert exc_role.value.code == "forbidden"

    with pytest.raises(pre_cutover.PreCutoverError) as exc_ev:
        pre_cutover.save_pre_cutover_checklist(
            tmp_path, eid, [{"item_id": "day0_admin_bootstrap", "checked": True, "evidence_ref": ""}], actor="lead@local", actor_role="fde_lead"
        )
    assert exc_ev.value.code == "invalid"

    with pytest.raises(pre_cutover.PreCutoverError) as exc_wv:
        pre_cutover.save_pre_cutover_checklist(
            tmp_path, eid, [{"item_id": "detached_daemon_watchdog", "waived": True, "waiver_reason": ""}], actor="lead@local", actor_role="fde_lead"
        )
    assert exc_wv.value.code == "invalid"

    # 严格布尔、空列表与重复 item_id 拒收（Codex #7, #16 / DSH #13）
    with pytest.raises(pre_cutover.PreCutoverError) as exc_empty:
        pre_cutover.save_pre_cutover_checklist(tmp_path, eid, [], actor="lead@local", actor_role="fde_lead")
    assert exc_empty.value.code == "invalid"
    with pytest.raises(pre_cutover.PreCutoverError) as exc_strbool:
        pre_cutover.save_pre_cutover_checklist(
            tmp_path, eid, [{"item_id": "day0_admin_bootstrap", "checked": "false", "evidence_ref": "ok"}], actor="lead@local", actor_role="fde_lead"
        )
    assert exc_strbool.value.code == "invalid"
    with pytest.raises(pre_cutover.PreCutoverError) as exc_dup:
        pre_cutover.save_pre_cutover_checklist(
            tmp_path,
            eid,
            [
                {"item_id": "day0_admin_bootstrap", "checked": True, "evidence_ref": "a.log"},
                {"item_id": "day0_admin_bootstrap", "checked": True, "evidence_ref": "b.log"},
            ],
            actor="lead@local",
            actor_role="fde_lead",
        )
    assert exc_dup.value.code == "invalid"

    # 3) Preflight 未完成时：常规模式 warn、严格私有化 fail，且越权项目受 allowed_engagements 拦截
    pf_warn = preflight.run_preflight(REPO_ROOT, tmp_path, engagement_id=eid, strict_privatization=False)
    assert {c["name"]: c for c in pf_warn["checks"]}["pre_cutover_checklist"]["status"] == "warn"
    pf_strict = preflight.run_preflight(REPO_ROOT, tmp_path, engagement_id=eid, strict_privatization=True)
    assert {c["name"]: c for c in pf_strict["checks"]}["pre_cutover_checklist"]["status"] == "fail"
    pf_denied = preflight.run_preflight(REPO_ROOT, tmp_path, engagement_id=eid, allowed_engagements=["eng-other"])
    assert {c["name"]: c for c in pf_denied["checks"]}["pre_cutover_checklist"]["status"] == "fail"

    # 4) 补齐全部 5 项（4 checked + 1 显式理由 waived）→ ready_for_cutover=True + 事件账留痕 + preflight pass
    full_items = [
        {"item_id": "day0_admin_bootstrap", "checked": True, "evidence_ref": "cutover/bootstrap_ok.log"},
        {"item_id": "credential_hygiene", "checked": True, "evidence_ref": "cutover/pwd_policy.md"},
        {"item_id": "staff_day0_onboarding", "checked": True, "evidence_ref": "cutover/staff_card.pdf"},
        {"item_id": "dry_run_full_chain", "checked": True, "evidence_ref": "cutover/dryrun_full.log"},
        {"item_id": "detached_daemon_watchdog", "waived": True, "waiver_reason": "目标现场使用 K8s Deployment 托管进程"},
    ]
    saved = pre_cutover.save_pre_cutover_checklist(tmp_path, eid, full_items, actor="lead@corp.local", actor_role="fde_lead")
    assert saved["ready_for_cutover"] is True and saved["completed_count"] == 5
    assert saved["waived_items"] == ["detached_daemon_watchdog"]
    assert any(e.get("payload", {}).get("target") == "pre_cutover_checklist" for e in fde_events.load_events(tmp_path, eid))

    # File-First 模式 expected_version CAS 冲突检测（Codex #8）
    with pytest.raises(pre_cutover.PreCutoverError) as exc_ff_cas:
        pre_cutover.save_pre_cutover_checklist(
            tmp_path, eid, full_items, actor="lead@corp.local", actor_role="fde_lead", expected_version=99
        )
    assert exc_ff_cas.value.code == "version_conflict"

    # File-First 事件链损坏时自动回滚清单写入，绝不落幽灵成功状态（Codex #15 / DSH #9）
    rb_dir = tmp_path / "rb_data"
    eid_rb = _seed_eng(rb_dir, "eng-cutover-rb")
    fde_events.event_log_path(rb_dir, eid_rb).write_text("{broken-event-chain\n", encoding="utf-8")
    with pytest.raises(pre_cutover.PreCutoverError) as exc_rb:
        pre_cutover.save_pre_cutover_checklist(rb_dir, eid_rb, full_items, actor="lead@corp.local", actor_role="fde_lead")
    assert exc_rb.value.code == "corrupt"
    assert not pre_cutover.pre_cutover_path(rb_dir, eid_rb).exists()

    pf_pass = preflight.run_preflight(REPO_ROOT, tmp_path, engagement_id=eid, strict_privatization=False)
    assert {c["name"]: c for c in pf_pass["checks"]}["pre_cutover_checklist"]["status"] == "pass"

    # 5) CLI pre-cutover show 返回 0
    capsys.readouterr()
    assert bandi_cli.main(["pre-cutover", "show", "--engagement", eid, "--data-dir", str(tmp_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["pre_cutover"]["ready_for_cutover"] is True

    # 6) HA CAS 409 冲突保护 + HTTP 403/200/409
    ha_db = tmp_path / "pc_cas.sqlite3"
    repo = pg_repository.PostgresStateRepository(dialect="sqlite", sqlite_path=ha_db)
    repo.ensure_schema()
    pg_snapshot.migrate_file_to_ha_repository(tmp_path, repo, dry_run=False, verify=True)
    monkeypatch.setenv("BANDI_STORAGE_BACKEND", "sqlite_ha")
    monkeypatch.setenv("BANDI_SQLITE_HA_PATH", str(ha_db))
    fde_repo.reset_active_repository_cache()
    try:
        op_fde = team_auth.create_operator(tmp_path, operator_id="fde-u", email="u@c.local", name="U", role="fde")
        op_lead = team_auth.create_operator(tmp_path, operator_id="lead-u", email="l@c.local", name="L", role="fde_lead")
        app = fde_http_app.FdeApp(data_dir=tmp_path, require_read_auth=True)
        srv = fde_http_app.make_fde_server(app, host="127.0.0.1", port=0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            def _put(tok: str, body: dict[str, Any]) -> int:
                req = urllib.request.Request(
                    f"{base}/api/fde/engagements/{eid}/pre-cutover",
                    data=json.dumps(body).encode("utf-8"),
                    method="PUT",
                    headers={"X-Console-Token": tok, "Content-Type": "application/json"},
                )
                try:
                    with urllib.request.urlopen(req, timeout=5) as r:
                        return r.status
                except urllib.error.HTTPError as e:
                    return e.code

            assert _put(op_fde["token"], {"items": full_items}) == 403
            assert _put(op_lead["token"], {"items": full_items, "expected_version": 99}) == 409
            assert _put(op_lead["token"], {"items": full_items}) == 200
        finally:
            srv.shutdown()
            srv.server_close()
    finally:
        repo.close()
        monkeypatch.undo()
        fde_repo.reset_active_repository_cache()

    # 7) 损坏 JSON 必须 fail-closed
    pre_cutover.pre_cutover_path(tmp_path, eid).write_text("{corrupt", encoding="utf-8")
    corrupt_doc = pre_cutover.load_pre_cutover_checklist(tmp_path, eid)
    assert corrupt_doc["status"] == "corrupt" and corrupt_doc["ready_for_cutover"] is False

    # 8) 便携 Skill 与四行业 Rubric 资产包完整性检查
    skill_md = REPO_ROOT / "skills" / "bandi-field-discovery-and-cutover" / "SKILL.md"
    rubric_md = REPO_ROOT / "skills" / "bandi-field-discovery-and-cutover" / "industry-interview-rubrics.md"
    assert skill_md.is_file() and rubric_md.is_file()
    skill_txt = skill_md.read_text(encoding="utf-8")
    rubric_txt = rubric_md.read_text(encoding="utf-8")
    for tag in ("D-075", "D-078", "D-073", "D-066"):
        assert tag in skill_txt
    for ind in ("creative_studio", "manufacturing_erp", "pharma_gxp", "finance"):
        assert ind in rubric_txt
