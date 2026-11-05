"""用量与打回率用例（T6b-1 · metrics 模块 + CLI）。

覆盖判据 §2.3 点名的十条 + 若干补充（边界 / 阴性对照）：

1. `parse_usage` 合法 5 键 ⇒ 原样；缺 `cacheWrite` ⇒ 结果无该键（**不补 0**）。
2. 浮点值 ⇒ `ValueError`；负数 ⇒ `ValueError`；`True` ⇒ `ValueError`（bool 不是 int）。
3. 未知键 ⇒ 被忽略且 `ignored_keys` 里报出来。
4. `record_usage` 两次 ⇒ `usage.jsonl` 两行、每行可 json 解析、`cost_micro_usd` 为 null。
5. `usage_totals`：两 run 的 input 求和正确；只出现过的键才在结果里。
6. `rejection_rate`：0 条 ⇒ `rate=None`；1 批（1 approved + 1 denied）⇒ `rate=0.5`；
   `"reject"` / `"rejected"` 也计 denied。
7. 混合无关 kind 的行（event/answer）⇒ 不计入分母。
8. `metrics_snapshot` 形状正确（含 note）。
9. CLI `metrics --dir 临时目录` ⇒ 单行合法 JSON、exit 0。
10. 坏 JSONL（一行不是 JSON）⇒ 抛错 / exit 2（**不许静默跳过**）。

**阴性对照**（判据 §4.2 的精神）：删一个必填字段 / 塞一个非法值 ⇒ 必须变红，
不许「静默降级成别的口径」。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from v2.governance.metrics import (
    USAGE_KEYS,
    metrics_snapshot,
    parse_usage,
    read_jsonl_rows,
    record_usage,
    rejection_rate,
    usage_totals,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI = REPO_ROOT / "scripts" / "governance.py"

FULL_USAGE = {
    "input": 2538,
    "output": 2,
    "cacheRead": 17920,
    "cacheWrite": 0,
    "total": 20460,
}


def read_usage_lines(base: Path) -> list[dict]:
    """读 `usage.jsonl` 的每一行（解析成 dict）。"""
    path = base / "usage.jsonl"
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


# ─── 1. parse_usage：合法 5 键原样 / 缺键不补 0 ──────────────────────────


def test_parse_usage_keeps_all_five_keys_as_is() -> None:
    """**判据 1 前半**：合法 5 键 ⇒ 原样返回（不多不少）。"""
    assert parse_usage(dict(FULL_USAGE)) == dict(FULL_USAGE)


def test_parse_usage_missing_key_is_not_filled_with_zero() -> None:
    """**判据 1 后半**：缺 `cacheWrite` ⇒ 结果里**没有**这个键（不补 0）。"""
    raw = {"input": 10, "output": 2, "cacheRead": 0, "total": 12}
    parsed = parse_usage(raw)
    assert "cacheWrite" not in parsed
    assert parsed["input"] == 10
    assert parsed["total"] == 12


def test_parse_usage_empty_mapping_gives_empty_result() -> None:
    """空 usage ⇒ 空结果（**不补 0**，一个键都不给）。"""
    assert parse_usage({}) == {}


def test_parse_usage_rejects_non_mapping() -> None:
    """usage 不是映射 ⇒ `TypeError`（不是别的异常）。"""
    with pytest.raises(TypeError):
        parse_usage([1, 2, 3])  # type: ignore[arg-type]


# ─── 2. 浮点 / 负数 / bool ⇒ ValueError ───────────────────────────────────


@pytest.mark.parametrize(
    "bad",
    [1.5, 0.0, -0.5, float("nan")],
    ids=["float", "float-zero", "neg-float", "nan"],
)
def test_parse_usage_rejects_float_values(bad: float) -> None:
    """**判据 2 前半**：浮点 token 数 ⇒ `ValueError`（半截 token 不存在）。"""
    with pytest.raises(ValueError):
        parse_usage({"input": bad})


def test_parse_usage_rejects_negative_value() -> None:
    """**判据 2 中段**：负数 ⇒ `ValueError`。"""
    with pytest.raises(ValueError):
        parse_usage({"input": -1})


def test_parse_usage_rejects_bool_value() -> None:
    """**判据 2 后半**：`True` ⇒ `ValueError`（bool 是 int 的子类，但不是计数）。"""
    with pytest.raises(ValueError):
        parse_usage({"input": True})


def test_parse_usage_rejects_string_value() -> None:
    """非数字（字符串）⇒ `ValueError`。"""
    with pytest.raises(ValueError):
        parse_usage({"input": "10"})


def test_parse_usage_raises_before_returning_anything() -> None:
    """**阴性对照**：一个键坏 ⇒ 整个解析失败（不许部分成功、悄悄漏掉坏键）。"""
    with pytest.raises(ValueError):
        parse_usage({"input": 10, "output": "x"})


# ─── 3. 未知键：忽略但要报出来 ───────────────────────────────────────────


def test_unknown_key_is_ignored_and_reported() -> None:
    """**判据 3**：未知键被忽略，且在 `ignored_keys` 里报出来。"""
    parsed = parse_usage({"input": 10, "total": 12, "cost": 3, "latencyMs": 40})
    assert parsed["input"] == 10
    assert parsed["total"] == 12
    assert "cost" not in parsed
    assert "latencyMs" not in parsed
    assert parsed["ignored_keys"] == ["cost", "latencyMs"]


def test_unknown_key_absent_means_no_ignored_keys_key() -> None:
    """没有未知键 ⇒ **不加** `ignored_keys`（合法输入下 parse_usage 就是原样）。"""
    assert "ignored_keys" not in parse_usage({"input": 1})


# ─── 4. record_usage：追加两行 / cost 为 null ────────────────────────────


def test_record_usage_appends_two_lines(tmp_path: Path) -> None:
    """**判据 4 前半**：两次 `record_usage` ⇒ `usage.jsonl` 两行，每行可解析。"""
    base = tmp_path / "gov"
    record_usage(base, "run-a", {"input": 10, "output": 2, "total": 12}, "2026-11-05T10:00:00Z")
    record_usage(base, "run-b", {"input": 5, "total": 5}, "2026-11-05T10:05:00Z")

    lines = read_usage_lines(base)
    assert len(lines) == 2
    assert lines[0]["run_id"] == "run-a"
    assert lines[1]["run_id"] == "run-b"


def test_record_usage_writes_null_cost_and_absent_pricing(tmp_path: Path) -> None:
    """**判据 4 后半**：`cost_micro_usd` 为 null、`pricing` 为 `"absent"`（不造假数）。"""
    base = tmp_path / "gov"
    record_usage(base, "run-a", {"input": 10}, "2026-11-05T10:00:00Z")
    line = read_usage_lines(base)[0]
    assert line["cost_micro_usd"] is None
    assert line["pricing"] == "absent"


def test_record_usage_does_not_fill_missing_usage_keys(tmp_path: Path) -> None:
    """落盘的 `usage` 只含报上来的键（缺键不补 0）。"""
    base = tmp_path / "gov"
    record_usage(base, "run-a", {"input": 10, "total": 10}, "2026-11-05T10:00:00Z")
    usage = read_usage_lines(base)[0]["usage"]
    assert usage == {"input": 10, "total": 10}
    assert "cacheWrite" not in usage


def test_record_usage_rejects_bad_run_id(tmp_path: Path) -> None:
    """**阴性对照**：`run_id` 空 ⇒ `ValueError`（不许写一条没主的账）。"""
    with pytest.raises(ValueError):
        record_usage(tmp_path / "gov", "  ", {"input": 1}, "2026-11-05T10:00:00Z")


def test_record_usage_rejects_bad_at(tmp_path: Path) -> None:
    """**阴性对照**：`at` 空 ⇒ `ValueError`（没时间戳的账没有位置）。"""
    with pytest.raises(ValueError):
        record_usage(tmp_path / "gov", "run-a", {"input": 1}, "")


def test_record_usage_rejects_invalid_usage(tmp_path: Path) -> None:
    """**阴性对照**：usage 不合法 ⇒ `ValueError`，且**不落盘**（不许记半条账）。"""
    base = tmp_path / "gov"
    with pytest.raises(ValueError):
        record_usage(base, "run-a", {"input": 1.5}, "2026-11-05T10:00:00Z")
    assert not (base / "usage.jsonl").exists()


# ─── 5. usage_totals：逐键求和 / 只含出现过的键 ──────────────────────────


def test_usage_totals_sums_across_runs(tmp_path: Path) -> None:
    """**判据 5 前半**：两个 run 的 `input` 求和正确。"""
    base = tmp_path / "gov"
    record_usage(base, "run-a", {"input": 10, "output": 2, "total": 12}, "2026-11-05T10:00:00Z")
    record_usage(base, "run-b", {"input": 5, "output": 1, "total": 6}, "2026-11-05T10:05:00Z")

    totals = usage_totals(base)
    assert totals["input"] == 15
    assert totals["output"] == 3
    assert totals["total"] == 18


def test_usage_totals_only_contains_appeared_keys(tmp_path: Path) -> None:
    """**判据 5 后半**：只出现过的键才在结果里（没报过 ⇒ 不补 0）。"""
    base = tmp_path / "gov"
    record_usage(base, "run-a", {"input": 10}, "2026-11-05T10:00:00Z")
    totals = usage_totals(base)
    assert totals == {"input": 10}
    assert "output" not in totals
    assert "total" not in totals


def test_usage_totals_empty_when_no_records(tmp_path: Path) -> None:
    """一条记录都没有 ⇒ `{}`（不是全 0）。"""
    assert usage_totals(tmp_path / "gov") == {}


def test_usage_totals_ignores_unknown_keys_in_records(tmp_path: Path) -> None:
    """记录里混进未知键 ⇒ 忽略（不参与求和）。"""
    base = tmp_path / "gov"
    base.mkdir(parents=True, exist_ok=True)
    (base / "usage.jsonl").write_text(
        json.dumps({"run_id": "run-a", "at": "t", "usage": {"input": 4, "cost": 99}}) + "\n",
        encoding="utf-8",
    )
    totals = usage_totals(base)
    assert totals == {"input": 4}


# ─── 6/7. rejection_rate：只算 decided / 词表 / 无关 kind 不进分母 ──────────


def test_rejection_rate_zero_rows_is_none() -> None:
    """**判据 6 前半**：0 条 ⇒ `rate=None`（没有样本 ≠ 一次都没被打回）。"""
    result = rejection_rate([])
    assert result == {"approved": 0, "denied": 0, "total": 0, "rate": None}


def test_rejection_rate_one_approved_one_denied_is_half() -> None:
    """**判据 6 中段**：1 批（1 approved + 1 denied）⇒ `rate=0.5`。"""
    rows = [
        {"kind": "decided", "card": 1, "title": "删数据？", "choice": "approve", "at": "t1"},
        {"kind": "decided", "card": 2, "title": "删库？", "choice": "deny", "at": "t2"},
    ]
    result = rejection_rate(rows)
    assert result["approved"] == 1
    assert result["denied"] == 1
    assert result["total"] == 2
    assert result["rate"] == 0.5


@pytest.mark.parametrize("choice", ["deny", "denied", "reject", "rejected"])
def test_rejection_rate_counts_all_deny_vocabulary(choice: str) -> None:
    """**判据 6 后半**：`"reject"` / `"rejected"` 也计 denied。"""
    result = rejection_rate([{"kind": "decided", "choice": choice}])
    assert result["denied"] == 1
    assert result["approved"] == 0
    assert result["rate"] == 1.0


@pytest.mark.parametrize("choice", ["approve", "approved"])
def test_rejection_rate_counts_all_approve_vocabulary(choice: str) -> None:
    """放行词表同样两说。"""
    result = rejection_rate([{"kind": "decided", "choice": choice}])
    assert result["approved"] == 1
    assert result["denied"] == 0
    assert result["rate"] == 0.0


def test_rejection_rate_ignores_other_kinds() -> None:
    """**判据 7**：`event` / `answer` 行不进分母（它们不是「决定」）。"""
    rows = [
        {"kind": "event", "at": "t0", "payload": {"action": "删数据"}},
        {"kind": "answer", "card": 1, "title": "删数据？", "options": ["删", "不删"],
         "choice": 1, "text": None, "about": "x", "by": "老大", "at": "t1"},
        {"kind": "decided", "card": 1, "title": "删数据？", "choice": "approve", "at": "t2"},
    ]
    result = rejection_rate(rows)
    assert result["total"] == 1
    assert result["approved"] == 1
    assert result["rate"] == 0.0


def test_rejection_rate_ignores_unknown_choice_values() -> None:
    """不认识的 `choice`（还没决定 / 别的词）⇒ 既不进分子也不进分母。"""
    rows = [
        {"kind": "decided", "choice": None},
        {"kind": "decided", "choice": "随便说点什么"},
        {"kind": "decided", "choice": "approve"},
    ]
    result = rejection_rate(rows)
    assert result["total"] == 1
    assert result["approved"] == 1
    assert result["denied"] == 0


def test_rejection_rate_all_denied_is_one() -> None:
    """全被打回 ⇒ `rate == 1.0`。"""
    rows = [
        {"kind": "decided", "choice": "deny"},
        {"kind": "decided", "choice": "reject"},
    ]
    assert rejection_rate(rows)["rate"] == 1.0


# ─── 8. metrics_snapshot 形状 ────────────────────────────────────────────


def test_metrics_snapshot_shape(tmp_path: Path) -> None:
    """**判据 8**：快照含 5 个键，`note` 明写「没有价格快照」。"""
    base = tmp_path / "gov"
    record_usage(base, "run-a", {"input": 10, "total": 12}, "2026-11-05T10:00:00Z")
    rows = [{"kind": "decided", "choice": "deny"}]

    snapshot = metrics_snapshot(base, rows=rows)
    assert set(snapshot) == {
        "usage_totals",
        "usage_records",
        "rejection_rate",
        "cost_micro_usd",
        "note",
    }
    assert snapshot["usage_totals"] == {"input": 10, "total": 12}
    assert snapshot["usage_records"] == 1
    assert snapshot["rejection_rate"]["rate"] == 1.0
    assert snapshot["cost_micro_usd"] is None
    assert snapshot["note"] == "price snapshot absent (stub)"


def test_metrics_snapshot_default_rows_is_empty(tmp_path: Path) -> None:
    """不给 rows ⇒ 打回率全 0、`rate=None`。"""
    snapshot = metrics_snapshot(tmp_path / "gov")
    assert snapshot["usage_records"] == 0
    assert snapshot["usage_totals"] == {}
    assert snapshot["rejection_rate"] == {
        "approved": 0,
        "denied": 0,
        "total": 0,
        "rate": None,
    }


# ─── 10. 坏 JSONL：不许静默跳过 ──────────────────────────────────────────


def test_bad_jsonl_line_raises_instead_of_skipping(tmp_path: Path) -> None:
    """**判据 10 前半**：坏行 ⇒ 抛 `ValueError`（点名文件与行号），**不许静默跳过**。"""
    base = tmp_path / "gov"
    base.mkdir(parents=True, exist_ok=True)
    (base / "usage.jsonl").write_text(
        '{"run_id": "run-a", "at": "t", "usage": {"input": 1}}\n'
        "{ 这不是 JSON\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError) as exc:
        usage_totals(base)
    assert "usage.jsonl" in str(exc.value)


def test_read_jsonl_rows_missing_file_is_empty(tmp_path: Path) -> None:
    """文件不存在 ⇒ `[]`（还没发生过，不是错）。"""
    assert read_jsonl_rows(tmp_path / "nope.jsonl") == []


# ─── 9. CLI ───────────────────────────────────────────────────────────────


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    """跑 CLI（用当前解释器，仓根当 cwd）。"""
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def test_cli_metrics_prints_one_line_json(tmp_path: Path) -> None:
    """**判据 9**：CLI `metrics --dir 临时目录` ⇒ 单行合法 JSON、exit 0。"""
    base = tmp_path / "gov"
    record_usage(base, "run-a", {"input": 10, "total": 12}, "2026-11-05T10:00:00Z")

    proc = _run_cli("--dir", str(base), "metrics")
    assert proc.returncode == 0, proc.stderr
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    assert len(lines) == 1, f"metrics 应只输出一行，实际 {len(lines)} 行"
    payload = json.loads(lines[0])
    assert payload["usage_totals"] == {"input": 10, "total": 12}
    assert payload["usage_records"] == 1
    assert payload["cost_micro_usd"] is None


def test_cli_metrics_with_context_file_computes_rejection_rate(tmp_path: Path) -> None:
    """`--context-file` 给了 ⇒ 按它算打回率。"""
    base = tmp_path / "gov"
    context = tmp_path / "ctx.jsonl"
    context.write_text(
        json.dumps({"kind": "decided", "choice": "approve"}) + "\n"
        + json.dumps({"kind": "decided", "choice": "deny"}) + "\n"
        + json.dumps({"kind": "event", "at": "t", "payload": {}}) + "\n",
        encoding="utf-8",
    )

    proc = _run_cli("--dir", str(base), "metrics", "--context-file", str(context))
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout.strip())
    assert payload["rejection_rate"]["approved"] == 1
    assert payload["rejection_rate"]["denied"] == 1
    assert payload["rejection_rate"]["rate"] == 0.5


def test_cli_metrics_bad_context_file_exits_2(tmp_path: Path) -> None:
    """**判据 10 后半**：上下文 JSONL 有坏行 ⇒ exit 2（数据坏，不许静默跳过）。"""
    context = tmp_path / "ctx.jsonl"
    context.write_text("{ 这不是 JSON\n", encoding="utf-8")

    proc = _run_cli("--dir", str(tmp_path / "gov"), "metrics", "--context-file", str(context))
    assert proc.returncode == 2, proc.stdout


def test_cli_metrics_bad_usage_file_exits_2(tmp_path: Path) -> None:
    """**阴性对照**：用量账里有坏行 ⇒ exit 2（数据坏，不许静默跳过）。"""
    base = tmp_path / "gov"
    base.mkdir(parents=True, exist_ok=True)
    (base / "usage.jsonl").write_text("{ 这不是 JSON\n", encoding="utf-8")

    proc = _run_cli("--dir", str(base), "metrics")
    assert proc.returncode == 2, proc.stdout


def test_cli_metrics_missing_context_file_exits_1(tmp_path: Path) -> None:
    """上下文文件不存在 ⇒ exit 1（参数错，不是数据坏）。"""
    proc = _run_cli(
        "--dir",
        str(tmp_path / "gov"),
        "metrics",
        "--context-file",
        str(tmp_path / "nope.jsonl"),
    )
    assert proc.returncode == 1, proc.stdout


def test_cli_metrics_on_empty_dir_still_exits_0(tmp_path: Path) -> None:
    """空目录（什么都没记过）⇒ 照样 exit 0 + 一行 JSON（不是错）。"""
    proc = _run_cli("--dir", str(tmp_path / "gov"), "metrics")
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout.strip())
    assert payload["usage_totals"] == {}
    assert payload["usage_records"] == 0


def test_cli_metrics_dir_flag_accepted_after_subcommand(tmp_path: Path) -> None:
    """`--dir` 写在子命令后面也能用（两种位置都要好使）。"""
    proc = _run_cli("metrics", "--dir", str(tmp_path / "gov"))
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout.strip())["usage_records"] == 0


def test_usage_keys_are_the_five_contract_keys() -> None:
    """5 键就是契约点名的 5 个（顺序固定）。"""
    assert USAGE_KEYS == ("input", "output", "cacheRead", "cacheWrite", "total")
