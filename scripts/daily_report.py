"""每日日报 CLI —— 每天 09:00 给老板发一张「昨天干了什么」的日报卡。

```bash
python scripts/daily_report.py --dry-run                 # 只打印 stats + 卡片 JSON，不发
python scripts/daily_report.py --once                    # 聚合 + 真发一张到 owner chat
python scripts/daily_report.py --once --date 2026-11-05  # 补发指定那一天
python scripts/daily_report.py --once --source m1        # 强制走 M1 列表接口（失败则报错）
python scripts/daily_report.py --loop                    # 常驻：每天 09:00 发（睡到点，非轮询）
```

**数据来源（TASK-031 §2 + TASK-041 改造）**

日报有**两档数据源**（`--source` 选）：

| source | 含义 | 怎么拿数据 |
|---|---|---|
| `m1_list`（**优先**） | M1 账本的**列表**接口（**一次**调用拿全部） | `GET /runs?since=当天00:00&limit=500` |
| `chain_log`（**兜底**） | chain 事实日志 + 逐 run GET（旧口径） | `var/feishu-chain.jsonl` → `GET /runs/{id}` |

* `--source auto`（**缺省**）⇒ **先 M1 列表，接口不存在/形状不对 ⇒ 自动退回 chain 日志**；
* `--source m1` ⇒ 只走列表接口（**接口不存在时仍退回 chain**，但 M1 **出错**时不退）；
* `--source chain` ⇒ 压根不调列表接口（走旧口径）。

**为什么要有这层抽象**（2026-11-07 真机事故）：
只靠 chain 日志 + 逐 run GET ⇒ ① M1 重启后老 run 404（「3 条 run 查不到」）；
② 逐条 GET 又慢。M1 侧 `GET /runs` 列表接口**尚未落地** ⇒ 本单先把
**客户端与兜底**做掉 ⇒ **接口落地后自动启用**（不用改 V2）。

**核心语义（钉死）**：

* **404 ≠ 空列表** —— 列表接口**不存在**时 `list_runs` 返回 `None`，
  **绝不用空列表冒充「查到了 0 条」**（那会被误读成「昨天没干活」）；
* 走了兜底 ⇒ **卡片备注追加一行**`（本日数据取自任务日志，M1 账本不可用）`
  ⇒ 老板知道这份数是从哪来的；
* 日志 JSON 带 `source` 字段（`m1_list` / `chain_log`）。

**红线**

* **不造数** —— M1 不可达 ⇒ **整卡不发**，日志记 `report_skipped_m1_unreachable`
  （**绝不发一张"全是 0"的假日报** —— 那比不发更坏：老板会以为昨天真没干活）；
* **总数按"派出去"算** —— 取不到 M1 的 run（M1 重启后老 run 会 404）**算进
  「总派单」**，只进 notes 说明有几件没查到，**不塞进任何分项**
  （否则「总派单 3」而事实日志明明记了 6 件 ⇒ **数字骗人**）；
* **失败不重试** —— 日报晚 1 分钟不如发错（重试会把一张重复的卡塞给老板）；
* **`--dry-run` 默认安全** —— 它**只打印**，一个字节都不发；
* **真发送只在 `--once` / `--loop`**；
* **凭据只进内存** —— 走 `v2.touch.config`，secret 不落盘、不打印。

**时区** —— 全部按 **Asia/Shanghai**（`v2.domain.tz.zone`）：窗口是
「昨天 00:00–24:00 本地时区」，09:00 也是本地时区。
"""

from __future__ import annotations

import argparse
import dataclasses
import io
import json
import os
import logging
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

#: 仓根（本文件在 `scripts/` 下 ⇒ 上一级就是仓根）。
REPO_ROOT = Path(__file__).resolve().parents[1]

#: 运行产物目录（**绝对路径** —— 相对路径会因为换 cwd 找错文件）。
VAR_DIR = REPO_ROOT / "var"

#: 事实日志（chain 的事实行 ⇒ 哪几个 run 在哪一天被派出去）。
DEFAULT_FACT_LOG = VAR_DIR / "feishu-chain.jsonl"

#: 白名单文件（`allowed_chat_ids[0]` ⇒ 日报发到哪个会话）。
DEFAULT_ALLOW_FILE = VAR_DIR / "feishu-allow.json"

#: 凭据文件的缺省位置（与网关 CLI 同一口径）。
DEFAULT_CREDENTIALS = Path(r"G:\DSH-Home\.credentials.yaml")

#: 日报时刻（本地时区）：每天 09:00。
DAILY_HOUR = 9
DAILY_MINUTE = 0

#: 日志格式（简洁 + 中文）。
LOG_FORMAT = "%(asctime)s %(levelname)-5s %(name)s：%(message)s"

#: **M1 不可达**时的日志标记（判据：日志里必须出现这个串）。
SKIPPED_M1_UNREACHABLE = "report_skipped_m1_unreachable"

LOGGER = logging.getLogger("daily_report")

#: 被替换掉的 stdout/stderr 包装器 —— **全局持有**，不许让它被 GC
#: （`TextIOWrapper` 被回收时会**关掉底层 buffer** ⇒ pytest 的捕获临时文件
#: 会因此提前关闭 ⇒ 后续写入报 "I/O operation on closed file"）。
_STDOUT_WRAPPERS: list[Any] = []


def __getattr__(name: str) -> Any:
    """**懒加载** `M1Unreachable`（定义在 `v2.touch.daily` 里 —— 单一真源）。

    为什么用 `__getattr__`：本文件被 `python scripts/daily_report.py` 直接跑时，
    **仓根不在 `sys.path` 上**（只有 `scripts/` 在）⇒ 模块级 `import v2.…` 会炸。
    平时大家写的是 `from v2.touch import daily`（在函数体内）⇒ 那里就能 import。
    """
    if name == "M1Unreachable":
        _ensure_repo_on_path()
        from v2.touch.daily import M1Unreachable

        return M1Unreachable
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _force_utf8_stdout() -> None:
    """把 stdout/stderr 换成 **UTF-8**（Windows 终端默认 GBK ⇒ 汉字会崩）。

    **已经是 UTF-8 的流一律不动** —— pytest 的捕获流就是 UTF-8，
    换掉它反而会把 pytest 的临时文件关掉（真踩过）。
    """
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is None:
            continue
        encoding = (getattr(stream, "encoding", "") or "").lower().replace("-", "")
        if encoding in ("utf8", "utf_8"):
            continue  # 已经是 UTF-8 ⇒ 不动
        buffer = getattr(stream, "buffer", None)
        if buffer is None:
            continue
        try:
            wrapper = io.TextIOWrapper(
                buffer, encoding="utf-8", errors="replace", line_buffering=True
            )
        except (ValueError, OSError):  # pragma: no cover - 极端环境兜底
            continue
        _STDOUT_WRAPPERS.append(wrapper)
        setattr(sys, stream_name, wrapper)


def _ensure_repo_on_path() -> None:
    """把仓根塞进 `sys.path`（直接 `python scripts/daily_report.py` 时用）。"""
    root = str(REPO_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)


# ═══════════════════════ 时区与时间窗口 ═══════════════════════


def _shanghai() -> Any:
    """拿 Asia/Shanghai 时区对象（**本机没有 IANA 库就 fail closed**）。"""
    _ensure_repo_on_path()
    from v2.domain.tz import zone

    return zone("Asia/Shanghai")


def _now(tz: Any) -> datetime:
    """当前时间（带时区）。"""
    return datetime.now(tz)


def yesterday_date(now: datetime) -> str:
    """**昨天**的日期串（`YYYY-MM-DD`，按 `now` 的时区）。

    日报在 09:00 发 ⇒ 09:00 时「昨天」已经完整过完了 —— 这正是"昨天跑了什么"的含义。
    """
    return (now.date() - timedelta(days=1)).isoformat()


def next_9am(now: datetime) -> datetime:
    """**下一个 09:00**（纯函数，不真等）。

    * 当天 09:00 **还没到** ⇒ 就是今天 09:00；
    * 当天 09:00 **已过** ⇒ 明天 09:00；
    * **正好 09:00:00** ⇒ 就是此刻（等 0 秒 ⇒ 立刻发）。

    naive 的 `now` 按 naive 处理（测试里常用 naive 时间）。
    """
    target_today = now.replace(
        hour=DAILY_HOUR, minute=DAILY_MINUTE, second=0, microsecond=0
    )
    if now <= target_today:
        return target_today
    return target_today + timedelta(days=1)


def _date_of_ts(ts: str, tz: Any) -> str | None:
    """事实日志的 `ts` ⇒ **Asia/Shanghai 的日期串**（解析不了 ⇒ `None`）。

    **实现已下沉到 `v2.touch.daily.date_of_ts`**（单一真源）；本函数保留为薄壳
    （既有调用方与测试都按这个名字用）。
    """
    _ensure_repo_on_path()
    from v2.touch import daily

    return daily.date_of_ts(ts, tz)


# ═══════════════════════ 事实日志 → run_id ═══════════════════════


def read_run_ids(fact_log: Path, *, date: str, tz: Any) -> list[str]:
    """从事实日志里取出**这一天**派出去的 `run_id`（**去重 + 保序**）。

    **实现已下沉到 `v2.touch.daily.chain_run_ids`**（TASK-041 取数层），
    本函数保留为薄壳（既有调用方与测试都按这个名字用）。
    """
    _ensure_repo_on_path()
    from v2.touch import daily

    return daily.chain_run_ids(Path(fact_log), date=date, tz=tz)


# ═══════════════════════ 拉取 run 快照 ═══════════════════════


def fetch_runs(
    client: Any,
    run_ids: Sequence[str],
    *,
    on_error: Callable[[str, str], None] | None = None,
) -> list[dict[str, Any]]:
    """逐个 `GET /runs/{id}` ⇒ 快照列表。

    **实现已下沉到 `v2.touch.daily.fetch_runs_by_id`**（TASK-041 取数层），
    本函数保留为薄壳（既有调用方与测试都按这个名字用）。

    **连不上 M1 ⇒ 抛 `M1Unreachable`**（整卡不发）。
    **单个 run 出错（404 / 坏 JSON…）⇒ 跳过那条并回调 `on_error`**。
    """
    _ensure_repo_on_path()
    from v2.touch import daily

    return daily.fetch_runs_by_id(client, run_ids, on_error=on_error)


# ═══════════════════════ 会话 ═══════════════════════


def read_owner_chat(allow_file: Path) -> str:
    """读 `allowed_chat_ids[0]`（**日报发给哪个会话**）。

    读不到 / 名单为空 ⇒ 空串（调用方据此**不发**，不许乱发）。
    """
    try:
        raw = Path(allow_file).read_text(encoding="utf-8-sig")
    except (FileNotFoundError, NotADirectoryError, OSError):
        return ""
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return ""
    if not isinstance(parsed, Mapping):
        return ""
    chats = parsed.get("allowed_chat_ids")
    if not isinstance(chats, (list, tuple)):
        return ""
    for chat_id in chats:
        if isinstance(chat_id, str) and chat_id:
            return chat_id
    return ""


# ═══════════════════════ 日志行 ═══════════════════════


def _log_line(payload: Mapping[str, Any]) -> None:
    """打一行 JSON 日志（机器可读）。"""
    print(json.dumps(dict(payload), ensure_ascii=False), flush=True)


def _skip_line(
    *,
    ts: str,
    date: str,
    reason: str,
    source: str,
    stats: Any = None,
) -> None:
    """「**没发出去**」时的那行日志（口径与成功那行**同字段** ⇒ 好对账）。"""
    payload: dict[str, Any] = {
        "ts": ts,
        "date": date,
        "sent": False,
        "total": 0,
        "succeeded": 0,
        "failed": 0,
        "denied": 0,
        "pending": 0,
        "tokens": 0,
        "source": str(source),
        "reason": reason,
    }
    if stats is not None:
        payload.update(
            {
                "total": stats.total,
                "succeeded": stats.succeeded,
                "failed": stats.failed,
                "denied": stats.denied,
                "pending": stats.pending,
                "tokens": stats.tokens,
            }
        )
    _log_line(payload)


# ═══════════════════════ 主流程 ═══════════════════════


def run_once(
    *,
    date: str,
    client: Any,
    api: Any | None,
    chat_id: str,
    fact_log: Path,
    tz: Any,
    now: datetime,
    dry_run: bool = False,
    source: str = "auto",
) -> int:
    """跑**一次**日报 ⇒ 返回退出码（0 = 成功）。

    * `--dry-run` ⇒ **只打印** stats + 卡片 JSON，**一个字节都不发**；
    * M1 不可达 ⇒ 打印带 `report_skipped_m1_unreachable` 的日志行并返回**非 0**。

    **取数**走 `v2.touch.daily.load_runs`（TASK-041）⇒ 有数据源优先级与兜底。
    """
    _ensure_repo_on_path()
    from v2.touch import daily

    ts = now.isoformat(timespec="seconds")

    errors: list[str] = []

    def _on_error(run_id: str, detail: str) -> None:
        errors.append(f"run {run_id} 取不到：{detail}")

    try:
        snapshots, source_used = daily.load_runs(
            date=date,
            m1_client=client,
            fact_log=Path(fact_log),
            tz=tz,
            source=source,
            on_error=_on_error,
        )
    except daily.M1Unreachable as exc:
        # **不发** —— 宁可今天没有日报，也不发一张"全是 0"的假日报。
        LOGGER.error("%s：M1 不可达 ⇒ 不发日报：%s", SKIPPED_M1_UNREACHABLE, exc)
        _skip_line(
            ts=ts,
            date=date,
            reason=SKIPPED_M1_UNREACHABLE,
            source=str(source),
        )
        return 2
    except daily.M1ListError as exc:
        # **m1 模式下 M1 列表接口出错** ⇒ 不兜底、不发（别拿残缺的数当日报）。
        LOGGER.error("M1 列表接口出错 ⇒ 不发日报：%s", exc)
        _skip_line(
            ts=ts,
            date=date,
            reason="m1_list_error",
            source=str(source),
        )
        return 2
    except ValueError as exc:
        # **入参不对**（比如 `--date` 写错格式）⇒ 明确报错，不发。
        LOGGER.error("日报参数不对 ⇒ 不发：%s", exc)
        _skip_line(ts=ts, date=date, reason="bad_argument", source=str(source))
        return 2

    # **取不到的**（M1 重启后老 run 404）⇒ 算进「总派单」，只进 notes。
    # 兜底口径（chain 日志）下「派出去几件」以事实日志为准；
    # 列表口径下 M1 自己就是账本 ⇒ 没查到的就是没派的。
    unresolved = 0
    if source_used == daily.SOURCE_CHAIN_LOG:
        dispatched = daily.chain_run_ids(Path(fact_log), date=date, tz=tz)
        unresolved = max(len(dispatched) - len(snapshots), 0)

    stats = daily.aggregate(
        snapshots,
        date=date,
        unresolved=unresolved,
        source=source_used,
    )
    if errors:
        stats = dataclasses.replace(stats, notes=stats.notes + tuple(errors[:5]))
    card = daily.render_card(stats)

    if dry_run:
        print("── 统计（dry-run，**不发**）──")
        print(
            json.dumps(
                daily.stats_payload(stats, ts=ts, sent=False),
                ensure_ascii=False,
                indent=2,
            )
        )
        print("── 卡片 JSON ──")
        print(json.dumps(card, ensure_ascii=False, indent=2))
        return 0

    if not chat_id:
        LOGGER.error(
            "不知道发给哪个会话（%s 里没有 allowed_chat_ids）⇒ 不发",
            DEFAULT_ALLOW_FILE,
        )
        _skip_line(
            ts=ts, date=date, reason="no_chat_id", source=source_used, stats=stats
        )
        return 3

    if api is None:
        LOGGER.error("没有发送端 ⇒ 不发")
        return 3

    try:
        message_id = api.send_card(chat_id, card)
    except Exception as exc:  # noqa: BLE001 - 发失败**不重试**（日报晚 1 分钟不如发错）
        LOGGER.error("日报发不出去（**不重试**）：%s: %s", type(exc).__name__, exc)
        _skip_line(
            ts=ts,
            date=date,
            reason=f"send_failed:{type(exc).__name__}",
            source=source_used,
            stats=stats,
        )
        return 4

    LOGGER.info("日报已发：date=%s message_id=%s", date, message_id)
    _log_line(daily.stats_payload(stats, ts=ts, sent=True))
    return 0


def run_loop(
    *,
    client_factory: Callable[[], Any],
    api_factory: Callable[[], Any],
    chat_id: str,
    fact_log: Path,
    tz: Any,
    now_factory: Callable[[], datetime],
    sleep: Callable[[float], None] = time.sleep,
    max_iterations: int | None = None,
    source: str = "auto",
) -> int:
    """常驻：每天 09:00 发一张（**睡到点，非轮询**）。

    **启动补跑**（2026-11-08 事故修复）：进程若在 09:00 之后才起来（重启/断网），
    只要还没到 12:00 且当天应发的日报**没有成功记录** ⇒ 立刻补发一次，
    绝不让 09:00 的日报静默消失。成功一次写 `daily-report.last-sent.txt`。

    `max_iterations` 只给测试用（免得单测里真等到明天）；生产路径是 `None`（永远跑）。
    """
    last_sent_path = Path(fact_log).parent / "daily-report.last-sent.txt"
    lock_path = Path(fact_log).parent / "daily-report.lock"

    def _last_sent() -> str:
        try:
            return last_sent_path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def _attempt(report_date: str, label: str, *, force: bool = False) -> int:
        # 同日已发 ⇒ 绝不再发（2026-11-10 事故：睡醒早 1 秒，同一班次跑了两次）
        if not force and _last_sent() == report_date:
            LOGGER.info("%s：%s 今天已发过（标记=%s）⇒ 跳过，不重复发送", label, report_date, last_sent_path.name)
            return 0
        # 单实例锁（第二道防线）：万一有两个循环实例同时醒来，也只有一个能发
        lock_fd = None
        try:
            lock_fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(lock_fd, str(os.getpid()).encode())
        except FileExistsError:
            try:
                age_s = time.time() - lock_path.stat().st_mtime
            except OSError:
                age_s = 0.0
            if age_s < 600:
                LOGGER.warning("%s：另一个日报实例正在发（锁 %.0fs）⇒ 跳过，避免重复", label, age_s)
                return 0
            try:
                lock_path.unlink()
                lock_fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(lock_fd, str(os.getpid()).encode())
            except OSError:
                LOGGER.warning("%s：清残留锁失败 ⇒ 跳过，避免重复", label)
                return 0
        try:
            return _attempt_locked(report_date, label)
        finally:
            if lock_fd is not None:
                try:
                    os.close(lock_fd)
                except OSError:
                    pass
                try:
                    lock_path.unlink()
                except OSError:
                    pass

    def _attempt_locked(report_date: str, label: str) -> int:
        client = None
        api = None
        try:
            client = client_factory()
            api = api_factory()
        except Exception as exc:  # noqa: BLE001 - 建不出客户端就跳这一轮
            LOGGER.error("%s：建不出客户端（跳过）：%s: %s", label, type(exc).__name__, exc)
            return 1
        if client is None:
            return 1
        try:
            code = run_once(
                date=report_date,
                client=client,
                api=api,
                chat_id=chat_id,
                fact_log=fact_log,
                tz=tz,
                now=now_factory(),
                source=source,
            )
        except Exception as exc:  # noqa: BLE001 - 一轮失败不许拖垮常驻进程
            LOGGER.error("%s：这一轮失败（继续等明天）：%s: %s", label, type(exc).__name__, exc)
            return 1
        if code == 0:
            try:
                last_sent_path.parent.mkdir(parents=True, exist_ok=True)
                last_sent_path.write_text(report_date + "\n", encoding="utf-8")
            except OSError as exc:
                LOGGER.warning("写已发标记失败（不影响已发出的日报）：%s", exc)
            LOGGER.info("%s：%s 已发（标记=%s）", label, report_date, last_sent_path.name)
        else:
            LOGGER.warning("%s：%s 未发出（exit=%s）", label, report_date, code)
        return code

    iterations = 0

    # ── 启动补跑：今天 09:00 已过、未到 12:00、且应发的日报没成功记录 ──
    boot = now_factory()
    catchup_date = yesterday_date(boot)
    nine = boot.replace(hour=9, minute=0, second=0, microsecond=0)
    if boot >= nine and boot.hour < 12 and _last_sent() != catchup_date:
        LOGGER.warning(
            "启动补跑：%s 的日报没有成功记录（last=%r）⇒ 现在补发",
            catchup_date,
            _last_sent(),
        )
        _attempt(catchup_date, "补跑")
        iterations += 1
        if max_iterations is not None and iterations >= max_iterations:
            return 0

    while True:
        now = now_factory()
        target = next_9am(now)
        wait_s = max((target - now).total_seconds(), 0.0)
        LOGGER.info(
            "下一次日报：%s（%.0f 秒后）", target.isoformat(timespec="seconds"), wait_s
        )
        try:
            sleep(wait_s)
        except Exception as exc:  # noqa: BLE001 - 睡不好也不许把常驻进程搞崩
            LOGGER.warning("睡不到点（%s: %s）⇒ 继续", type(exc).__name__, exc)

        # 睡醒可能**略早**（实测提前约 1 秒）⇒ 补睡到点，否则会把同一班次跑两次
        for _ in range(120):
            remain = (target - now_factory()).total_seconds()
            if remain <= 0:
                break
            sleep(min(remain, 1.0))

        report_date = yesterday_date(now_factory())
        _attempt(report_date, "定时")
        iterations += 1
        if max_iterations is not None and iterations >= max_iterations:
            return 0


# ═══════════════════════ CLI ═══════════════════════


def build_parser() -> argparse.ArgumentParser:
    """造参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="daily_report.py",
        description="每日 09:00 日报卡（老板视角；数字全部来自 M1 账本）",
    )
    parser.add_argument(
        "--credentials",
        default=str(DEFAULT_CREDENTIALS),
        help=f"凭据文件（缺省 {DEFAULT_CREDENTIALS}）",
    )
    parser.add_argument(
        "--allow",
        default="",
        help="白名单文件（缺省 <仓根>/var/feishu-allow.json）",
    )
    parser.add_argument(
        "--fact-log",
        default="",
        help="事实日志（缺省 <仓根>/var/feishu-chain.jsonl）",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        help="日志级别（INFO / DEBUG / …）",
    )
    parser.add_argument(
        "--source",
        default="auto",
        choices=["auto", "m1", "chain"],
        help="取数模式：auto=先 M1 账本列表、不可用则退回任务日志（缺省）；"
             "m1=优先 M1 列表接口（接口不存在时仍退回任务日志）；"
             "chain=只用任务日志（旧口径）",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="**只打印** stats + 卡片 JSON，不发",
    )
    mode.add_argument(
        "--once",
        action="store_true",
        help="聚合 + 真发一张到 owner chat",
    )
    mode.add_argument(
        "--loop",
        action="store_true",
        help="常驻：每天 09:00 发（睡到点，非轮询）",
    )
    parser.add_argument(
        "--date",
        default="",
        help="统计哪一天（YYYY-MM-DD；缺省 = 昨天）",
    )
    return parser


def _build_client(config: Any) -> Any:
    """构造 M1 客户端（**真 HTTP** —— `stub=False`）。"""
    _ensure_repo_on_path()
    from v2.bridge.client import M1Client

    return M1Client(config.m1_base_url, stub=False)


def _build_api(config: Any) -> Any:
    """构造飞书发送端。"""
    _ensure_repo_on_path()
    from v2.touch.feishu_api import FeishuApi

    return FeishuApi(config.app_id, config.app_secret)


def _load_config(args: argparse.Namespace) -> Any:
    """读配置（凭据文件 / 白名单文件 / 环境变量）。"""
    _ensure_repo_on_path()
    from v2.touch.config import load_config_with_dir

    return load_config_with_dir(
        data_dir=VAR_DIR,
        credentials=Path(args.credentials),
        allow_file=Path(args.allow) if args.allow else None,
    )


def main(
    argv: list[str] | None = None,
    *,
    client: Any = None,
    api: Any = None,
    chat_id: str | None = None,
    now: datetime | None = None,
    now_factory: Callable[[], datetime] | None = None,
) -> int:
    """入口。

    **注入点**（给单测用）：`client` / `api` / `chat_id` / `now` / `now_factory`
    —— 给了就**不构造真对象**（单测因此能断言「发了几张卡」而不碰真飞书）。
    """
    _force_utf8_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, str(args.log_level).upper(), logging.INFO),
        format=LOG_FORMAT,
    )

    _ensure_repo_on_path()
    tz = _shanghai()

    def _clock() -> datetime:
        if now_factory is not None:
            return now_factory()
        if now is not None:
            return now
        return _now(tz)

    fact_log = Path(args.fact_log) if args.fact_log else DEFAULT_FACT_LOG
    allow_file = Path(args.allow) if args.allow else DEFAULT_ALLOW_FILE

    real_client = client
    real_api = api

    if args.loop:
        config = None
        if real_client is None or real_api is None:
            config = _load_config(args)
        target_chat = chat_id if chat_id is not None else read_owner_chat(allow_file)
        return run_loop(
            client_factory=(
                (lambda: real_client)
                if real_client is not None
                else (lambda: _build_client(config))
            ),
            api_factory=(
                (lambda: real_api)
                if real_api is not None
                else (lambda: _build_api(config))
            ),
            chat_id=target_chat,
            fact_log=fact_log,
            tz=tz,
            now_factory=_clock,
            source=str(args.source),
        )

    report_date = str(args.date) if args.date else yesterday_date(_clock())

    # **dry-run 不需要发送端** ⇒ 不建它（也就不用碰凭据）。
    need_api = not args.dry_run
    if real_client is None or (need_api and real_api is None):
        config = _load_config(args)
        if real_client is None:
            real_client = _build_client(config)
        if need_api and real_api is None:
            real_api = _build_api(config)

    target_chat = chat_id if chat_id is not None else read_owner_chat(allow_file)

    return run_once(
        date=report_date,
        client=real_client,
        api=real_api,
        chat_id=target_chat,
        fact_log=fact_log,
        tz=tz,
        now=_clock(),
        dry_run=bool(args.dry_run),
        source=str(args.source),
    )


if __name__ == "__main__":
    raise SystemExit(main())
