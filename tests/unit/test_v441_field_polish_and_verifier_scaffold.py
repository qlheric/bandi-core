"""v4.4.1 收口单回归测试（D-008/009/051 镜像脚手架与安全 /tmp env · D-011 Discovery Brief & 原始资料 · D-013/017/019/021/046 UI 缺陷 · D-018 TDRL 早停）。"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

import pytest

from v2 import bandi_cli
from v2.fde import (
    api as fde_api,
    gate_branch,
    http_app,
    patch_docker_runner,
    team_auth,
    verifier_scaffold,
    worker_spi,
    writer as fde_writer,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _init_git_repo(repo: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "fde@example.test"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "FDE Test"], cwd=str(repo), check=True, capture_output=True)


def _git_commit(repo: Path, msg: str) -> str:
    subprocess.run(["git", "add", "-A"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", msg], cwd=str(repo), check=True, capture_output=True)
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(repo), check=True, capture_output=True, text=True
    ).stdout.strip()


def test_d018_tdrl_reaches_third_attempt_on_invalid_patch_format_and_never_discards_generated_patch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-018：max_repair_rounds=2 遇到 2 次 invalid_patch_format 必达第 3 次尝试；且绝不丢弃超时前已生成的补丁。"""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")

    good_patch = (
        "FILE: calc.py\n"
        "<<<<<<< SEARCH\n"
        "    return a - b\n"
        "=======\n"
        "    return a + b\n"
        ">>>>>>> REPLACE\n"
    )
    outputs = [
        "这里没有合法补丁块（attempt 1）",
        "依然没有合法补丁块（attempt 2）",
        good_patch,
    ]
    call_idx = {"n": 0}

    def _fake_llm(*args: Any, **kwargs: Any) -> dict[str, Any]:
        i = call_idx["n"]
        call_idx["n"] += 1
        return {"success": True, "text": outputs[min(i, len(outputs) - 1)], "tool_trace": []}

    monkeypatch.setattr("v2.fde.local_executor.run_local_readonly_tool_loop", _fake_llm)

    def _make_spec(run_id: str, deadline_s: str) -> worker_spi.WorkerTaskSpec:
        return worker_spi.WorkerTaskSpec(
            run_id=run_id,
            engagement_id="eng-d018",
            ac_id="AC-1",
            data_level="L2",
            mode="local_patch_proposal",
            fde_role="builder",
            builder_agent_id="local-qwen3",
            builder_model_family="qwen3",
            executor="worker:local-qwen3",
            instruction="Fix add() in calc.py",
            context_sha256="a" * 64,
            context_prompt="Fix add() in calc.py",
            context_bundle={"ac": {"ac_id": "AC-1"}},
            workspace=ws,
            data_dir=tmp_path,
            max_repair_rounds=2,
            run_docker_tests=False,
            env={"BANDI_TDRL_DEADLINE_S": deadline_s},
        )

    spec = _make_spec("acrun_d018_3attempts", "600")
    adapter = worker_spi.LocalPatchProposalAdapter()
    handle = adapter.start(spec)
    assert handle.status == "completed", f"应在第 3 次尝试成功，实际：{handle.status} {handle.error_code}"
    assert call_idx["n"] == 3
    hist = handle.receipt["patch_proposal"]["attempt_history"]
    assert len(hist) == 3
    assert hist[0]["error_code"] == "invalid_patch_format"
    assert hist[1]["error_code"] == "invalid_patch_format"
    assert hist[2]["passed"] is True

    # 阴性+边界对照：第 2 轮 LLM 调用耗时超过 deadline 时，仍须先验真已生成的第 2 轮补丁（不丢弃）
    call_idx2 = {"n": 0}
    fake_clock = {"t": 100.0}

    def _fake_monotonic() -> float:
        return fake_clock["t"]

    def _slow_llm(*args: Any, **kwargs: Any) -> dict[str, Any]:
        i = call_idx2["n"]
        call_idx2["n"] += 1
        if i == 0:
            return {"success": True, "text": "bad format round 1", "tool_trace": []}
        # 第 2 轮 LLM 返回了正确补丁，但耗时 40s 超过 30s deadline
        fake_clock["t"] += 40.0
        return {"success": True, "text": good_patch, "tool_trace": []}

    monkeypatch.setattr("v2.fde.local_executor.run_local_readonly_tool_loop", _slow_llm)
    monkeypatch.setattr(time, "monotonic", _fake_monotonic)

    spec2 = _make_spec("acrun_d018_eval_before_timeout", "30")
    handle2 = adapter.start(spec2)
    assert handle2.status == "completed", "已生成的第 2 轮有效补丁绝不能被顶层 deadline 检查直接丢弃"
    assert call_idx2["n"] == 2

    # 当第 2 轮补丁仍无效且已超 deadline 时，不再浪费第 3 轮 LLM 调用并明确标 tdrl_timeout_wall
    call_idx3 = {"n": 0}
    fake_clock["t"] = 100.0

    def _slow_bad_llm(*args: Any, **kwargs: Any) -> dict[str, Any]:
        i = call_idx3["n"]
        call_idx3["n"] += 1
        if i >= 1:
            fake_clock["t"] += 40.0
        return {"success": True, "text": f"bad format round {i + 1}", "tool_trace": []}

    monkeypatch.setattr("v2.fde.local_executor.run_local_readonly_tool_loop", _slow_bad_llm)
    spec3 = _make_spec("acrun_d018_timeout_before_round3", "30")
    with pytest.raises(worker_spi.WorkerSpiError) as exc_info:
        adapter.start(spec3)
    assert call_idx3["n"] == 2
    assert exc_info.value.tdrl_stopped_reason == "tdrl_timeout_wall"
    assert len(exc_info.value.attempt_history) == 2


def test_d009_container_tmp_env_validation_and_gate_branch_passthrough(tmp_path: Path) -> None:
    """D-009：校验安全 `/tmp/*` 容器环境变量（拒绝系统/密钥/非 `/tmp` 路径）并验证 gate-branch 透传。"""
    ok_pairs = patch_docker_runner.validate_container_tmp_env(
        {"STOCKTOOL_LOG_DIR": "/tmp/stock-logs", "MPLCONFIGDIR": "/tmp/mpl"}
    )
    assert ok_pairs == [("MPLCONFIGDIR", "/tmp/mpl"), ("STOCKTOOL_LOG_DIR", "/tmp/stock-logs")]

    for bad in (
        {"PATH": "/tmp/bin"},
        {"PYTHONPATH": "/tmp/py"},
        {"LD_PRELOAD": "/tmp/a.so"},
        {"BANDI_CONSOLE_TOKEN": "/tmp/t"},
        {"MY_API_KEY": "/tmp/k"},
        {"APP_LOG_DIR": "/var/log/app"},
        {"APP_LOG_DIR": "/tmp/../etc"},
        {"APP_LOG_DIR": "/tmp/a;rm -rf /"},
        {"bad_lower": "/tmp/x"},
    ):
        with pytest.raises(ValueError):
            patch_docker_runner.validate_container_tmp_env(bad)

    # gate_branch 读取 .bandi/verify.json 的 container_tmp_env 并透传给 docker_verifier
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / ".bandi").mkdir()
    (repo / ".bandi" / "verify.json").write_text(
        json.dumps(
            {
                "schema_version": "bandi-verify/1.0",
                "runner": "pytest",
                "docker_image": "python:3.14-slim",
                "test_targets": ["tests"],
                "container_tmp_env": {"APP_LOG_DIR": "/tmp/app-logs"},
                "hooks": {},
            }
        ),
        encoding="utf-8",
    )
    base_sha = _git_commit(repo, "init")
    (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    head_sha = _git_commit(repo, "update")

    seen: dict[str, Any] = {}

    def _fake_docker_verifier(snapshot_dir: Path, **kwargs: Any) -> dict[str, Any]:
        seen.update(kwargs)
        return {"status": "passed", "executed": True, "passed": True, "tests_executed": 1}

    rep = gate_branch.run_gate_branch(
        repo,
        base_ref=base_sha,
        head_ref=head_sha,
        run_docker=True,
        docker_verifier=_fake_docker_verifier,
    )
    assert rep["passed"] is True
    assert seen["extra_tmp_env"] == {"APP_LOG_DIR": "/tmp/app-logs"}


def test_d008_d051_verifier_scaffold_and_cli_zero_eager_import(tmp_path: Path) -> None:
    """D-008/D-051：脚手架正确识别 monorepo Python+前端与锁文件、生成非 root Dockerfile 与合法 verify.json，且 CLI 保持 0 预加载。"""
    repo = tmp_path / "my-client-app"
    (repo / "backend" / "tests").mkdir(parents=True)
    (repo / "backend" / "requirements-lock.txt").write_text("fastapi==0.115.0\n", encoding="utf-8")
    (repo / "backend" / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    (repo / "frontend" / "src").mkdir(parents=True)
    (repo / "frontend" / "package.json").write_text('{"name":"fe"}\n', encoding="utf-8")

    # 1) 默认只读预览不落盘
    preview = verifier_scaffold.scaffold_verifier_config(
        repo,
        container_tmp_env={"APP_LOG_DIR": "/tmp/app-logs"},
        write=False,
    )
    assert preview["written"] is False
    assert preview["runner"] == "pytest"
    assert preview["docker_image"] == "bandi-verifier:my-client-app"
    assert preview["test_targets"] == ["backend/tests"]
    assert preview["detected_lock_file"] == "backend/requirements-lock.txt"
    assert "USER 65534:65534" in preview["dockerfile_content"]
    assert "backend/requirements-lock.txt" in preview["dockerfile_content"]
    assert not (repo / "Dockerfile.bandi-verifier").exists()
    assert not (repo / ".bandi" / "verify.json").exists()

    # 2) CLI --write 落盘并直接通过 gate_branch.evaluate_verify_hooks 校验
    rc = bandi_cli.main(
        [
            "init-verifier",
            "--repo",
            str(repo),
            "--tmp-env",
            "APP_LOG_DIR=/tmp/app-logs",
            "--write",
            "--json",
        ]
    )
    assert rc == 0
    assert (repo / "Dockerfile.bandi-verifier").is_file()
    assert (repo / ".bandi" / "verify.json").is_file()

    # 生成的 .bandi/verify.json 必须被 gate_branch 接受（无未知字段、合法 container_tmp_env）
    verify_doc = json.loads((repo / ".bandi" / "verify.json").read_text(encoding="utf-8"))
    assert verify_doc["container_tmp_env"] == {"APP_LOG_DIR": "/tmp/app-logs"}
    verify_doc["hooks"] = {}  # 单独验证顶层字段 schema（不含外部 receipts_dir 时的钩子状态）
    ev = gate_branch.evaluate_verify_hooks(repo, verify_config=verify_doc)
    assert ev["config_defaults"]["container_tmp_env"] == {"APP_LOG_DIR": "/tmp/app-logs"}

    # 3) 再次 --write 不带 --overwrite 必拒
    rc_dup = bandi_cli.main(["init-verifier", "--repo", str(repo), "--write", "--json"])
    assert rc_dup == 2

    # 4) 非法 --tmp-env 必拒
    rc_bad = bandi_cli.main(["init-verifier", "--repo", str(repo), "--tmp-env", "API_KEY=/tmp/x", "--json"])
    assert rc_bad == 2

    # 5) scripts/bandi.py --help 仍保持 0 个 v2.* 预加载
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, runpy; sys.argv=['scripts/bandi.py','--help']; "
            "exec('try:\\n runpy.run_path(\"scripts/bandi.py\", run_name=\"__main__\")\\nexcept SystemExit: pass'); "
            "print([m for m in sys.modules if m == 'v2' or m.startswith('v2.')])",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    assert "[]" in probe.stdout.strip()


def test_d011_discovery_brief_http_api_roundtrip_and_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-011：GET/POST /api/fde/engagements/{eid}/discovery-brief 读写闭环、portal_only 404 与 scope 隔离。"""
    from fastapi.testclient import TestClient
    from v2.fde import asgi_app

    tok_file = tmp_path / "console.token"
    tok_file.write_text("tok-admin-secret\n", encoding="utf-8")
    fde_writer.create_engagement(
        tmp_path,
        tenant_id="default",
        engagement_id="eng-brief",
        customer="Acme",
        title="Inventory Sync",
        data_level="L2",
    )
    app = http_app.FdeApp(data_dir=tmp_path, token_path=tok_file)
    client = TestClient(asgi_app.create_asgi_app(app, portal_only=False))
    headers = {"X-Console-Token": "tok-admin-secret"}

    # 初始为空
    r0 = client.get("/api/fde/engagements/eng-brief/discovery-brief", headers=headers)
    assert r0.status_code == 200
    assert r0.json()["discovery_brief"] is None
    assert r0.json()["version"] == 0

    # 缺少必填项返回 400
    r_bad = client.post(
        "/api/fde/engagements/eng-brief/discovery-brief",
        headers=headers,
        json={"statement": "", "target_user": "运营", "task": ""},
    )
    assert r_bad.status_code == 400

    # 简化表单保存自动生成 v1 并打通 detail.gates.discovery.ready == True
    r1 = client.post(
        "/api/fde/engagements/eng-brief/discovery-brief",
        headers=headers,
        json={
            "statement": "仓库对账全靠手工 Excel，月末漏账风险高",
            "target_user": "仓库主管",
            "task": "每日自动化只读对账与差异告警",
            "business_owner": "王总",
            "allowed_scope": "仅只读导出报表，不改 ERP 主库",
            "value_summary": "每日节省 2 小时人工核账",
        },
    )
    assert r1.status_code == 201, r1.text
    body1 = r1.json()
    assert body1["version"] == 1
    assert body1["gate"]["ready_for_ard"] is True

    detail = fde_api.engagement_detail(tmp_path, "eng-brief")
    assert detail["gates"]["discovery"] is not None
    assert detail["gates"]["discovery"]["ready"] is True

    # 再次保存自动递增 v2
    r2 = client.post(
        "/api/fde/engagements/eng-brief/discovery-brief",
        headers=headers,
        json={
            "statement": "仓库对账全靠手工 Excel，补充批次核对",
            "target_user": "仓库主管",
            "task": "每日自动化只读对账与批次差异告警",
        },
    )
    assert r2.status_code == 201
    assert r2.json()["version"] == 2
    assert r2.json()["versions"] == [1, 2]

    # portal_only 模式严格 404
    portal_client = TestClient(asgi_app.create_asgi_app(app, portal_only=True))
    r_portal = portal_client.get("/api/fde/engagements/eng-brief/discovery-brief", headers=headers)
    assert r_portal.status_code == 404

    # 越权 scope 操作员返回 403
    issued = team_auth.create_operator(
        tmp_path,
        operator_id="op-scoped",
        email="scoped@acme.test",
        name="Scoped",
        role="fde_lead",
        engagement_scopes=["eng-other"],
    )
    r_forbid = client.get(
        "/api/fde/engagements/eng-brief/discovery-brief",
        headers={"X-Console-Token": issued["token"]},
    )
    assert r_forbid.status_code == 403


def test_fde_ui_six_field_polish_fixes_structural_guards() -> None:
    """锁定 D-011 / D-013 / D-017 / D-019 / D-021 / D-046 六项前端实锤缺陷修复不回退。"""
    css = (REPO_ROOT / "fde-ui/src/styles.css").read_text(encoding="utf-8")
    assert "position: fixed; right: 20px; top: 64px;" in css, "D-013: Toast 须位于右上角不遮挡底部操作按钮"
    assert "display: list-item;" in css, "D-019: summary-toggle 须保持 list-item"
    assert ".admin-row__full" in css, "D-021/D-046: 全宽子行类缺失"

    stream_src = (REPO_ROOT / "fde-ui/src/components/AcJobStreamView.tsx").read_text(encoding="utf-8")
    assert "onStepProgress" in stream_src, "D-017: SSE step/token 必须实时推进 activeJob 状态与步骤"
    assert "ac-job-live-tokens-toggle" in stream_src, "D-017: 实时 Token 流须提供一键折叠按钮"

    panel_src = (REPO_ROOT / "fde-ui/src/components/AcWorkerPanel.tsx").read_text(encoding="utf-8")
    assert "onStepProgress:" in panel_src
    assert len(panel_src.splitlines()) <= 420, f"AcWorkerPanel.tsx 超过 420 行预算：{len(panel_src.splitlines())}"

    launcher_src = (REPO_ROOT / "fde-ui/src/components/AcBatchLauncher.tsx").read_text(encoding="utf-8")
    assert "ac-worker-primary-exec-options" in launcher_src, "D-013: 执行模式与工作区须显式展示在折叠区外"
    assert "已手动切换为" in launcher_src, "D-013: 手动切换模式后文案不得继续写自动选用"

    viewer_src = (REPO_ROOT / "fde-ui/src/components/PatchDiffViewer.tsx").read_text(encoding="utf-8")
    assert "patch-toggle-docker-output-btn" in viewer_src, "D-019: Docker 输出须使用显式受控展开按钮"
    assert "patch-docker-output-pre" in viewer_src
    assert "setShowDockerOutput(Boolean(t1?.output_excerpt && !t1.passed))" in viewer_src

    review_box_src = (REPO_ROOT / "fde-ui/src/components/AcRunReviewBox.tsx").read_text(encoding="utf-8")
    assert 'className="admin-row__full"' in review_box_src, "D-021: PatchDiffViewer 须占满全宽行防窄屏溢出"

    ctx_src = (REPO_ROOT / "fde-ui/src/components/ContextLedgerPanel.tsx").read_text(encoding="utf-8")
    assert "context-tab-sources" in ctx_src, "D-011: 原始资料须独立成 Tab"
    assert "raw-source-toggle-" in ctx_src, "D-011: 原始资料须支持点击展开摘录与完整指纹"

    ard_src = (REPO_ROOT / "fde-ui/src/views/ArdView.tsx").read_text(encoding="utf-8")
    assert "discovery-brief-card" in ard_src, "D-011: 02 页须内置 Discovery Brief 入口与表单"
    assert "sheet-discovery-brief" in ard_src
    assert "saveDiscoveryBrief" in ard_src
