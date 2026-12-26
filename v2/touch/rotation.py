"""**运行账轮转** —— 让「只追加」的文件**不会无限长**（T17a / TASK-047）。

## 为什么要它（审查待办 2/3）

去重表（`feishu-events.jsonl`）与审批状态账（`feishu-approvals.jsonl`）
都是**只追加**的 JSONL —— 跑得越久越大 ⇒ 迟早撑爆磁盘、拖慢读。

本模块给它们一个**统一的轮转口径**：

1. **超限就改名** —— 文件大小超过 `max_bytes` ⇒ 把它改名成
   `<原名>.YYYY-MM-DD.<n>.bak`（同一天同一秒撞名 ⇒ `<n>` 递增），
   然后**新建一个空文件**接着写；
2. **过期就清** —— `.bak` 里日期比 `keep_days` 天前更早的 ⇒ 删掉；
3. **坏了不崩** —— 路径不存在 / 不可写 / 磁盘满 ⇒ **原文件不碰**，
   返回一个「没轮转」的结果（**账本服务不许因为轮转失败而停摆**）。

## 原子性（关键）

轮转用 `os.replace`（同目录内**原子改名**）⇒ 要么改名成功、要么**原封不动**。
**先改名后建空文件**：万一建空文件失败 ⇒ 内容**还在 `.bak` 里**（**不丢数据**），
只是新文件暂时不存在（下一笔追加会重新创建）。

## 命名口径

* `<原名>` —— 含扩展名（`feishu-events.jsonl`）；
* 日期 —— **本地时区**的那一天（`YYYY-MM-DD`）；
* `<n>` —— 从 `1` 起，**同秒冲突**时递增（撞了就往后找空位）。

## 参数语义（**故意选得保守**）

* `max_bytes <= 0` ⇒ **关闭轮转**（只清理旧备份）；
* `keep_days <= 0` ⇒ **不清理任何备份**（明确关闭清理）——
  与「保留 0 天」这种读法冲突时，**以「关掉」为准**（更安全 ⇒ 不误删）。

## 读侧（T17b / TASK-048）：**轮转了也读得到历史**

轮转把内容搬进了 `.bak` ⇒ 只读当前文件的读者**会漏掉历史**。
本模块因此提供 `read_fact_log_lines`：**当前文件 + 窗口内的备份**一起读，
按「文件日期（旧→新）+ 行序」拼回一条时间线 ⇒
日报兜底（`v2.touch.daily`）与控制台兜底（`v2.console.server`）都改用它。

**日期过滤口径与清理口径一致**（同 `prune_old_backups`）：
日期 `< 今天 - keep_days` 的备份**既不读也不留**；`keep_days <= 0` ⇒
**不做日期过滤**（与「关闭清理」对齐 ⇒ 不误丢）。

## 读侧（T17c / TASK-051）：**轮转了也判得重**（`.bak` 启动加载）

去重表存在的**唯一理由**就是「同一件事不许派两次单」。
轮转把旧键挪进了 `.bak` ⇒ 只读当前文件的网关**重启后会忘掉旧键**
⇒ 同一事件重投**可能多派一次单**（脑侧复核 TASK-047 时发现的真口子）。

本模块因此再提供 `read_jsonl_with_backups`：**当前文件 + 窗口内的备份**一起读，
并按**去重键**合并（**后写覆盖前写**）⇒ 网关启动时一次加载就**不丢旧键**。
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

#: 本模块的日志器（**不打印内容**，只记文件名）。
LOGGER = logging.getLogger("v2.touch.rotation")

#: 备份文件名的匹配式 —— `<原名>.<YYYY-MM-DD>.<n>.bak`。
#:
#: **为什么用正则而不是 `str.split`**：原名本身**可能带点**
#: （`feishu-events.jsonl`）⇒ 按最后三段拆最稳。
BACKUP_PATTERN = re.compile(
    r"^(?P<stem>.+)\.(?P<date>\d{4}-\d{2}-\d{2})\.(?P<seq>\d+)\.bak$"
)

#: 备份文件的扩展名。
BACKUP_SUFFIX = ".bak"

#: 读事实日志时**默认**保留几天的备份（与写侧 `keep_days` 同口径）。
DEFAULT_KEEP_DAYS = 7


@dataclass(frozen=True)
class RotateResult:
    """一次轮转的结果（**纯数据**，便于单测断言）。

    * `rotated` —— 这次**有没有真的轮转**（改名 + 新建空文件）；
    * `backup` —— 改名出来的备份文件位置（**没轮转 ⇒ `None`**）；
    * `pruned` —— 这次**清掉了哪些过期备份**（新到旧）。
    """

    rotated: bool = False
    backup: Path | None = None
    pruned: list[Path] = field(default_factory=list)


class FactLogUnavailable(RuntimeError):
    """事实日志**读不出来**（文件在，但读它出错）—— 读方据此决定兜底。

    **与「文件不存在」分开**：不存在是**合法状态**（还没写过 ⇒ 空列表），
    读失败是**故障**（⇒ 控制台该回 503，不该回空列表冒充「查到了 0 条」）。
    """


def _backup_dir_and_prefix(path: Path) -> tuple[Path, str]:
    """备份文件所在的目录与**前缀**（`<原名>.`）。

    备份名 = `<前缀><日期>.<序号>.bak` ⇒ 前缀必须**带原扩展名**。
    """
    return path.parent, f"{path.name}."


def _existing_backups(path: Path) -> list[Path]:
    """列出这个文件对应的**所有备份**（按文件名排序 ⇒ 老的在前）。"""
    directory, prefix = _backup_dir_and_prefix(path)
    try:
        entries = list(directory.iterdir())
    except OSError:
        return []
    backups = [
        entry
        for entry in entries
        if entry.name.startswith(prefix)
        and entry.name.endswith(BACKUP_SUFFIX)
        and BACKUP_PATTERN.match(entry.name)
    ]
    backups.sort(key=lambda item: item.name)
    return backups


def _next_backup_path(path: Path, *, day: str) -> Path:
    """给今天的这一轮找**没被占用的**备份名（撞名就加序号）。"""
    directory, prefix = _backup_dir_and_prefix(path)
    seq = 1
    candidate = directory / f"{prefix}{day}.{seq}{BACKUP_SUFFIX}"
    while candidate.exists():
        seq += 1
        candidate = directory / f"{prefix}{day}.{seq}{BACKUP_SUFFIX}"
    return candidate


def _backup_date(path: Path) -> str | None:
    """从备份文件名里取出**日期段**（`YYYY-MM-DD`）；认不出 ⇒ `None`。"""
    match = BACKUP_PATTERN.match(path.name)
    if match is None:
        return None
    return match.group("date")


def _parse_day(day: str) -> datetime | None:
    """把 `YYYY-MM-DD` 解析成 `datetime`（解析不了 ⇒ `None`）。"""
    try:
        return datetime.strptime(day, "%Y-%m-%d")
    except (TypeError, ValueError):
        return None


def prune_old_backups(path: Path, *, keep_days: int, now: float) -> list[Path]:
    """清掉 `keep_days` 天**之前**的备份 ⇒ 返回清掉的文件列表。

    * `keep_days <= 0` ⇒ **不清**（明确关闭清理 ⇒ 不误删）；
    * 日期段认不出的备份 ⇒ **保留**（不猜 ⇒ 不误删）；
    * 删不掉（权限/占用）⇒ **跳过**（不许因为删备份把调用方搞崩）。

    **口径按「日期」比**（不是按秒）⇒ 今天 10:00 轮转出来的备份
    与 7 天前 00:00 的备份**都算「还留着」**（保留最近 `keep_days` 个自然日）。
    """
    if keep_days <= 0:
        return []
    today = datetime.fromtimestamp(float(now)).date()
    cutoff = today - timedelta(days=int(keep_days))
    pruned: list[Path] = []
    for backup in _existing_backups(path):
        day = _backup_date(backup)
        if day is None:
            continue
        parsed = _parse_day(day)
        if parsed is None:
            continue
        if parsed.date() >= cutoff:
            continue
        try:
            backup.unlink()
        except OSError as exc:
            LOGGER.warning("删不掉旧备份（跳过）：%s（%s）", backup.name, exc)
            continue
        pruned.append(backup)
    return pruned


def rotate_if_needed(
    path: Path,
    *,
    max_bytes: int,
    keep_days: int,
    now: float,
) -> RotateResult:
    """文件超限就轮转 ⇒ 返回 `RotateResult`。

    :param path: 目标文件（**不存在 ⇒ 什么都不做**）；
    :param max_bytes: 轮转阈值（字节）；**`<= 0` ⇒ 关闭轮转**；
    :param keep_days: 备份保留天数；**`<= 0` ⇒ 不清理**；
    :param now: 当前时间（epoch 秒）—— **可注入** ⇒ 测得到、不用真等。

    **失败不崩**：路径是目录 / 不可写 / 磁盘满 ⇒ 返回「没轮转」的结果，
    **原文件不碰**（账本服务不许因为轮转失败而停摆）。
    """
    target = Path(path)
    pruned = prune_old_backups(target, keep_days=keep_days, now=now)

    if max_bytes <= 0:
        return RotateResult(rotated=False, backup=None, pruned=pruned)

    try:
        st = target.stat()
    except OSError:
        # 文件不存在 / 读不到 ⇒ 没东西可轮转（**不是错误**）。
        return RotateResult(rotated=False, backup=None, pruned=pruned)
    if not stat.S_ISREG(st.st_mode):
        # 路径是目录或非常规文件 ⇒ 不碰（Linux 目录 st_size 通常为 4096，不可误轮转）。
        return RotateResult(rotated=False, backup=None, pruned=pruned)
    if st.st_size <= max_bytes:
        return RotateResult(rotated=False, backup=None, pruned=pruned)

    day = datetime.fromtimestamp(float(now)).strftime("%Y-%m-%d")
    backup = _next_backup_path(target, day=day)
    try:
        # **原子改名** ⇒ 失败时原文件**原封不动**。
        os.replace(target, backup)
    except OSError as exc:
        LOGGER.warning("轮转失败（原文件保留）：%s（%s）", target.name, exc)
        return RotateResult(rotated=False, backup=None, pruned=pruned)

    # 改名成功 ⇒ 建一个**空文件**接着写。
    # 建不出来 ⇒ 内容**还在备份里**（**不丢数据**）⇒ 只记日志。
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("", encoding="utf-8")
    except OSError as exc:
        LOGGER.warning("轮转后建新文件失败（内容仍在备份里）：%s（%s）", target.name, exc)

    LOGGER.info("已轮转：%s ⇒ %s", target.name, backup.name)
    return RotateResult(rotated=True, backup=backup, pruned=pruned)


# ─── 读侧（T17b / TASK-048）────────────────────────────────────────────


def _backup_sort_key(path: Path) -> tuple[str, int]:
    """备份的排序键 —— `(日期串, 序号)`。

    **为什么不按文件名排**：同一天的多个备份（`.1.bak` / `.10.bak`）按字符串排
    会得到 `1, 10, 2` 的**错序** ⇒ 序号要按**数字**比。
    """
    match = BACKUP_PATTERN.match(path.name)
    if match is None:
        return ("", 0)
    try:
        seq = int(match.group("seq"))
    except (TypeError, ValueError):  # pragma: no cover - 正则已保证是数字
        seq = 0
    return (match.group("date"), seq)


def _read_one(path: Path) -> list[dict[str, Any]]:
    """读一个 JSONL 文件 ⇒ 里面的对象列表（**坏行跳过**）。

    * 读不到 ⇒ 抛 `OSError`（**由调用方决定怎么处理**）；
    * **坏行跳过**（一行脏数据不该让整份历史读不出来）；
    * 不是 JSON 对象的行也跳过（不假装它是有效数据）。
    """
    raw = path.read_text(encoding="utf-8", errors="replace")
    rows: list[dict[str, Any]] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            record = json.loads(stripped)
        except (TypeError, ValueError):
            continue  # 坏行 —— 跳过，不崩
        if isinstance(record, dict):
            rows.append(record)
    return rows


def read_fact_log_lines(
    path: Path,
    *,
    keep_days: int = DEFAULT_KEEP_DAYS,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """读事实日志（**当前文件 + 窗口内的轮转备份**）⇒ 一串 JSON 对象。

    **为什么读侧也要改**：轮转把旧内容搬进了 `.bak` ⇒ 只读当前文件的读者
    **会漏掉历史**（日报会少算「昨天派了几件」、控制台列表会少显示老 run）。

    **拼装顺序**：备份按 `(日期, 序号)` **旧→新**，**当前文件排最后**（最新）
    ⇒ 拼出来的时间线与「只追加」的原始顺序一致。

    **日期过滤**：备份日期 `< 今天 - keep_days` 的**不读**
    （与 `prune_old_backups` 的清理口径**一致** ⇒ 读到的与留下的同口径）；
    `keep_days <= 0` ⇒ **不做日期过滤**（与「关闭清理」对齐 ⇒ 不误丢）。

    **坏行跳过**（一行脏数据不该让整份历史读不出来）。

    :param path: 事实日志路径（**不存在 ⇒ 返回空列表**，不是错误）。
    :param keep_days: 备份保留天数（**读窗口**）。
    :param now: 当前时间（epoch 秒）—— **可注入** ⇒ 测得到；不给 ⇒ 用本机时间。
    :raises FactLogUnavailable: 文件**在**，但**一个都读不出来**（⇒ 故障，
        不是「空」）。**文件不存在不算故障**（还没写过 ⇒ 空列表）。
    """
    target = Path(path)
    stamp = time.time() if now is None else float(now)
    cutoff: Any = None
    if keep_days > 0:
        cutoff = datetime.fromtimestamp(stamp).date() - timedelta(days=int(keep_days))

    # ── 备份：窗口内的，按 (日期, 序号) 旧→新 ──────────────────────────
    backups: list[tuple[tuple[str, int], Path]] = []
    for backup in _existing_backups(target):
        day = _backup_date(backup)
        if day is None:
            continue
        parsed = _parse_day(day)
        if parsed is None:
            continue
        if cutoff is not None and parsed.date() < cutoff:
            continue  # 超出读窗口 ⇒ 不读
        backups.append((_backup_sort_key(backup), backup))
    backups.sort(key=lambda item: item[0])

    rows: list[dict[str, Any]] = []
    failed = 0
    read_ok = 0
    for _key, backup in backups:
        try:
            rows.extend(_read_one(backup))
        except OSError as exc:
            failed += 1
            LOGGER.warning("读不到备份（跳过）：%s（%s）", backup.name, exc)
            continue
        read_ok += 1

    # ── 当前文件（最新 ⇒ 排最后）──────────────────────────────────────
    if target.exists():
        try:
            rows.extend(_read_one(target))
            read_ok += 1
        except OSError as exc:
            failed += 1
            LOGGER.warning("读不到事实日志（跳过）：%s（%s）", target.name, exc)

    if failed and not read_ok:
        # **一个都读不出来** ⇒ 故障（不是「空」）⇒ 交给调用方兜底。
        raise FactLogUnavailable(f"读不到事实日志：{target}")
    return rows


# ─── 读侧（T17c / TASK-051）：跨备份合并（`.bak` 启动加载）─────────────────

#: 「这条记录没有去重键」的**哨兵**（配一个自增序号 ⇒ 每条都独立，不被合并）。
_NO_KEY = object()


def _default_key_fn(record: dict[str, Any]) -> Any:
    """默认的去重键 —— `record["key"]`（**没有就是没有** ⇒ 不合并）。"""
    return record.get("key")


def _merge_by_key(
    rows: list[dict[str, Any]],
    key_fn: Callable[[dict[str, Any]], Any],
) -> list[dict[str, Any]]:
    """按去重键合并记录（**后写覆盖前写** ⇒ 同 key 只留最新一条）。

    * 有键的记录 ⇒ 同键**只留最后那条**（保留它第一次出现的位置）；
    * **没有键**的记录 ⇒ **各自独立**（不许被合并掉 ⇒ 不丢记录）；
    * 键**不可哈希** ⇒ 当成没键（不许因为一条坏记录把整份账读崩）。
    """
    merged: dict[Any, dict[str, Any]] = {}
    anonymous = 0
    for record in rows:
        try:
            key = key_fn(record)
        except Exception:  # noqa: BLE001 - 自定义 key_fn 抛异常也不许崩
            key = None
        if key is None or (isinstance(key, str) and not key):
            key = (_NO_KEY, anonymous)
            anonymous += 1
        try:
            merged[key] = record
        except TypeError:
            # 键不可哈希 ⇒ 当成匿名记录（不许因此丢掉一条）。
            merged[(_NO_KEY, anonymous)] = record
            anonymous += 1
    return list(merged.values())


def read_jsonl_with_backups(
    path: Path,
    *,
    keep_days: int = DEFAULT_KEEP_DAYS,
    now: float | None = None,
    key_fn: Callable[[dict[str, Any]], Any] | None = None,
) -> list[dict[str, Any]]:
    """读 JSONL（**当前文件 + 窗口内的轮转备份**）⇒ **按去重键合并**的记录。

    **为什么要它（T17c / TASK-051）**：轮转把旧键挪进了 `.bak` ⇒
    只读当前文件的网关**重启后会忘掉旧键** ⇒ 同一事件重投**可能多派一次单**。
    去重表存在的唯一理由就是防这个 ⇒ **启动时必须把 `.bak` 也读进来**。

    **拼装顺序**：备份按 `(日期, 序号)` **旧→新**，**当前文件排最后**（最新）
    ⇒ 合并时**后写覆盖前写**（当前文件里的键赢）。

    **日期过滤**：备份日期 `< 今天 - keep_days` 的**不读**
    （与 `prune_old_backups` 的清理口径**一致**）；
    `keep_days <= 0` ⇒ **不做日期过滤**（与「关闭清理」对齐 ⇒ 不误丢）。

    **坏行跳过**（一行脏数据不该让整份历史读不出来）。

    :param path: 账本路径（**不存在 ⇒ 返回空列表**，不是错误）。
    :param keep_days: 备份保留天数（**读窗口**）。
    :param now: 当前时间（epoch 秒）—— **可注入** ⇒ 测得到；不给 ⇒ 用本机时间。
    :param key_fn: 去重键的取法（缺省 `record.get("key")`）。
        **没有键的记录各自独立**（不会被合并掉）。
    :raises FactLogUnavailable: 文件**在**，但**一个都读不出来**（⇒ 故障，
        不是「空」）。**文件不存在不算故障**（还没写过 ⇒ 空列表）。
    """
    target = Path(path)
    stamp = time.time() if now is None else float(now)
    cutoff: Any = None
    if keep_days > 0:
        cutoff = datetime.fromtimestamp(stamp).date() - timedelta(days=int(keep_days))

    # ── 备份：窗口内的，按 (日期, 序号) 旧→新 ──────────────────────────
    backups: list[tuple[tuple[str, int], Path]] = []
    for backup in _existing_backups(target):
        day = _backup_date(backup)
        if day is None:
            continue
        parsed = _parse_day(day)
        if parsed is None:
            continue
        if cutoff is not None and parsed.date() < cutoff:
            continue  # 超出读窗口 ⇒ 不读
        backups.append((_backup_sort_key(backup), backup))
    backups.sort(key=lambda item: item[0])

    rows: list[dict[str, Any]] = []
    failed = 0
    read_ok = 0
    for _key, backup in backups:
        try:
            rows.extend(_read_one(backup))
        except OSError as exc:
            failed += 1
            LOGGER.warning("读不到备份（跳过）：%s（%s）", backup.name, exc)
            continue
        read_ok += 1

    # ── 当前文件（最新 ⇒ 排最后）──────────────────────────────────────
    #
    # **为什么不用 `exists()` 先探**：老口径（`Gateway._seen_keys`）是
    # **无条件 `read_text` 一次**（不存在 ⇒ 抛 `FileNotFoundError` ⇒ 当空集）
    # ⇒ 「首次判重读一次盘」这个口径**不能变**（既有单测按它断言）
    # ⇒ 这里也**无条件读一次**，只把「文件不在」当成**合法状态**。
    try:
        rows.extend(_read_one(target))
        read_ok += 1
    except (FileNotFoundError, NotADirectoryError):
        pass  # 文件不存在 ⇒ **合法状态**（还没写过 ⇒ 空列表，不是故障）。
    except OSError as exc:
        failed += 1
        LOGGER.warning("读不到账本（跳过）：%s（%s）", target.name, exc)

    if failed and not read_ok:
        # **一个都读不出来** ⇒ 故障（不是「空」）⇒ 交给调用方兜底。
        raise FactLogUnavailable(f"读不到账本：{target}")

    resolver = key_fn if key_fn is not None else _default_key_fn
    return _merge_by_key(rows, resolver)
