"""S5 eval runner 测试：只读、确定性、冻结 artifact。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.eval import runner  # noqa: E402


def test_freeze_and_pass_deterministic(tmp_path: Path) -> None:
    (tmp_path / "out.txt").write_text("报表：42\n", encoding="utf-8")
    case = runner.freeze_case("c1", "task_1", tmp_path, ["out.txt"])
    one = runner.run_case(case, tmp_path)
    two = runner.run_case(case, tmp_path)
    assert one.verdict == "PASS"
    assert one.as_dict() == two.as_dict()
    assert one.artifact_hash == two.artifact_hash


def test_mutated_workspace_fails_frozen_hash(tmp_path: Path) -> None:
    (tmp_path / "out.txt").write_text("42\n", encoding="utf-8")
    case = runner.freeze_case("c1", "task_1", tmp_path, ["out.txt"])
    (tmp_path / "out.txt").write_text("43\n", encoding="utf-8")
    result = runner.run_case(case, tmp_path)
    assert result.verdict == "FAIL"
    assert any(item["name"] == "artifact_hash" and not item["ok"] for item in result.checks)


def test_contains_and_missing_are_deterministic(tmp_path: Path) -> None:
    (tmp_path / "out.txt").write_text("结论：可上线\n", encoding="utf-8")
    ok = runner.EvalCase("c1", "task_1", (
        runner.Assertion("file_exists", "out.txt"),
        runner.Assertion("file_contains", "out.txt", contains="可上线"),
    ))
    assert runner.run_case(ok, tmp_path).verdict == "PASS"
    missing = runner.EvalCase("c2", "task_1", (runner.Assertion("file_exists", "missing.txt"),))
    assert runner.run_case(missing, tmp_path).verdict == "FAIL"
    traversal = runner.EvalCase("c3", "task_1", (runner.Assertion("file_exists", "../secret"),))
    assert runner.run_case(traversal, tmp_path).verdict == "UNKNOWN"


def test_ledger_append(tmp_path: Path) -> None:
    case = runner.EvalCase("c1", "task_1", (runner.Assertion("file_exists", "x"),))
    (tmp_path / "x").write_text("x", encoding="utf-8")
    result = runner.run_case(case, tmp_path)
    ledger = tmp_path / "eval.jsonl"
    runner.append_result(ledger, result, recorded_at="2026-11-15T00:00:00Z")
    row = json.loads(ledger.read_text(encoding="utf-8").strip())
    assert row["verdict"] == "PASS" and row["recorded_at"].startswith("2026-11-15")
