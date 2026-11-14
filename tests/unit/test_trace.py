"""M3 trace（S4）测试：traceparent、JSONL、fail-open。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import trace  # noqa: E402


def test_traceparent_roundtrip() -> None:
    parent = trace.new_traceparent()
    parsed = trace.parse_traceparent(parent)
    child = trace.child_traceparent(parent)
    child_parsed = trace.parse_traceparent(child)
    assert child_parsed["trace_id"] == parsed["trace_id"]
    assert child_parsed["parent_span_id"] != parsed["parent_span_id"]
    assert trace.trace_env(parent)["TRACEPARENT"] == parent
    with pytest.raises(trace.TraceError):
        trace.parse_traceparent("bad")
    with pytest.raises(trace.TraceError):
        trace.parse_traceparent("00-" + "0" * 32 + "-" + "1" * 16 + "-01")


def test_jsonl_span_and_read(tmp_path: Path) -> None:
    writer = trace.TraceWriter(tmp_path)
    parent = trace.new_traceparent()
    assert writer.span("task_1", parent, "job.queued", status="ok",
                       attributes={"executor": "worker"}) is True
    rows = writer.read("task_1")
    assert len(rows) == 1
    assert rows[0]["name"] == "job.queued"
    assert rows[0]["attributes"]["executor"] == "worker"
    line = (tmp_path / "trace" / "task_1.jsonl").read_text(encoding="utf-8").strip()
    assert json.loads(line)["trace_id"] == trace.parse_traceparent(parent)["trace_id"]


def test_trace_fail_open(tmp_path: Path) -> None:
    writer = trace.TraceWriter(tmp_path / "not-a-dir")
    (tmp_path / "not-a-dir").write_text("file", encoding="utf-8")
    assert writer.span("task_1", trace.new_traceparent(), "x") is False
    assert writer.read("task_1") == []
