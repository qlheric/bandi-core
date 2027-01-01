"""Change 5 回归测试（含三方会审 C5-F1..C5-F8 红队加固）：
AdminView 治理档位折卡与无闪现加载、CLI 99->5 家族收敛与 bandi up 真实下游环境变量/SSRF/LAN 门禁、
Rust/Python doctor 只读默认/权限元数据对齐/旧二进制拦截/删除失败阴性对照、
旧 .ps1 退役与 UTF-16/大小写/子目录防回流扫描、legacy .vbs 清理、R2 不可收窄及 10 Skill 单仓等价台账校验。"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import time

import pytest

from scripts import audit_legacy_retirement, verify as verify_policy
from v2 import bandi_cli
from v2.fde import edge_bridge, local_executor, patch_docker_runner, security_primitives, user_autostart

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def test_admin_view_wires_governance_tier_avoids_flash_and_keeps_core_panels() -> None:
    """验证 AdminView.tsx 保留既有加载 effect、独立 tierLoading 防闪现卸载、动态文案及 4 块 solo 核心面板常显。"""
    admin_src = (REPO_ROOT / "fde-ui" / "src" / "views" / "AdminView.tsx").read_text(encoding="utf-8")
    helpers_src = (REPO_ROOT / "fde-ui" / "src" / "components" / "adminHelpers.tsx").read_text(encoding="utf-8")

    # 1) 保留既有无竞态加载 effect 签名（兼容 test_fde_ui_admin.py:392）
    assert "useEffect(() => {\n    loadPreview()\n    loadInvites()\n    loadCrs()" in admin_src
    # 2) 独立 tierLoading 防首屏闪现挂载→卸载企业面板，并支持动态展开/收起文案
    assert "const [tierLoading, setTierLoading] = useState(true)" in admin_src
    assert "!tierLoading && (enterpriseOverride ?? !defaultCollapsed)" in admin_src
    assert "getGovernanceTier(engagementId)" in admin_src
    assert "shouldCollapseEnterprisePanels" in admin_src
    assert "collapsed_enterprise_panels" in helpers_src
    assert "已临时展开模板资产" in admin_src and "已折叠模板资产" in admin_src
    assert 'data-testid="enterprise-panels-toggle-strip"' in admin_src
    assert 'data-testid="toggle-enterprise-panels-btn"' in admin_src

    marker = "{showEnterprisePanels && ("
    assert marker in admin_src
    before_fold, inside_fold = admin_src.split(marker, 1)
    for core_panel in ("<ReleasePanel", "<InvitationsPanel", "<EvidenceVisibilityPanel", "<ChangeRequestPanel"):
        assert core_panel in before_fold, f"核心面板 {core_panel} 不可被放入企业折叠块"
    for heavy_panel in ("<TemplateCatalogPanel", "jump-global-governance-btn", "<TeamGovernancePanel"):
        assert heavy_panel in inside_fold, f"企业重卡 {heavy_panel} 应受 showEnterprisePanels 控制"


def test_fde_cli_five_family_convergence_global_flags_and_legacy_alias_compatibility(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """验证 scripts/fde.py 全量 99 条子命令 100% 归入 5 大族、族后全局选项提升、`--` 护栏与新旧双语法等价。"""
    import fde as fde_cli
    from fde_cli import family_router

    parser = fde_cli._build_parser()
    sub_action = next(a for a in parser._actions if hasattr(a, "choices") and isinstance(a.choices, dict))
    parser_cmds = set(sub_action.choices.keys())
    mapped_cmds = family_router.all_mapped_commands()

    # 1) 100% 全量精确覆盖，零遗漏、零冗余、零家族名冲突
    assert mapped_cmds == parser_cmds, f"差异: missing={parser_cmds - mapped_cmds}, extra={mapped_cmds - parser_cmds}"
    assert len(family_router.FAMILY_ORDER) == 5
    assert set(family_router.FAMILY_ORDER).isdisjoint(parser_cmds)

    # 2) 默认 --help 仅展示 5 大族导航，不把 99 条平铺子命令全部倾倒
    capsys.readouterr()
    assert fde_cli.main(["--help"]) == 0
    root_help = capsys.readouterr().out
    for fam in ("eng", "ac", "portal", "ops", "admin"):
        assert fam in root_help
    assert len(root_help.splitlines()) < 30
    assert "clause-registry-save" not in root_help

    # 单族 --help 与非法子命令
    assert fde_cli.main(["ops", "--help"]) == 0
    ops_help = capsys.readouterr().out
    assert "preflight" in ops_help and "backup-create" in ops_help
    assert fde_cli.main(["ops", "nonexistent-subcmd"]) == 2
    capsys.readouterr()

    # 3) 真实执行对比：族前/族后全局选项与旧平铺别名结果 100% 等价（Claude #7）
    data_dir = tmp_path / "fde_data"
    assert fde_cli.main(["--data-dir", str(data_dir), "--json", "eng", "portfolio"]) == 0
    out_fam_before = json.loads(capsys.readouterr().out)
    assert fde_cli.main(["eng", "--data-dir", str(data_dir), "--json", "portfolio"]) == 0
    out_fam_after = json.loads(capsys.readouterr().out)
    assert fde_cli.main(["--data-dir", str(data_dir), "--json", "portfolio"]) == 0
    out_flat = json.loads(capsys.readouterr().out)
    for payload in (out_fam_before, out_fam_after, out_flat):
        # 剥离跨秒时钟字段，避免 3 次连续 CLI 调用跨越整秒触发假失败
        if isinstance(payload.get("portfolio"), dict) and "generated_at" in payload["portfolio"]:
            assert isinstance(payload["portfolio"].pop("generated_at"), str)
        if "generated_at" in payload:
            assert isinstance(payload.pop("generated_at"), str)
    assert out_fam_before == out_fam_after == out_flat

    # 4) `--list-all-commands` 在根选项区有效，但在 `--` 或子命令参数位绝不劫持（Codex #12 / Claude #7）
    norm_list, msg_list, rc_list = family_router.resolve_family_argv(["--list-all-commands"])
    assert norm_list is None and rc_list == 0 and "clause-registry-save" in msg_list
    norm_dash, _, rc_dash = family_router.resolve_family_argv(["exec-brief-verify", "--", "--list-all-commands"])
    assert rc_dash == 0 and norm_dash == ["exec-brief-verify", "--", "--list-all-commands"]

    # 5) 短别名解析校验：`ac dispatch` -> `ac-dispatch`
    norm, _, rc = family_router.resolve_family_argv(["ac", "dispatch", "--help"])
    assert rc == 0 and norm == ["ac-dispatch", "--help"]


def test_bandi_up_shortcut_flags_real_env_wiring_ssrf_and_lan_portal_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """验证 bandi up 写入真实下游消费环境变量、复用 D-007 URL 防 SSRF/query 校验、fail-closed --lan 与正确 portal_url。"""
    ws = tmp_path / "demo_ws"
    ws.mkdir()
    data_dir = tmp_path / "bandi_data"

    # 1) 合法一站式参数：注入真实下游消费变量（BANDI_ALLOWED_WORKSPACES / BANDI_ALLOWED_INTAKE_ROOTS / BANDI_LOCAL_LLM_BASE_URL / BANDI_PATCH_DOCKER_VERIFIER）
    capsys.readouterr()
    rc_ok = bandi_cli.main(
        [
            "up",
            "--data-dir",
            str(data_dir),
            "--workspace",
            str(ws),
            "--llm-url",
            "http://127.0.0.1:11434/",
            "--enable-docker",
            "--dry-run",
            "--json",
        ]
    )
    assert rc_ok == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["ok"] is True
    applied = plan["applied_env"]
    assert str(ws.resolve()) in applied["BANDI_ALLOWED_WORKSPACES"]
    assert str(ws.resolve()) in applied["BANDI_ALLOWED_INTAKE_ROOTS"]
    assert applied["BANDI_LOCAL_LLM_BASE_URL"] == "http://127.0.0.1:11434"
    assert applied["BANDI_PATCH_DOCKER_VERIFIER"] == "1"

    # 验证真实下游消费方模块名称 100% 匹配（Codex #2 / Claude #1 / DSH #1）
    assert local_executor.LOCAL_LLM_BASE_URL_ENV == "BANDI_LOCAL_LLM_BASE_URL"
    assert patch_docker_runner.DOCKER_VERIFIER_ENV == "BANDI_PATCH_DOCKER_VERIFIER"

    # 2) 阴性对照：缺失目录、含凭据/query/fragment/公有云/IMDS SSRF URL 均须返回 2
    assert bandi_cli.main(["up", "--data-dir", str(data_dir), "--workspace", str(tmp_path / "missing"), "--dry-run", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["code"] == "invalid_workspace"

    for bad_url in (
        "http://alice:secret@127.0.0.1:11434",
        "http://127.0.0.1:11434/v1?api_key=leak123",
        "http://127.0.0.1:11434/v1#frag",
        "http://169.254.169.254/latest/meta-data",
        "https://api.openai.com/v1",
        "ftp://127.0.0.1:21",
    ):
        assert bandi_cli.main(["up", "--data-dir", str(data_dir), "--llm-url", bad_url, "--dry-run", "--json"]) == 2
        assert json.loads(capsys.readouterr().out)["code"] == "invalid_llm_url", f"应拒绝 {bad_url}"

    # 3) 阴性对照：内部工作台单传 --lan（无 --portal-only）必须 fail-closed 拦截
    assert bandi_cli.main(["up", "--data-dir", str(data_dir), "--lan", "--dry-run", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["code"] == "lan_requires_portal_only"

    # 4) 阴性对照：--portal-only --lan 缺少四项非回环安全前提必须 fail-closed 拦截
    for k in (
        "PORTAL_ALLOW_NON_LOOPBACK",
        "PORTAL_TLS_CERTFILE",
        "PORTAL_TLS_KEYFILE",
        "PORTAL_TRUST_PROXY",
        "PORTAL_TRUSTED_PROXIES",
        "PORTAL_PUBLIC_BASE_URL",
        "BANDI_PORTAL_BASE_URL",
        "PORTAL_COOKIE_SECURE",
        "PORTAL_ALLOWED_HOSTS",
        "PORTAL_ALLOWED_ORIGINS",
    ):
        monkeypatch.delenv(k, raising=False)
    assert bandi_cli.main(["up", "--data-dir", str(data_dir), "--portal-only", "--lan", "--dry-run", "--json"]) == 2
    err_lan = json.loads(capsys.readouterr().out)
    assert err_lan["code"] == "portal_lan_exposure_blocked" and len(err_lan["errors"]) >= 4

    # 5) 正例：受信反代 HTTPS 模式下 portal_url 展示真实公网 https 基址而非 http://0.0.0.0（Codex #10 / Claude #6）
    monkeypatch.setenv("PORTAL_TRUST_PROXY", "1")
    monkeypatch.setenv("PORTAL_TRUSTED_PROXIES", "127.0.0.1/32")
    monkeypatch.setenv("PORTAL_PUBLIC_BASE_URL", "https://portal.example.com")
    monkeypatch.setenv("PORTAL_COOKIE_SECURE", "1")
    monkeypatch.setenv("PORTAL_ALLOWED_HOSTS", "portal.example.com")
    monkeypatch.setenv("PORTAL_ALLOWED_ORIGINS", "https://portal.example.com")
    assert bandi_cli.main(["up", "--data-dir", str(data_dir), "--portal-only", "--lan", "--dry-run", "--json"]) == 0
    lan_plan = json.loads(capsys.readouterr().out)
    assert lan_plan["ok"] is True and lan_plan["lan_exposure"] is True
    assert lan_plan["portal_url"] == "https://portal.example.com/portal/"
    assert lan_plan["listen_url"] == "http://0.0.0.0:18086/"
    assert "--allow-portal-non-loopback" in lan_plan["command"]


def test_edge_doctor_zero_write_readonly_default_dual_engine_alignment_and_old_binary_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """验证 Rust 与 Python 双引擎引擎身份、只读零写入 mtime 零变化、只读目录元数据告警对齐、删除探针失败阻断与旧二进制拒信。"""
    import shutil
    import uuid

    edge_bridge.shutdown_edge_pools()
    has_rust_bin = edge_bridge.locate_bandi_edge_binary(repo_root=REPO_ROOT) is not None
    assert has_rust_bin, "当前仓库已编译原生 bandi-edge 二进制，应可定位用于双引擎实测"

    base_tmp = REPO_ROOT / "rust" / "bandi-edge" / "target" / f".tmp_c5_doc_{uuid.uuid4().hex[:8]}"
    base_tmp.mkdir(parents=True, exist_ok=True)
    try:
        for prefer_rust, expected_engine in ((True, "rust_bandi_edge"), (False, "python_fallback")):
            ro_dir = base_tmp / f"ro_{prefer_rust}"
            ro_dir.mkdir()
            old_ts = time.time() - 120.0
            os.utime(ro_dir, (old_ts, old_ts))
            mtime_before = ro_dir.stat().st_mtime_ns

            rep_ro = edge_bridge.run_edge_doctor(
                data_dir=ro_dir, ports=(), airgap=False, probe_write=False, prefer_rust=prefer_rust, repo_root=REPO_ROOT
            )
            assert rep_ro["engine"] == expected_engine
            assert rep_ro["ok"] is True
            assert rep_ro["read_only_probe"] is True
            assert ro_dir.stat().st_mtime_ns == mtime_before, f"{expected_engine} 默认只读体检改动了目录 mtime"
            assert list(ro_dir.iterdir()) == []

            # 含 .env 敏感文件时双引擎均对 data_dir_rw 报 warn
            dirty_dir = base_tmp / f"dirty_{prefer_rust}"
            dirty_dir.mkdir()
            (dirty_dir / ".env").write_text("SAMPLE=1\n", encoding="utf-8")
            rep_dirty = edge_bridge.run_edge_doctor(
                data_dir=dirty_dir, ports=(), airgap=False, probe_write=False, prefer_rust=prefer_rust, repo_root=REPO_ROOT
            )
            assert rep_dirty["engine"] == expected_engine
            dd_chk = next(c for c in rep_dirty["checks"] if c["name"] == "data_dir_rw")
            assert dd_chk["status"] == "warn" and ".env" in dd_chk["detail"]

            # 显式 probe_write=True：执行写删回读探针并清理零残留
            pw_dir = base_tmp / f"pw_{prefer_rust}"
            pw_dir.mkdir()
            rep_pw = edge_bridge.run_edge_doctor(
                data_dir=pw_dir, ports=(), airgap=False, probe_write=True, prefer_rust=prefer_rust, repo_root=REPO_ROOT
            )
            assert rep_pw["engine"] == expected_engine
            assert rep_pw["ok"] is True
            assert rep_pw["read_only_probe"] is False
            assert list(pw_dir.iterdir()) == []

        # 只读元数据目录在 Python 回退分支与 Rust 口径一致返回 warn（Claude #3 / Codex #5 / DSH #5）
        ro_meta_dir = base_tmp / "ro_meta_py"
        ro_meta_dir.mkdir()
        monkeypatch.setattr(edge_bridge, "_is_dir_readonly_meta", lambda _p: True)
        rep_ro_meta = edge_bridge.run_edge_doctor(
            data_dir=ro_meta_dir, ports=(), airgap=False, probe_write=False, prefer_rust=False, repo_root=REPO_ROOT
        )
        dd_ro = next(c for c in rep_ro_meta["checks"] if c["name"] == "data_dir_rw")
        assert dd_ro["status"] == "warn" and "只读" in dd_ro["detail"]
        monkeypatch.undo()

        # 阴性对照：显式写探针删除临时文件失败不得返回假绿（Codex #6 / Claude #8）
        unlink_dir = base_tmp / "unlink_fail"
        unlink_dir.mkdir()
        orig_unlink = Path.unlink

        def _fail_probe_unlink(self: Path, *a, **kw):  # type: ignore[no-untyped-def]
            if self.name.startswith(".bandi-doctor-probe-"):
                raise PermissionError("simulated locked probe")
            return orig_unlink(self, *a, **kw)

        monkeypatch.setattr(Path, "unlink", _fail_probe_unlink)
        err_cleanup = edge_bridge._probe_data_dir_write_py(unlink_dir)
        monkeypatch.undo()
        assert "probe_cleanup_" in err_cleanup
        for leftover in unlink_dir.glob(".bandi-doctor-probe-*"):
            leftover.unlink(missing_ok=True)

        # 阴性对照：旧版 Rust 二进制未声明 doctor_readonly 时，probe_write=False 必须回退 Python 只读而不调旧二进制（Codex #4 / DSH #6）
        old_bin_dir = base_tmp / "old_bin_guard"
        old_bin_dir.mkdir()
        called_old: list[list[str]] = []
        monkeypatch.setattr(
            edge_bridge,
            "edge_status",
            lambda **_kw: {"available": True, "engine": "rust_bandi_edge", "doctor_readonly": False, "capabilities": ["doctor"]},
        )
        monkeypatch.setattr(edge_bridge, "_run_edge_json", lambda args, **_kw: called_old.append(args) or None)
        rep_old_fallback = edge_bridge.run_edge_doctor(
            data_dir=old_bin_dir, ports=(), airgap=False, probe_write=False, prefer_rust=True, repo_root=REPO_ROOT
        )
        monkeypatch.undo()
        assert rep_old_fallback["engine"] == "python_fallback"
        assert rep_old_fallback["read_only_probe"] is True
        assert called_old == [], "未声明 doctor_readonly 的旧二进制绝不可被调用写探针"

        # CLI 冒烟：bandi doctor 默认只读与 --probe-write
        cli_dir = base_tmp / "cli_dir"
        cli_dir.mkdir()
        capsys.readouterr()
        assert bandi_cli.main(["doctor", "--data-dir", str(cli_dir), "--no-probe-llm", "--json"]) == 0
        cli_ro = json.loads(capsys.readouterr().out)
        assert cli_ro["read_only_probe"] is True
        assert bandi_cli.main(["doctor", "--data-dir", str(cli_dir), "--probe-write", "--no-probe-llm", "--json"]) == 0
        cli_pw = json.loads(capsys.readouterr().out)
        assert cli_pw["read_only_probe"] is False
    finally:
        shutil.rmtree(base_tmp, ignore_errors=True)


def test_legacy_ps1_retirement_utf16_case_cleanup_and_r2_guard_unweakened(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """验证旧 .ps1 已退役、UTF-16/大写 .PS1/var/ai-briefs/新退役脚本名防回流扫描、旧 .vbs 清理及 R2 关键词零收窄。"""
    assert not (REPO_ROOT / "scripts" / "install_autostart.ps1").exists()
    assert not (REPO_ROOT / "scripts" / "install_console_autostart.ps1").exists()
    guard = audit_legacy_retirement.verify_retired_clean(REPO_ROOT)
    assert guard["ok"] is True
    assert guard["lingering_paths"] == []
    assert guard["ps1_violations"] == []

    # 阴性对照矩阵：UTF-16LE BOM、大写 .PS1、var/ai-briefs、新退役脚本名与嵌套 Agentwork_v2 路径全部必红拦截
    fake_repo = tmp_path / "fake_repo"
    (fake_repo / "scripts").mkdir(parents=True)
    (fake_repo / "var" / "ai-briefs").mkdir(parents=True)
    # 1) UTF-16LE BOM 编码含 feishu_gateway.py（Windows PS 5.1 常见编码）
    (fake_repo / "scripts" / "utf16_bad.ps1").write_bytes(
        b"\xff\xfe" + "python scripts/feishu_gateway.py\r\n".encode("utf-16-le")
    )
    # 2) 大写 .PS1 含 install_autostart.ps1 与嵌套开发机路径
    (fake_repo / "scripts" / "WRAPPER.PS1").write_text(
        "$p = 'D:\\work\\Agentwork_v2'\n& scripts/install_autostart.ps1\n", encoding="utf-8"
    )
    # 3) var/ai-briefs 下违规 .ps1
    (fake_repo / "var" / "ai-briefs" / "bad_brief.ps1").write_text(
        "$Root = 'G:\\Agentwork_v2'\n", encoding="utf-8"
    )
    bad_guard = audit_legacy_retirement.verify_retired_clean(fake_repo)
    assert bad_guard["ok"] is False
    by_file = {v["file"]: set(v["patterns"]) for v in bad_guard["ps1_violations"]}
    assert "retired_feishu_gateway" in by_file["scripts/utf16_bad.ps1"]
    assert "retired_install_autostart" in by_file["scripts/WRAPPER.PS1"]
    assert "hardcoded_dev_repo_path" in by_file["scripts/WRAPPER.PS1"]
    assert "hardcoded_dev_repo_path" in by_file["var/ai-briefs/bad_brief.ps1"]

    # 旧 Windows Startup .vbs 清理入口验证（只删 3 枚历史 .vbs，保留日志与其他文件，Codex #9）
    fake_startup = tmp_path / "win_startup"
    fake_startup.mkdir()
    for legacy_vbs in user_autostart.LEGACY_WINDOWS_STARTUP_FILES:
        (fake_startup / legacy_vbs).write_text("' legacy\n", encoding="ascii")
    keep_file = fake_startup / "user-note.txt"
    keep_file.write_text("keep", encoding="utf-8")
    capsys.readouterr()
    assert bandi_cli.main(["autostart", "cleanup-legacy", "--startup-dir", str(fake_startup), "--json"]) == 0
    clean_out = json.loads(capsys.readouterr().out)
    assert clean_out["ok"] is True and clean_out["removed_count"] == 3 and clean_out["data_preserved"] is True
    for legacy_vbs in user_autostart.LEGACY_WINDOWS_STARTUP_FILES:
        assert not (fake_startup / legacy_vbs).exists()
    assert keep_file.is_file()

    # R2 制度红线关键词严禁收窄
    assert verify_policy.R2_KEYWORDS == ("idempot", "budget", "audit")


def test_ten_skills_consolidated_with_sha256_roles_zero_leaks_and_honest_ledger() -> None:
    """验证 4 包 10 份领域 Skill 无损收编、SHA-256/bytes/target_roles 一致、台账无本机绝对路径且逐项核对 18 份历史测试。"""
    pb_root = REPO_ROOT / "skills" / "fde-playbooks"
    manifest_path = pb_root / "MANIFEST.json"
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["total_skills"] == 10
    assert manifest["packs"] == [
        "disc.db-pg@0.1.0",
        "disc.fde-core@0.1.0",
        "disc.sre-sla@0.1.0",
        "vert.pharma-gxp@0.1.0",
    ]
    assert len(manifest["skills"]) == 10

    ledger_path = REPO_ROOT / "docs" / "fde-workbench-migration-equivalence-ledger.md"
    assert ledger_path.is_file()
    ledger_txt = ledger_path.read_text(encoding="utf-8")

    # 严禁宿主机绝对路径与 file:/// 链接进入入库台账（Claude #9）
    assert "file:///" not in ledger_txt
    assert "C:/Users/" not in ledger_txt and "C:\\Users\\" not in ledger_txt
    assert "git reset --hard" not in ledger_txt or "严禁" in ledger_txt
    assert "git -C G:\\fde-workbench revert" in ledger_txt

    for entry in manifest["skills"]:
        sp = pb_root / entry["rel_path"]
        assert sp.is_file(), f"缺少收编 Skill: {entry['rel_path']}"
        raw = sp.read_bytes()
        assert len(raw) == entry["bytes"]
        assert hashlib.sha256(raw).hexdigest() == entry["sha256"]
        text = raw.decode("utf-8")
        assert not security_primitives.scan_string_for_pii_or_secret(text), f"Skill 含敏感命中: {entry['rel_path']}"
        assert "G:\\" not in text and "G:/" not in text and "C:\\" not in text
        # 逐行核对台账角色列与 MANIFEST target_roles 100% 一致（Codex #11 / Claude #9 / DSH #3）
        expected_roles = ", ".join(f"`{r}`" for r in entry["target_roles"])
        row_matches = [ln for ln in ledger_txt.splitlines() if f"`{entry['name']}`" in ln and "|" in ln]
        assert len(row_matches) == 1, f"台账缺少或重复 Skill 行：{entry['name']}"
        assert expected_roles in row_matches[0], f"台账角色列与 MANIFEST 不一致：{entry['name']} expected={expected_roles} got={row_matches[0]}"

    for subsys in ("01 MCP", "02 现场摸底", "03 施工", "04 随身值班", "05 高管简报"):
        assert subsys in ledger_txt

    # 核对全部 18 份历史测试文件名均在台账中有记录
    historical_18 = (
        "test_ecosystem_e2e_real_repos.py",
        "test_harness_pipeline_and_spi.py",
        "test_hermes_ops_and_exec_brief.py",
        "test_intake_radar_and_discover.py",
        "test_mcp_mesh.py",
        "test_v22_packs_ab_workflows.py",
        "test_v23_local_forge_and_stress.py",
        "test_v25_bandi_client_and_packs.py",
        "test_v30_ha_and_wasm_sandbox.py",
        "test_v31_mcp_streamable_client.py",
        "test_v33_bandi_client_enterprise.py",
        "test_v34_bandi_client_mcp2026_dr.py",
        "test_v35_bandi_client_a2a_trail_proposal.py",
        "test_v36_bandi_client_ha_coverage_injection.py",
        "test_v40_keepalive_authority_and_mcp_mesh.py",
        "test_v41_field_discovery_and_patch_client.py",
        "test_v42_golden_shadow_and_handoff_client.py",
        "test_v43_hitl_takeover_and_escalate_client.py",
    )
    for hist in historical_18:
        assert hist in ledger_txt, f"台账遗漏历史测试：{hist}"

    # 机械防幻觉：台账引用的全部主仓 tests/unit/*.py 与 v2/fde/*.py 路径必须 100% 真实存在
    cited_paths = sorted(set(re.findall(r"(?:tests/unit|v2/fde)/[A-Za-z0-9_]+\.py", ledger_txt)))
    assert len(cited_paths) >= 25
    for rel_p in cited_paths:
        assert (REPO_ROOT / rel_p).is_file(), f"等价台账引用了不存在的主仓路径：{rel_p}"
