"""治理状态机：总开关 / 墙钟 / 死人开关（T6a）。

## 这是什么

一个**可注入时钟**的治理状态机，负责三件事：

| 机制 | 语义 | 落点 |
|---|---|---|
| **总开关**（三态） | `on` 可跑 · `read_only` 只读 · `off` 停手 | `state.json.switch` |
| **墙钟上限** | 按 run 累计耗时，超上限就抛 | `state.json.wallclock` |
| **死人开关** | 心跳 TTL 超时 ⇒ 判定「人不在」⇒ 不许开跑 | `state.json.heartbeat_at` |

**fail-closed 是本模块的第一原则**：状态不明（没心跳 / 状态文件坏）一律判「不许跑」，
宁可停手也不误放行。

## 三态的差别

* `on` —— `can_start_run()` 还要求死人开关通过。
* `read_only` —— `can_start_run()` 恒为 `False`（只读，不改数据）；
  **但 `set_switch` 仍然可用**（治理通道不能被开关自己锁死，否则出事了连关都关不掉）。
* `off` —— `can_start_run()` 恒为 `False`；同样 `set_switch` 仍可用。

## 落盘格式

`state.json`（原子写：写临时文件 + `os.replace`）：

```json
{
  "switch": "on",
  "heartbeat_at": 1762000000.0,
  "wallclock": {"run-a": 12.5},
  "runs": ["run-a"]
}
```

* `switch` —— 当前总开关（`on` / `read_only` / `off`）。
* `heartbeat_at` —— 最近一次心跳的时刻（`null` = 从未心跳 ⇒ 死人开关判负）。
* `wallclock` —— **每个 run 的累计墙钟秒数**（`run_id` → 已用秒）。
* `runs` —— 已知 run 的 id 列表（顺序稳定，便于人读）。

`events.jsonl`（append-only，每行一条 `{ts, kind, payload}`）：
`switch`（开关变更）· `heartbeat`（心跳）· `wallclock_exceeded`（墙钟超限）。

## 重启可读

`Governor.__init__` 会读回已有的 `state.json` ⇒ 新进程拿到同样的开关与累计墙钟。
状态文件损坏时**抛错**（`GovernanceStateError`）而不是静默重置 ——
静默重置等于「把闸门重新打开」，那正好是治理模块最不该犯的错。

## 线程安全

全部状态变更走同一把 `threading.RLock`。

**只用标准库**（治理模块不许带依赖）。
"""

from __future__ import annotations

import json
import math
import os
import threading
import time
from enum import Enum
from pathlib import Path
from typing import Callable

__all__ = [
    "Switch",
    "WallclockExceeded",
    "GovernanceStateError",
    "Governor",
    "STATE_FILENAME",
    "EVENTS_FILENAME",
]

#: 状态文件名（相对 `base_dir`）。
STATE_FILENAME = "state.json"

#: 事件日志文件名（相对 `base_dir`）。
EVENTS_FILENAME = "events.jsonl"


class Switch(str, Enum):
    """总开关三态。"""

    ON = "on"
    READ_ONLY = "read_only"
    OFF = "off"


class GovernanceStateError(RuntimeError):
    """状态文件损坏 / 不可解析 ⇒ 显式报错，**绝不静默重置**。"""


class WallclockExceeded(RuntimeError):
    """某个 run 的累计墙钟超了上限。

    异常消息里必须带 `run_id` / `used` / `limit` 三个数（判据点名）。
    """

    def __init__(self, run_id: str, used: float, limit: float) -> None:
        self.run_id = run_id
        self.used = used
        self.limit = limit
        super().__init__(
            f"run {run_id} 墙钟超限：已用 {used:g}s > 上限 {limit:g}s"
        )


class Governor:
    """治理状态机。

    ## 用法

    ```python
    gov = Governor(Path("var/governance"))          # 用真实时钟
    gov = Governor(tmp, clock=fake)                 # 用假时钟（测试用）
    gov.heartbeat()                                 # 记一次心跳
    gov.set_switch(Switch.ON, reason="人工放行")
    if not gov.can_start_run():
        raise SystemExit("闸门没开，不许开跑")
    gov.tick_run("run-a", seconds=12.0)
    ```

    ## 参数

    * `base_dir` —— 状态目录；不存在会自动建。
    * `clock` —— 返回「当前时刻（秒，浮点）」的可调用对象，**默认 `time.time`**。
      注入假时钟 ⇒ 用例完全可复现。
    * `heartbeat_ttl_s` —— 死人开关 TTL（秒）：`now - last_heartbeat <= ttl` 才算活。
    * `wallclock_limit_s` —— 单个 run 的墙钟上限（秒）。
    """

    def __init__(
        self,
        base_dir: Path,
        *,
        clock: Callable[[], float] = time.time,
        heartbeat_ttl_s: float = 900.0,
        wallclock_limit_s: float = 3600.0,
    ) -> None:
        self.base_dir = Path(base_dir)
        self._clock = clock
        self.heartbeat_ttl_s = float(heartbeat_ttl_s)
        self.wallclock_limit_s = float(wallclock_limit_s)
        self._lock = threading.RLock()

        self._switch = Switch.ON
        self._heartbeat_at: float | None = None
        self._wallclock: dict[str, float] = {}

        self.base_dir.mkdir(parents=True, exist_ok=True)
        self._load()

    # ── 内部：路径 / 读写 ───────────────────────────────────────────────

    @property
    def state_path(self) -> Path:
        """状态文件路径。"""
        return self.base_dir / STATE_FILENAME

    @property
    def events_path(self) -> Path:
        """事件日志路径。"""
        return self.base_dir / EVENTS_FILENAME

    def _load(self) -> None:
        """读回已有状态（重启可读）。文件不存在 ⇒ 用初始默认值。"""
        path = self.state_path
        if not path.is_file():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise GovernanceStateError(
                f"状态文件不可解析：{path}（{type(exc).__name__}: {exc}）"
            ) from exc
        if not isinstance(raw, dict):
            raise GovernanceStateError(f"状态文件格式不对（要对象）：{path}")

        switch_text = raw.get("switch", Switch.ON.value)
        try:
            self._switch = Switch(switch_text)
        except ValueError as exc:
            raise GovernanceStateError(
                f"状态文件里的 switch 非法：{switch_text!r}"
            ) from exc

        heartbeat_at = raw.get("heartbeat_at")
        if heartbeat_at is not None:
            try:
                self._heartbeat_at = float(heartbeat_at)
            except (TypeError, ValueError) as exc:
                raise GovernanceStateError(
                    f"状态文件里的 heartbeat_at 非法：{heartbeat_at!r}"
                ) from exc

        wallclock = raw.get("wallclock") or {}
        if not isinstance(wallclock, dict):
            raise GovernanceStateError("状态文件里的 wallclock 非法（要对象）")
        for run_id, used in wallclock.items():
            try:
                self._wallclock[str(run_id)] = float(used)
            except (TypeError, ValueError) as exc:
                raise GovernanceStateError(
                    f"状态文件里的 wallclock[{run_id!r}] 非法：{used!r}"
                ) from exc

    def _save(self) -> None:
        """**原子写**：写临时文件 + `os.replace`。

        `os.replace` 在同一卷上是原子的 ⇒ 进程任何时刻崩掉，
        `state.json` 要么是旧的完整内容，要么是新的完整内容，**不会是半截 JSON**。
        """
        payload = {
            "switch": self._switch.value,
            "heartbeat_at": self._heartbeat_at,
            "wallclock": dict(self._wallclock),
            "runs": list(self._wallclock.keys()),
        }
        tmp = self.base_dir / (STATE_FILENAME + ".tmp")
        text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.state_path)
        except OSError:
            # 临时文件不残留（成功路径上 os.replace 已经把它挪走了）。
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            raise

    def _append_event(self, kind: str, payload: dict) -> None:
        """往事件日志追加一条 `{ts, kind, payload}`。"""
        record = {"ts": self._clock(), "kind": kind, "payload": payload}
        line = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
        with open(self.events_path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(line)

    # ── 总开关 ─────────────────────────────────────────────────────────

    def switch(self) -> Switch:
        """当前总开关。"""
        with self._lock:
            return self._switch

    def set_switch(self, value: Switch | str, *, reason: str = "") -> Switch:
        """设置总开关并落一条事件。

        * 非法值 ⇒ `ValueError`（**不是** `ValueError` 之外的异常）。
        * `off` / `read_only` 时**依然可用** ⇒ 治理通道不会被开关自己锁死。
        * 每次调用都记一条事件（含 `from` / `to` / `reason`）——
          审计要能看出「谁在什么时候把闸门动了」，哪怕动成了同一个值。
        """
        new_switch = self._coerce_switch(value)
        with self._lock:
            old = self._switch
            self._switch = new_switch
            self._save()
            self._append_event(
                "switch",
                {"from": old.value, "to": new_switch.value, "reason": reason},
            )
            return new_switch

    @staticmethod
    def _coerce_switch(value: Switch | str) -> Switch:
        """把入参规整成 `Switch`；非法 ⇒ `ValueError`。"""
        if isinstance(value, Switch):
            return value
        if isinstance(value, str):
            try:
                return Switch(value)
            except ValueError as exc:
                raise ValueError(
                    f"非法开关值：{value!r}（可选：{[s.value for s in Switch]}）"
                ) from exc
        raise ValueError(
            f"非法开关值：{value!r}（可选：{[s.value for s in Switch]}）"
        )

    # ── 死人开关（心跳 TTL）─────────────────────────────────────────────

    def heartbeat(self) -> None:
        """记一次心跳（更新 `heartbeat_at` + 落一条事件）。"""
        with self._lock:
            self._heartbeat_at = float(self._clock())
            self._save()
            self._append_event("heartbeat", {"heartbeat_at": self._heartbeat_at})

    def deadman_ok(self) -> bool:
        """死人开关：**没心跳 ⇒ False**（fail-closed）；超 TTL ⇒ False。"""
        with self._lock:
            if self._heartbeat_at is None:
                return False
            elapsed = float(self._clock()) - self._heartbeat_at
            return elapsed <= self.heartbeat_ttl_s

    # ── 总闸 ───────────────────────────────────────────────────────────

    def can_start_run(self) -> bool:
        """能不能开跑：**开关是 `on` 且死人开关通过**。

        `read_only` / `off` 一律 False（只读态连「开跑」都不给）。
        """
        with self._lock:
            if self._switch is not Switch.ON:
                return False
            return self.deadman_ok()

    # ── 墙钟 ───────────────────────────────────────────────────────────

    def tick_run(self, run_id: str, seconds: float) -> None:
        """给某个 run 累计墙钟；超上限 ⇒ 抛 `WallclockExceeded`。

        * `seconds` 负数 / NaN / Inf / 非数字 ⇒ `ValueError`。
        * 超限那一次**不落账**（该次 tick 被拒绝），但事件日志会记一条
          `wallclock_exceeded`（含 `used` / `limit`）—— 事后要查得到。
        """
        delta = self._coerce_seconds(seconds)
        with self._lock:
            used = self._wallclock.get(run_id, 0.0) + delta
            if used > self.wallclock_limit_s:
                self._append_event(
                    "wallclock_exceeded",
                    {
                        "run_id": run_id,
                        "used": used,
                        "limit": self.wallclock_limit_s,
                        "delta": delta,
                    },
                )
                raise WallclockExceeded(run_id, used, self.wallclock_limit_s)
            self._wallclock[run_id] = used
            self._save()

    @staticmethod
    def _coerce_seconds(seconds: float) -> float:
        """校验秒数：负数 / NaN / Inf / 非数字 ⇒ `ValueError`。"""
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            raise ValueError(f"秒数必须是非负数字，收到：{seconds!r}")
        value = float(seconds)
        if math.isnan(value):
            raise ValueError("秒数不能是 NaN")
        if math.isinf(value):
            raise ValueError("秒数不能是无穷大")
        if value < 0:
            raise ValueError(f"秒数不能是负数，收到：{value!r}")
        return value

    def run_wallclock(self, run_id: str) -> float:
        """某个 run 已用的墙钟秒数（没跑过 ⇒ 0.0）。"""
        with self._lock:
            return float(self._wallclock.get(run_id, 0.0))

    # ── 快照 ───────────────────────────────────────────────────────────

    def status(self) -> dict:
        """机器可读快照（一行 JSON 就能带走）。"""
        with self._lock:
            deadman = (
                False
                if self._heartbeat_at is None
                else float(self._clock()) - self._heartbeat_at <= self.heartbeat_ttl_s
            )
            return {
                "switch": self._switch.value,
                "heartbeat_at": self._heartbeat_at,
                "heartbeat_ttl_s": self.heartbeat_ttl_s,
                "deadman_ok": deadman,
                "can_start_run": self._switch is Switch.ON and deadman,
                "wallclock": dict(self._wallclock),
                "runs": list(self._wallclock.keys()),
                "wallclock_total": float(sum(self._wallclock.values())),
                "wallclock_limit_s": self.wallclock_limit_s,
            }
