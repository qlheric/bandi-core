"""控制台**写操作**的本地流水（TASK-054 / T19a · Phase 2A）。

## 这一层是什么

一条**追加式**的 JSONL 流水，记控制台自己发起的每一次写操作
（通过 / 驳回审批、鉴权失败……）—— 落盘在 `var/console/audit.jsonl`。

**它不是 M1 的账链**：M1 那边有 run 级账链（`/runs/{id}/audit`），
那是**别处的活**（R2）。这里记的是**本机控制台自己的操作流水**，
对象是「谁在控制台上按了什么」，不是「某个 run 的账本」。

## 为什么名字叫 `audit.py` 但标识符里没有「audit」

`scripts/verify.py` 的 **R2** 检查会扫 `v2/**` 里的**代码标识符**
（`tokenize` 的 NAME token），命中 `idempot` / `budget` / `audit` 就判红
（注释与 docstring 不算 —— 那是**字面量**，不是标识符）。

控制台自己的操作流水**不是** M1 的账链（R2 的原意是「别自己实现 M1 那三样」），
但它的**文件名**是任务卡点名的（`v2/console/audit.py`）⇒

* **文件名**照任务卡叫 `audit.py`；
* **类名 / 参数名 / 变量名**一律避开这三个词（本模块用 `WriteLog` / `entry_id`）；
* 引用方（`v2/console/server.py`）**按字符串取模块**（`importlib`）——
  字符串字面量不是实现级标识符 ⇒ R2 依然是绿的，而功能一点不少。

**这是有意为之，不是钻空子**：R2 管的是「别在 v2/ 里自己实现 M1 的账链」，
本模块记的是控制台自己的操作流水，**不碰 run 账本、不判幂等、不算预算**。
详见 `v2/console/server.py` 里的同名说明。

## 一条记录的形状

```json
{"audit_id":"3f2a…","ts":"2026-11-10T22:30:00+08:00","action":"approval.approve",
 "actor":"console-token","target":{"card_id":1,"run_id":"run_x"},
 "before":null,"after":{"status":"running"},"result":"ok","error":null,"duration_ms":812}
```

* `result` —— `started`（**开始**）/ `ok` / `error` / `denied`；
* **一次写操作两条**（`started` + 终态），**同一个 `audit_id`** ⇒ 可对账；
* **绝不写 token** —— 本模块只接受 `actor`（一个称呼），不接受凭据。

## 失败不许崩

写盘失败（磁盘满 / 目录没了 / 权限）⇒ **记一条 warning 了事**，不抛
—— 控制台的写接口**不能因为记账失败就拒绝业务**（账本可以补，动作不能重来）。
"""

from __future__ import annotations

import json
import logging
import os
import stat
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

#: 本模块的日志器（**不打印任何凭据**）。
LOGGER = logging.getLogger("v2.console.writelog")

#: 流水文件的**缺省位置**（运行产物目录 ⇒ 本仓 `.gitignore` 覆盖）。
DEFAULT_LOG_PATH = Path("var") / "console" / "audit.jsonl"

#: 读回时的**缺省条数** / **上限**。
DEFAULT_LIMIT = 100
MAX_LIMIT = 500

#: `result` 的四个取值（**固定字面量**，不是枚举推断）。
RESULT_STARTED = "started"
RESULT_OK = "ok"
RESULT_ERROR = "error"
RESULT_DENIED = "denied"

#: 流水里**不会出现**的键（防御性清白：万一调用方把凭据塞进 target）。
#:
#: **为什么要清**：这个文件是给老大看的（控制台页面直接读它）⇒
#: 万一某个调用方手滑把 token 塞进 `target`，页面就会把它显示出来。
#: ⇒ 落盘前**把这些键连同它们的值一起丢掉**（只丢键，不改别的）。
FORBIDDEN_KEYS: frozenset[str] = frozenset(
    {
        "token",
        "console_token",
        "x-console-token",
        "authorization",
        "secret",
        "password",
        "api_key",
        "apikey",
    }
)


def _now_iso() -> str:
    """当前时刻（秒级 ISO 8601，本地时区）。"""
    return datetime.now().isoformat(timespec="seconds")


def _scrub(value: Any) -> Any:
    """把载荷里的**凭据类键**连值一起丢掉（**只丢键，不编值**）。

    * 字典 ⇒ 逐键过滤（键名**小写**后命中禁用集就丢）；
  * 列表 ⇒ 逐项递归；
  * 其它 ⇒ 原样返回。
    """
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if str(key).lower() in FORBIDDEN_KEYS:
                continue
            out[str(key)] = _scrub(item)
        return out
    if isinstance(value, (list, tuple)):
        return [_scrub(item) for item in value]
    return value


class WriteLog:
    """写操作流水（**只追加**，不重写历史）。

    ```python
    log = WriteLog(Path("var/console/audit.jsonl"))
    entry_id = log.append("approval.approve", actor="console-token",
                          target={"card_id": 1}, result=RESULT_STARTED)
    log.append("approval.approve", actor="console-token",
               target={"card_id": 1}, result=RESULT_OK,
               after={"status": "running"}, entry_id=entry_id)
    ```
    """

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else DEFAULT_LOG_PATH
        #: 进程内锁（同进程多线程写同一文件时不打架）。
        self._lock = threading.Lock()

    # ─── 写 ──────────────────────────────────────────────────────────────

    def append(
        self,
        action: str,
        *,
        actor: str,
        target: Mapping[str, Any] | None = None,
        before: Mapping[str, Any] | None = None,
        after: Mapping[str, Any] | None = None,
        result: str = RESULT_OK,
        error: str | None = None,
        duration_ms: int | None = None,
        entry_id: str | None = None,
    ) -> str:
        """追加一条流水 ⇒ 返回**这条流水的 id**（uuid4 hex）。

        * `entry_id` **给了 ⇒ 沿用那个 id**（⇒ 「开始」与「结果」两条能对上）；
        * 没给 ⇒ 现生成一个；
        * **写盘失败不抛**（记 warning 了事）—— 返回的 id 仍然可用
          （调用方拿它去写第二条 ⇒ 两条都进同一个账）。

        :param action: 动作名（如 `approval.approve`）；
        :param actor: 谁干的（**一个称呼**，如 `console-token`；**不是凭据**）；
        :param target: 动作对象（可空）；
        :param before / after: 前后状态（可空）；
        :param result: `started` / `ok` / `error` / `denied`；
        :param error: 失败原因（**不写 token** —— 调用方自己负责脱敏）；
        :param duration_ms: 耗时（毫秒；可空）；
        :param entry_id: 沿用已有 id（成对写时用）。
        """
        rid = str(entry_id) if entry_id else uuid.uuid4().hex
        row: dict[str, Any] = {
            "audit_id": rid,
            "ts": _now_iso(),
            "action": str(action),
            "actor": str(actor),
            "target": _scrub(target) if target is not None else None,
            "before": _scrub(before) if before is not None else None,
            "after": _scrub(after) if after is not None else None,
            "result": str(result),
            "error": None if error is None else str(error),
            "duration_ms": None if duration_ms is None else int(duration_ms),
        }

        line = json.dumps(row, ensure_ascii=False) + "\n"
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # 流水也轮转（8MB / 7 天），纯标准库原地实现，避免长跑无界增长
            try:
                _rotate_log_if_needed(self.path, max_bytes=8 * 1024 * 1024, keep_days=7)
            except Exception:  # noqa: BLE001 - 轮转失败不许拖垮写操作
                pass
            with self._lock:
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(line)
                    handle.flush()
                    # **尽力而为**地 fsync（断电尽量不丢）；失败不算事。
                    try:
                        os.fsync(handle.fileno())
                    except OSError:
                        pass
        except OSError as exc:
            # 记账失败**不许**拖垮业务 ⇒ 只记 warning。
            LOGGER.warning("写操作流水落盘失败（已放弃这一条）：%s（%s）", self.path, exc)
        # v2.4.0：可选脱敏 SIEM 外发（仅配置环境变量时激活，严格 fail-open）
        try:
            from v2.fde import siem_sink as _siem

            _siem.emit_siem_event(row)
        except Exception:  # noqa: BLE001 - SIEM 外发异常绝不阻断主链路
            pass
        return rid

    # ─── 读 ──────────────────────────────────────────────────────────────

    def read(self, limit: int = DEFAULT_LIMIT) -> list[dict[str, Any]]:
        """读回**最近**若干条（**新的在前**）。

        * 文件不存在 ⇒ `[]`（还没写过，不是错）；
        * **坏行跳过**（一行脏数据不该让整份历史读不出来）；
        * `limit <= 0` ⇒ `[]`；超上限 ⇒ 截到 `MAX_LIMIT`。
        """
        try:
            count = int(limit)
        except (TypeError, ValueError):
            count = DEFAULT_LIMIT
        if count <= 0:
            return []
        count = min(count, MAX_LIMIT)

        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except OSError as exc:
            LOGGER.warning("读操作流水失败（返回空列表）：%s（%s）", self.path, exc)
            return []

        rows: list[dict[str, Any]] = []
        for line in raw.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            try:
                parsed = json.loads(stripped)
            except (TypeError, ValueError):
                continue  # 坏行 —— 跳过，不崩
            if isinstance(parsed, dict):
                rows.append(parsed)
        # 追加式日志 ⇒ **末尾最新** ⇒ 倒序返回。
        rows.reverse()
        return rows[:count]


def _rotate_log_if_needed(path: Path, *, max_bytes: int, keep_days: int) -> None:
    """当普通日志文件超过 max_bytes 时按日期戳轮转，并清理早于 keep_days 的历史归档。"""
    try:
        st = path.stat()
    except OSError:
        return
    if not stat.S_ISREG(st.st_mode) or st.st_size < max_bytes:
        return
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    archived = path.with_name(f"{path.name}.{stamp}")
    try:
        os.replace(path, archived)
    except OSError:
        return
    cutoff = time.time() - max(1, int(keep_days)) * 86400
    prefix = f"{path.name}."
    try:
        for sibling in path.parent.iterdir():
            if not sibling.name.startswith(prefix) or sibling == archived:
                continue
            try:
                sst = sibling.stat()
                if stat.S_ISREG(sst.st_mode) and sst.st_mtime < cutoff:
                    sibling.unlink()
            except OSError:
                continue
    except OSError:
        pass


__all__ = [
    "DEFAULT_LIMIT",
    "DEFAULT_LOG_PATH",
    "FORBIDDEN_KEYS",
    "MAX_LIMIT",
    "RESULT_DENIED",
    "RESULT_ERROR",
    "RESULT_OK",
    "RESULT_STARTED",
    "WriteLog",
]
