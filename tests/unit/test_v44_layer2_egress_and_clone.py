"""Change 3 Group 1 回归测试：出口守卫、61/61 HA 注册表、patch_filter（D-035）与 workspace-clone。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from v2 import bandi_cli
from v2.fde import (
    dispatch_bridge,
    docling_bridge,
    egress_guard,
    events as fde_events,
    local_executor,
    patch_filter,
    patch_sandbox,
    pg_repository,
    pg_snapshot,
    repository as fde_repo,
    state_io,
    worker_spi,
    workspace_clone,
    writer as fde_writer,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _seed_eng(data_dir: Path, eid: str = "eng-l2-egress", *, data_level: str = "L1") -> str:
    fde_writer.create_engagement(
        data_dir,
        tenant_id="default",
        engagement_id=eid,
        customer="ACME Corp",
        title="Layer2 Egress Test",
        data_level=data_level,
    )
    fde_writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-2026-01",
        sow_ref="SOW-2026-01",
        client_dri="boss@acme.local",
        compliance_path="standard",
    )
    return eid


def test_registry_61_domains_and_sqlite_ha_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 PERSISTENT_STATE_REGISTRY 达到 61/61 = 100% HA，并验证 egress_policy 与 cutover_windows 双模迁移与导出。"""
    from v2.fde import gate_branch

    assert len(state_io.PERSISTENT_STATE_REGISTRY) >= 61
    assert "egress_policy" in state_io.REGISTRY_BY_DOMAIN_ID
    assert "cutover_windows" in state_io.REGISTRY_BY_DOMAIN_ID
    cov = state_io.ha_domain_coverage_report(tmp_path)
    assert cov["total_persistent_domains"] >= 61
    assert cov["ha_wired_domains"] == cov["total_persistent_domains"]
    assert cov["coverage_percent"] == 100.0

    src_dir = tmp_path / "file_src"
    eid = _seed_eng(src_dir, "eng-ha61", data_level="L1")
    egress_guard.save_egress_policy(
        src_dir,
        eid,
        code_egress_policy="sanitized_clone_allowed",
        actor="lead@corp.local",
        actor_role="fde_lead",
        note="允许脱敏工作区外包评审",
    )
    gate_branch.save_cutover_windows(
        src_dir,
        eid,
        [
            {
                "window_id": "ql-snap",
                "label": "quant-lens 夜间快照窗",
                "kind": "recurring_weekly",
                "timezone": "Asia/Shanghai",
                "weekdays": [0, 1, 2, 3, 4],
                "start_hhmm": "21:10",
                "end_hhmm": "21:35",
                "blocked_actions": ["cutover", "merge"],
            }
        ],
        actor="lead@corp.local",
        actor_role="fde_lead",
    )

    ha_db = tmp_path / "ha61.sqlite3"
    repo = pg_repository.PostgresStateRepository(dialect="sqlite", sqlite_path=ha_db)
    repo.ensure_schema()
    mig = pg_snapshot.migrate_file_to_ha_repository(src_dir, repo, dry_run=False, verify=True)
    assert mig["ok"] is True and mig["post_verify_passed"] is True
    assert mig["migrated_counts_by_namespace"].get("egress_policy", 0) == 1
    assert mig["migrated_counts_by_namespace"].get("cutover_windows", 0) == 1

    monkeypatch.setenv("BANDI_STORAGE_BACKEND", "sqlite_ha")
    monkeypatch.setenv("BANDI_SQLITE_HA_PATH", str(ha_db))
    fde_repo.reset_active_repository_cache()
    try:
        empty_pod = tmp_path / "empty_pod_b"
        empty_pod.mkdir()
        loaded_ep = egress_guard.load_egress_policy(empty_pod, eid)
        assert loaded_ep["status"] == "valid"
        assert loaded_ep["code_egress_policy"] == "sanitized_clone_allowed"
        assert loaded_ep["zdr_claim_forbidden"] is True

        loaded_cw = gate_branch.load_cutover_windows(empty_pod, eid)
        assert loaded_cw["status"] == "valid"
        assert len(loaded_cw["windows"]) == 1
        assert loaded_cw["windows"][0]["window_id"] == "ql-snap"

        exp_dir = tmp_path / "ha_export"
        pg_snapshot.export_engagement_to_files(repo, eid, exp_dir)
        assert (exp_dir / "fde" / "engagements" / eid / "egress-policy.json").is_file()
        assert (exp_dir / "fde" / "engagements" / eid / "cutover-windows.json").is_file()
    finally:
        repo.close()
        monkeypatch.undo()
        fde_repo.reset_active_repository_cache()


def test_egress_policy_default_corrupt_roles_and_channel_enforcement(tmp_path: Path) -> None:
    """验证默认 strict_local_only、损坏 fail-closed、L2/L3 锁死、角色拦截与全通道 enforce_egress。"""
    eid_l1 = _seed_eng(tmp_path, "eng-eg-l1", data_level="L1")
    eid_l2 = _seed_eng(tmp_path, "eng-eg-l2", data_level="L2")

    # 1) 未配置默认 strict_local_only 且恒定 zdr_claim_forbidden=True
    default_doc = egress_guard.load_egress_policy(tmp_path, eid_l1)
    assert default_doc["configured"] is False
    assert default_doc["code_egress_policy"] == "strict_local_only"
    assert default_doc["zdr_claim_forbidden"] is True

    # 2) 默认策略阻断所有主动外发（即便项目为 L1），但放行回环本地模型/本地 docling
    for ch in ("code_payload", "external_llm", "docling_remote", "workspace_export"):
        with pytest.raises(egress_guard.EgressGuardError) as exc_info:
            egress_guard.enforce_egress(tmp_path, eid_l1, channel=ch, target_url="https://api.openai.com/v1")
        assert exc_info.value.code == "egress_policy_blocked"

    local_ok = egress_guard.enforce_egress(
        tmp_path, eid_l1, channel="external_llm", target_url="http://127.0.0.1:11434/v1"
    )
    assert local_ok["allowed"] is True and local_ok["target_scope"] == "local"

    # 3) 低权限角色改策略被拒；L2 严禁放宽至非本地策略
    with pytest.raises(egress_guard.EgressGuardError) as exc_role:
        egress_guard.save_egress_policy(
            tmp_path, eid_l1, code_egress_policy="sanitized_clone_allowed", actor="op@local", actor_role="fde_operator"
        )
    assert exc_role.value.code == "forbidden"

    with pytest.raises(egress_guard.EgressGuardError) as exc_l2:
        egress_guard.save_egress_policy(
            tmp_path, eid_l2, code_egress_policy="approved_cloud_l1_only", actor="lead@local", actor_role="fde_lead"
        )
    assert exc_l2.value.code == "data_level_blocked"

    # 4) 显式落盘 strict_local_only 后，连入站 external_cli_receipt 与 SPI 也硬阻断；同时事件账记录签认
    egress_guard.save_egress_policy(
        tmp_path, eid_l1, code_egress_policy="strict_local_only", actor="lead@local", actor_role="fde_lead", note="锁定纯本地"
    )
    evts = fde_events.load_events(tmp_path, eid_l1)
    assert any(e.get("payload", {}).get("target") == "egress_policy" for e in evts)

    with pytest.raises(egress_guard.EgressGuardError) as exc_rcpt:
        egress_guard.enforce_egress(tmp_path, eid_l1, channel="external_cli_receipt")
    assert exc_rcpt.value.code == "egress_policy_blocked"

    ext_adapter = worker_spi.ExternalL1Adapter()
    with pytest.raises(worker_spi.WorkerSpiError) as exc_spi:
        worker_spi.enforce_spi_data_level(ext_adapter, "L1", data_dir=tmp_path, engagement_id=eid_l1)
    assert exc_spi.value.code == "data_level_blocked"

    # 5) dispatch_bridge 在显式 strict_local_only 下强制路由到本地执行器
    plan = dispatch_bridge.resolve_fde_dispatch(tmp_path, engagement_id=eid_l1, fde_role="builder")
    assert dispatch_bridge.is_local_executor(plan["executor"]) is True
    assert plan["egress_policy"]["code_egress_policy"] == "strict_local_only"

    # 6) docling_bridge 与 local_executor 接入统一出口守卫拦截公网端点
    with pytest.raises(docling_bridge.DoclingBridgeError) as exc_doc:
        docling_bridge.parse_document_bytes(
            b"# hello",
            "spec.md",
            data_level="L1",
            data_dir=tmp_path,
            engagement_id=eid_l1,
            env={docling_bridge.DOCLING_URL_ENV: "https://docling.public.example"},
        )
    assert exc_doc.value.code == "egress_policy_blocked"

    with pytest.raises(local_executor.LocalExecutorError):
        local_executor.validate_local_base_url(
            "https://cloud.example.com/v1",
            data_dir=tmp_path,
            engagement_id=eid_l1,
        )

    # 7) 损坏 egress-policy.json 必须 fail-closed 锁死
    egress_guard.egress_policy_path(tmp_path, eid_l1).write_text("{corrupt", encoding="utf-8")
    corrupt_doc = egress_guard.load_egress_policy(tmp_path, eid_l1)
    assert corrupt_doc["status"] == "corrupt" and corrupt_doc["code_egress_policy"] == "strict_local_only"
    with pytest.raises(egress_guard.EgressGuardError) as exc_c:
        egress_guard.enforce_egress(tmp_path, eid_l1, channel="external_cli_receipt")
    assert exc_c.value.code == "egress_policy_corrupt"


def test_patch_filter_d035_large_file_diagnostic_and_sandbox_budget(tmp_path: Path) -> None:
    """根治 D-035：编辑 >512 KiB 文件精确报 file_skipped_too_large；支持 .bandi-patch-ignore 并拒绝越界规则。"""
    # 验证 patch_sandbox.py 瘦身达标（<= 540 行）
    sandbox_lines = len((REPO_ROOT / "v2" / "fde" / "patch_sandbox.py").read_text(encoding="utf-8").splitlines())
    assert sandbox_lines <= 540, f"patch_sandbox.py 行数 {sandbox_lines} 超出 540 目标"

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "app.py").write_text("x = 1\n", encoding="utf-8")
    (ws / "huge_bundle.html").write_text("A" * (patch_filter.MAX_SINGLE_FILE_BYTES + 2048), encoding="utf-8")
    (ws / "noise.tmp.txt").write_text("skip me\n", encoding="utf-8")
    (ws / ".bandi-patch-ignore").write_text("# comment\nnoise.tmp.txt\n", encoding="utf-8")

    shadow = tmp_path / "shadow"
    meta = patch_sandbox.create_clean_shadow_copy(ws, shadow)
    assert meta["skipped_large"] == 1
    assert meta["skipped_ignored"] == 1
    assert not (shadow / "noise.tmp.txt").exists()
    assert len(meta["skipped_large_files"]) == 1
    assert meta["skipped_large_files"][0]["path"] == "huge_bundle.html"
    assert meta["skipped_large_files"][0]["size_bytes"] > patch_filter.MAX_SINGLE_FILE_BYTES

    # 阴性对照：尝试编辑超大文件必须精确报 file_skipped_too_large，绝不报 search_not_found
    with pytest.raises(patch_sandbox.PatchSandboxError) as exc_large:
        patch_sandbox.run_patch_proposal_pipeline(
            ws,
            [{"path": "huge_bundle.html", "search": "AAAA", "replace": "BBBB"}],
        )
    assert exc_large.value.code == "file_skipped_too_large"
    assert "512 KiB" in str(exc_large.value)

    # 阴性对照：非法 .bandi-patch-ignore（含 .. 或绝对路径）必须 fail-closed 拒绝
    for bad_rule in ("../escape.txt\n", "/etc/passwd\n", "C:\\Windows\\win.ini\n"):
        (ws / ".bandi-patch-ignore").write_text(bad_rule, encoding="utf-8")
        with pytest.raises(patch_sandbox.PatchSandboxError) as exc_bad:
            patch_sandbox.create_clean_shadow_copy(ws, tmp_path / "shadow_bad")
        assert exc_bad.value.code == "unsafe_ignore_rule"


def test_workspace_clone_strips_secrets_redacts_or_strips_pii_and_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """验证 bandi workspace-clone 剥离高敏文件、双档 fixtures PII 处理、防呆校验与出口策略联动。"""
    src = tmp_path / "src_repo"
    (src / ".git").mkdir(parents=True)
    (src / ".git" / "config").write_text("[core]\n\trepositoryformatversion = 0\n", encoding="utf-8")
    (src / "src").mkdir()
    (src / "src" / "main.py").write_text("print('ok')\n", encoding="utf-8")
    (src / ".env").write_text("API_SECRET=real_value_123\n", encoding="utf-8")
    (src / ".env.example").write_text("API_SECRET=placeholder\nCONTACT=boss@corp.example\n", encoding="utf-8")
    (src / "prod.sqlite").write_bytes(b"SQLite format 3\x00dummy")
    fake_key_hdr = "-----BEGIN " + "RSA PRIVATE KEY-----\n"
    fake_api_tok = "sk-" + "1234567890abcdef1234"
    (src / "id_rsa.pem").write_text(fake_key_hdr + "abc\n", encoding="utf-8")
    (src / "node_modules" / "pkg").mkdir(parents=True)
    (src / "node_modules" / "pkg" / "index.js").write_text("module.exports={}\n", encoding="utf-8")
    (src / "fixtures").mkdir()
    (src / "fixtures" / "sample.csv").write_text(
        f"name,email,phone,token\n张三,alice@secret.example,13812345678,{fake_api_tok}\n",
        encoding="utf-8",
    )

    # 1) redact 模式：剥离高敏文件 + 样例 PII 就地脱敏 + 清单零宿主机绝对路径
    dst_redact = tmp_path / "clean_redact"
    res_r = workspace_clone.clone_clean_workspace(src, dst_redact, pii_mode="redact")
    assert res_r["ok"] is True
    assert (dst_redact / "src" / "main.py").is_file()
    assert not (dst_redact / ".git").exists()
    assert not (dst_redact / ".env").exists()
    assert not (dst_redact / "prod.sqlite").exists()
    assert not (dst_redact / "id_rsa.pem").exists()
    assert not (dst_redact / "node_modules").exists()

    scrubbed_csv = (dst_redact / "fixtures" / "sample.csv").read_text(encoding="utf-8")
    assert "alice@secret.example" not in scrubbed_csv
    assert "13812345678" not in scrubbed_csv
    assert fake_api_tok not in scrubbed_csv
    assert "[REDACTED_PII]" in scrubbed_csv

    manifest_text = (dst_redact / "clone-manifest.json").read_text(encoding="utf-8")
    assert str(tmp_path) not in manifest_text
    manifest = json.loads(manifest_text)
    assert manifest["redacted_files_count"] >= 2  # fixtures/sample.csv + .env.example
    assert manifest["stripped_counts"].get("git_history", 0) >= 1
    assert manifest["stripped_counts"].get("env_secret", 0) >= 1
    assert manifest["stripped_counts"].get("db_or_dump", 0) >= 1

    # 2) strip 模式：含 PII 的 fixture 直接整文件剥离
    dst_strip = tmp_path / "clean_strip"
    res_s = workspace_clone.clone_clean_workspace(src, dst_strip, pii_mode="strip")
    assert not (dst_strip / "fixtures" / "sample.csv").exists()
    assert res_s["manifest"]["stripped_counts"].get("fixture_pii_stripped", 0) >= 1

    # 3) 防呆：目标位于源目录内或非空均拒
    with pytest.raises(workspace_clone.WorkspaceCloneError) as exc_nest:
        workspace_clone.clone_clean_workspace(src, src / "sub_clone")
    assert exc_nest.value.code == "unsafe_destination"

    with pytest.raises(workspace_clone.WorkspaceCloneError) as exc_nonempty:
        workspace_clone.clone_clean_workspace(src, dst_redact)
    assert exc_nonempty.value.code == "destination_not_empty"

    # 4) 绑定项目出口策略：默认 strict_local_only 拒绝克隆；切至 sanitized_clone_allowed 后 CLI 成功
    data_dir = tmp_path / "data"
    eid = _seed_eng(data_dir, "eng-clone", data_level="L1")
    rc_blocked = bandi_cli.main(
        ["workspace-clone", "--source", str(src), "--dest", str(tmp_path / "cli_blk"), "--engagement", eid, "--data-dir", str(data_dir), "--json"]
    )
    assert rc_blocked == 2
    assert not (tmp_path / "cli_blk").exists()

    rc_set = bandi_cli.main(
        ["egress-policy", "set", "--engagement", eid, "--data-dir", str(data_dir), "--policy", "sanitized_clone_allowed", "--role", "fde_lead", "--json"]
    )
    assert rc_set == 0
    capsys.readouterr()

    rc_ok = bandi_cli.main(
        ["workspace-clone", "--source", str(src), "--dest", str(tmp_path / "cli_ok"), "--engagement", eid, "--data-dir", str(data_dir), "--json"]
    )
    assert rc_ok == 0
    out_json = json.loads(capsys.readouterr().out)
    assert out_json["ok"] is True
    assert out_json["manifest"]["egress_policy_applied"] == "sanitized_clone_allowed"


def test_review_hardening_egress_full_wiring_cas_and_clone_wal_pem_card_utf16(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """覆盖三方会审 F4/F5/F9/F13/F14：同步 ac_worker 拦截、local_executor/notifier 拦截、CLI 空角色拒单、HA CAS 冲突与 WAL/多行PEM/银行卡/UTF-16/二进制 fixture。"""
    from v2.fde import ac_worker, gate_branch
    from v2.portal import notifier

    data_dir = tmp_path / "data"
    eid = _seed_eng(data_dir, "eng-redteam-eg", data_level="L1")
    fde_writer.create_ard(
        data_dir,
        eid,
        problem="红队加固校验",
        scope="核心范围",
        non_goals=["无"],
        acceptance=[{"ac_id": "AC-1", "statement": "过", "verification": "单测", "owner": "fde@local"}],
    )
    fde_writer.lock_ard(data_dir, eid, version=1)

    # F14：CLI 省略 --role 不可绕过管理员校验
    rc_norole = bandi_cli.main(
        ["egress-policy", "set", "--engagement", eid, "--data-dir", str(data_dir), "--policy", "sanitized_clone_allowed", "--json"]
    )
    assert rc_norole == 2

    # F4：显式 strict_local_only 必须同步拦死 ac_worker.dispatch_ac_run(mode="external_cli_receipt")
    egress_guard.save_egress_policy(
        data_dir, eid, code_egress_policy="strict_local_only", actor="lead@corp.local", actor_role="fde_lead"
    )
    with pytest.raises(ac_worker.AcWorkerError) as exc_ac:
        ac_worker.dispatch_ac_run(
            data_dir,
            eid,
            ac_id="AC-1",
            mode="external_cli_receipt",
            external_receipt={"summary": "ok", "artifact_ref": "out.md", "artifact_sha256": "a" * 64},
        )
    assert exc_ac.value.code == "data_level_blocked"

    # F4：resolve_local_endpoint 透传 data_dir/engagement_id 拦公网端点
    with pytest.raises(local_executor.LocalExecutorError):
        local_executor.resolve_local_endpoint(
            "worker:local-qwen-airgap",
            data_dir=data_dir,
            engagement_id=eid,
            env={
                local_executor.LOCAL_LLM_BASE_URL_ENV: "https://api.mistral.ai/v1",
                local_executor.LOCAL_LLM_ALLOWED_HOSTS_ENV: "api.mistral.ai",
            },
        )

    # F4：notifier 在 BANDI_STRICT_CLOUD_DATA_LEVEL=DENY_ALL 下阻断公网 webhook
    notified_rep = notifier.dispatch_desensitized_notification(
        notifier.build_sanitized_event(engagement_id=eid, action="test", object_id="o1", result="ok"),
        env={
            notifier.FEISHU_WEBHOOK_ENV: "https://open.feishu.cn/open-apis/bot/v2/hook/demo",
            egress_guard.STRICT_CLOUD_DATA_LEVEL_ENV: "DENY_ALL",
        },
    )
    assert notified_rep["delivered"] is False
    assert "feishu" in notified_rep["channels_skipped_egress_blocked"]

    # F13：HA 模式下过期的 expected_version 触发 version_conflict
    ha_db = tmp_path / "cas.sqlite3"
    repo = pg_repository.PostgresStateRepository(dialect="sqlite", sqlite_path=ha_db)
    repo.ensure_schema()
    pg_snapshot.migrate_file_to_ha_repository(data_dir, repo, dry_run=False, verify=True)
    monkeypatch.setenv("BANDI_STORAGE_BACKEND", "sqlite_ha")
    monkeypatch.setenv("BANDI_SQLITE_HA_PATH", str(ha_db))
    fde_repo.reset_active_repository_cache()
    try:
        with pytest.raises(egress_guard.EgressGuardError) as exc_cas:
            egress_guard.save_egress_policy(
                data_dir, eid, code_egress_policy="sanitized_clone_allowed", actor="lead@corp.local", actor_role="fde_lead", expected_version=99
            )
        assert exc_cas.value.code == "version_conflict"
        with pytest.raises(gate_branch.GateBranchError) as exc_cw_cas:
            gate_branch.save_cutover_windows(
                data_dir, eid, [], actor="lead@corp.local", actor_role="fde_lead", expected_version=99
            )
        assert exc_cw_cas.value.code == "version_conflict"
    finally:
        repo.close()
        monkeypatch.undo()
        fde_repo.reset_active_repository_cache()

    # F5 + F9：SQLite WAL/SHM 剥离、多行 PEM/银行卡/密钥赋值/UTF-16 脱敏、二进制 fixture 剥离，同时保留 .github/workflows/ci.yml
    src = tmp_path / "rich_src"
    (src / ".github" / "workflows").mkdir(parents=True)
    (src / ".github" / "workflows" / "ci.yml").write_text("name: ci\n", encoding="utf-8")
    (src / "prod.sqlite-wal").write_bytes(b"WAL-SENSITIVE-DATA")
    (src / "prod.sqlite3-shm").write_bytes(b"SHM-SENSITIVE-DATA")
    (src / "fixtures").mkdir()
    pem_full = "-----BEGIN " + "PRIVATE KEY-----\nMIIBODYLINE1\nMIIBODYLINE2\n-----END " + "PRIVATE KEY-----\n"
    card_num = "4532" + "0151" + "1283" + "0366"
    (src / "fixtures" / "payload_sample.txt").write_text(
        f"{pem_full}card={card_num}\nAPI_SECRET=super_real_value_999\n",
        encoding="utf-8",
    )
    (src / "fixtures" / "utf16_users.csv").write_bytes("email\nboss@utf16.example\n".encode("utf-16"))
    (src / "fixtures" / "sheet.xlsx").write_bytes(b"PK\x03\x04\x00\x00binary_xlsx")

    dst = tmp_path / "rich_dst"
    res = workspace_clone.clone_clean_workspace(src, dst, pii_mode="redact")
    assert (dst / ".github" / "workflows" / "ci.yml").is_file()
    assert not (dst / "prod.sqlite-wal").exists()
    assert not (dst / "prod.sqlite3-shm").exists()
    assert not (dst / "fixtures" / "sheet.xlsx").exists()
    assert res["manifest"]["stripped_counts"].get("fixture_unscannable_stripped", 0) >= 1

    sec_txt = (dst / "fixtures" / "payload_sample.txt").read_text(encoding="utf-8")
    assert "MIIBODYLINE1" not in sec_txt and card_num not in sec_txt and "super_real_value_999" not in sec_txt
    assert "[REDACTED_PII]" in sec_txt
    u16_txt = (dst / "fixtures" / "utf16_users.csv").read_bytes().decode("utf-16")
    assert "boss@utf16.example" not in u16_txt and "[REDACTED_PII]" in u16_txt
