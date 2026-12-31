"""v4.3.1 Phase A 后端实战止血包回归测试（7 项真机缺陷精准修复 + 阴性对照）。

覆盖：
- D-023/D-024：HITL 接管/模型升级继承父 Tier-1 Docker runner 与 test_targets；
- D-015：pytest 执行数解析统计 passed/failed/errors 且保持 0 passed 伪绿拦截；
- D-022：Tier-1 失败摘要优先保留 output_excerpt 尾部失败原因；
- D-020：TDRL 第 2/3 轮异常/空输出/LocalExecutorError 追加 attempt_history 并写 stopped_reason；
- D-014：补丁 LLM max_tokens 默认 3072 可配置钳制，qwen3 默认 reasoning_effort=none 且尊重显式配置；
- D-016：异步补丁终态 WorkerSpiError 落盘不可变 failed ac_run + 空 diff + index.jsonl；
- D-003/D-005：bandi doctor 人读 PASS/FAIL 与明细输出、bandi up PYTHONUNBUFFERED、server_entry flush；
- D-009：monorepo 子目录将 /workspace/<subdir> 加入容器 sys.path，隔离参数不变；
- D-031：Windows CRLF 工作树生成的包可在 LF Git worktree 纯行尾适配落地，真实内容差 1 字节仍 base_drift 回滚。
"""

from __future__ import annotations

import argparse
import builtins
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from typing import Any
import zipfile

import pytest

from v2 import bandi_cli
from v2.fde import (
    ac_worker,
    dispatch_bridge,
    edge_bridge,
    local_executor,
    patch_docker_runner,
    patch_git_apply,
    patch_handoff_pack,
    patch_sandbox,
    patch_takeover,
    runtime_probe,
    server_entry,
    worker_runtime,
    worker_spi,
    writer,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _seed_engagement(data_dir: Path, eid: str = "eng-v431-phase-a", data_level: str = "L2") -> str:
    writer.create_engagement(
        data_dir,
        engagement_id=eid,
        tenant_id="default",
        customer="Phase A Field Test Client",
        title="v4.3.1 Phase A 止血包",
        data_level=data_level,
    )
    writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-431",
        sow_ref="SOW-431",
        client_dri="dri@corp.invalid",
        compliance_path="private_vpc",
        actor="lead@local",
    )
    ard = writer.create_ard(
        data_dir,
        eid,
        problem="修复业务计算缺陷并验证隔离单测",
        scope="仅生成只读沙箱补丁提案",
        non_goals=["禁止写回原仓"],
        assumptions=[{"text": "现有单测为真源", "owner": "client_dri", "validate_by": "上线前"}],
        acceptance=[{"ac_id": "AC-1", "statement": "修复计算逻辑", "verification": "pytest 全绿", "owner": "fde"}],
    )
    writer.lock_ard(data_dir, eid, ard.version)
    return eid


def _make_ws(tmp_path: Path, name: str = "ws") -> Path:
    ws = tmp_path / name
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "calc.py").write_text("def fee(x):\n    return x * 1\n", encoding="utf-8")
    return ws


def _fake_tier1_report(
    *,
    runner: str = "pytest",
    test_targets: list[str] | None = None,
    passed: bool = False,
    output_excerpt: str = "FAILED tests/test_calc.py::test_fee - AssertionError",
) -> dict[str, Any]:
    return {
        "schema_version": "bandi-patch-tier1/1.1",
        "verification_tier": "tier1_docker_isolated",
        "status": "passed" if passed else "failed",
        "executed": True,
        "passed": passed,
        "tests_executed": 2,
        "exit_code": 0 if passed else 1,
        "duration_ms": 12,
        "runner": runner,
        "test_targets": list(test_targets or []),
        "reason": "" if passed else "1 failed",
        "output_excerpt": output_excerpt,
    }


class _FakeAdapterHandle:
    def __init__(self, receipt: dict[str, Any]) -> None:
        self.status = str(receipt.get("status") or "completed")
        self.receipt = receipt


def _fake_patch_receipt() -> dict[str, Any]:
    return {
        "status": "completed",
        "summary": "fake verified patch",
        "artifact_content": "# fake patch run\n",
        "findings": {"facts_cited": [], "assumptions": [], "open_questions": []},
        "tool_trace": [{"tool": "fake"}],
        "patch_diff": "--- a/src/calc.py\n+++ b/src/calc.py\n@@ -1,2 +1,2 @@\n def fee(x):\n-    return x * 1\n+    return x * 2\n",
        "patch_proposal": {
            "schema_version": "bandi-patch-proposal/1.1",
            "patch_sha256": "c" * 64,
            "passed": True,
            "changed_files": ["src/calc.py"],
            "diff_stats": {"files_changed": 1, "lines_added": 1, "lines_removed": 1},
            "file_hashes": {"src/calc.py": "d" * 64},
            "tier0_report": {"passed": True, "blockers": [], "blocker_count": 0, "warning_count": 0},
            "tier1_report": _fake_tier1_report(passed=True),
            "attempt_history": [{"attempt": 1, "phase": "verified", "passed": True}],
            "tdrl_attempts": 1,
            "tdrl_stopped_reason": "",
        },
    }


# ---------------------------------------------------------------- D-023 / D-024


def test_d023_d024_takeover_and_escalate_inherit_parent_docker_runner_and_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data_inherit"
    eid = _seed_engagement(data_dir)
    ws = _make_ws(tmp_path, "ws_inherit")

    # 父 run：Tier-1 pytest 失败，携带 runner=pytest 与 backend/tests/... 目标
    monkeypatch.setattr(
        patch_sandbox._docker_mod,
        "verify_patch_tier1_docker",
        lambda *a, **kw: _fake_tier1_report(
            runner="pytest", test_targets=["backend/tests/test_a.py"], passed=False
        ),
    )
    parent_run = ac_worker.dispatch_ac_run(
        data_dir,
        eid,
        ac_id="AC-1",
        mode="local_patch_proposal",
        workspace=ws,
        patch_edits=[{"path": "src/calc.py", "search": "return x * 1", "replace": "return x * 2"}],
        run_docker_tests=True,
        docker_runner="pytest",
        docker_test_targets=["backend/tests/test_a.py"],
        actor="builder@corp.local",
    )["ac_run"]
    assert parent_run["status"] == "failed"
    assert parent_run["patch_proposal"]["tier1_report"]["runner"] == "pytest"

    # diagnosis 补齐 3 个父 Docker 字段
    _parent, diagnosis, _prompt = patch_takeover._load_parent_run_and_diagnosis(
        data_dir, eid, parent_run["run_id"]
    )
    assert diagnosis["parent_docker_runner"] == "pytest"
    assert diagnosis["parent_docker_test_targets"] == ["backend/tests/test_a.py"]
    assert diagnosis["parent_run_docker_tests"] is True

    captured: list[Any] = []

    def _fake_start(self: Any, spec: Any, **_kw: Any) -> _FakeAdapterHandle:
        captured.append(spec)
        return _FakeAdapterHandle(_fake_patch_receipt())

    monkeypatch.setattr(worker_spi.LocalPatchProposalAdapter, "start", _fake_start)

    raw_patch = "FILE: src/calc.py\n<<<<<<< SEARCH\nreturn x * 1\n=======\nreturn x * 2\n>>>>>>> REPLACE\n"

    # 1) 调用方未显式传 runner/ targets（默认 unittest / 空）→ 自动继承父 pytest 与 backend/tests/test_a.py
    res_take = patch_takeover.takeover_ac_run_patch(
        data_dir,
        eid,
        parent_run["run_id"],
        workspace=ws,
        actor="alice@corp.local",
        raw_patch_text=raw_patch,
        run_docker_tests=True,
    )
    assert captured[0].docker_runner == "pytest"
    assert tuple(captured[0].docker_test_targets) == ("backend/tests/test_a.py",)
    assert res_take["ac_run"]["inherited_diagnosis"]["parent_docker_runner"] == "pytest"
    assert res_take["ac_run"]["inherited_diagnosis"]["parent_docker_test_targets"] == ["backend/tests/test_a.py"]
    assert res_take["ac_run"]["inherited_diagnosis"]["parent_run_docker_tests"] is True

    # 2) 调用方显式传非默认 runner / targets → 尊重调用方
    patch_takeover.takeover_ac_run_patch(
        data_dir,
        eid,
        parent_run["run_id"],
        workspace=ws,
        actor="alice@corp.local",
        raw_patch_text=raw_patch,
        run_docker_tests=True,
        docker_runner="node_test",
        docker_test_targets=["frontend/tests/a.test.js"],
    )
    assert captured[1].docker_runner == "node_test"
    assert tuple(captured[1].docker_test_targets) == ("frontend/tests/a.test.js",)

    # 3) 模型升级同样继承父 Docker 配置
    monkeypatch.setattr(
        dispatch_bridge,
        "resolve_fde_dispatch",
        lambda *a, **kw: {
            "effective_data_level": "L2",
            "executor": "worker:local-mlx-32b",
            "selected_agent": {"agent_id": "ag-local-mlx", "model_family": "qwen3-32b"},
            "model_family": "qwen3-32b",
        },
    )
    esc = patch_takeover.escalate_ac_run_patch(
        data_dir,
        eid,
        parent_run["run_id"],
        workspace=ws,
        actor="alice@corp.local",
        target_executor="worker:local-mlx-32b",
        run_docker_tests=True,
        max_repair_rounds=0,
    )
    assert captured[2].docker_runner == "pytest"
    assert tuple(captured[2].docker_test_targets) == ("backend/tests/test_a.py",)
    assert esc["ac_run"]["inherited_diagnosis"]["parent_docker_runner"] == "pytest"


# ---------------------------------------------------------------- D-015


def test_d015_pytest_executed_count_sums_passed_failed_errors_and_keeps_zero_passed_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parse = patch_docker_runner.parse_tests_executed_count

    # 正向：失败+通过合计为真实执行数，不能因只看 passed 而报 0 伪绿/漏报
    assert parse("pytest", "2 failed, 2 passed in 0.12s") == 4
    assert parse("pytest", "4 failed in 0.10s") == 4
    assert parse("pytest", "10 failed in 5.00s") == 10
    assert parse("pytest", "0 passed") == 0
    assert parse("pytest", "4 passed, 2 failed in 1.00s") == 6
    assert parse("pytest", "1 failed, 2 errors in 0.20s") == 3
    assert parse("pytest", "collected 0 items\nno tests ran in 0.01s") is None

    # 阴性对照：0 passed 仍返回 0，verify 判为 no_tests 拒绝伪绿
    class _FakeProc:
        def __init__(self, cmd: Any, **_kw: Any) -> None:
            self.cmd = cmd
            self.returncode = 0

        def communicate(self, timeout: float | None = None) -> tuple[bytes, bytes]:
            return (b"0 passed in 0.01s\n", b"")

        def wait(self, timeout: float | None = None) -> int:
            return 0

        def kill(self) -> None:
            return None

    monkeypatch.setattr(
        runtime_probe,
        "discover_docker_runtime",
        lambda _env=None: {
            "available": True,
            "binary": "docker",
            "docker_bin": "docker",
            "runtime_kind": "docker_desktop",
            "search_path": "",
        },
    )
    monkeypatch.setattr(patch_docker_runner.subprocess, "Popen", _FakeProc)
    t1_zero = patch_docker_runner.verify_patch_tier1_docker(
        tmp_path,
        runner="pytest",
        env={"BANDI_PATCH_DOCKER_VERIFIER": "1"},
    )
    assert t1_zero["status"] == "no_tests" and t1_zero["passed"] is False
    assert t1_zero["tests_executed"] == 0


# ---------------------------------------------------------------- D-022


def test_d022_tier1_failure_summary_keeps_tail_failure_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    eid = _seed_engagement(tmp_path / "data_tail")
    data_dir = tmp_path / "data_tail"
    ws = _make_ws(tmp_path, "ws_tail")
    long_head = "HEAD_SHOULD_BE_DROPPED_" + ("X" * 520)
    tail = (
        "short test summary info\n"
        "FAILED tests/test_calc.py::test_fee - AssertionError: 8.0 != 9.0\n"
        "KeyError: 'fee'"
    )
    monkeypatch.setattr(
        patch_sandbox._docker_mod,
        "verify_patch_tier1_docker",
        lambda *a, **kw: _fake_tier1_report(
            runner="pytest", test_targets=["tests/test_calc.py"], output_excerpt=long_head + "\n" + tail
        ),
    )
    calls = {"n": 0}

    def _fake_loop(_prompt: str, **_kw: Any) -> dict[str, Any]:
        calls["n"] += 1
        return {
            "success": True,
            "text": json.dumps(
                {"summary": "fix", "edits": [{"path": "src/calc.py", "search": "return x * 1", "replace": "return x * 2"}]}
            ),
            "tool_trace": [],
        }

    monkeypatch.setattr(local_executor, "run_local_readonly_tool_loop", _fake_loop)
    spec = worker_spi.WorkerTaskSpec(
        run_id="acrun_tail01",
        engagement_id=eid,
        ac_id="AC-1",
        data_level="L2",
        mode="local_patch_proposal",
        fde_role="builder",
        builder_agent_id="ag-local",
        builder_model_family="qwen3",
        executor="worker:local-qwen3",
        instruction="fix",
        context_sha256="a" * 64,
        context_prompt="prompt",
        context_bundle={},
        workspace=ws,
        max_repair_rounds=0,
        run_docker_tests=True,
        docker_runner="pytest",
        docker_test_targets=("tests/test_calc.py",),
    )
    adapter = worker_spi.LocalPatchProposalAdapter()
    handle = adapter.start(spec)
    assert handle.status == "failed"
    rec = adapter.collect_receipt(handle)
    fail_sum = rec["patch_proposal"]["attempt_history"][0]["failure_summary"]
    assert len(fail_sum) <= 400
    assert "short test summary info" in fail_sum
    assert "AssertionError" in fail_sum and "FAILED" in fail_sum and "KeyError" in fail_sum
    assert "HEAD_SHOULD_BE_DROPPED" not in fail_sum


# ---------------------------------------------------------------- D-020


def _tdrl_spec(eid: str, ws: Path, run_id: str) -> worker_spi.WorkerTaskSpec:
    return worker_spi.WorkerTaskSpec(
        run_id=run_id,
        engagement_id=eid,
        ac_id="AC-1",
        data_level="L2",
        mode="local_patch_proposal",
        fde_role="builder",
        builder_agent_id="ag-local",
        builder_model_family="qwen3",
        executor="worker:local-qwen3",
        instruction="fix",
        context_sha256="a" * 64,
        context_prompt="prompt",
        context_bundle={},
        workspace=ws,
        max_repair_rounds=1,
        run_docker_tests=False,
    )


def test_d020_tdrl_retry_failures_record_attempt_history_and_stopped_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    eid = _seed_engagement(tmp_path / "data_tdrl")
    ws = _make_ws(tmp_path, "ws_tdrl")
    adapter = worker_spi.LocalPatchProposalAdapter()

    def _run_with(seq: list[Any]) -> worker_spi.WorkerSpiError:
        it = iter(seq)

        def _fake_loop(_prompt: str, **_kw: Any) -> dict[str, Any]:
            item = next(it)
            if isinstance(item, Exception):
                raise item
            return item

        monkeypatch.setattr(local_executor, "run_local_readonly_tool_loop", _fake_loop)
        with pytest.raises(worker_spi.WorkerSpiError) as exc_info:
            adapter.start(_tdrl_spec(eid, ws, "acrun_tdrl"))
        return exc_info.value

    invalid = {"success": True, "text": "not valid json at all"}
    missing_anchor = {
        "success": True,
        "text": json.dumps(
            {"summary": "bad", "edits": [{"path": "src/calc.py", "search": "NOT_EXIST", "replace": "return x * 2"}]}
        ),
    }

    # 1) 第 2 轮空输出 -> 记录第 2 轮并写 retry_empty_output
    err_empty = _run_with([invalid, {"success": True, "text": ""}])
    assert err_empty.tdrl_stopped_reason == "retry_empty_output"
    assert len(err_empty.attempt_history) == 2
    assert err_empty.attempt_history[1]["attempt"] == 2
    assert err_empty.attempt_history[1]["error_code"] == "empty_output"

    # 2) 第 2 轮 LocalExecutorError -> 记录第 2 轮并写 retry_local_error
    err_local = _run_with([invalid, local_executor.LocalExecutorError("timeout", "local timeout")])
    assert err_local.tdrl_stopped_reason == "retry_local_error"
    assert len(err_local.attempt_history) == 2
    assert err_local.attempt_history[1]["phase"] == "llm_error"
    assert err_local.attempt_history[1]["error_code"] == "local_error"

    # 3) 第 2 轮仍解析失败 -> 记录第 2 轮并写 retry_invalid_patch_format
    err_parse = _run_with([invalid, invalid])
    assert err_parse.code == "invalid_patch_format"
    assert err_parse.tdrl_stopped_reason == "retry_invalid_patch_format"
    assert len(err_parse.attempt_history) == 2
    assert err_parse.attempt_history[1]["phase"] == "parse_or_anchor_error"

    # 4) 第 2 轮 search_not_found -> 记录第 2 轮并写 retry_search_not_found
    err_anchor = _run_with([invalid, missing_anchor])
    assert err_anchor.code == "search_not_found"
    assert err_anchor.tdrl_stopped_reason == "retry_search_not_found"
    assert len(err_anchor.attempt_history) == 2
    assert err_anchor.attempt_history[1]["error_code"] == "search_not_found"


# ---------------------------------------------------------------- D-014


def test_d014_patch_max_tokens_and_qwen3_reasoning_effort_injection_controls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    eid = _seed_engagement(tmp_path / "data_tokens")
    ws = _make_ws(tmp_path, "ws_tokens")
    captured: list[dict[str, Any]] = []

    def _fake_loop(_prompt: str, **kwargs: Any) -> dict[str, Any]:
        captured.append(dict(kwargs))
        return {
            "success": True,
            "text": json.dumps(
                {"summary": "fix", "edits": [{"path": "src/calc.py", "search": "return x * 1", "replace": "return x * 2"}]}
            ),
            "tool_trace": [],
        }

    monkeypatch.setattr(local_executor, "run_local_readonly_tool_loop", _fake_loop)
    adapter = worker_spi.LocalPatchProposalAdapter()

    def _run(env: dict[str, str], executor: str = "worker:local-qwen3") -> dict[str, Any]:
        spec = worker_spi.WorkerTaskSpec(
            run_id="acrun_tok",
            engagement_id=eid,
            ac_id="AC-1",
            data_level="L2",
            mode="local_patch_proposal",
            fde_role="builder",
            builder_agent_id="ag-local",
            builder_model_family="qwen3",
            executor=executor,
            instruction="fix",
            context_sha256="a" * 64,
            context_prompt="prompt",
            context_bundle={},
            workspace=ws,
            max_repair_rounds=0,
            run_docker_tests=False,
            env=env,
        )
        handle = adapter.start(spec)
        assert handle.status == "completed"
        return captured[-1]

    # 1) 默认 max_tokens=3072，且 qwen3 模型默认注入 reasoning_effort=none
    kw_default = _run({"BANDI_LOCAL_LLM_MODEL": "qwen3:8b"})
    assert kw_default["max_tokens"] == 3072
    env_injected = kw_default["env"]
    assert env_injected["BANDI_LOCAL_LLM_REASONING_EFFORT"] == "none"
    # 通过真实端点解析确认注入生效于请求配置
    resolved = local_executor.resolve_local_endpoint(
        "worker:local-qwen3",
        env={
            **env_injected,
            "BANDI_LOCAL_LLM_BASE_URL": "http://127.0.0.1:11434/v1",
        },
    )
    assert resolved["reasoning_effort"] == "none"

    # 2) BANDI_PATCH_MAX_TOKENS 上下界钳制
    assert _run({"BANDI_LOCAL_LLM_MODEL": "qwen3:8b", "BANDI_PATCH_MAX_TOKENS": "99999"})["max_tokens"] == 8192
    assert _run({"BANDI_LOCAL_LLM_MODEL": "qwen3:8b", "BANDI_PATCH_MAX_TOKENS": "10"})["max_tokens"] == 1024
    assert _run({"BANDI_LOCAL_LLM_MODEL": "qwen3:8b", "BANDI_PATCH_MAX_TOKENS": "4096"})["max_tokens"] == 4096

    # 3) 用户显式 BANDI_LOCAL_LLM_REASONING_EFFORT -> 完全尊重，不覆盖为 none
    kw_env = _run({"BANDI_LOCAL_LLM_MODEL": "qwen3:8b", "BANDI_LOCAL_LLM_REASONING_EFFORT": "low"})
    assert kw_env["env"]["BANDI_LOCAL_LLM_REASONING_EFFORT"] == "low"

    # 4) 端点配置显式 reasoning_effort -> 完全尊重
    eps = json.dumps(
        {"local-qwen3": {"base_url": "http://127.0.0.1:11434/v1", "model": "qwen3:8b", "reasoning_effort": "high"}}
    )
    kw_ep = _run({"BANDI_LOCAL_LLM_ENDPOINTS_JSON": eps})
    assert "BANDI_LOCAL_LLM_REASONING_EFFORT" not in kw_ep["env"]

    # 5) 非 qwen3 模型不注入 reasoning_effort
    kw_other = _run({"BANDI_LOCAL_LLM_MODEL": "llama3.1:8b"})
    assert "BANDI_LOCAL_LLM_REASONING_EFFORT" not in kw_other["env"]


# ---------------------------------------------------------------- D-016


def test_d016_async_failed_patch_run_persists_immutable_ac_run_and_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data_async_patch"
    eid = _seed_engagement(data_dir, eid="eng-async-patch", data_level="L3")
    ws = _make_ws(tmp_path, "ws_async_patch")
    monkeypatch.setattr(
        dispatch_bridge,
        "resolve_fde_dispatch",
        lambda *a, **kw: {
            "effective_data_level": "L3",
            "executor": "worker:local-qwen3",
            "selected_agent": {"agent_id": "ag-local-qwen", "model_family": "qwen3"},
            "model_family": "qwen3",
        },
    )
    monkeypatch.setattr(
        local_executor,
        "run_local_readonly_tool_loop",
        lambda _p, **_kw: {"success": True, "text": "not valid json at all", "tool_trace": []},
    )
    rt = worker_runtime.WorkerRuntime(data_dir, max_workers=1)
    try:
        job = rt.start_ac_job(
            eid,
            ac_id="AC-1",
            mode="local_patch_proposal",
            workspace=ws,
            instruction="fix",
            auto_ai_review=False,
            max_repair_rounds=1,
            actor="builder@corp.local",
            env={"BANDI_LOCAL_LLM_MODEL": "qwen3:8b"},
        )
        run_id = job["run_id"]
        final_job = rt.wait_for_job(eid, run_id, timeout_s=20.0)
        assert final_job["status"] == "failed"
        assert final_job["error_code"] == "invalid_patch_format"

        rec = ac_worker.get_ac_run(data_dir, eid, run_id)
        assert rec["status"] == "failed"
        pm = rec["patch_proposal"]
        assert pm["passed"] is False
        assert pm["error_code"] == "invalid_patch_format"
        assert pm["changed_files"] == []
        assert pm["tier0_report"]["passed"] is False
        assert pm["tier0_report"]["blockers"]
        assert len(pm["attempt_history"]) == 2
        assert pm["tdrl_attempts"] == len(pm["attempt_history"]) == 2
        assert pm["tdrl_stopped_reason"] == "retry_invalid_patch_format"
        # 空 diff 产物可被 get_ac_run_patch 验真读取（前端 HITL 按钮可达）
        patch_view = ac_worker.get_ac_run_patch(data_dir, eid, run_id)
        assert patch_view["unified_diff"] == ""
        assert len(patch_view["patch_sha256"]) == 64

        idx_file = data_dir / "fde" / "engagements" / eid / "ac-runs" / "index.jsonl"
        idx_rows = [json.loads(ln) for ln in idx_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert any(row.get("run_id") == run_id for row in idx_rows)
    finally:
        rt.shutdown(wait=True)

    # 阴性对照：非 local_patch_proposal 模式与已存在 ac_run 均不得落盘/覆盖
    assert (
        ac_worker.persist_failed_patch_run(
            data_dir, eid, "acrun_other", SimpleNamespace(mode="local_readonly_loop"), worker_spi.WorkerSpiError("invalid", "x")
        )
        is None
    )
    sha_before = rec["execution_sha256"]
    assert (
        ac_worker.persist_failed_patch_run(data_dir, eid, run_id, SimpleNamespace(mode="local_patch_proposal"), worker_spi.WorkerSpiError("invalid", "overwrite"))
        is None
    )
    assert ac_worker.get_ac_run(data_dir, eid, run_id)["execution_sha256"] == sha_before


# ---------------------------------------------------------------- D-003 / D-005


def test_d003_doctor_human_output_status_and_non_pass_details(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    report = {
        "ok": False,
        "engine": "test-engine",
        "checks": [
            {"name": "data_dir_rw", "status": "fail", "detail": "无法写入", "remediation": "chmod 700 data"},
            {"name": "binary_self_check", "status": "warn", "detail": "回退纯 Python", "remediation": "编译 rust"},
            {"name": "airgap_proxy_egress", "status": "pass", "detail": "无代理", "remediation": ""},
        ],
    }
    rt = {
        "os": {"platform": "testos", "machine": "x64"},
        "container_runtime": {"runtime_kind": "docker_desktop"},
        "hints": ["hint-a"],
    }
    monkeypatch.setattr(edge_bridge, "run_edge_doctor", lambda **_kw: dict(report))
    monkeypatch.setattr(runtime_probe, "build_cross_platform_runtime_report", lambda *_a, **_kw: dict(rt))
    args = argparse.Namespace(json=False, airgap=False, data_dir=str(tmp_path), no_probe_llm=True)
    rc = bandi_cli._cmd_doctor(args)
    out = capsys.readouterr().out
    assert rc == 2
    assert "status=FAIL" in out and "status=None" not in out
    assert "[FAIL] data_dir_rw: 无法写入 -> chmod 700 data" in out
    assert "[WARN] binary_self_check: 回退纯 Python -> 编译 rust" in out
    assert "airgap_proxy_egress" not in out

    report["ok"] = True
    monkeypatch.setattr(edge_bridge, "run_edge_doctor", lambda **_kw: dict(report))
    rc2 = bandi_cli._cmd_doctor(args)
    out2 = capsys.readouterr().out
    assert rc2 == 0 and "status=PASS" in out2 and "status=None" not in out2


def test_d005_up_pythonunbuffered_and_server_entry_flush(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured_env: list[dict[str, str]] = []

    def _fake_call(cmd: list[str], env: dict[str, str] | None = None) -> int:
        captured_env.append(dict(env or {}))
        return 0

    monkeypatch.setattr(bandi_cli.subprocess, "call", _fake_call)
    monkeypatch.delenv("PYTHONUNBUFFERED", raising=False)
    args = argparse.Namespace(
        profile="solo",
        data_dir=str(tmp_path / "data_up"),
        host="127.0.0.1",
        port=18123,
        allow_degraded=True,
        json=False,
        no_open=True,
        portal_only=False,
        dry_run=False,
    )
    assert bandi_cli._cmd_up(args) == 0
    assert captured_env[-1].get("PYTHONUNBUFFERED") == "1"

    # 用户已显式设置则尊重原值
    monkeypatch.setenv("PYTHONUNBUFFERED", "0")
    assert bandi_cli._cmd_up(args) == 0
    assert captured_env[-1].get("PYTHONUNBUFFERED") == "0"

    # server_entry 启动地址与 ?bootstrap= 链接打印必须 flush=True
    printed: list[tuple[str, dict[str, Any]]] = []
    orig_print = builtins.print

    def _spy_print(*a: Any, **kw: Any) -> None:
        msg = " ".join(str(x) for x in a)
        printed.append((msg, dict(kw)))
        orig_print(*a, **kw)

    monkeypatch.setattr(builtins, "print", _spy_print)
    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda *_a, **_kw: None)
    callbacks: list[Any] = []
    rc_srv = server_entry.main(
        [
            "--port",
            "18124",
            "--host",
            "127.0.0.1",
            "--data-dir",
            str(tmp_path / "data_srv"),
            "--no-open",
        ],
        prog="server-entry-test",
        webbrowser_mod=SimpleNamespace(open=lambda *_a, **_kw: True),
        atexit_mod=SimpleNamespace(register=callbacks.append),
    )
    for cb in callbacks:
        cb()
    assert rc_srv == 0
    started = [kw for msg, kw in printed if "已启动" in msg]
    boot = [kw for msg, kw in printed if "?bootstrap=" in msg]
    assert started and all(kw.get("flush") is True for kw in started)
    assert boot and all(kw.get("flush") is True for kw in boot)


# ---------------------------------------------------------------- D-009


def test_d009_monorepo_subdir_added_to_sys_path_without_changing_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "monorepo"
    (ws / "backend" / "app").mkdir(parents=True)
    (ws / "backend" / "tests").mkdir(parents=True)
    (ws / "backend" / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    (ws / "backend" / "app" / "__init__.py").write_text("VALUE = 42\n", encoding="utf-8")
    (ws / "backend" / "tests" / "test_ok.py").write_text(
        "import unittest\nfrom app import VALUE\n\n"
        "class T(unittest.TestCase):\n"
        "    def test_value(self):\n"
        "        self.assertEqual(VALUE, 42)\n",
        encoding="utf-8",
    )
    (ws / "backend" / "tests" / "test_pytest_ok.py").write_text(
        "from app import VALUE\n\ndef test_value():\n    assert VALUE == 42\n",
        encoding="utf-8",
    )

    cmd_ut, env_ut, _ = patch_docker_runner.build_runner_command_and_env(
        "unittest", ["backend/tests/test_ok.py"], workspace_root=ws
    )
    assert "sys.path.append('/workspace/backend')" in cmd_ut[3]
    local_boot = cmd_ut[3].replace("'/workspace/backend'", repr(str(ws / "backend"))).replace(
        "'/workspace'", repr(str(ws))
    )
    res_ok = subprocess.run(
        [sys.executable, "-I", "-c", local_boot, "backend/tests/test_ok.py"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr
    assert patch_docker_runner.parse_tests_executed_count("unittest", res_ok.stdout + res_ok.stderr) == 1

    cmd_pt, env_pt, _ = patch_docker_runner.build_runner_command_and_env(
        "pytest", ["backend/tests/test_pytest_ok.py"], workspace_root=ws
    )
    assert "sys.path.append('/workspace/backend')" in cmd_pt[3]
    local_boot_pt = cmd_pt[3].replace("'/workspace/backend'", repr(str(ws / "backend"))).replace(
        "'/workspace'", repr(str(ws))
    )
    res_pt = subprocess.run(
        [sys.executable, "-I", "-c", local_boot_pt, "backend/tests/test_pytest_ok.py"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res_pt.returncode == 0, res_pt.stdout + res_pt.stderr
    assert patch_docker_runner.parse_tests_executed_count("pytest", res_pt.stdout + res_pt.stderr) == 1

    # 阴性对照：旧 2 参调用不加入子目录 -> 真实导入失败；非 monorepo 形态也不加入
    cmd_old, _, _ = patch_docker_runner.build_runner_command_and_env("unittest", ["backend/tests/test_ok.py"])
    assert "/workspace/backend" not in cmd_old[3]
    old_boot = cmd_old[3].replace("'/workspace'", repr(str(ws)))
    res_fail = subprocess.run(
        [sys.executable, "-I", "-c", old_boot, "backend/tests/test_ok.py"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res_fail.returncode != 0
    assert "app" in (res_fail.stdout + res_fail.stderr)

    other_ws = tmp_path / "plain_ws"
    (other_ws / "backend" / "tests").mkdir(parents=True)
    cmd_plain, _, _ = patch_docker_runner.build_runner_command_and_env(
        "unittest", ["backend/tests/test_ok.py"], workspace_root=other_ws
    )
    assert "/workspace/backend" not in cmd_plain[3]

    # 隔离参数仍保持只读、无网络、非 root、全降权
    for runner in ("unittest", "pytest"):
        captured_cmd: list[str] = []

        class _PopenCapture:
            def __init__(self, cmd: Any, **_kw: Any) -> None:
                captured_cmd.extend([str(x) for x in cmd])
                self.returncode = 0

            def communicate(self, timeout: float | None = None) -> tuple[bytes, bytes]:
                return (b"Ran 1 tests in 0.001s\nOK\n1 passed in 0.01s\n", b"")

            def wait(self, timeout: float | None = None) -> int:
                return 0

            def kill(self) -> None:
                return None

        monkeypatch.setattr(
            runtime_probe,
            "discover_docker_runtime",
            lambda _env=None: {
                "available": True,
                "binary": "docker",
                "docker_bin": "docker",
                "runtime_kind": "docker_desktop",
                "search_path": "",
            },
        )
        monkeypatch.setattr(patch_docker_runner.subprocess, "Popen", _PopenCapture)
        patch_docker_runner.verify_patch_tier1_docker(
            ws,
            runner=runner,
            test_targets=["backend/tests/test_ok.py"],
            env={"BANDI_PATCH_DOCKER_VERIFIER": "1"},
        )
        joined = " ".join(captured_cmd)
        assert "--network=none" in joined
        assert "--read-only" in joined
        assert "--user 65534:65534" in joined
        assert "--cap-drop=ALL" in joined
        assert f"sys.path.append('/workspace/backend')" in joined


# ---------------------------------------------------------------- D-031


def test_d031_crlf_worktree_pack_applies_to_lf_git_worktree_and_rejects_non_eol_drift(
    tmp_path: Path,
) -> None:
    """CRLF 工作树生成包 -> LF Git worktree 纯行尾适配落地；改动 1 字节真实内容仍 base_drift 并回滚。"""
    if not shutil.which("git"):
        pytest.skip("git not available")

    base_lf = b"def allow(user):\n    return user == 'root'\n"
    repo = tmp_path / "repo_lf_gateway"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "privacy_gateway.py").write_bytes(base_lf)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "core.autocrlf", "false"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@corp.local"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init-lf"], cwd=str(repo), check=True, capture_output=True)

    data_dir = tmp_path / "data_d031"
    eid = _seed_engagement(data_dir, eid="eng-d031")

    def _make_pack(name: str, crlf_base: bytes, search: str, replace: str) -> Path:
        ws = tmp_path / f"ws_{name}"
        (ws / "src").mkdir(parents=True)
        (ws / "src" / "privacy_gateway.py").write_bytes(crlf_base)
        run_res = ac_worker.dispatch_ac_run(
            data_dir,
            eid,
            ac_id="AC-1",
            mode="local_patch_proposal",
            workspace=ws,
            patch_edits=[{"path": "src/privacy_gateway.py", "search": search, "replace": replace}],
            actor="builder@corp.local",
        )
        rid = run_res["ac_run"]["run_id"]
        assert run_res["ac_run"]["status"] == "completed"
        ac_worker.review_ac_run(
            data_dir,
            eid,
            rid,
            decision="approved",
            review_note="Approved for D-031 CRLF/LF apply",
            reviewer_actor="reviewer@corp.local",
        )
        pack_zip = tmp_path / f"{name}-pack.zip"
        patch_handoff_pack.build_patch_handoff_pack(data_dir, eid, rid, out_zip=pack_zip)
        return pack_zip

    # 阳性对照：CRLF 工作树生成包（diff 正文与 base/after 哈希均为 CRLF）-> LF worktree 纯行尾适配成功
    pack_ok = _make_pack(
        "crlf_ok",
        base_lf.replace(b"\n", b"\r\n"),
        "return user == 'root'",
        "return user in ('root', 'admin')",
    )
    with zipfile.ZipFile(pack_ok, "r") as zf:
        assert b"\r\n" in zf.read("patch.diff")
    wt_ok = tmp_path / "wt_d031_ok"
    res = patch_git_apply.apply_patch_handoff_pack_to_git(
        pack_ok, repo, git_branch="bandi/d031-eol-ok", worktree_dir=wt_ok
    )
    assert res["ok"] is True
    assert res["eol_adapted_files"] == {"src/privacy_gateway.py": "lf"}
    expected_after_lf = base_lf.replace(b"user == 'root'", b"user in ('root', 'admin')")
    applied_bytes = (wt_ok / "src" / "privacy_gateway.py").read_bytes()
    assert applied_bytes == expected_after_lf
    assert b"\r\n" not in applied_bytes
    assert (repo / "src" / "privacy_gateway.py").read_bytes() == base_lf

    # 阴性对照：仅改 1 个非行尾字节（root -> roQt），纯行尾切换后仍不等于 exp_base，必须 base_drift 并回滚
    tampered_lf = base_lf.replace(b"'root'", b"'roQt'")
    pack_bad = _make_pack(
        "crlf_tampered",
        tampered_lf.replace(b"\n", b"\r\n"),
        "return user == 'roQt'",
        "return user in ('root', 'admin')",
    )
    wt_bad = tmp_path / "wt_d031_bad"
    with pytest.raises(patch_git_apply.PatchGitApplyError) as exc_drift:
        patch_git_apply.apply_patch_handoff_pack_to_git(
            pack_bad, repo, git_branch="bandi/d031-eol-bad", worktree_dir=wt_bad
        )
    assert exc_drift.value.code == "base_drift"
    assert not wt_bad.exists()
    br_chk = subprocess.run(
        ["git", "show-ref", "--verify", "--quiet", "refs/heads/bandi/d031-eol-bad"],
        cwd=str(repo),
        capture_output=True,
    )
    assert br_chk.returncode != 0
    assert (repo / "src" / "privacy_gateway.py").read_bytes() == base_lf
