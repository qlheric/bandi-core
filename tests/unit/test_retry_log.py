from pathlib import Path

from v2.touch import retry_log


def test_retry_log_summary(tmp_path: Path) -> None:
    retry_log.append_retry(tmp_path, run_id="run_a", reason="tool_error", success=True)
    retry_log.append_retry(tmp_path, run_id="run_b", reason="tool_error", success=False)
    out = retry_log.summarize(tmp_path)
    assert out["retry_attempts"] == 2
    assert out["retry_succeeded"] == 1
    assert out["retry_rate"] == 0.5


def test_retry_log_missing_is_zero(tmp_path: Path) -> None:
    out = retry_log.summarize(tmp_path)
    assert out == {"retry_attempts": 0, "retry_succeeded": 0, "retry_rate": 0.0}
