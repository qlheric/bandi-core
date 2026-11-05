"""治理状态机用例（T6a · 总开关 / 墙钟 / 死人开关）。

**全部用假时钟**（`FakeClock`）⇒ 用例完全可复现，不受机器时间影响。

覆盖判据点名的九条 + 若干补充：

1. 初始无心跳 ⇒ `deadman_ok()` False、`can_start_run()` False（**fail-closed**）。
2. `heartbeat()` 后 ⇒ True；假时钟前移超过 TTL ⇒ 自动 False。
3. `set_switch(OFF)` / `READ_ONLY` ⇒ `can_start_run()` False；事件日志各追加一条。
4. 非法 switch 值 ⇒ `ValueError`。
5. 墙钟累计正确；超限抛 `WallclockExceeded` 且消息含 run_id/used/limit。
6. 负数 / NaN 秒 ⇒ `ValueError`。
7. **重启可读**：写状态 → 新实例 → `switch` / `run_wallclock` 一致。
8. **原子写**：`state.json.tmp` 不残留；JSON 可解析；**替换走 `os.replace`**。
9. CLI：`status` 输出单行合法 JSON 且退出 0；`switch off` 后 `status` 反映 off。

**阴性对照**（判据 §4.2 要求）：状态文件损坏 ⇒ 抛错（**不是**静默重置闸门）。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from v2.governance.state import (
    GovernanceStateError,
    Governor,
    Switch,
    WallclockExceeded,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI = REPO_ROOT / "scripts" / "governance.py"


class FakeClock:
    """假时钟：只被显式推动，永不自走 ⇒ 用例可复现。"""

    def __init__(self, start: float = 1_762_000_000.0) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        """前移 `seconds` 秒并返回新时刻。"""
        self.now += float(seconds)
        return self.now


@pytest.fixture()
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture()
def gov(tmp_path: Path, clock: FakeClock) -> Governor:
    """一个**从未心跳过**的 Governor（初始状态）。"""
    return Governor(tmp_path / "gov", clock=clock)


def read_events(base: Path) -> list[dict]:
    """读事件日志（每行一条 JSON）。"""
    path = base / "events.jsonl"
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


# ─── 1. fail-closed：初始无心跳不许开跑 ───────────────────────────────────


def test_initial_no_heartbeat_is_fail_closed(gov: Governor) -> None:
    """**判据 1**：初始无心跳 ⇒ 死人开关判负 ⇒ 不许开跑。"""
    assert gov.deadman_ok() is False
    assert gov.can_start_run() is False


# ─── 2. 心跳与 TTL ───────────────────────────────────────────────────────


def test_heartbeat_makes_deadman_ok(gov: Governor, clock: FakeClock) -> None:
    """**判据 2 前半**：心跳一次 ⇒ 死人开关转好。"""
    gov.heartbeat()
    assert gov.deadman_ok() is True
    assert gov.can_start_run() is True  # 默认开关是 on


def test_deadman_expires_after_ttl(gov: Governor, clock: FakeClock) -> None:
    """**判据 2 后半**：假时钟前移超过 TTL ⇒ 自动判负。"""
    gov.heartbeat()
    clock.advance(899.0)  # ttl 默认 900 ⇒ 还没到
    assert gov.deadman_ok() is True
    clock.advance(2.0)  # 累计 901 > 900 ⇒ 超时
    assert gov.deadman_ok() is False
    assert gov.can_start_run() is False


def test_heartbeat_at_exactly_ttl_is_still_ok(gov: Governor, clock: FakeClock) -> None:
    """边界：`now - last_heartbeat == ttl` 仍算活（判据口径是 `<=`）。"""
    gov.heartbeat()
    clock.advance(900.0)
    assert gov.deadman_ok() is True


# ─── 3. 三态开关 ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "value",
    [Switch.OFF, Switch.READ_ONLY],
    ids=["off", "read_only"],
)
def test_non_on_switch_blocks_run(gov: Governor, value: Switch) -> None:
    """**判据 3**：`off` / `read_only` ⇒ `can_start_run()` False。"""
    gov.heartbeat()  # 先把死人开关弄好 ⇒ 挡住的只可能是总开关
    assert gov.can_start_run() is True
    gov.set_switch(value, reason="用例")
    assert gov.can_start_run() is False
    assert gov.switch() is value


def test_switch_change_appends_event(gov: Governor) -> None:
    """**判据 3 后半**：每次开关变更都追加一条事件。"""
    gov.set_switch(Switch.OFF, reason="事故停手")
    gov.set_switch(Switch.READ_ONLY, reason="只查不改")
    events = read_events(gov.base_dir)
    kinds = [e["kind"] for e in events]
    assert kinds == ["switch", "switch"]
    assert events[0]["payload"]["to"] == "off"
    assert events[0]["payload"]["reason"] == "事故停手"
    assert events[1]["payload"]["to"] == "read_only"
    assert events[1]["payload"]["from"] == "off"


def test_off_still_allows_set_switch(gov: Governor) -> None:
    """`off` 时 `set_switch` **仍然可用**（治理通道不能被开关自己锁死）。"""
    gov.set_switch(Switch.OFF)
    assert gov.switch() is Switch.OFF
    assert gov.set_switch(Switch.ON) is Switch.ON


def test_read_only_does_not_change_data(gov: Governor) -> None:
    """`read_only` 只读：没有「跑起来」这回事。"""
    gov.set_switch(Switch.READ_ONLY)
    status = gov.status()
    assert status["switch"] == "read_only"
    assert status["can_start_run"] is False
    assert status["runs"] == []


# ─── 4. 非法开关值 ──────────────────────────────────────────────────────


@pytest.mark.parametrize("bad", ["ON", "on!", "", "enable", None, 3])
def test_invalid_switch_value_raises_value_error(gov: Governor, bad: object) -> None:
    """**判据 4**：非法 switch 值 ⇒ `ValueError`（不是别的异常）。"""
    with pytest.raises(ValueError):
        gov.set_switch(bad)  # type: ignore[arg-type]


def test_invalid_switch_value_leaves_state_unchanged(gov: Governor) -> None:
    """非法值**不得**改状态（不能因为写错就把闸门弄坏）。"""
    with pytest.raises(ValueError):
        gov.set_switch("nope")
    assert gov.switch() is Switch.ON


# ─── 5. 墙钟累计与超限 ──────────────────────────────────────────────────


def test_wallclock_accumulates(gov: Governor) -> None:
    """**判据 5 前半**：两次 tick 累加正确。"""
    gov.tick_run("run-a", 10.0)
    assert gov.run_wallclock("run-a") == 10.0
    gov.tick_run("run-a", 2.5)
    assert gov.run_wallclock("run-a") == 12.5
    assert gov.run_wallclock("run-b") == 0.0


def test_wallclock_exceeded_raises_with_details(tmp_path: Path, clock: FakeClock) -> None:
    """**判据 5 后半**：超限抛 `WallclockExceeded`，消息含 run_id / used / limit。"""
    gov = Governor(tmp_path / "gov", clock=clock, wallclock_limit_s=10.0)
    gov.tick_run("run-x", 6.0)
    with pytest.raises(WallclockExceeded) as exc:
        gov.tick_run("run-x", 5.0)
    err = exc.value
    assert err.run_id == "run-x"
    assert err.used == pytest.approx(11.0)
    assert err.limit == pytest.approx(10.0)
    message = str(err)
    assert "run-x" in message
    assert "11" in message
    assert "10" in message


def test_wallclock_exceeded_appends_event(tmp_path: Path, clock: FakeClock) -> None:
    """墙钟超限要留一条事件（事后查得到）。"""
    gov = Governor(tmp_path / "gov", clock=clock, wallclock_limit_s=1.0)
    with pytest.raises(WallclockExceeded):
        gov.tick_run("run-y", 2.0)
    events = read_events(gov.base_dir)
    assert any(e["kind"] == "wallclock_exceeded" for e in events)


def test_wallclock_exceeded_does_not_book_the_run(tmp_path: Path, clock: FakeClock) -> None:
    """超限那一次**不落账**（被拒绝的 tick 不算数）。"""
    gov = Governor(tmp_path / "gov", clock=clock, wallclock_limit_s=10.0)
    gov.tick_run("run-z", 4.0)
    with pytest.raises(WallclockExceeded):
        gov.tick_run("run-z", 8.0)
    assert gov.run_wallclock("run-z") == 4.0


# ─── 6. 负数 / NaN ──────────────────────────────────────────────────────


@pytest.mark.parametrize("bad", [-1.0, -0.001, float("nan"), float("inf")])
def test_bad_seconds_raise_value_error(gov: Governor, bad: float) -> None:
    """**判据 6**：负数 / NaN / Inf ⇒ `ValueError`。"""
    with pytest.raises(ValueError):
        gov.tick_run("run-a", bad)


def test_bad_seconds_do_not_change_wallclock(gov: Governor) -> None:
    """非法秒数**不得**污染累计值。"""
    with pytest.raises(ValueError):
        gov.tick_run("run-a", float("nan"))
    assert gov.run_wallclock("run-a") == 0.0


# ─── 7. 重启可读 ────────────────────────────────────────────────────────


def test_state_survives_restart(tmp_path: Path, clock: FakeClock) -> None:
    """**判据 7**：写状态 → 新实例 ⇒ 开关与累计墙钟一致。"""
    base = tmp_path / "gov"
    first = Governor(base, clock=clock)
    first.set_switch(Switch.READ_ONLY, reason="交接班")
    first.tick_run("run-a", 7.25)

    second = Governor(base, clock=clock)
    assert second.switch() is Switch.READ_ONLY
    assert second.run_wallclock("run-a") == 7.25


def test_heartbeat_survives_restart(tmp_path: Path, clock: FakeClock) -> None:
    """心跳也要能跨进程读回（否则重启就等于「人不在」）。"""
    base = tmp_path / "gov"
    Governor(base, clock=clock).heartbeat()
    clock.advance(10.0)
    assert Governor(base, clock=clock).deadman_ok() is True


# ─── 8. 原子写 ──────────────────────────────────────────────────────────


def test_atomic_write_leaves_no_tmp_file(gov: Governor) -> None:
    """**判据 8**：成功后 `state.json.tmp` 不残留；JSON 可解析。"""
    gov.set_switch(Switch.OFF)
    gov.tick_run("run-a", 1.0)
    tmp = gov.base_dir / "state.json.tmp"
    assert not tmp.exists()
    payload = json.loads((gov.base_dir / "state.json").read_text(encoding="utf-8"))
    assert payload["switch"] == "off"
    assert payload["wallclock"]["run-a"] == 1.0
    assert payload["runs"] == ["run-a"]


def test_atomic_write_uses_replace(tmp_path: Path, clock: FakeClock, monkeypatch) -> None:
    """**原子性的真检验**：写状态必须走「临时文件 + `os.replace`」。

    为什么要有这条：只查「`state.json.tmp` 不残留」**测不出原子性** ——
    直接覆写目标文件同样不留 tmp，但写一半崩掉就会留下半截 JSON。
    真正的判据是：**替换动作是一次 `os.replace`**（同一卷上原子）。
    这里把 `os.replace` 掐掉 ⇒ 落盘必须失败，且**旧状态文件必须完好**。
    """
    base = tmp_path / "gov"
    gov = Governor(base, clock=clock)
    gov.set_switch(Switch.OFF, reason="初始")
    before = (base / "state.json").read_text(encoding="utf-8")

    def boom(*_args, **_kwargs):
        raise OSError("故意让 replace 失败")

    monkeypatch.setattr("v2.governance.state.os.replace", boom)
    with pytest.raises(OSError):
        gov.set_switch(Switch.ON, reason="这该失败")

    # 旧状态必须完好（没被半截内容污染）。
    assert (base / "state.json").read_text(encoding="utf-8") == before
    # 临时文件不许残留。
    assert not (base / "state.json.tmp").exists()


def test_state_file_content_has_required_keys(gov: Governor) -> None:
    """状态文件必须含 `switch` / `heartbeat_at` / `wallclock` / `runs`。"""
    gov.heartbeat()
    payload = json.loads((gov.base_dir / "state.json").read_text(encoding="utf-8"))
    for key in ("switch", "heartbeat_at", "wallclock", "runs"):
        assert key in payload


# ─── 阴性对照：状态文件坏了必须报错，不得静默重置 ──────────────────────────


def test_corrupt_state_file_raises_instead_of_resetting(tmp_path: Path) -> None:
    """**阴性对照**：状态文件损坏 ⇒ 抛 `GovernanceStateError`。

    静默重置等于「把闸门重新打开」——那正是治理模块最不该犯的错。
    """
    base = tmp_path / "gov"
    base.mkdir(parents=True)
    (base / "state.json").write_text("{ 这不是 JSON", encoding="utf-8")
    with pytest.raises(GovernanceStateError):
        Governor(base)


def test_unknown_switch_in_state_file_raises(tmp_path: Path) -> None:
    """**阴性对照**：状态文件里的 switch 值不认识 ⇒ 报错，不猜。"""
    base = tmp_path / "gov"
    base.mkdir(parents=True)
    (base / "state.json").write_text(
        json.dumps({"switch": "banana", "heartbeat_at": None, "wallclock": {}}),
        encoding="utf-8",
    )
    with pytest.raises(GovernanceStateError):
        Governor(base)


# ─── 9. CLI ─────────────────────────────────────────────────────────────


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


def test_cli_status_prints_one_line_json(tmp_path: Path) -> None:
    """**判据 9 前半**：`status` 输出**单行**合法 JSON 且退出 0。"""
    proc = _run_cli("--dir", str(tmp_path / "gov"), "status")
    assert proc.returncode == 0, proc.stderr
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    assert len(lines) == 1, f"status 应只输出一行，实际 {len(lines)} 行"
    payload = json.loads(lines[0])
    assert payload["switch"] == "on"
    assert payload["deadman_ok"] is False


def test_cli_switch_off_then_status_reflects_it(tmp_path: Path) -> None:
    """**判据 9 后半**：`switch off` 后 `status` 反映 off（跨进程 ⇒ 落盘生效）。"""
    proc = _run_cli("--dir", str(tmp_path / "gov"), "switch", "off", "--reason", "演练")
    assert proc.returncode == 0, proc.stderr

    proc2 = _run_cli("--dir", str(tmp_path / "gov"), "status")
    assert proc2.returncode == 0, proc2.stderr
    payload = json.loads(proc2.stdout.strip())
    assert payload["switch"] == "off"
    assert payload["can_start_run"] is False


def test_cli_dir_flag_accepted_after_subcommand(tmp_path: Path) -> None:
    """`--dir` 写在子命令后面也能用（两种位置都要好使）。"""
    proc = _run_cli("status", "--dir", str(tmp_path / "gov"))
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout.strip())["switch"] == "on"


def test_cli_bad_switch_value_exits_1(tmp_path: Path) -> None:
    """参数错 ⇒ 退出码 1。"""
    proc = _run_cli("--dir", str(tmp_path / "gov"), "switch", "banana")
    assert proc.returncode == 1
