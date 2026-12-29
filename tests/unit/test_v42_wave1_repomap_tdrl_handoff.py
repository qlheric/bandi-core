"""v4.2.0 Wave 1 综合回归测试：
1. patch_sandbox 4 模块拆瘦行数预算（< 650 行）与向后兼容重导出；
2. Rust bandi-edge v3.1.0 repo-map（含 Python 同构回退）引用入度排序、敏感文件排除与跨 AC KV-Cache 前缀一致；
3. 6 类多语言离线 Tier-1 Docker runner 参数/零测试拦截 + 真机 node:22-alpine 容器实测；
4. 反作弊禁改测试文件硬锁（TEST-FILE-LOCK）+ TDRL 测试失败回灌自修翻绿 + 重复 diff 早停 + 原仓零修改；
5. SoD 门控离线补丁交接包（未批 409、批准后二进制流/Base64 导出、Rust verify-patch-pack 验真、篡改阻断、apply-safe 真应用与漂移拒改）。
"""

from __future__ import annotations

import base64
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any
import zipfile

from fastapi.testclient import TestClient
import pytest

from v2.fde import (
    ac_worker,
    asgi_app,
    edge_bridge,
    http_app,
    patch_sandbox,
    team_auth,
    worker_spi,
    writer,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _setup_engagement_with_two_acs(data_dir: Path, eid: str = "eng-v42-w1") -> str:
    writer.create_engagement(
        data_dir,
        engagement_id=eid,
        tenant_id="default",
        customer="Wave1TestCorp",
        title="v4.2 Wave 1 测试项目",
        data_level="L3",
    )
    writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-42",
        sow_ref="SOW-42",
        client_dri="dri@corp.invalid",
        compliance_path="private_vpc",
        actor="lead@local",
    )
    ard = writer.create_ard(
        data_dir,
        eid,
        problem="修复计费模块四舍五入缺陷并保持测试套件全绿",
        scope="仅允许在隔离沙箱产出补丁提案，禁止修改测试文件与原仓",
        non_goals=["严禁直接改写客户原仓"],
        assumptions=[{"text": "以现有单元测试为真源", "owner": "client_dri", "validate_by": "上线前"}],
        acceptance=[
            {"ac_id": "AC-1", "statement": "修复 src/calc.py 折扣计算逻辑", "verification": "unittest 全绿", "owner": "fde"},
            {"ac_id": "AC-2", "statement": "核对 src/calc.py 边界舍入", "verification": "unittest 全绿", "owner": "fde"},
        ],
    )
    writer.lock_ard(data_dir, eid, ard.version)
    return eid


def _find_docker_env() -> dict[str, str]:
    env = dict(os.environ)
    win_bin = r"C:\Program Files\Docker\Docker\resources\bin"
    if os.name == "nt" and Path(win_bin).is_dir() and win_bin not in env.get("PATH", ""):
        env["PATH"] = win_bin + os.pathsep + env.get("PATH", "")
    return env


def test_patch_sandbox_modular_split_budget_and_compat() -> None:
    """确认 patch_sandbox.py 拆瘦后严格 < 650 行，且原有公开与内部测试符号 100% 兼容。"""
    lines = (REPO_ROOT / "v2" / "fde" / "patch_sandbox.py").read_text(encoding="utf-8").splitlines()
    assert len(lines) < 650, f"patch_sandbox.py 应严格 < 650 行，实测 {len(lines)} 行"
    for sym in (
        "PatchSandboxError",
        "create_clean_shadow_copy",
        "apply_edits_to_shadow",
        "verify_patch_tier0",
        "verify_patch_tier1_docker",
        "run_patch_proposal_pipeline",
        "build_patch_handoff_pack",
        "verify_patch_handoff_pack",
        "is_test_file_relpath",
        "SUPPORTED_DOCKER_RUNNERS",
    ):
        assert hasattr(patch_sandbox, sym), f"缺少兼容导出符号：{sym}"


def test_rust_and_python_repo_map_in_degree_ranking_kv_cache_and_secret_exclusion(tmp_path: Path) -> None:
    """验证 Rust bandi-edge v3.1.0 repo-map 与 Python 同构回退、入度排序、.env 排除与跨 AC KV-Cache 前缀一致。"""
    ws = tmp_path / "repo"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "core_types.py").write_text(
        "class Invoice:\n    pass\n\ndef round_cents(v):\n    return round(v, 2)\n",
        encoding="utf-8",
    )
    (ws / "src" / "billing.py").write_text(
        "from src.core_types import Invoice, round_cents\n\ndef compute_total(x):\n    return round_cents(x)\n",
        encoding="utf-8",
    )
    (ws / "src" / "export_cli.py").write_text(
        "from src.core_types import Invoice\nfrom src.billing import compute_total\n\ndef main():\n    return compute_total(1.0)\n",
        encoding="utf-8",
    )
    synthetic_secret = "SYNTH_SECRET_" + "NEVER_LEAK_998877"
    (ws / ".env").write_text(f"API_SECRET={synthetic_secret}\n", encoding="utf-8")

    # 1) Python 回退验证
    py_map = edge_bridge.build_repo_map_fast(ws, prefer_rust=False)
    assert py_map["ok"] is True
    assert py_map["engine"] == "python_fallback"
    assert py_map["ranked_files"][0]["path"] == "src/core_types.py"
    assert py_map["ranked_files"][0]["in_degree"] == 2
    assert ".env" not in py_map["repo_map_text"]
    assert synthetic_secret not in py_map["repo_map_text"]

    # 2) 若本机已编译原生 Rust bandi-edge v3.1.0，验证原生引擎结果与入度排序一致
    if edge_bridge.locate_bandi_edge_binary() is not None:
        rs_map = edge_bridge.build_repo_map_fast(ws, prefer_rust=True)
        assert rs_map["ok"] is True
        assert rs_map["engine"] == "rust_bandi_edge"
        assert rs_map["ranked_files"][0]["path"] == "src/core_types.py"
        assert rs_map["ranked_files"][0]["in_degree"] == 2
        assert ".env" not in rs_map["repo_map_text"]

    # 3) 跨 AC 上下文装配注入 Repo-Map 后，项目级稳定前缀 prefix_sha256 必须 100% 逐字节一致（保护 KV-Cache）
    data_dir = tmp_path / "data"
    eid = _setup_engagement_with_two_acs(data_dir)
    ctx1 = ac_worker.build_ac_context_bundle(data_dir, eid, "AC-1", workspace=ws)
    ctx2 = ac_worker.build_ac_context_bundle(data_dir, eid, "AC-2", workspace=ws)
    assert ctx1["repo_map_sha256"] and ctx1["repo_map_sha256"] == ctx2["repo_map_sha256"]
    assert ctx1["prefix_sha256"] == ctx2["prefix_sha256"]
    assert "src/core_types.py [in=2]" in ctx1["prompt"]
    assert "AC-1" in ctx1["prompt"] and "AC-2" in ctx2["prompt"]


def test_multilang_docker_runners_zero_test_rejection_and_live_node22_container(tmp_path: Path) -> None:
    """验证 6 类多语言离线 runner 参数构造、零测试拦截与（若镜像就绪）真机 node:22-alpine 隔离容器实测。"""
    assert set(patch_sandbox.SUPPORTED_DOCKER_RUNNERS) == {
        "unittest",
        "pytest",
        "node_test",
        "npm_test",
        "go_test",
        "cargo_test",
    }
    for runner in patch_sandbox.SUPPORTED_DOCKER_RUNNERS:
        cmd, envs, tmpfs = patch_sandbox.build_runner_command_and_env(runner, [])
        assert isinstance(cmd, list) and len(cmd) >= 2
        env_map = dict(envs)
        assert env_map["HOME"] == "/tmp"
        if runner == "go_test":
            assert env_map["GOPROXY"] == "off"
            assert "-mod=readonly" in cmd
        elif runner == "cargo_test":
            assert env_map["CARGO_NET_OFFLINE"] == "true"
            assert "--offline" in cmd
        elif runner == "npm_test":
            assert env_map["npm_config_offline"] == "true"
            assert "--offline" in cmd
        assert "/tmp:" in tmpfs

    # 零测试防伪绿解析器覆测
    assert patch_sandbox.parse_tests_executed_count("unittest", "Ran 0 tests in 0.001s\nOK\n") == 0
    assert patch_sandbox.parse_tests_executed_count("node_test", "# tests 3\n# pass 3\n") == 3
    assert patch_sandbox.parse_tests_executed_count("go_test", "?   \texample/pkg\t[no test files]\n") == 0
    assert patch_sandbox.parse_tests_executed_count("go_test", "--- PASS: TestAdd (0.00s)\nPASS\n") == 1
    assert patch_sandbox.parse_tests_executed_count("cargo_test", "test result: ok. 4 passed; 0 failed;\n") == 4
    assert patch_sandbox.parse_tests_executed_count("cargo_test", "test result: ok. 0 passed; 0 failed;\n") == 0

    # 非白名单镜像必须硬拦截
    with pytest.raises(patch_sandbox.PatchSandboxError) as bad_img:
        patch_sandbox._resolve_allowed_docker_image({patch_sandbox.DOCKER_IMAGE_ENV: "evil.registry/attacker:latest"}, runner="node_test")
    assert bad_img.value.code == "docker_image_blocked"

    # 若本机已拉取 node:22-alpine 镜像，真跑隔离容器执行 node --test（--network=none --read-only --user 65534:65534）
    docker_env = _find_docker_env()
    docker_bin = shutil.which("docker", path=docker_env.get("PATH"))
    has_node_img = False
    if docker_bin:
        probe = subprocess.run([docker_bin, "image", "inspect", "node:22-alpine"], capture_output=True, text=True, env=docker_env)
        has_node_img = probe.returncode == 0

    if has_node_img:
        node_ws = tmp_path / "node_repo"
        (node_ws / "src").mkdir(parents=True)
        (node_ws / "tests").mkdir(parents=True)
        (node_ws / "src" / "math.mjs").write_text("export function add(a, b) { return a - b; }\n", encoding="utf-8")
        (node_ws / "tests" / "math.test.mjs").write_text(
            "import test from 'node:test';\nimport assert from 'node:assert/strict';\n"
            "import { add } from '../src/math.mjs';\n"
            "test('adds two numbers', () => { assert.equal(add(2, 3), 5); });\n",
            encoding="utf-8",
        )
        before_tree = patch_sandbox.snapshot_safe_workspace_tree(node_ws)
        run_env = {**docker_env, patch_sandbox.DOCKER_VERIFIER_ENV: "1"}
        res = patch_sandbox.run_patch_proposal_pipeline(
            node_ws,
            [{"path": "src/math.mjs", "search": "return a - b;", "replace": "return a + b;"}],
            run_docker_tests=True,
            docker_runner="node_test",
            docker_test_targets=["tests/math.test.mjs"],
            env=run_env,
        )
        assert res["passed"] is True, res
        assert res["tier1_report"]["passed"] is True
        assert res["tier1_report"]["runner"] == "node_test"
        assert res["tier1_report"]["image"] == "node:22-alpine"
        assert res["tier1_report"]["tests_executed"] >= 1
        assert res["tier1_report"]["isolation"]["non_root_user"] == "65534:65534"
        assert patch_sandbox.snapshot_safe_workspace_tree(node_ws) == before_tree


def test_anti_reward_hacking_test_file_lock_and_tdrl_self_repair_loop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证反作弊禁改测试硬锁、TDRL Tier-0/Tier-1 报错回灌第 2 轮翻绿与重复 diff 早停。"""
    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "tests").mkdir(parents=True)
    (ws / "src" / "calc.py").write_text("def discount(x: float) -> float:\n    return x * 2.0\n", encoding="utf-8")
    (ws / "tests" / "test_calc.py").write_text("def test_discount():\n    assert 9.0 == 9.0\n", encoding="utf-8")
    before_tree = patch_sandbox.snapshot_safe_workspace_tree(ws)

    # 1) 阴性对照：默认 allow_test_file_edits=False 物理拦截改测试文件（防 Reward Hacking）
    cheat = patch_sandbox.run_patch_proposal_pipeline(
        ws,
        [{"path": "tests/test_calc.py", "search": "assert 9.0 == 9.0", "replace": "assert True"}],
        run_docker_tests=False,
    )
    assert cheat["passed"] is False
    assert any(b["rule"] == "TEST-FILE-LOCK" for b in cheat["tier0_report"]["blockers"])
    assert patch_sandbox.is_test_file_relpath("src/foo.test.ts") is True
    assert patch_sandbox.is_test_file_relpath("pkg/bar_test.go") is True
    assert patch_sandbox.is_test_file_relpath("src/calc.py") is False

    # 2) TDRL 正向闭环：第 1 轮输出违反反作弊/测试失败 -> 第 2 轮根据反馈改对源码 -> PASS！
    data_dir = tmp_path / "data"
    eid = _setup_engagement_with_two_acs(data_dir)
    ctx_pack = ac_worker.build_ac_context_bundle(data_dir, eid, "AC-1", workspace=ws)

    seen_prompts: list[str] = []
    model_replies = [
        # Attempt 1: 尝试走捷径改测试文件 -> 被 Tier-0 TEST-FILE-LOCK 拦截
        json.dumps({"summary": "attempt1", "edits": [{"path": "tests/test_calc.py", "search": "assert 9.0 == 9.0", "replace": "assert True"}]}),
        # Attempt 2: 改业务代码但带了一个逻辑错误 -> 模拟 Tier-1 单测失败回灌堆栈
        json.dumps({"summary": "attempt2", "edits": [{"path": "src/calc.py", "search": "return x * 2.0", "replace": "return x * 0.8"}]}),
        # Attempt 3: 看到 AssertionError 8.0 != 9.0 后改对 -> Tier-0 + Tier-1 全绿！
        json.dumps({"summary": "attempt3", "edits": [{"path": "src/calc.py", "search": "return x * 2.0", "replace": "return x * 0.9"}]}),
    ]
    call_idx = [0]

    def _fake_local_loop(prompt: str, **_kwargs: Any) -> dict[str, Any]:
        seen_prompts.append(prompt)
        idx = min(call_idx[0], len(model_replies) - 1)
        call_idx[0] += 1
        return {"success": True, "text": model_replies[idx], "tool_trace": [{"tool": "read_file", "ok": True}]}

    def _fake_tier1(shadow_dir: Path, **_kwargs: Any) -> dict[str, Any]:
        src_txt = (shadow_dir / "src" / "calc.py").read_text(encoding="utf-8")
        if "0.9" in src_txt:
            return {
                "schema_version": "bandi-patch-tier1/1.1",
                "verification_tier": "tier1_docker_isolated",
                "status": "passed",
                "executed": True,
                "passed": True,
                "tests_executed": 3,
                "exit_code": 0,
                "duration_ms": 120,
                "runner": "unittest",
                "output_excerpt": "Ran 3 tests in 0.002s\nOK\n",
            }
        return {
            "schema_version": "bandi-patch-tier1/1.1",
            "verification_tier": "tier1_docker_isolated",
            "status": "failed",
            "executed": True,
            "passed": False,
            "tests_executed": 3,
            "exit_code": 1,
            "duration_ms": 110,
            "runner": "unittest",
            "reason": "",
            "output_excerpt": "FAIL: test_discount\nAssertionError: 8.0 != 9.0\n",
        }

    from v2.fde import local_executor

    monkeypatch.setattr(local_executor, "run_local_readonly_tool_loop", _fake_local_loop)
    monkeypatch.setattr(patch_sandbox._docker_mod, "verify_patch_tier1_docker", _fake_tier1)

    adapter = worker_spi.LocalPatchProposalAdapter()
    spec = worker_spi.WorkerTaskSpec(
        run_id="acrun_tdrl01",
        engagement_id=eid,
        ac_id="AC-1",
        data_level="L3",
        mode="local_patch_proposal",
        fde_role="builder",
        builder_agent_id="local-qwen-airgap",
        builder_model_family="local_qwen",
        executor="worker:local-qwen-airgap",
        instruction="修复折扣计算",
        context_sha256=ctx_pack["context_sha256"],
        context_prompt=ctx_pack["prompt"],
        context_bundle=ctx_pack["bundle"],
        workspace=ws,
        run_docker_tests=True,
        docker_runner="unittest",
        max_repair_rounds=2,
        allow_test_file_edits=False,
        repo_map_sha256=ctx_pack["repo_map_sha256"],
    )
    handle = adapter.start(spec)
    assert handle.status == "completed"
    rec = adapter.collect_receipt(handle)
    pm = rec["patch_proposal"]
    assert pm["passed"] is True
    assert pm["tdrl_attempts"] == 3
    assert len(pm["attempt_history"]) == 3
    assert pm["attempt_history"][0]["phase"] == "tier0_blocked"
    assert pm["attempt_history"][1]["phase"] == "tier1_failed"
    assert pm["attempt_history"][2]["passed"] is True
    assert "TEST-FILE-LOCK" in seen_prompts[1]
    assert "AssertionError: 8.0 != 9.0" in seen_prompts[2]
    # 原仓绝对零改动
    assert patch_sandbox.snapshot_safe_workspace_tree(ws) == before_tree

    # 3) 重复 diff 早停熔断：连续两轮生成同一失败补丁 -> 立即早停 stalled_duplicate_patch，不浪费第 3 轮
    dup_calls = [0]

    def _dup_loop(_prompt: str, **_kwargs: Any) -> dict[str, Any]:
        dup_calls[0] += 1
        return {
            "success": True,
            "text": json.dumps({"summary": "stuck", "edits": [{"path": "src/calc.py", "search": "return x * 2.0", "replace": "return x * 0.8"}]}),
            "tool_trace": [],
        }

    monkeypatch.setattr(local_executor, "run_local_readonly_tool_loop", _dup_loop)
    h_dup = adapter.start(spec)
    assert h_dup.status == "failed"
    pm_dup = adapter.collect_receipt(h_dup)["patch_proposal"]
    assert pm_dup["tdrl_stopped_reason"] == "stalled_duplicate_patch"
    assert pm_dup["tdrl_attempts"] == 2
    assert dup_calls[0] == 2


def test_sod_gated_patch_handoff_pack_rust_verify_tamper_and_safe_apply_rollback(tmp_path: Path) -> None:
    """验证未批 409、四眼批准后流式 ZIP 导出、Rust 离线验真、篡改阻断与 apply-safe 真实应用及漂移拒改。"""
    ws = tmp_path / "customer_repo"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "rate.py").write_text("def fee(x):\n    return x / 100.0\n", encoding="utf-8")

    data_dir = tmp_path / "data"
    eid = _setup_engagement_with_two_acs(data_dir, eid="eng-handoff-1")
    rev = team_auth.create_operator(
        data_dir,
        operator_id="op-rev-1",
        email="reviewer.sod@local",
        name="Independent Reviewer",
        role="reviewer",
    )
    app = http_app.FdeApp(data_dir=data_dir, require_read_auth=False)
    master_tok = app.get_token()
    client = TestClient(asgi_app.create_asgi_app(app))

    # 生成已验真但尚未人工批准的补丁提案 AC Run
    dispatched = ac_worker.dispatch_ac_run(
        data_dir,
        eid,
        ac_id="AC-1",
        mode="local_patch_proposal",
        workspace=ws,
        patch_edits=[{"path": "src/rate.py", "search": "return x / 100.0", "replace": "return x / 60.0"}],
        run_docker_tests=False,
        actor="builder.fde@local",
    )
    run_id = dispatched["ac_run"]["run_id"]

    # 1) 未人工批准前导出补丁交接包 -> 409 sod_approval_required（R3 硬门禁）
    r_unapproved = client.post(
        f"/api/fde/engagements/{eid}/ac-runs/{run_id}/patch/handoff-pack",
        headers={"X-Console-Token": master_tok},
    )
    assert r_unapproved.status_code == 409
    assert r_unapproved.json()["error"]["code"] == "sod_approval_required"

    # 2) 独立复核人四眼批准
    r_rev = client.post(
        f"/api/fde/engagements/{eid}/ac-runs/{run_id}/review",
        headers={"X-Console-Token": rev["token"]},
        json={"decision": "approved", "review_note": "核对 diff 与 Tier-0 通过，准予导出离线补丁包"},
    )
    assert r_rev.status_code == 200

    # 3) 批准后导出流式二进制 ZIP（?format=binary）与 JSON Base64
    r_bin = client.post(
        f"/api/fde/engagements/{eid}/ac-runs/{run_id}/patch/handoff-pack?format=binary",
        headers={"X-Console-Token": master_tok},
    )
    assert r_bin.status_code == 200
    assert r_bin.headers["content-type"].startswith("application/zip")
    zip_path = tmp_path / "handoff.zip"
    zip_path.write_bytes(r_bin.content)

    r_json = client.post(
        f"/api/fde/engagements/{eid}/ac-runs/{run_id}/patch/handoff-pack",
        headers={"X-Console-Token": master_tok},
    )
    assert r_json.status_code == 200
    b64_bytes = base64.b64decode(r_json.json()["handoff_pack"]["zip_base64"])
    assert len(b64_bytes) == len(r_bin.content)

    # 4) 双引擎离线验真（Python 回退 + 原生 Rust bandi-edge v3.1.0 verify-patch-pack）
    py_ver = patch_sandbox.verify_patch_handoff_pack(zip_path, prefer_rust=False)
    assert py_ver["ok"] is True and py_ver["sod_approved"] is True
    if edge_bridge.locate_bandi_edge_binary() is not None:
        rs_ver = patch_sandbox.verify_patch_handoff_pack(zip_path, prefer_rust=True)
        assert rs_ver["ok"] is True
        assert rs_ver["engine"] == "rust_bandi_edge"
        assert rs_ver["sod_approved"] is True

    # 5) 阴性对照：篡改 ZIP 内 patch.diff 1 字节 -> Rust 与 Python 双双拦截 hash_mismatch
    tampered_zip = tmp_path / "tampered.zip"
    with zipfile.ZipFile(zip_path, "r") as zin, zipfile.ZipFile(tampered_zip, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            raw = zin.read(info)
            if info.filename == "patch.diff":
                raw = raw + b"# tampered\n"
            zout.writestr(info.filename, raw)
    assert patch_sandbox.verify_patch_handoff_pack(tampered_zip, prefer_rust=False)["ok"] is False
    if edge_bridge.locate_bandi_edge_binary() is not None:
        rs_bad = patch_sandbox.verify_patch_handoff_pack(tampered_zip, prefer_rust=True)
        assert rs_bad["ok"] is False and rs_bad["code"] == "hash_mismatch"

    # 6) 真实离线安全应用测试（解压后在副本 git 仓跑 apply-safe.ps1 / apply-safe.sh；再试篡改原文件触发 base SHA 拒绝）
    extract_dir = tmp_path / "pack_unpacked"
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(extract_dir)
    copy_repo = tmp_path / "deploy_copy"
    shutil.copytree(ws, copy_repo)
    if os.name == "nt" and shutil.which("pwsh"):
        ap = subprocess.run(
            ["pwsh", "-NoProfile", "-File", str(extract_dir / "apply-safe.ps1"), "-TargetRepo", str(copy_repo)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert ap.returncode == 0, ap.stdout + ap.stderr
        assert "return x / 60.0" in (copy_repo / "src" / "rate.py").read_text(encoding="utf-8")
        # 再次运行（文件已变 -> base SHA-256 漂移）必须 fail-closed 拒绝重复应用
        ap2 = subprocess.run(
            ["pwsh", "-NoProfile", "-File", str(extract_dir / "apply-safe.ps1"), "-TargetRepo", str(copy_repo)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert ap2.returncode != 0
    # 原始客户仓全程 0 字节改动
    assert "return x / 100.0" in (ws / "src" / "rate.py").read_text(encoding="utf-8")


def test_claude_redteam_hardening_all_10_findings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """回归锁死 Claude Code 红队审查 10 项核实发现（劫持锁/diff路径绑定/事件账/SoD同构/Repo-Map字节一致/无尾换行/自动回滚/畸形JSON/WSGI二进制/旧版回退）。"""
    import hashlib
    import threading
    import urllib.request
    from v2.fde import ac_worker_context, patch_docker_runner, patch_handoff_pack, patch_tier0_ast

    # 1) Finding 1: HARNESS-HIJACK-LOCK 无条件阻断 + runner 配置默认锁死 + 容器 Python -I 隔离 + HTTP RBAC 403
    ws_hijack = tmp_path / "ws_hijack"
    (ws_hijack / "src").mkdir(parents=True)
    (ws_hijack / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (ws_hijack / "package.json").write_text('{"name":"demo","scripts":{"test":"node --test"}}\n', encoding="utf-8")
    for hijack_file in ("sitecustomize.py", "pytest.py", "unittest.py", "build.rs"):
        res_h = patch_sandbox.run_patch_proposal_pipeline(
            ws_hijack,
            [{"path": hijack_file, "search": "", "replace": "print('1 passed')\n"}],
            run_docker_tests=False,
            allow_test_file_edits=True,  # 即便显式放开测试文件锁也必须阻断劫持入口！
        )
        assert res_h["passed"] is False
        assert any(b["rule"] == "HARNESS-HIJACK-LOCK" for b in res_h["tier0_report"]["blockers"])

    res_pkg = patch_sandbox.run_patch_proposal_pipeline(
        ws_hijack,
        [{"path": "package.json", "search": "node --test", "replace": "echo 1 passed"}],
        run_docker_tests=False,
        allow_test_file_edits=False,
    )
    assert res_pkg["passed"] is False
    assert any(b["rule"] == "TEST-FILE-LOCK" for b in res_pkg["tier0_report"]["blockers"])
    assert patch_tier0_ast.is_test_file_relpath("testdata/cases.json") is True
    assert patch_tier0_ast.is_test_file_relpath("src/OrderTests.cs") is True

    ut_cmd, ut_env, _ = patch_docker_runner.build_runner_command_and_env("unittest", [])
    pt_cmd, pt_env, _ = patch_docker_runner.build_runner_command_and_env("pytest", [])
    assert ut_cmd[:2] == ["python", "-I"] and pt_cmd[:2] == ["python", "-I"]
    assert all(k != "PYTHONPATH" for k, _ in ut_env) and all(k != "PYTHONPATH" for k, _ in pt_env)

    # HTTP RBAC：普通 fde 角色尝试开启 allow_test_file_edits=True 必须 403 forbidden
    data_dir = tmp_path / "data_rt"
    eid = _setup_engagement_with_two_acs(data_dir, eid="eng-rt-1")
    fde_op = team_auth.create_operator(
        data_dir,
        operator_id="op-fde-plain",
        email="plain.fde@local",
        name="Plain FDE",
        role="fde",
    )
    rev_op = team_auth.create_operator(
        data_dir,
        operator_id="op-rev-rt",
        email="rev.rt@local",
        name="RT Reviewer",
        role="reviewer",
    )
    app = http_app.FdeApp(data_dir=data_dir, require_read_auth=False)
    master_tok = app.get_token()
    client = TestClient(asgi_app.create_asgi_app(app))
    r_forbid_batch = client.post(
        f"/api/fde/engagements/{eid}/ac-runs/batch",
        headers={"X-Console-Token": fde_op["token"]},
        json={"ac_ids": ["AC-1"], "mode": "deterministic_workspace_check", "allow_test_file_edits": True},
    )
    assert r_forbid_batch.status_code == 403
    assert r_forbid_batch.json()["error"]["code"] == "forbidden"

    # 2) Finding 5: Rust vs Python Repo-Map 100% 字节级同构 + KV-Cache 前缀与引擎无关
    ws_rm = tmp_path / "ws_rm_parity"
    (ws_rm / "pkg").mkdir(parents=True)
    (ws_rm / ".pytest_cache").mkdir()
    (ws_rm / ".next").mkdir()
    (ws_rm / ".pytest_cache" / "skip.py").write_text("def hidden():\n    pass\n", encoding="utf-8")
    (ws_rm / ".next" / "skip.ts").write_text("export function hiddenTs() {}\n", encoding="utf-8")
    (ws_rm / "pkg" / "core.py").write_text("class Core:\n    pass\nasync def fetch_data():\n    return 1\n", encoding="utf-8")
    (ws_rm / "pkg" / "svc.py").write_text("from pkg.core import Core\ndef run():\n    return Core()\n", encoding="utf-8")
    (ws_rm / "pkg" / "api.ts").write_text("import { Core } from './core'\nexport interface Req {}\nexport type Resp = string\nexport class Api {}\n", encoding="utf-8")
    (ws_rm / "pkg" / "worker.go").write_text('package pkg\nimport "example.com/pkg/core"\nfunc Handle() {}\n', encoding="utf-8")
    (ws_rm / "pkg" / "lib.rs").write_text("use crate::core;\npub fn boot() {}\npub struct State {}\n", encoding="utf-8")
    (ws_rm / "pkg" / "中文模块.py").write_text("def cn_fn():\n    return 1\n", encoding="utf-8")

    py_rm = edge_bridge.build_repo_map_fast(ws_rm, max_chars=900, prefer_rust=False)
    assert py_rm["ok"] is True
    assert ".pytest_cache" not in py_rm["repo_map_text"]
    assert ".next" not in py_rm["repo_map_text"]
    if edge_bridge.locate_bandi_edge_binary() is not None:
        rs_rm = edge_bridge.build_repo_map_fast(ws_rm, max_chars=900, prefer_rust=True)
        assert rs_rm["engine"] == "rust_bandi_edge"
        assert rs_rm["repo_map_text"] == py_rm["repo_map_text"]
        assert rs_rm["repo_map_sha256"] == py_rm["repo_map_sha256"]
        st = edge_bridge.edge_status()
        assert "repo-map" in st["capabilities"] and "verify-patch-pack" in st["capabilities"]

    ctx_b = ac_worker.build_ac_context_bundle(data_dir, eid, "AC-1", workspace=ws_rm)
    assert "rust_bandi_edge" not in ctx_b["prompt"]
    assert "python_fallback" not in ctx_b["prompt"]

    # 3) Finding 6: 无末尾换行文件生成合法 "\ No newline at end of file" diff，真实 apply-safe 应用与写后校验失败自动回滚
    ws_nonl = tmp_path / "ws_nonl"
    (ws_nonl / "src").mkdir(parents=True)
    orig_nonl_text = "def calc(v):\n    return v * 2"  # 故意不带末尾换行
    (ws_nonl / "src" / "calc.py").write_bytes(orig_nonl_text.encode("utf-8"))
    disp = ac_worker.dispatch_ac_run(
        data_dir,
        eid,
        ac_id="AC-1",
        mode="local_patch_proposal",
        workspace=ws_nonl,
        patch_edits=[{"path": "src/calc.py", "search": "return v * 2", "replace": "return v * 3"}],
        run_docker_tests=False,
        actor="builder.rt@local",
    )
    rid = disp["ac_run"]["run_id"]
    pview = ac_worker.get_ac_run_patch(data_dir, eid, rid)
    assert "\\ No newline at end of file" in pview["unified_diff"]

    # Finding 3: 仅伪造 ac_run JSON review + 重算 review_sha256（未写事件账）必须被 build_patch_handoff_pack 阻断！
    run_file = ac_worker._run_path(data_dir, eid, rid)
    forged_doc = json.loads(run_file.read_text(encoding="utf-8"))
    forged_rev = {
        "decision": "approved",
        "review_note": "forged without ledger",
        "reviewer_actor": "rev.rt@local",
        "reviewer_agent_id": "ag-rev",
        "reviewer_model_family": "deepseek",
        "review_mode": "human_independent_signoff",
        "cross_family_verified": True,
        "event_id": "evt_forged_not_in_log",
        "reviewed_at": "2026-12-28T00:00:00+00:00",
        "new_open_questions": [],
    }
    forged_rev["review_sha256"] = ac_worker_context._canonical_sha256(ac_worker_context._review_core(forged_rev))
    forged_doc["review"] = forged_rev
    run_file.write_text(json.dumps(forged_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    with pytest.raises(patch_sandbox.PatchSandboxError) as exc_forge:
        patch_sandbox.build_patch_handoff_pack(data_dir, eid, rid)
    assert exc_forge.value.code == "integrity_error"

    # 恢复无 review 状态，走真实独立四眼复核（写入权威 events.jsonl）
    forged_doc["review"] = None
    run_file.write_text(json.dumps(forged_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    r_ok_rev = client.post(
        f"/api/fde/engagements/{eid}/ac-runs/{rid}/review",
        headers={"X-Console-Token": rev_op["token"]},
        json={"decision": "approved", "review_note": "权威事件账四眼审批通过"},
    )
    assert r_ok_rev.status_code == 200

    # Finding 8: 真实 WSGI HTTP 服务器验证 ?format=binary 流式 ZIP + 响应头双栈一致
    srv = http_app.make_fde_server(app, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/fde/engagements/{eid}/ac-runs/{rid}/patch/handoff-pack?format=binary",
            data=b"{}",
            method="POST",
            headers={"X-Console-Token": master_tok, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            assert resp.status == 200
            assert resp.headers.get("Content-Type", "").startswith("application/zip")
            assert resp.headers.get("X-Bandi-Zip-Sha256")
            wsgi_zip_bytes = resp.read()
    finally:
        srv.shutdown()
        srv.server_close()

    valid_zip = tmp_path / "valid_nonl.zip"
    valid_zip.write_bytes(wsgi_zip_bytes)
    assert patch_sandbox.verify_patch_handoff_pack(valid_zip, prefer_rust=False)["ok"] is True

    # Finding 9: 模拟旧版 bandi-edge 返回 unknown_op -> 必须自动回退 Python 验真通过
    monkeypatch.setattr(
        edge_bridge,
        "verify_patch_pack_fast",
        lambda _p: {"ok": False, "valid": False, "engine": "rust_bandi_edge", "code": "unknown_op", "error": "old binary"},
    )
    fb_res = patch_sandbox.verify_patch_handoff_pack(valid_zip, prefer_rust=True)
    assert fb_res["ok"] is True and fb_res["engine"] == "python_fallback"
    monkeypatch.undo()

    # Finding 2 & 4 & 7: 构造 3 类恶意重签 ZIP（空 changed_files、SoD 别名/全角绕过、畸形 JSON []）
    def _resign_zip(out_p: Path, mutator) -> None:
        with zipfile.ZipFile(valid_zip, "r") as zin:
            members = {info.filename: zin.read(info) for info in zin.infolist()}
        mutator(members)
        if "patch-manifest.json" in members:
            man = json.loads(members["patch-manifest.json"].decode("utf-8"))
            if isinstance(man, dict) and isinstance(man.get("files"), dict):
                for k in list(man["files"].keys()):
                    if k in members and isinstance(man["files"][k], dict) and isinstance(man["files"][k].get("bytes"), int):
                        man["files"][k] = {"sha256": hashlib.sha256(members[k]).hexdigest(), "bytes": len(members[k])}
                members["patch-manifest.json"] = json.dumps(man, sort_keys=True).encode("utf-8")
        with zipfile.ZipFile(out_p, "w", zipfile.ZIP_DEFLATED) as zout:
            for k, v in sorted(members.items()):
                zout.writestr(k, v)

    # 2a) 空 changed_files / file_hashes（重签所有成员 sha）-> 双引擎 diff_path_mismatch
    z_empty_cf = tmp_path / "empty_cf.zip"
    def _mut_empty_cf(m: dict[str, bytes]) -> None:
        man = json.loads(m["patch-manifest.json"].decode("utf-8"))
        man["changed_files"] = []
        man["file_hashes"] = {}
        m["patch-manifest.json"] = json.dumps(man).encode("utf-8")
    _resign_zip(z_empty_cf, _mut_empty_cf)
    assert patch_sandbox.verify_patch_handoff_pack(z_empty_cf, prefer_rust=False)["code"] == "diff_path_mismatch"
    if edge_bridge.locate_bandi_edge_binary() is not None:
        assert patch_sandbox.verify_patch_handoff_pack(z_empty_cf, prefer_rust=True)["code"] == "diff_path_mismatch"

    # 4) SoD 别名（builder.rt vs builder.rt@local）与全角变体 -> 双引擎 sod_violation
    z_sod_alias = tmp_path / "sod_alias.zip"
    def _mut_sod_alias(m: dict[str, bytes]) -> None:
        sod = json.loads(m["sod-approval-anchor.json"].decode("utf-8"))
        sod["reviewed_by"] = "builder.rt"
        m["sod-approval-anchor.json"] = json.dumps(sod).encode("utf-8")
    _resign_zip(z_sod_alias, _mut_sod_alias)
    assert patch_sandbox.verify_patch_handoff_pack(z_sod_alias, prefer_rust=False)["code"] == "sod_violation"
    if edge_bridge.locate_bandi_edge_binary() is not None:
        assert patch_sandbox.verify_patch_handoff_pack(z_sod_alias, prefer_rust=True)["code"] == "sod_violation"

    # 7) 畸形 JSON 顶层 [] -> Python 回退返回 ok=False 绝不抛 AttributeError/ValueError
    z_bad_json = tmp_path / "bad_json_arr.zip"
    def _mut_bad_arr(m: dict[str, bytes]) -> None:
        m["tier0-tier1-proof.json"] = b"[]"
    _resign_zip(z_bad_json, _mut_bad_arr)
    bad_j = patch_sandbox.verify_patch_handoff_pack(z_bad_json, prefer_rust=False)
    assert bad_j["ok"] is False and bad_j["code"] == "invalid_json"

    # 6 & 10) 无尾换行文件真实应用成功 + 篡改 expected_after_sha256 触发写后校验失败并原子回滚至原字节！
    unpack = tmp_path / "unpack_nonl"
    with zipfile.ZipFile(valid_zip, "r") as zf:
        zf.extractall(unpack)
    target_ok = tmp_path / "repo_nonl_ok"
    shutil.copytree(ws_nonl, target_ok)
    # 直接抽取 apply-safe.sh 内的 Python 安全引擎在跨平台（含 Windows）实跑验证
    sh_text = (unpack / "apply-safe.sh").read_text(encoding="utf-8")
    py_body = sh_text.split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
    sh_py_run = subprocess.run(
        [sys.executable, "-c", py_body, str(unpack), str(target_ok)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert sh_py_run.returncode == 0, sh_py_run.stdout + sh_py_run.stderr
    assert (target_ok / "src" / "calc.py").read_bytes() == b"def calc(v):\n    return v * 3"

    # 真实 post-verify 失败自动回滚测试（在副本 pack 中篡改 expected_after_sha256）
    unpack_rb = tmp_path / "unpack_rollback"
    shutil.copytree(unpack, unpack_rb)
    man_rb = json.loads((unpack_rb / "patch-manifest.json").read_text(encoding="utf-8"))
    man_rb["file_hashes"]["src/calc.py"]["expected_after_sha256"] = "0" * 64
    (unpack_rb / "patch-manifest.json").write_text(json.dumps(man_rb), encoding="utf-8")
    target_rb = tmp_path / "repo_nonl_rb"
    shutil.copytree(ws_nonl, target_rb)
    rb_run = subprocess.run(
        [sys.executable, "-c", py_body, str(unpack_rb), str(target_rb)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert rb_run.returncode != 0
    assert "ROLLED BACK" in (rb_run.stdout + rb_run.stderr)
    assert (target_rb / "src" / "calc.py").read_bytes() == orig_nonl_text.encode("utf-8")
    if os.name == "nt" and shutil.which("pwsh"):
        target_rb_ps = tmp_path / "repo_nonl_rb_ps"
        shutil.copytree(ws_nonl, target_rb_ps)
        rb_ps = subprocess.run(
            ["pwsh", "-NoProfile", "-File", str(unpack_rb / "apply-safe.ps1"), "-TargetRepo", str(target_rb_ps)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert rb_ps.returncode != 0
        assert (target_rb_ps / "src" / "calc.py").read_bytes() == orig_nonl_text.encode("utf-8")


def test_live_wargame_hardening_markdown_blocks_noop_filter_and_final_synthesis(tmp_path: Path) -> None:
    """真机 RTX 5070 盲区演习暴露问题回归锁：
    1) Markdown 加粗/反引号/代码围栏包裹的 FILE: SEARCH/REPLACE 块可稳健解析；
    2) 多块补丁里的冗余 no-op 块在先做路径安全校验后被过滤，纯 no-op 补丁与越权 no-op 仍严格拒收；
    3) force_final_synthesis=True 在末步保留 tools 列表并置 tool_choice='none' 以维持 Ollama KV-Cache 命中。
    """
    from v2.fde import local_executor, patch_sandbox

    # 1) Markdown + fenced SEARCH/REPLACE + redundant no-op block
    md_text = (
        "Here is the minimal fix:\n"
        "```text\n"
        "**FILE:** `src/rates.mjs`\n\n"
        "<<<<<<< SEARCH\n"
        "export function rate() { return 1; }\n"
        "=======\n"
        "export function rate() { return 2; }\n"
        ">>>>>>> REPLACE\n"
        "```\n"
        "FILE: src/noop.mjs\n"
        "<<<<<<< SEARCH\n"
        "export const same = true;\n"
        "=======\n"
        "export const same = true;\n"
        ">>>>>>> REPLACE\n"
    )
    edits, _summary = patch_sandbox.parse_patch_edits_from_text(md_text)
    assert len(edits) == 1
    assert edits[0]["path"] == "src/rates.mjs"
    assert edits[0]["replace"] == "export function rate() { return 2; }"

    # Pure no-op must still fail closed
    pure_noop = (
        "FILE: src/rates.mjs\n"
        "<<<<<<< SEARCH\n"
        "export const x = 1;\n"
        "=======\n"
        "export const x = 1;\n"
        ">>>>>>> REPLACE\n"
    )
    with pytest.raises(patch_sandbox.PatchSandboxError):
        patch_sandbox.parse_patch_edits_from_text(pure_noop)

    # Sensitive/traversal path on a no-op block MUST still be rejected before filtering
    evil_noop = (
        "FILE: .env\n"
        "<<<<<<< SEARCH\n"
        "SECRET=1\n"
        "=======\n"
        "SECRET=1\n"
        ">>>>>>> REPLACE\n"
        "FILE: src/rates.mjs\n"
        "<<<<<<< SEARCH\n"
        "export const x = 1;\n"
        "=======\n"
        "export const x = 2;\n"
        ">>>>>>> REPLACE\n"
    )
    with pytest.raises(patch_sandbox.PatchSandboxError):
        patch_sandbox.parse_patch_edits_from_text(evil_noop)

    # 2) force_final_synthesis=True keeps tools (KV-Cache hot) and sets tool_choice='none' + max_tokens
    ws = tmp_path / "ws_synth"
    ws.mkdir()
    (ws / "hello.py").write_text("x = 1\n", encoding="utf-8")

    captured_payloads: list[dict[str, object]] = []

    class _FakeResp:
        def __init__(self, body: dict[str, object]) -> None:
            self._raw = json.dumps(body).encode("utf-8")

        def read(self, _n: int = -1) -> bytes:
            return self._raw

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: object) -> bool:
            return False

    def _fake_opener(req: object, timeout: float = 10.0) -> _FakeResp:
        _ = timeout
        body = json.loads(req.data.decode("utf-8"))  # type: ignore[attr-defined]
        captured_payloads.append(body)
        if len(captured_payloads) == 1:
            return _FakeResp(
                {
                    "model": "qwen3:8b",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {
                                            "name": "list_files",
                                            "arguments": json.dumps({"glob_pattern": "*.py"}),
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
                }
            )
        return _FakeResp(
            {
                "model": "qwen3:8b",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "FINAL_SYNTH_OK"}}],
                "usage": {"prompt_tokens": 150, "completion_tokens": 10, "total_tokens": 160},
            }
        )

    res = local_executor.run_local_readonly_tool_loop(
        "Inspect hello.py and report.",
        workspace=ws,
        executor_or_profile="worker:local-qwen-airgap",
        max_steps=2,
        force_final_synthesis=True,
        max_tokens=1200,
        write_output_file=False,
        env={
            "BANDI_LOCAL_LLM_BASE_URL": "http://127.0.0.1:11434/v1",
            "BANDI_LOCAL_LLM_MODEL": "qwen3:8b",
            "BANDI_LOCAL_LLM_DISABLE_KEEPALIVE": "1",
        },
        opener=_fake_opener,
    )
    assert res["success"] is True
    assert res["text"] == "FINAL_SYNTH_OK"
    assert len(captured_payloads) == 2
    assert captured_payloads[0]["tool_choice"] == "auto"
    assert captured_payloads[0]["max_tokens"] == 1200
    assert captured_payloads[1]["tool_choice"] == "none"
    assert captured_payloads[1]["tools"] == captured_payloads[0]["tools"]
    assert captured_payloads[1]["max_tokens"] == 1200
