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
import threading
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

#: cron 快照文件名后缀（与 registry 的 `-executors.json` 区分，避免被回滚接口误认）。
CRON_SNAPSHOT_SUFFIX = "-cron-tasks.json"

#: 允许的 cron 状态（DSH 的任务库口径）。
CRON_STATUS_ACTIVE = "active"
CRON_STATUS_PAUSED = "paused"
_ALLOWED_STATUS = (CRON_STATUS_ACTIVE, CRON_STATUS_PAUSED)
_ALLOWED_UPDATE = {
    "title": str,
    "schedule": str,
    "prompt": str,
    "scheduleText": str,
    "timeoutSeconds": int,
    "maxRetries": int,
    "retryBackoffMs": int,
    "priority": int,
}

_WRITE_LOCK = threading.Lock()


class ScheduleError(RuntimeError):
    """调度读/写失败（不许静默假成功）。"""


class ScheduleNotFound(LookupError):
    """cron 任务库里没有这个 id。"""


class ScheduleWriteError(ScheduleError):
    """写 cron 任务库失败（原文件保持不动）。"""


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


# ═══════════════════════════ 写：启停 cron 任务 ═══════════════════════════


def _cron_store_path(home: Path) -> Path:
    return home / CRON_STORE_REL


def _snapshot_cron_store(
    raw_text: str, *, data_dir: Path, stamp: str
) -> str:
    """把 cron 任务库**逐字节**拷进 `var/console/snapshots/`，返回文件名。"""
    folder = Path(data_dir) / "console" / "snapshots"
    folder.mkdir(parents=True, exist_ok=True)
    base = f"{stamp}{CRON_SNAPSHOT_SUFFIX}"
    target = folder / base
    index = 1
    while target.exists():
        target = folder / f"{stamp}-{index}{CRON_SNAPSHOT_SUFFIX}"
        index += 1
    target.write_text(raw_text, encoding="utf-8")
    return target.name


def set_cron_status(
    task_id: str,
    status: str,
    *,
    dsh_home: Path | None = None,
    data_dir: Path,
    now_fn: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """启停一条 **cron** 任务（只改 `tasks.json` 里的 `status`）。

    * 写前把原文件逐字节快照到 `var/console/snapshots/<ts>-cron-tasks.json`；
    * 原子替换（tmp + `os.replace`）；失败 ⇒ 原文件不动；
    * 已经是目标状态 ⇒ `changed=False`，**不写盘、不生成快照**；
    * 找不到 id ⇒ `ScheduleNotFound`；状态非法 ⇒ `ValueError`。

    返回：`{task_id, old_status, new_status, changed, snapshot}`。
    """
    desired = str(status or "").strip()
    if desired not in _ALLOWED_STATUS:
        raise ValueError(f"status 只能是 {_ALLOWED_STATUS}，实际 {status!r}")
    target_id = str(task_id or "").strip()
    if not target_id:
        raise ValueError("task_id 不能为空")

    home = dsh_home if dsh_home is not None else _dsh_home()
    if home is None:
        raise ScheduleError("未找到 DSH home —— 无法写 cron 任务库")
    path = _cron_store_path(Path(home))
    if not path.is_file():
        raise ScheduleError(f"cron 任务库不存在：{path}")

    stamp = (now_fn() if now_fn is not None else datetime.now()).strftime("%Y%m%d-%H%M%S")
    with _WRITE_LOCK:
        try:
            raw_text = path.read_text(encoding="utf-8")
            raw = json.loads(raw_text)
        except OSError as exc:
            raise ScheduleError(f"cron 任务库读不了：{exc}") from exc
        except json.JSONDecodeError as exc:
            raise ScheduleError(f"cron 任务库不是合法 JSON：{exc}") from exc
        if not isinstance(raw, Mapping) or not isinstance(raw.get("tasks"), list):
            raise ScheduleError("cron 任务库结构不对（缺 tasks 数组）")

        target = None
        for entry in raw["tasks"]:
            if isinstance(entry, Mapping) and str(entry.get("id") or "") == target_id:
                target = entry
                break
        if target is None:
            raise ScheduleNotFound(f"cron 任务不存在：{target_id}")

        old_status = target.get("status")
        if old_status == desired:
            return {
                "task_id": target_id,
                "old_status": old_status,
                "new_status": desired,
                "changed": False,
                "snapshot": None,
            }

        snapshot = _snapshot_cron_store(raw_text, data_dir=Path(data_dir), stamp=stamp)
        target["status"] = desired
        tmp = path.with_name(path.name + ".tmp")
        try:
            tmp.write_text(
                json.dumps(raw, ensure_ascii=False, separators=(",", ":")) + "\n",
                encoding="utf-8",
            )
            os.replace(tmp, path)
        except OSError as exc:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise ScheduleWriteError(f"写 cron 任务库失败（原文件未动）：{exc}") from exc

        return {
            "task_id": target_id,
            "old_status": old_status,
            "new_status": desired,
            "changed": True,
            "snapshot": snapshot,
        }

def _patch_cron_task(
    task_id: str,
    *,
    data_dir: Path,
    dsh_home: Path | None,
    mutate: Callable[[dict[str, Any]], None],
    now_fn: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """通用 cron 写：快照 + 原子替换；mutate 只改目标记录。"""
    target_id = str(task_id or "").strip()
    if not target_id:
        raise ValueError("task_id 不能为空")
    home = dsh_home if dsh_home is not None else _dsh_home()
    if home is None:
        raise ScheduleError("未找到 DSH home —— 无法写 cron 任务库")
    path = _cron_store_path(Path(home))
    if not path.is_file():
        raise ScheduleError(f"cron 任务库不存在：{path}")
    stamp = (now_fn() if now_fn is not None else datetime.now()).strftime("%Y%m%d-%H%M%S")
    with _WRITE_LOCK:
        try:
            raw_text = path.read_text(encoding="utf-8")
            raw = json.loads(raw_text)
        except OSError as exc:
            raise ScheduleError(f"cron 任务库读不了：{exc}") from exc
        except json.JSONDecodeError as exc:
            raise ScheduleError(f"cron 任务库不是合法 JSON：{exc}") from exc
        if not isinstance(raw, Mapping) or not isinstance(raw.get("tasks"), list):
            raise ScheduleError("cron 任务库结构不对（缺 tasks 数组）")
        target = None
        for entry in raw["tasks"]:
            if isinstance(entry, dict) and str(entry.get("id") or "") == target_id:
                target = entry
                break
        if target is None:
            raise ScheduleNotFound(f"cron 任务不存在：{target_id}")
        before = json.dumps(target, ensure_ascii=False, sort_keys=True)
        mutate(target)
        after = json.dumps(target, ensure_ascii=False, sort_keys=True)
        if before == after:
            return {"task_id": target_id, "changed": False, "snapshot": None}
        target["updatedAt"] = int((now_fn() if now_fn is not None else datetime.now()).timestamp() * 1000)
        snapshot = _snapshot_cron_store(raw_text, data_dir=Path(data_dir), stamp=stamp)
        tmp = path.with_name(path.name + ".tmp")
        try:
            tmp.write_text(json.dumps(raw, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
            os.replace(tmp, path)
        except OSError as exc:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise ScheduleWriteError(f"写 cron 任务库失败（原文件未动）：{exc}") from exc
        return {"task_id": target_id, "changed": True, "snapshot": snapshot}


def update_cron(
    task_id: str,
    fields: Mapping[str, Any],
    *,
    dsh_home: Path | None = None,
    data_dir: Path,
    now_fn: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """编辑 cron 参数（title/schedule/prompt/timeout/retries/priority 等）。"""
    clean: dict[str, Any] = {}
    for key, value in dict(fields or {}).items():
        if key not in _ALLOWED_UPDATE:
            raise ValueError(f"不支持编辑字段：{key}")
        expected = _ALLOWED_UPDATE[key]
        if expected is int:
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{key} 必须是非负整数")
        elif not isinstance(value, str):
            raise ValueError(f"{key} 必须是字符串")
        clean[key] = value
    if not clean:
        raise ValueError("没有要改的字段")

    def mutate(target: dict[str, Any]) -> None:
        target.update(clean)

    return _patch_cron_task(task_id, data_dir=data_dir, dsh_home=dsh_home, mutate=mutate, now_fn=now_fn)


def request_cron_run_now(
    task_id: str,
    *,
    dsh_home: Path | None = None,
    data_dir: Path,
    now_fn: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """请求调度器下一轮立即取这条（写 nextRunAt=now + active）。"""
    def mutate(target: dict[str, Any]) -> None:
        now = now_fn() if now_fn is not None else datetime.now()
        target["status"] = CRON_STATUS_ACTIVE
        target["nextRunAt"] = int(now.timestamp() * 1000)

    return _patch_cron_task(task_id, data_dir=data_dir, dsh_home=dsh_home, mutate=mutate, now_fn=now_fn)
