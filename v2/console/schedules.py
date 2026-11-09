"""调度的**只读**视图（TASK-053 / T16c）。

## 这一层负责什么

把「谁在什么时候会自己动」摊成一张表 —— **只列，不改**：

| source | 来源 | 文件 |
|---|---|---|
| `dsh` | DSH 内置调度器 | `~/.dsh/storages/schedule.json` |
| `cron` | cron 任务库 | `~/.dsh/data/cron/tasks.json` 的 `tasks` |

## 铁律

* **只读** —— 只打开 JSON 读，**不写、不启停**；
* **不编** —— 读不到 ⇒ 空列表 + `errors` 里写清原因；
* **没有的字段写 `null`** —— 不拿别处的值凑。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

#: DSH home 的候选位置（**按顺序**找第一个存在的）。
_DSH_HOME_CANDIDATES = (
    Path.home() / ".dsh",
    Path(r"G:\DSH-Home"),
)

#: DSH 内置调度器的存档（相对 DSH home）。
SCHEDULE_STORE_REL = "storages/schedule.json"
#: cron 任务库（相对 DSH home）。
CRON_STORE_REL = "data/cron/tasks.json"

#: 来源标识。
SOURCE_DSH = "dsh"
SOURCE_CRON = "cron"


@dataclass
class ScheduleItem:
    """一条调度（**只读视图**）。"""

    id: str
    source: str
    title: str
    expression: str | None
    timezone: str | None
    status: str | None
    last_run_at: str | None
    next_run_at: str | None

    def as_dict(self) -> dict[str, Any]:
        """转成 API 响应里的一项。"""
        return {
            "id": self.id,
            "source": self.source,
            "title": self.title,
            "expression": self.expression,
            "timezone": self.timezone,
            "status": self.status,
            "last_run_at": self.last_run_at,
            "next_run_at": self.next_run_at,
        }


@dataclass
class ScheduleSnapshot:
    """一次采集的结果：调度列表 + 出错说明。"""

    items: list[ScheduleItem] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        """转成 API 响应体。"""
        return {
            "schedules": [item.as_dict() for item in self.items],
            "errors": list(self.errors),
        }


# ═══════════════════════════ 小工具 ═══════════════════════════


def _dsh_home() -> Path | None:
    """找 DSH home（**按候选顺序**，第一个存在的）。"""
    env_home = os.environ.get("DSH_HOME", "").strip()
    candidates = ([Path(env_home)] if env_home else []) + list(_DSH_HOME_CANDIDATES)
    for candidate in candidates:
        try:
            if candidate.is_dir():
                return candidate
        except OSError:
            continue
    return None


def _ms_to_iso(value: Any) -> str | None:
    """cron 的时间戳是**毫秒** ⇒ 本地时间 ISO 串（不是数字 ⇒ `None`）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(float(value) / 1000.0).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return None


def _text(value: Any) -> str | None:
    """字符串化（空 ⇒ `None`）。"""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


# ═══════════════════════════ DSH 内置调度器 ═══════════════════════════


def read_dsh_schedules(path: Path) -> list[ScheduleItem]:
    """读 DSH 内置调度器（`storages/schedule.json`）。

    结构：`tables.tasks` ⇒ `{任务 id: {record: {...}, status, lastDelivery}}`。

    * `expression` —— cron 型取 `expression`、rrule 型取 `rrule`、
      一次性（`at`）取 `scheduledAt`；
    * `last_run_at` —— `lastDelivery.deliveredAt`；
    * `next_run_at` —— `record.scheduledAt`。

    :raises FileNotFoundError: 文件不在；
    :raises ValueError: 文件不是预期的 JSON 形状。
    """
    raw = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    if not isinstance(raw, Mapping):
        raise ValueError("schedule.json 顶层不是 JSON 对象")
    tables = raw.get("tables")
    if not isinstance(tables, Mapping):
        return []
    tasks = tables.get("tasks")
    if not isinstance(tasks, Mapping):
        return []

    items: list[ScheduleItem] = []
    for key, entry in tasks.items():
        if not isinstance(entry, Mapping):
            continue
        record = entry.get("record")
        record = record if isinstance(record, Mapping) else {}
        kind = str(record.get("kind") or "")
        expression = (
            _text(record.get("expression"))
            or _text(record.get("rrule"))
            or _text(record.get("scheduledAt"))
        )
        last_delivery = entry.get("lastDelivery")
        last_delivery = last_delivery if isinstance(last_delivery, Mapping) else {}
        items.append(
            ScheduleItem(
                id=_text(record.get("id")) or str(key),
                source=SOURCE_DSH,
                title=_text(record.get("title")) or f"（{kind or '未命名'}任务）",
                expression=expression,
                timezone=_text(record.get("timeZone")),
                status=_text(entry.get("status")),
                last_run_at=_text(last_delivery.get("deliveredAt")),
                next_run_at=_text(record.get("scheduledAt")),
            )
        )
    return items


# ═══════════════════════════ cron 任务库 ═══════════════════════════


def read_cron_schedules(path: Path) -> list[ScheduleItem]:
    """读 cron 任务库（`data/cron/tasks.json` 的 `tasks`）。

    * `expression` —— `schedule`（cron 表达式）；
    * `last_run_at` / `next_run_at` —— `lastRunAt` / `nextRunAt`（**毫秒** ⇒ 转 ISO）。

    :raises FileNotFoundError: 文件不在；
    :raises ValueError: 文件不是预期的 JSON 形状。
    """
    raw = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    if not isinstance(raw, Mapping):
        raise ValueError("tasks.json 顶层不是 JSON 对象")
    tasks = raw.get("tasks")
    if not isinstance(tasks, list):
        raise ValueError("tasks.json 里没有 tasks 数组")

    items: list[ScheduleItem] = []
    for entry in tasks:
        if not isinstance(entry, Mapping):
            continue
        items.append(
            ScheduleItem(
                id=_text(entry.get("id")) or "",
                source=SOURCE_CRON,
                title=_text(entry.get("title")) or "（未命名 cron 任务）",
                expression=_text(entry.get("schedule")),
                timezone=_text(entry.get("timezone")),
                status=_text(entry.get("status")),
                last_run_at=_ms_to_iso(entry.get("lastRunAt")),
                next_run_at=_ms_to_iso(entry.get("nextRunAt")),
            )
        )
    return items


# ═══════════════════════════ 主入口 ═══════════════════════════


def collect(
    *,
    dsh_home: Path | None = None,
    home_fn: Callable[[], Path | None] | None = None,
) -> ScheduleSnapshot:
    """采集调度（**只读**）。

    * 某个来源读不到 ⇒ **该来源为空**，并在 `errors` 里写明原因（**不编**）；
    * 两个来源都读不到 ⇒ 返回**空列表** + errors（**不 500**）。
    """
    snapshot = ScheduleSnapshot()
    if home_fn is not None:
        # **显式注入的 home_fn 就是唯一来源** —— 它返回 None 就该是「没有 home」，
        # 绝不回落到机器上的真 DSH home（否则单测会读到真数据）。
        home = home_fn()
    else:
        home = dsh_home if dsh_home is not None else _dsh_home()
    if home is None:
        snapshot.errors.append("未找到 DSH home —— 没有调度数据可读")
        return snapshot

    dsh_path = home / SCHEDULE_STORE_REL
    try:
        snapshot.items.extend(read_dsh_schedules(dsh_path))
    except FileNotFoundError:
        snapshot.errors.append(f"DSH 内置调度存档不存在：{dsh_path}")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        snapshot.errors.append(f"DSH 内置调度读不了：{exc}")

    cron_path = home / CRON_STORE_REL
    try:
        snapshot.items.extend(read_cron_schedules(cron_path))
    except FileNotFoundError:
        snapshot.errors.append(f"cron 任务库不存在：{cron_path}")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        snapshot.errors.append(f"cron 任务库读不了：{exc}")

    return snapshot
