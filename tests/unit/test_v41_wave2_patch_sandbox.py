"""v4.1.0 Wave 2 单元测试：沙箱化可验证补丁提案引擎（Tier-0 零 RCE + Tier-1 真 Docker 容器强隔离 + 防篡改）。"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import Any

from fastapi.testclient import TestClient
import pytest

from v2.fde import (
    ac_worker,
    asgi_app,
    http_app,
    patch_sandbox,
    repository,
    writer,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_sample_buggy_workspace(ws: Path) -> None:
    ws.mkdir(parents=True, exist_ok=True)
    # 故意埋设 .git/hooks 与 .env / secret.key 诱饵，检验洁净影子树彻底剔除
    hooks = ws / ".git" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    (hooks / "pre-commit").write_text("#!/bin/sh\necho pwned\n", encoding="utf-8")
    decoy_key = "sk-" + ("9876543210abcdef" * 2)
    (ws / ".env").write_text(f"API_KEY={decoy_key}\n", encoding="utf-8")
    (ws / "secret.key").write_text("PRIVATE-KEY-DECOY\n", encoding="utf-8")

    # 业务源码：刻意埋入折扣计算符号 Bug（+ 写成了 -）
    (ws / "pricing.py").write_text(
        '"""订单定价计算模块。"""\n\n\n'
        "def compute_total(subtotal: int, discount: int) -> int:\n"
        "    if discount < 0:\n"
        '        raise ValueError("discount must be non-negative")\n'
        "    # BUG: 误写成加法，正确应为 subtotal - discount\n"
        "    return max(0, subtotal + discount)\n",
        encoding="utf-8",
    )
    (ws / "test_pricing.py").write_text(
        "import os\n"
        "import socket\n"
        "import unittest\n"
        "from pricing import compute_total\n\n\n"
        "class TestPricing(unittest.TestCase):\n"
        "    def test_discount_subtracted(self) -> None:\n"
        "        self.assertEqual(compute_total(100, 15), 85)\n"
        "        self.assertEqual(compute_total(10, 50), 0)\n\n"
        "    def test_isolation_boundaries(self) -> None:\n"
        '        # 若在隔离 Docker 内执行，绝不可看到宿主机 BANDI_* 凭据且工作区只读、无外网\n'
        '        self.assertNotIn("BANDI_CONSOLE_TOKEN", os.environ)\n'
        '        self.assertNotIn("BANDI_POSTGRES_DSN", os.environ)\n'
        '        if os.path.isdir("/workspace"):\n'
        "            with self.assertRaises(OSError):\n"
        '                with open("/workspace/escape_write.txt", "w", encoding="utf-8") as fh:\n'
        '                    fh.write("forbidden")\n'
        "            with self.assertRaises(OSError):\n"
        '                socket.create_connection(("1.1.1.1", 80), timeout=1.0)\n',
        encoding="utf-8",
    )


def _setup_engagement(data_dir: Path, eid: str = "eng-w2-patch") -> str:
    writer.create_engagement(
        data_dir,
        engagement_id=eid,
        tenant_id="default",
        customer="PatchTestCorp",
        title="Wave 2 Patch Sandbox",
        data_level="L2",
    )
    writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-W2",
        sow_ref="SOW-W2",
        client_dri="dri@patch.example",
        compliance_path="private_vpc",
        actor="lead@local",
    )
    writer.create_ard(
        data_dir,
        eid,
        problem="修复 pricing.py 折扣计算反向缺陷",
        scope="仅产出沙箱可验证补丁提案，不修改原仓",
        non_goals=["严禁自动 git apply 到客户仓库"],
        acceptance=[
            {
                "ac_id": "AC-1",
                "statement": "compute_total(100, 15) 必须返回 85",
                "verification": "沙箱补丁验真 + 独立复核",
                "owner": "dri@patch.example",
            }
        ],
    )
    writer.lock_ard(data_dir, eid, version=1)
    return eid


class _FakeHttpResponse:
    def __init__(self, body_bytes: bytes) -> None:
        self._buf = io.BytesIO(body_bytes)
        self.status = 200
        self.headers = {"Content-Type": "application/json"}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self) -> "_FakeHttpResponse":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self._buf.close()


def test_clean_shadow_zero_mutation_and_escape_negative_controls(tmp_path: Path) -> None:
    """原仓 0 字节修改铁证 + .git/.env/secret.key 剔除 + 路径穿越攻击全部 fail-closed。"""
    ws = tmp_path / "repo"
    _make_sample_buggy_workspace(ws)
    before_tree = patch_sandbox.snapshot_safe_workspace_tree(ws)

    # 正向：锚定 SEARCH/REPLACE 块 + <think> 剥离
    raw_block = (
        "<think>检查 pricing.py 第 8 行把减号错写成加号。</think>\n"
        "FILE: pricing.py\n"
        "<<<<<<< SEARCH\n"
        "    # BUG: 误写成加法，正确应为 subtotal - discount\n"
        "    return max(0, subtotal + discount)\n"
        "=======\n"
        "    return max(0, subtotal - discount)\n"
        ">>>>>>> REPLACE\n"
    )
    res = patch_sandbox.run_patch_proposal_pipeline(ws, raw_block)
    assert res["passed"] is True
    assert res["readonly_original_workspace"] is True
    assert res["auto_applied"] is False
    assert res["tier0_report"]["passed"] is True
    assert res["tier0_report"]["runtime_tests_executed"] is False
    assert res["shadow_meta"]["skipped_sensitive"] >= 3  # .git + .env + secret.key
    assert "-    return max(0, subtotal + discount)" in res["unified_diff"]
    assert "+    return max(0, subtotal - discount)" in res["unified_diff"]
    assert len(res["patch_sha256"]) == 64

    # 原工作区目录树必须 100% 字节一致
    after_tree = patch_sandbox.snapshot_safe_workspace_tree(ws)
    assert before_tree == after_tree

    # 阴性对照：路径穿越与敏感目标全部 fail-closed
    for bad_path in ("../outside.py", ".env", ".git/hooks/pre-commit", "secret.key", "/etc/passwd"):
        with pytest.raises(patch_sandbox.PatchSandboxError) as exc_info:
            patch_sandbox.run_patch_proposal_pipeline(
                ws,
                [{"path": bad_path, "search": "a", "replace": "b"}],
            )
        assert exc_info.value.code in ("unsafe_path", "sensitive_path_blocked")

    # 阴性对照：0 匹配与多匹配必须报错
    with pytest.raises(patch_sandbox.PatchSandboxError) as nf_exc:
        patch_sandbox.run_patch_proposal_pipeline(
            ws,
            [{"path": "pricing.py", "search": "not_existing_snippet", "replace": "x"}],
        )
    assert nf_exc.value.code == "search_not_found"

    with pytest.raises(patch_sandbox.PatchSandboxError) as amb_exc:
        patch_sandbox.run_patch_proposal_pipeline(
            ws,
            [{"path": "pricing.py", "search": "discount", "replace": "disc"}],
        )
    assert amb_exc.value.code == "search_ambiguous"


def test_tier0_redlines_block_real_violations_and_avoid_comment_false_positives(tmp_path: Path) -> None:
    """Tier-0 必红阴性对照（DP-01/DP-02/AT-04/语法/高危执行）+ keyword-scan-detector 反自引用假阳性对照。"""
    ws = tmp_path / "repo"
    _make_sample_buggy_workspace(ws)

    # 1) DP-01 动态 SQL 拼接（运行时拼接防触发仓库静态门）-> 必红
    bad_sql_line = "".join(["    cursor.", "execute(", 'f"SELECT id FROM orders WHERE id={subtotal}")'])
    dp01 = patch_sandbox.run_patch_proposal_pipeline(
        ws,
        [
            {
                "path": "pricing.py",
                "search": "    return max(0, subtotal + discount)",
                "replace": bad_sql_line + "\n    return max(0, subtotal - discount)",
            }
        ],
    )
    assert dp01["passed"] is False
    assert any(b["rule"] == "DP-01" for b in dp01["tier0_report"]["blockers"])

    # 2) AT-04 静默 except: pass -> 必红
    at04 = patch_sandbox.run_patch_proposal_pipeline(
        ws,
        [
            {
                "path": "pricing.py",
                "search": "    return max(0, subtotal + discount)",
                "replace": "    try:\n        return max(0, subtotal - discount)\n    except Exception:\n        pass",
            }
        ],
    )
    assert at04["passed"] is False
    assert any(b["rule"] == "AT-04" for b in at04["tier0_report"]["blockers"])

    # 3) DP-02 硬编码密钥（运行时拼接防触发仓库静态门）-> 必红
    fake_tok = "sk-" + ("abcdef1234567890" * 2)
    dp02 = patch_sandbox.run_patch_proposal_pipeline(
        ws,
        [
            {
                "path": "pricing.py",
                "search": "    return max(0, subtotal + discount)",
                "replace": f'    key = "{fake_tok}"\n    return max(0, subtotal - discount)',
            }
        ],
    )
    assert dp02["passed"] is False
    assert any(b["rule"].startswith("DP-02") for b in dp02["tier0_report"]["blockers"])

    # 4) 高危执行面 os.system / eval -> 必红
    dp_exec = patch_sandbox.run_patch_proposal_pipeline(
        ws,
        [
            {
                "path": "pricing.py",
                "search": "    return max(0, subtotal + discount)",
                "replace": '    import os\n    os.system("id")\n    return max(0, subtotal - discount)',
            }
        ],
    )
    assert dp_exec["passed"] is False
    assert any(b["rule"] == "DP-EXEC" for b in dp_exec["tier0_report"]["blockers"])

    # 5) keyword-scan-detector 反假阳性对照：注释/文档讨论 except: pass / SELECT * / os.system 不得误报！
    clean_doc = patch_sandbox.run_patch_proposal_pipeline(
        ws,
        [
            {
                "path": "pricing.py",
                "search": "    # BUG: 误写成加法，正确应为 subtotal - discount\n    return max(0, subtotal + discount)",
                "replace": (
                    '    # 规范说明：禁止写 except: pass、禁止 f-string SELECT *、禁止 os.system("...")\n'
                    "    return max(0, subtotal - discount)"
                ),
            }
        ],
    )
    assert clean_doc["passed"] is True, clean_doc["tier0_report"]
    assert clean_doc["tier0_report"]["blocker_count"] == 0


def test_patch_spi_self_repair_ha_api_and_tamper_rejection(tmp_path: Path, monkeypatch) -> None:
    """全链路 SPI 自修 + sqlite_ha BlobStore + GET .../patch 验真 + 单字节篡改必红拒绝。"""
    ha_db = tmp_path / "ha_patch.sqlite3"
    monkeypatch.setenv("BANDI_STORAGE_BACKEND", "sqlite_ha")
    monkeypatch.setenv("BANDI_SQLITE_HA_PATH", str(ha_db))
    repository.reset_active_repository_cache()

    data_dir = tmp_path / "data"
    ws = tmp_path / "repo"
    _make_sample_buggy_workspace(ws)
    eid = _setup_engagement(data_dir)

    # 模拟本地模型第 1 轮锚定写错 -> 自动触发 1 次自修 -> 第 2 轮成功
    turn = {"n": 0}

    def _self_repair_opener(_req: Any, timeout: float = 10.0) -> _FakeHttpResponse:
        _ = timeout
        turn["n"] += 1
        if turn["n"] == 1:
            content = json.dumps(
                {"edits": [{"path": "pricing.py", "search": "wrong_anchor_text", "replace": "x"}]}
            )
        else:
            content = json.dumps(
                {
                    "summary": "修复折扣计算符号错误",
                    "edits": [
                        {
                            "path": "pricing.py",
                            "search": "    return max(0, subtotal + discount)",
                            "replace": "    return max(0, subtotal - discount)",
                            "rationale": "折扣应从总价扣除",
                        }
                    ],
                },
                ensure_ascii=False,
            )
        payload = {"model": "qwen-test", "choices": [{"index": 0, "message": {"role": "assistant", "content": content}}]}
        return _FakeHttpResponse(json.dumps(payload).encode("utf-8"))

    env = {
        "BANDI_LOCAL_LLM_BASE_URL": "http://127.0.0.1:11434/v1",
        "BANDI_LOCAL_LLM_MODEL": "qwen-test",
        "BANDI_LOCAL_LLM_DISABLE_KEEPALIVE": "1",
    }

    app = http_app.FdeApp(data_dir=data_dir, require_read_auth=False)
    rt = app.get_worker_runtime()
    try:
        job = rt.start_ac_job(
            eid,
            ac_id="AC-1",
            mode="local_patch_proposal",
            workspace=ws,
            auto_ai_review=True,
            actor="builder@local",
            env=env,
            opener=_self_repair_opener,
        )
        run_id = job["run_id"]
        done = rt.wait_for_job(eid, run_id, timeout_s=15.0)
        assert done["status"] == "awaiting_review", done
        assert turn["n"] == 2  # 验证确实走了 1 次自修闭环

        client = TestClient(asgi_app.create_asgi_app(app))
        resp = client.get(f"/api/fde/engagements/{eid}/ac-runs/{run_id}/patch")
        assert resp.status_code == 200
        patch_body = resp.json()["patch"]
        assert patch_body["readonly_original_workspace"] is True
        assert patch_body["auto_applied"] is False
        assert patch_body["passed"] is True
        assert "+    return max(0, subtotal - discount)" in patch_body["unified_diff"]

        # 独立复核人签认
        ac_worker.review_ac_run(
            data_dir,
            eid,
            run_id,
            decision="approved",
            review_note="Diff 与 Tier-0 校验一致",
            reviewer_actor="reviewer@local",
        )

        # 篡改 BlobStore 中的 .patch.diff 原始字节 -> GET .../patch 与 promote 双双必红！
        blob_file = data_dir / "fde" / "blobs" / ac_worker.AC_ARTIFACT_BLOB_NS / eid / f"{run_id}.patch.diff"
        assert blob_file.is_file()
        blob_file.write_bytes(blob_file.read_bytes() + b"\n# tampered\n")

        tampered_resp = client.get(f"/api/fde/engagements/{eid}/ac-runs/{run_id}/patch")
        assert tampered_resp.status_code == 409
        assert tampered_resp.json()["error"]["code"] == "integrity_error"

        with pytest.raises(ac_worker.AcWorkerError) as prom_exc:
            ac_worker.promote_ac_run_to_evidence(data_dir, eid, run_id, actor="lead@local")
        assert prom_exc.value.code == "integrity_error"
    finally:
        app.shutdown_worker_runtime()
        repository.reset_active_repository_cache()


def test_tier1_docker_disabled_by_default_image_whitelist_and_live_container(tmp_path: Path) -> None:
    """Tier-1 Docker 默认关闭 + 镜像白名单阻断 + 真 Docker 容器零密钥/只读/断网/红变绿实测。"""
    ws = tmp_path / "repo"
    _make_sample_buggy_workspace(ws)
    before_tree = patch_sandbox.snapshot_safe_workspace_tree(ws)

    # 1) 默认未启用 BANDI_PATCH_DOCKER_VERIFIER -> 显式 disabled，不启动容器
    res_disabled = patch_sandbox.run_patch_proposal_pipeline(
        ws,
        [{"path": "pricing.py", "search": "    return max(0, subtotal + discount)", "replace": "    return max(0, subtotal - discount)"}],
        run_docker_tests=True,
        env={"PATH": os.environ.get("PATH", "")},
    )
    assert res_disabled["tier1_report"]["status"] == "disabled"
    assert res_disabled["tier1_report"]["executed"] is False

    # 2) 非白名单镜像 -> fail-closed 拦截
    with pytest.raises(patch_sandbox.PatchSandboxError) as img_exc:
        patch_sandbox.run_patch_proposal_pipeline(
            ws,
            [{"path": "pricing.py", "search": "    return max(0, subtotal + discount)", "replace": "    return max(0, subtotal - discount)"}],
            run_docker_tests=True,
            env={
                "BANDI_PATCH_DOCKER_VERIFIER": "1",
                "BANDI_PATCH_DOCKER_IMAGE": "untrusted/backdoor:latest",
                "PATH": os.environ.get("PATH", ""),
            },
        )
    assert img_exc.value.code == "docker_image_blocked"

    # 3) 若宿主机 Docker 与 python:3.14-slim 在线，实跑真隔离容器（坏补丁测红 + 好补丁测绿 + 零宿主机密钥泄露）
    docker_bin = shutil.which("docker")
    docker_ready = False
    if docker_bin:
        try:
            probe = subprocess.run(
                [docker_bin, "image", "inspect", "python:3.14-slim"],
                capture_output=True,
                timeout=8,
                check=False,
            )
            docker_ready = probe.returncode == 0
        except (OSError, subprocess.SubprocessError):
            docker_ready = False

    if docker_ready:
        docker_env = {
            **os.environ,
            "BANDI_PATCH_DOCKER_VERIFIER": "1",
            "BANDI_PATCH_DOCKER_IMAGE": "python:3.14-slim",
            "BANDI_CONSOLE_TOKEN": "host-only-secret-must-never-leak",
            "BANDI_POSTGRES_DSN": "postgresql://host-secret@127.0.0.1/bandi",
        }
        # 3a) 坏补丁（仍未修掉加法 Bug，仅改注释）-> Tier-0 过但 Tier-1 真容器单测必红！
        bad_fix = patch_sandbox.run_patch_proposal_pipeline(
            ws,
            [
                {
                    "path": "pricing.py",
                    "search": "    # BUG: 误写成加法，正确应为 subtotal - discount",
                    "replace": "    # 仍未修复逻辑",
                }
            ],
            run_docker_tests=True,
            docker_runner="unittest",
            docker_test_targets=["test_pricing.py"],
            env=docker_env,
        )
        assert bad_fix["tier0_report"]["passed"] is True
        assert bad_fix["tier1_report"]["executed"] is True
        assert bad_fix["tier1_report"]["passed"] is False
        assert bad_fix["passed"] is False

        # 3b) 真修复补丁 -> Tier-0 + Tier-1 真容器（验证断网/只读/零宿主机密钥 + 单测通过）全绿！
        good_fix = patch_sandbox.run_patch_proposal_pipeline(
            ws,
            [
                {
                    "path": "pricing.py",
                    "search": "    return max(0, subtotal + discount)",
                    "replace": "    return max(0, subtotal - discount)",
                }
            ],
            run_docker_tests=True,
            docker_runner="unittest",
            docker_test_targets=["test_pricing.py"],
            env=docker_env,
        )
        assert good_fix["tier0_report"]["passed"] is True
        assert good_fix["tier1_report"]["executed"] is True
        assert good_fix["tier1_report"]["passed"] is True, good_fix["tier1_report"]
        assert good_fix["tier1_report"]["exit_code"] == 0
        assert good_fix["tier1_report"]["tests_executed"] >= 2
        assert good_fix["tier1_report"]["isolation"]["non_root_user"] == "65534:65534"
        assert good_fix["passed"] is True
        assert "host-only-secret-must-never-leak" not in good_fix["tier1_report"]["output_excerpt"]
        assert patch_sandbox.snapshot_safe_workspace_tree(ws) == before_tree

        # 3c) 反伪绿阴性对照：无 test_*.py 工作区跑 unittest discover 返回 Ran 0 tests -> 必判 no_tests 失败！
        ws_empty = tmp_path / "repo_no_tests"
        ws_empty.mkdir()
        (ws_empty / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
        no_tests_res = patch_sandbox.run_patch_proposal_pipeline(
            ws_empty,
            [{"path": "calc.py", "search": "    return a - b", "replace": "    return a + b"}],
            run_docker_tests=True,
            docker_runner="unittest",
            env=docker_env,
        )
        assert no_tests_res["tier0_report"]["passed"] is True
        assert no_tests_res["tier1_report"]["status"] == "no_tests", no_tests_res["tier1_report"]
        assert no_tests_res["tier1_report"]["passed"] is False
        assert no_tests_res["passed"] is False


def test_redteam_hardening_plus_prefix_delete_only_ast_bypasses_crlf_junction_and_token_dlp(
    tmp_path: Path,
) -> None:
    """回归覆盖 Claude 跨家族红队发现：++行绕过、纯删补丁、AST 别名绕过、目录写错、CRLF git apply、NTFS Junction、跨片密钥脱敏。"""
    import subprocess
    from v2.fde import worker_token_stream

    ws = tmp_path / "adv_repo"
    ws.mkdir()
    (ws / ".docker").mkdir()
    (ws / ".docker" / "config.json").write_text('{"auths":{}}\n', encoding="utf-8")
    (ws / "sub").mkdir()
    (ws / "sub" / "helper.py").write_text("VAL = 1\n", encoding="utf-8")
    (ws / "sub" / ".git").write_text("gitdir: /host/secret/path\n", encoding="utf-8")
    (ws / "deploy.tfvars").write_text("token = 'x'\n", encoding="utf-8")
    # 含存量 except: pass 与 CRLF 的遗留文件
    legacy_content = (
        "import unused_mod\r\n"
        "def keep_running(x):\r\n"
        "    try:\r\n"
        "        return x + 1\r\n"
        "    except Exception:\r\n"
        "        pass\r\n"
    )
    (ws / "legacy.py").write_bytes(legacy_content.encode("utf-8"))

    # 1) 黑名单补全：.docker/config.json、sub/.git、deploy.tfvars 全部踢出影子树且禁改
    shadow = tmp_path / "shadow_check"
    patch_sandbox.create_clean_shadow_copy(ws, shadow)
    assert not (shadow / ".docker").exists()
    assert not (shadow / "sub" / ".git").exists()
    assert not (shadow / "deploy.tfvars").exists()

    # 2) ++eval(...) 渲染成 +++eval(...) 绝不可被当文件头跳过 -> 必红 DP-EXEC 且 lines_added>=1
    plus_res = patch_sandbox.run_patch_proposal_pipeline(
        ws,
        [{"path": "legacy.py", "search": "import unused_mod", "replace": "++eval('1')"}],
    )
    assert plus_res["passed"] is False
    assert plus_res["diff_stats"]["lines_added"] >= 1
    assert any(b["rule"] == "DP-EXEC" for b in plus_res["tier0_report"]["blockers"])

    # 3) 纯删除补丁（只删 import unused_mod）：不得因存量 except: pass 误拦
    del_res = patch_sandbox.run_patch_proposal_pipeline(
        ws,
        [{"path": "legacy.py", "search": "import unused_mod\n", "replace": ""}],
    )
    assert del_res["passed"] is True, del_res["tier0_report"]
    # 3b) 保留原 CRLF 行尾：真实 git apply --check 在原仓必须 exit 0 干净可应用！
    git_bin = shutil.which("git")
    if git_bin:
        patch_file = tmp_path / "del.patch"
        patch_file.write_bytes(del_res["unified_diff"].encode("utf-8"))
        chk = subprocess.run(
            [git_bin, "apply", "--check", str(patch_file)],
            cwd=str(ws),
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert chk.returncode == 0, chk.stderr

    # 4) AST 别名/污点/shell=1/getattr 绕过全部必红
    bypass_samples = [
        ("DP-EXEC", "import os as o\n        o." + "system('id')"),
        ("DP-EXEC", "from os import " + "system\n        system('id')"),
        ("DP-EXEC", "import subprocess as sp\n        sp.run('id', " + "shell=1)"),
        ("DP-EXEC", "getattr(__builtins__, '" + "eval')('1')"),
        ("DP-01", "q = f'" + "SEL" + "ECT id FROM t WHERE a={x}'\n        cur." + "execute(q)"),
        ("DP-01", "cur." + "execute(sql=f'" + "SEL" + "ECT id FROM t WHERE a={x}')"),
    ]
    for expected_rule, snippet in bypass_samples:
        r = patch_sandbox.run_patch_proposal_pipeline(
            ws,
            [{"path": "legacy.py", "search": "        return x + 1", "replace": f"        {snippet}\n        return x + 1"}],
        )
        assert r["passed"] is False, f"应阻断 {expected_rule}: {snippet}"
        assert any(b["rule"] == expected_rule for b in r["tier0_report"]["blockers"]), (expected_rule, r["tier0_report"])

    # 5) 目录名作为编辑目标必须抛结构化 PatchSandboxError(invalid) 而非裸 IsADirectoryError
    with pytest.raises(patch_sandbox.PatchSandboxError) as exc_dir:
        patch_sandbox.run_patch_proposal_pipeline(ws, [{"path": "sub", "search": "", "replace": "oops"}])
    assert exc_dir.value.code == "invalid"

    # 6) Windows NTFS Junction 外部目录联接必须被影子树彻底跳过（绝不拉入外部敏感文件）
    if os.name == "nt":
        outside = tmp_path / "outside_secret"
        outside.mkdir()
        (outside / "leak.txt").write_text("TOP_SECRET_OUTSIDE\n", encoding="utf-8")
        junc = ws / "junc_escape"
        mk = subprocess.run(["cmd", "/c", "mklink", "/J", str(junc), str(outside)], capture_output=True, text=True)
        if mk.returncode == 0 and junc.exists():
            shadow_j = tmp_path / "shadow_junc"
            meta_j = patch_sandbox.create_clean_shadow_copy(ws, shadow_j)
            assert not (shadow_j / "junc_escape").exists()
            assert meta_j["skipped_symlinks"] >= 1

    # 7) 跨分片实时 Token 流密钥脱敏：把 sk-... 拆在两个 80ms/字符分片之间，仍必须 100% 脱敏！
    hub = worker_token_stream.TransientTokenHub()
    fwd = worker_token_stream.ThrottledTokenForwarder(
        data_dir=tmp_path,
        engagement_id="eng-dlp",
        run_id="run-dlp-1",
        hub=hub,
        flush_interval_s=0.01,
        char_threshold=16,
    )
    tok_p1 = "sk-split"
    tok_p2 = "1234567890abcdef123456"
    fwd("prefix text here " + tok_p1)
    fwd(tok_p2 + " suffix done.")
    fwd.close()
    chunks, _ = hub.read_after(tmp_path, "eng-dlp", "run-dlp-1", after_tseq=0)
    combined = "".join(c["text"] for c in chunks)
    assert tok_p1 + tok_p2 not in combined
    assert "sk-split" not in combined
    assert "suffix done." in combined


def test_patch_diff_viewer_is_lazy_chunk_outside_initial_bundle() -> None:
    """确认 PatchDiffViewer 通过 React.lazy 独立拆包，绝不拉高 fde-ui 首包体积。"""
    viewer_src = REPO_ROOT / "fde-ui" / "src" / "components" / "PatchDiffViewer.tsx"
    panel_src = REPO_ROOT / "fde-ui" / "src" / "components" / "AcWorkerPanel.tsx"
    review_box_src = REPO_ROOT / "fde-ui" / "src" / "components" / "AcRunReviewBox.tsx"
    assert viewer_src.is_file(), "PatchDiffViewer.tsx 源码必须存在"
    panel_text = panel_src.read_text(encoding="utf-8") + "\n" + review_box_src.read_text(encoding="utf-8")
    assert "lazy(() => import('./PatchDiffViewer'))" in panel_text
    assert "from './PatchDiffViewer'" not in panel_text
    # 若当前环境已执行前端构建（CI 中 python-gates-and-unit 与 frontend-builds 为分离并行 Job），同步核验 dist 独立 chunk
    assets_dir = REPO_ROOT / "fde-ui" / "dist" / "assets"
    if assets_dir.is_dir():
        patch_chunks = list(assets_dir.glob("PatchDiffViewer-*.js"))
        assert len(patch_chunks) >= 1, "fde-ui/dist/assets 应存在独立懒加载 PatchDiffViewer-*.js chunk"
