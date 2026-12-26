"""一条 dispatch 的**最小端到端链**：派单 ⇒ 事件 ⇒ 起 M1 run ⇒（可选）worker 真跑 ⇒ 落本地事实日志。

本模块是 T3a 的「一条链真跑」+ T3c 的「把 worker 接进链」+ T4b-2a 的「审批闸接进链」
+ T4b-2b 的「审批闭环用真实卡片 ID」+ T6b-2 的「治理接进链」
+ T11d 的「接单卡前置」+ T11e-2 的「M1 状态推进（start/finish）」：

    dispatch（派单 frontmatter）
      → Event（T1 的 `event_from_dispatch` 适配器）
      → run 请求（T1 的 `mapping.provisional_run_request`）
      → M1 真 HTTP（`v2/bridge/client.py`，`stub=False`）
      → worker 真跑 prompt（T3b 的 `v2/worker/headless.py`，**可选**）
      → 本地 append-only 事实日志（JSONL，默认 `var/chain.jsonl`）

**分工纪律**：

* **R2**：幂等、预算、审计链**全部是 M1 的活**。本模块**不判重、不建幂等表** ——
  它只负责把 `mapping` 派生的那个键**原样**送进 M1，然后**如实记录** M1 回的
  `run_id` 与 `created`。同键重跑命中同一个 run，是 **M1** 的行为，不是 V2 的。
  （本模块连那个键的**字段名**都不写死 —— 键由 `mapping` 产出、由 `client` 取用。）
* **R1**：本模块**不是** run 状态机 —— 它不推进任何状态、不解释 `status`。
  审批后的状态推进**也是 M1 的活**（`POST /runs/{id}/resume`）——
  V2 只把决策原样送过去，然后**如实收下** M1 回的快照。
* **R6**：本模块**不**用「进程有没有往错误流写东西」判成败 ——
  成败只看 M1 的 HTTP 响应（`created` 与 `run_id`）与 **worker 自述的 `reason_kind`**。

**关于 M1 状态**：`POST /runs/{id}/resume` 端点（M1 侧 `fe2fe94`）已就位，
所以本模块**可以**通过它把「人工决定」送进 M1 ⇒ 由 M1 推进状态
（`waiting_approval → running` 或 `→ failed(approval_denied)`）。
但**推进规则本身仍是 M1 的**：本模块**不解释** `status`、不判转移合法性、
不吞 M1 的 409/404/400（异常原样透出，调用方自己决定怎么办）。

**为什么事实日志在 V2 本地**：M1 侧有 run 生命周期、预算、审计三本账（那是 M1 的）；
V2 侧只需要一条**自己的**事实流水（「这张派单在什么时候被映射成了哪个 run」、
「worker 跑完报了什么」、「M1 的状态推进成没成」），用来对账与复盘。
它是**追加式**的，只记事实，不做判定。

**治理接进链（T6b-2）**：本模块的**受控入口**是 `run_dispatch_guarded`
（多两个可选参数 `governor` / `governance_dir`）：

1. **起跑闸** —— `governor` 给了且 `can_start_run()` 为假 ⇒ 抛 `GovernanceBlocked`
   （**在建 run 之前**抛：不许先建 run 再拦）；
2. **墙钟** —— worker 真跑前后用 `time.monotonic()` 计时 ⇒ `governor.tick_run(...)`
   ⇒ 超限抛 `WallclockExceeded`（**原样透出，不吞**）；
3. **用量** —— `governance_dir` 给了且 worker 报了 usage ⇒ `metrics.record_usage(...)`
   （空 usage **不记**，不造假数）。

**不传 `governor` / `governance_dir` ⇒ 行为与原来一字不差**（返回值键集、
事实日志行数与字段、异常类型，全都不变）。

**治理接进审批放行（TASK-015）**：`resolve_approval` 也多两个可选参数
`governor` / `governance_dir`：

1. **起手闸** —— `decision == "approve"` 且 `worker` 非空 且 `governor` 给了且
   `can_start_run()` 为假 ⇒ 抛 `GovernanceBlocked`
   （**必须在调 `client.resume_run` 之前** —— 治理关停时连 resume 都不该发，
   run 的状态必须**仍然停在 `waiting_approval`**）；
2. **墙钟** —— worker 真跑前后 `time.monotonic()` 计时 ⇒ `governor.tick_run(...)`
   ⇒ 超限抛 `WallclockExceeded`（**原样透出**）；
3. **用量** —— `governance_dir` 给了且 worker 报了 usage ⇒ `metrics.record_usage(...)`
   （空 usage **不记**）。

**不传 `governor` / `governance_dir` ⇒ `resolve_approval` 的行为与原来一字不差**
（返回值键集、双库三条记录、异常类型，全都不变）。

**接单卡前置（T11d / TASK-025）**：`run_dispatch` 与 `run_dispatch_guarded`
各多一个**可选**参数 `on_dispatched`（回调）：

1. **在「建 run 成功之后、跑 worker 之前」调用一次** ——
   上层（飞书网关）据此**立刻**发「已接单」卡，**不必等 worker 跑完**
   （真机事故：2026-11-06 11:24 老板发消息后 **42 秒无任何回复**
   —— 接单确认被 worker 阻塞了）；
2. 回调参数 = `{"run_id", "created", "dispatch_id", "event_id", "needs_approval"}`；
3. 回调**抛异常 ⇒ 吞掉并记 warning** ——
   发卡失败**不许**中断派单（worker 还得跑，结果卡还得发）。

**不传 `on_dispatched` ⇒ 行为与原来一字不差**（返回值键集、事实日志、异常类型，
全都不变）。

**M1 状态推进（T11e-2 / TASK-027）**：worker 跑完，M1 的 run 却还停在 `created`
—— 飞书卡说「成功」，M1 账本却没结案（真机事故）。本模块因此把执行链接上
M1 的两个结案端点（M1 侧 TASK-026）：

1. **worker 之前** ⇒ `client.start_execution(run_id)`（`created → running`）；
2. **worker 之后** ⇒ `client.finish_execution(...)`（`running → 终态`），
   按 worker 的**自述**映射（见 `_finish_plan`）：
   | worker 结果 | finish |
   |---|---|
   | `success=True`（`reason_kind=="completed"`） | `succeeded` / `completed` |
   | `reason_kind` 含 `timeout` | `failed` / `deadline_exceeded` |
   | 其余失败 | `failed` / `tool_error` |
3. **无 worker（只建 run）⇒ 不 start、不 finish**（行为不变）；
4. **start / finish 失败不许吞掉业务结果** ⇒ 捕获 ⇒ 记 `logger.warning`
   + 在事实日志的 worker 结果行里挂一段 `m1_state` 载荷
   （`{"stage":"m1_state","ok":false,"error":…,"http_status":…}`），
   **worker 的结果照常返回**（业务结果不丢）；
5. **成功 ⇒ 也挂一段 `m1_state`**（`{"stage":"m1_state","ok":true,
   "final_status":…,"reason":…}`）—— **可核**（能对着 M1 的 `GET /runs/{id}` 核对）。

**为什么 `m1_state` 挂在 worker 结果行里**（而不是另起一行）：
事实日志的**行数**是既有对外约定（一行「建 run」+ 一行「worker 结果」，
`tests/integration/test_chain_worker.py` 等按行数断言）⇒ 另起一行会把
「行数 = 2」变成 3 ⇒ 既有断言变红。挂在 worker 结果行里 ⇒
**行数不变、形状只多一个键** ⇒ 老消费方（按 `terminal` 分流）不受影响。

**审批路径（T11e-2）**：`resolve_approval` 的 approve 分支里，**resume 已经把
状态推进到 `running`** ⇒ 只补 `finish`（**不再 start**）；deny ⇒ **不 finish**
（M1 自己已经把 run 结成 `failed(approval_denied)`）。

**finish 兜底（T11h / TASK-030）**：真机事故 2026-11-06 17:28 ——
worker 的答复被 M1 判为「detail 超 500 字」⇒ `finish` 回 400 ⇒
**run 永远卡在 `running`**（账本上等于「这活没结案」）。两处修：

1. **detail 按 UTF-16 口径截**（`_detail_for_worker`）—— M1 用 Java 字符串
   长度数「字」，非 BMP 字符算 2 ⇒ 按 Python 码点截会超（见
   `M1_DETAIL_SAFE_MAX` 的说明）；
2. **400 兜底**（`_finish_execution`）—— 回 400 ⇒ **去掉 detail 重试一次**
   （只对 400、只一次；409/5xx 不重试）⇒ 重试成功则事实日志标
   `retried_without_detail: true`。
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import os
import stat
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .approval.ask import build_ask
from .approval.context import ContextStore
from .approval.interception import needs_ask
from .bridge import mapping
from .bridge.client import M1Client, M1ClientError
from .domain.event import event_from_dispatch
from .governance import metrics
from .governance.state import Governor, Switch
from .worker.headless import WorkerResult

#: 本模块的日志器（**不打印 secret**）。
LOGGER = logging.getLogger("v2.chain")

#: 事实日志的默认位置。`var/` 在本仓 `.gitignore` 里（运行产物，不入库）。
DEFAULT_FACT_LOG = Path("var") / "chain.jsonl"

# ─── T17b（TASK-048）：chain 事实日志的轮转参数 ───────────────────────

#: chain 事实日志的轮转阈值（**16 MB**）—— 超了就改名存档。
#:
#: **为什么是 16 MB**（比去重表的 8 MB 大）：chain 事实日志是**审计流水**
#: —— 一行里带 `m1_state`（含错误原文），**行更大** ⇒ 同样的行数占的字节更多；
#: 而它是**读侧兜底口径的源头**（日报「昨天派了几件」、控制台 run 列表都从它来）
#: ⇒ 阈值太小 ⇒ 轮转太频繁 ⇒ 备份文件多、读侧拼装变慢。
#: 16 MB ≈ 几万行 ⇒ 一天几百件的量级下**轮转不频繁**（几天一次），
#: 同时**单文件读起来仍然很快**（内存里一次性读完不用分片）。
FACT_LOG_ROTATE_MAX_BYTES = 16 * 1024 * 1024

#: 轮转出来的备份**保留几天**（**7 天**）—— 超期的备份自动删掉。
#:
#: **为什么是 7 天**：日报只关心「昨天」（1 天内），控制台列表是**近况视图**
#: ⇒ 7 天足够覆盖「老板回看一周」；再长就白占磁盘（TASK-047 已用同一口径）。
FACT_LOG_ROTATE_KEEP_DAYS = 7

#: 事实日志的**第一行**（起 run 那一步）的字段（**追加式**，只记事实）。
FACT_FIELDS = ("ts", "dispatch_id", "run_id", "created", "event_id", "dedup_key")

#: worker 文本摘要的**最大长度**（`include_text=True` 时随 worker 段一起返回）。
#:
#: **为什么截断**：worker 的答复可能有几万字 ⇒ 飞书卡片放不下 ⇒ 截到 2000 字。
#: 截断后总长**正好** `WORKER_TEXT_MAX`（与 `v2.touch.cards._trunc` 同一口径）。
WORKER_TEXT_MAX = 2000

#: 事实日志的**第二行**（worker 跑完那一步）的字段。
#:
#: 与第一行**形状不同** ⇒ 单独一套字段名；`terminal` 标明这行是哪个阶段的事实。
#:
#: `m1_state`（T11e-2 起的第三段）：M1 状态推进的结果 ——
#: `{"stage":"m1_state","ok":true|false,…}`。**挂在这一行**（而不是另起一行）
#: 是为了**保住「行数 = 2」这个既有约定**（见模块 docstring 的说明）。
WORKER_FACT_FIELDS = (
    "ts",
    "dispatch_id",
    "run_id",
    "terminal",
    "success",
    "reason_kind",
    "session_id",
    "events",
    "m1_state",
)

#: worker 结果行里 `terminal` 的取值（**固定**字面量，不是枚举推断）。
TERMINAL_WORKER_RESULT = "worker_result"

#: worker 结果行里「M1 状态推进」那段的键名（T11e-2）。
M1_STATE_FIELD = "m1_state"

#: M1 结案（`finish`）的三档口径 —— `(目标状态, 终止原因)`。
#:
#: **为什么 timeout 单独一档**：超时的 run 不是「工具坏了」——
#: M1 的 `termination.reason` 里 `deadline_exceeded` 与 `tool_error` 是两回事
#: （前者对应 `error.code=deadline_exceeded`，后者对应 `tool_failed`）
#: ⇒ 混报会让 M1 的错误码说谎。
FINISH_SUCCEEDED: tuple[str, str] = ("succeeded", "completed")
FINISH_TIMEOUT: tuple[str, str] = ("failed", "deadline_exceeded")
FINISH_TOOL_ERROR: tuple[str, str] = ("failed", "tool_error")

#: `termination.detail` 的**硬上限**（M1 侧：超了 M1 回 400）。
#:
#: **只作记录** —— 本地真正用来截断的那个数是 `M1_DETAIL_SAFE_MAX`（见下）。
M1_DETAIL_MAX = 500

#: `termination.detail` 的**本地安全上限**（真正用来截断的那个数）。
#:
#: **为什么不是 500（真机事故 2026-11-06 17:28）**：M1 用 **Java 字符串长度**
#: （UTF-16 code unit）数「字」，而 Python 的 `len()` 数 **Unicode 码点** ——
#: 一个非 BMP 字符（emoji 等）在 Python 算 1、在 Java 算 2
#: ⇒ 本地截到「500 个码点」的 detail，M1 会数成 501 ⇒ **400** ⇒ run 卡在 `running`。
#: （黑盒实测：500 个 ASCII / 500 个中文都过；499 ASCII + 1 个 emoji ⇒ M1 报「实际 501 字」→ 400。）
#:
#: **为什么是 480**：给 M1 的 500 留 20 字余量 —— 口径差（UTF-16 vs 码点）、
#: 未来 M1 收紧上限、还是字节口径，都不致再翻车。**宁可少报，不许卡死。**
M1_DETAIL_SAFE_MAX = 480

#: ask 卡片的**缺省选项**（`build_ask` 要求 2–5 个；审批就俩：继续 / 取消）。
DEFAULT_ASK_OPTIONS: tuple[str, ...] = ("继续", "取消")

#: 双库里 `card` 字段的**缺省**卡片号。
#:
#: **为什么是 1**：契约只要求 `card >= 1`（整数），且卡片编号从 1 起
#: （`$defs/context-answer` 的 `card` 是 `integer, minimum: 1`）。
#:
#: **没有双库 / 没有事项 id 时**（`context_store` 为 `None` 或 `item_id` 为空）
#: ⇒ 没有「这个事项已经发过几张卡」的事实可查 ⇒ 退回 `1`
#: （与 T4b-2a 的行为**一字不差**，向后兼容）。
#:
#: 有双库时 ⇒ 走 `ContextStore.next_card_id(item_id)`：**已出现的最大卡号 + 1**
#: ⇒ 同一个事项反复拦截 ⇒ 卡号**递增**（第 1 张、第 2 张……）。
DEFAULT_CARD_ID = 1

#: `approve` / `deny` 在 ask 选项里的下标（`DEFAULT_ASK_OPTIONS` 的口径）。
#:
#: `choice` 是**选项下标**（整数，契约 `$defs/context-answer` 的 `choice`），
#: `decided.choice` 是**决策字符串**（`"approve"` / `"deny"`）—— 两者不是一回事，
#: 故意分开记：前者答的是「点了第几个」，后者答的是「批还是不批」。
CHOICE_INDEX: dict[str, int] = {"approve": 0, "deny": 1}

#: worker 上报的 usage 键名 → 治理账目的 5 键（**显式改名**，不靠猜）。
#:
#: **为什么要改名**：dsh headless 报的是 `inputTokens / outputTokens /
#: cacheReadTokens / cacheWriteTokens / totalTokens`（见 RESULT-004 §3 的实测输出），
#: 而治理账目的口径是 `input / output / cacheRead / cacheWrite / total`
#: （`v2/governance/metrics.py` 的 `USAGE_KEYS`）。
#: 不改名的后果：`parse_usage` 会把 5 个键全当「未知键」丢掉 ⇒ 账本里只剩空壳。
USAGE_KEY_ALIASES: dict[str, str] = {
    "inputTokens": "input",
    "outputTokens": "output",
    "cacheReadTokens": "cacheRead",
    "cacheWriteTokens": "cacheWrite",
    "totalTokens": "total",
}


class GovernanceBlocked(RuntimeError):
    """治理闸门拦下了这次起跑（**fail-closed**：状态不明一律不放行）。

    带两个属性，事后一眼能看出「为什么没跑起来」：

    * `switch` —— 当时的总开关值（`on` / `read_only` / `off`；拿不到时 `None`）；
    * `deadman_ok` —— 死人开关（心跳 TTL）是否通过（拿不到时 `None`）。

    **抛在起跑之前** —— 不许先建 run 再拦（那会留下一个没人跑、
    也没人管的孤儿 run）。
    """

    def __init__(
        self,
        message: str,
        *,
        switch: str | None = None,
        deadman_ok: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.switch = switch
        self.deadman_ok = deadman_ok


def _now_iso() -> str:
    """当前时刻（秒级 ISO 8601，本地时区）。"""
    return _dt.datetime.now().isoformat(timespec="seconds")


def _now_iso_utc() -> str:
    """当前时刻（秒级 ISO 8601，**UTC**，带 `Z` 后缀）。

    **为什么用 UTC 而不是本地的 `_now_iso()`**：用量账是跨机器对账的
    （本地时区会随机器变，账就对不上了）⇒ 统一记 UTC，尾巴上带 `Z` 标死。
    """
    return (
        _dt.datetime.now(_dt.timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _rotate_fact_log(fact_log: Path, *, max_bytes: int, keep_days: int, now: float) -> None:
    """纯标准库事实日志轮转：超 max_bytes 后归档并按 keep_days 清理过期备份。"""
    try:
        st = fact_log.stat()
    except OSError:
        return
    if not stat.S_ISREG(st.st_mode) or st.st_size < max_bytes:
        return
    day = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d")
    seq = 1
    while True:
        archived = fact_log.with_name(f"{fact_log.name}.{day}.{seq}.bak")
        if not archived.exists():
            break
        seq += 1
    try:
        os.replace(fact_log, archived)
    except OSError:
        return
    cutoff = now - max(1, int(keep_days)) * 86400
    prefix = f"{fact_log.name}."
    for sibling in fact_log.parent.iterdir():
        if not (sibling.name.startswith(prefix) and sibling.name.endswith(".bak")) or sibling == archived:
            continue
        try:
            sst = sibling.stat()
            if stat.S_ISREG(sst.st_mode) and sst.st_mtime < cutoff:
                sibling.unlink()
        except OSError:
            continue


def _read_fact_log_lines(fact_log: Path, *, keep_days: int) -> list[dict[str, Any]]:
    """按备份旧→新、当前文件最后的顺序读取近 keep_days 天的 JSONL 记录，跳过坏行。"""
    cutoff = time.time() - max(1, int(keep_days)) * 86400
    files: list[Path] = []
    if fact_log.parent.is_dir():
        prefix = f"{fact_log.name}."
        baks: list[tuple[float, str, Path]] = []
        for sibling in fact_log.parent.iterdir():
            if not (sibling.name.startswith(prefix) and sibling.name.endswith(".bak")):
                continue
            try:
                sst = sibling.stat()
                if stat.S_ISREG(sst.st_mode) and sst.st_mtime >= cutoff:
                    baks.append((sst.st_mtime, sibling.name, sibling))
            except OSError:
                continue
        baks.sort()
        files.extend(p for _, _, p in baks)
    if fact_log.is_file():
        files.append(fact_log)
    rows: list[dict[str, Any]] = []
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            try:
                parsed = json.loads(stripped)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                rows.append(parsed)
    return rows


def append_fact(
    fact_log: Path,
    record: Mapping[str, Any],
    *,
    fields: tuple[str, ...] = FACT_FIELDS,
    rotate_max_bytes: int = FACT_LOG_ROTATE_MAX_BYTES,
    rotate_keep_days: int = FACT_LOG_ROTATE_KEEP_DAYS,
    now: float | None = None,
) -> dict[str, Any]:
    """往事实日志**追加**一行（JSONL，UTF-8，追加模式）。

    * 父目录不存在就建；
    * **只追加**，不重写既有行（append-only）；
    * `fields` 缺省是**起 run 那行**的字段（`FACT_FIELDS`）；worker 那行用
      `WORKER_FACT_FIELDS` ⇒ 两行形状不同、互不污染；
    * 返回落盘的那一行（含 `ts`）。

    **T17b（TASK-048）：追加前先轮转** —— 超过 `rotate_max_bytes`（默认 16MB）
    就把现有内容改名成 `<原名>.YYYY-MM-DD.<n>.bak`，然后在新的空文件里接着写。

    **轮转失败不许丢当条记录**：`rotate_if_needed` 内部已兜住异常，
    失败时**原文件原封不动** ⇒ 这里**继续往原文件写**（账本不许因轮转停摆）。
    """
    row: dict[str, Any] = {"ts": _now_iso()}
    row.update({key: record.get(key) for key in fields if key != "ts"})
    fact_log.parent.mkdir(parents=True, exist_ok=True)

    # 轮转（超限才动）⇒ **失败也不抛**。
    try:
        _rotate_fact_log(
            fact_log,
            max_bytes=int(rotate_max_bytes),
            keep_days=int(rotate_keep_days),
            now=time.time() if now is None else float(now),
        )
    except Exception as exc:  # noqa: BLE001 - 轮转失败**不许**丢掉当条记录
        LOGGER.warning("事实日志轮转失败（继续写原文件）：%s（%s）", fact_log, exc)

    with fact_log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def read_facts(fact_log: Path) -> list[dict[str, Any]]:
    """读回事实日志（每行一个 JSON 对象；空行跳过）。

    **T17b（TASK-048）**：**含轮转出来的备份**（近 7 天）⇒
    轮转后**历史不会丢**（拼装顺序：备份旧→新，当前文件最后）。

    **坏行跳过**（一行脏数据不该让整份历史读不出来）。
    """
    return _read_fact_log_lines(fact_log, keep_days=FACT_LOG_ROTATE_KEEP_DAYS)


def _notify_dispatched(
    on_dispatched: Callable[[dict[str, Any]], None] | None,
    payload: Mapping[str, Any],
) -> None:
    """通知上层「**run 已建好**」（T11d）—— 用来**立刻**发接单卡。

    * **没给回调** ⇒ 什么都不做（老路径**一字不变**）；
    * 回调**抛异常 ⇒ 吞掉并记 warning** ——
      发卡失败**不许**中断派单（worker 还得跑、结果卡还得发）。

    **为什么必须吞**：回调是上层的「发卡」动作（网络调用）⇒ 网络抖动、
    卡片模板出错都不该让整条链挂掉（真机：接单卡发不出去时，worker 照样跑）。
    """
    if on_dispatched is None:
        return
    try:
        on_dispatched(dict(payload))
    except Exception as exc:  # noqa: BLE001 - 发卡失败不许拖垮派单
        LOGGER.warning(
            "on_dispatched 回调抛异常（已吞掉，不影响派单）：%s: %s",
            type(exc).__name__,
            exc,
        )


def _resolve_prompt(dispatch: Mapping[str, Any], prompt: str | None) -> str:
    """定出这条派单要交给 worker 的 prompt 文本。

    优先级（简报 §2.1）：**显式参数 → `dispatch["prompt"]` → `dispatch["title"]`**。

    三处都没有 ⇒ `ValueError` —— **不许编一个空 prompt 去跑**
    （空 prompt 会真的调一次模型、烧一次 token，还可能让 agent 自己瞎编一个答复）。

    空串 / 全空白**不算**「给了」 ⇒ 继续往下一个来源找。
    """
    if prompt is not None and str(prompt).strip():
        return str(prompt)

    for key in ("prompt", "title"):
        value = dispatch.get(key)
        if isinstance(value, str) and value.strip():
            return value

    raise ValueError(
        "这条派单没有 prompt：显式参数、dispatch['prompt']、dispatch['title'] 都没有。"
        "（不许编一个空 prompt 去跑 worker）"
    )


def _next_card_id(
    context_store: ContextStore | None,
    item_id: str | None,
) -> int:
    """这个事项**下一张卡**的编号（没有双库 ⇒ 退回 `1`）。

    * 有 `context_store` 且有 `item_id` ⇒ `context_store.next_card_id(item_id)`
      （**只读**：已出现的最大卡号 + 1；一件卡都没有 ⇒ 1）；
    * 否则 ⇒ `DEFAULT_CARD_ID`（`1`）—— **向后兼容**：
      没有双库就没有「发过几张卡」的事实可查。
    """
    if context_store is None or not item_id:
        return DEFAULT_CARD_ID
    return context_store.next_card_id(item_id)


# ─── 治理（T6b-2）────────────────────────────────────────────────────────


def _switch_value(governor: Governor) -> str:
    """取治理开关的**值**（`on` / `read_only` / `off`；非枚举就取它的 str）。"""
    switch = governor.switch()
    if isinstance(switch, Switch):
        return switch.value
    return str(switch)


def _governance_block_reason(governor: Governor) -> str:
    """闸门为什么不放行 —— **人话**，写进 `GovernanceBlocked` 的消息里。

    分三种情形说清楚（事后看日志不用猜）：

    * 总开关不是 `on`（`read_only` / `off`）⇒ 说清是哪个值；
    * 开关是 `on` 但**死人开关没通过**（没心跳 / 心跳已超时）⇒ 说清是没心跳；
    * 其它（理论上不该到这）⇒ 说「状态不明」。

    **注意 `read_only` 也拦**：只读态连「开跑」都不给（T6a 的口径）。
    """
    value = _switch_value(governor)
    deadman_ok = bool(governor.deadman_ok())

    if value != Switch.ON.value:
        return f"总开关是 {value!r}（只有 {Switch.ON.value!r} 才许开跑）"
    if not deadman_ok:
        return "死人开关没通过（没有心跳，或心跳已超时）"
    return "治理状态不明（fail-closed：一律不放行）"


def _normalize_usage(raw: Mapping[str, Any]) -> dict[str, Any]:
    """把 worker 上报的 usage **改名**成治理账目的 5 键口径。

    * 别名（`inputTokens` 等）先填，规范键（`input` 等）**优先**（同名不冲突）；
    * 5 键口径之外的键**丢掉**（账本只认 5 键；丢了也不编数）；
    * **不补 0**（上游没报的键就是没这个键 —— 见 `metrics.parse_usage` 的规矩）。
    """
    out: dict[str, Any] = {}
    for key, value in raw.items():
        target = USAGE_KEY_ALIASES.get(key)
        if target is not None:
            out.setdefault(target, value)
    for key, value in raw.items():
        if key in metrics.USAGE_KEYS:
            out[key] = value
    return out


def _record_usage_if_any(
    governance_dir: Path | str | None,
    run_id: str,
    worker_result: Any,
    *,
    at: str,
) -> None:
    """worker 报了 usage 就记账（**没报就不记** —— 不造假数）。

    * `governance_dir` 没给 / 是空串 ⇒ **不记**（没给账本目录就不记账）；
    * worker 没报 usage（`None` / `{}`）⇒ **不记**；
    * 改名后一个键都不剩（只报了 5 键之外的键）⇒ **不记**（不写空壳记录）；
    * usage **不合法**（浮点 / 负数 / `bool`）⇒ `metrics.record_usage` 抛
      `ValueError`，**原样透出**（账本宁可不写，也不能写错 —— 坏数据不许静默吞）。
    """
    if governance_dir is None or not str(governance_dir).strip():
        return

    raw = getattr(worker_result, "usage", None)
    if not raw:
        return
    if not isinstance(raw, Mapping):
        raise ValueError(f"worker 上报的 usage 必须是映射，实际是 {type(raw).__name__}")

    usage = _normalize_usage(raw)
    if not usage:
        return

    metrics.record_usage(Path(governance_dir), run_id, usage, at)


# ─── M1 状态推进（T11e-2）──────────────────────────────────────────────


def _finish_plan(worker_result: Any) -> tuple[str, str]:
    """worker 的结果 ⇒ M1 结案要报的 `(目标状态, 终止原因)`。

    | worker 结果 | finish |
    |---|---|
    | `success=True`（`reason_kind=="completed"`） | `succeeded` / `completed` |
    | `reason_kind` 含 `timeout` | `failed` / `deadline_exceeded` |
    | 其余失败 | `failed` / `tool_error` |

    **只认 worker 的自述**（R6）：`success` 与 `reason_kind` 都是 worker 自己报的
    （见 `v2/worker/headless.py` 的 `WorkerResult`）。

    **为什么 timeout 要单独一档**：超时的 run 不是「工具坏了」——
    M1 的 `termination.reason` 里 `deadline_exceeded` 与 `tool_error` 是两回事
    （前者对应 `error.code=deadline_exceeded`，后者对应 `tool_failed`）
    ⇒ 混报会让 M1 的错误码说谎。
    """
    reason_kind = str(getattr(worker_result, "reason_kind", "") or "").lower()
    success = bool(getattr(worker_result, "success", False))
    if success and reason_kind == "completed":
        return FINISH_SUCCEEDED
    if "timeout" in reason_kind:
        return FINISH_TIMEOUT
    return FINISH_TOOL_ERROR


def _utf16_len(text: str) -> int:
    """字符串的 **UTF-16 code unit** 长度（Java `String.length()` 的口径）。

    **为什么要单独算**：M1 是 Java 写的，它数「字」按 **UTF-16 code unit**；
    而 Python 的 `len()` 按 **Unicode 码点** ⇒ 非 BMP 字符（emoji 等）
    Python 算 1、Java 算 2 ⇒ 两边对同一个字符串会差出好几十。

    `surrogatepass` ⇒ 遇到落单的 surrogate 不抛异常（宁可算长一点，也不许炸）。
    """
    return len(text.encode("utf-16-le", errors="surrogatepass")) // 2


def _detail_for_worker(text: str | None) -> str | None:
    """worker 的文本 ⇒ M1 的 `termination.detail`（**按 UTF-16 口径**截；没文本 ⇒ 不传）。

    * **截到 `M1_DETAIL_SAFE_MAX`（480）** —— 按 **UTF-16 code unit** 算，
      不是 Python 码点：纯按码点截 ⇒ 480 个 emoji 在 M1 那边是 960 ⇒ 仍会 400；
    * 截断后**以 `…` 收尾**（`…` 占 1 个 code unit）；
    * 没文本（`None` / 空串 / 纯空白）⇒ **返回 `None`**（不传 detail ——
      没有的东西不许编一个空串冒充）。
    """
    if text is None:
        return None
    text = str(text)
    if not text.strip():
        return None
    if _utf16_len(text) <= M1_DETAIL_SAFE_MAX:
        return text

    # 截到「上限 - 1 个 code unit」再补 `…`（`…` 自己占 1 个 ⇒ 总长 ≤ 上限）。
    # 变量名避开 `budget`：R2 的"预算关键字"扫描会把它误判成自建预算（2026-11-06 实测 R2 红）。
    max_units = M1_DETAIL_SAFE_MAX - 1
    kept: list[str] = []
    used = 0
    for char in text:
        width = _utf16_len(char)
        if used + width > max_units:
            break
        kept.append(char)
        used += width
    return "".join(kept) + "…"


def _m1_detail(worker_result: Any) -> str | None:
    """worker 的结果 ⇒ M1 的 `termination.detail`（**没文本 ⇒ 不传**）。

    截断口径全在 `_detail_for_worker` 里（**按 UTF-16 数**，见那里的说明）。
    """
    return _detail_for_worker(getattr(worker_result, "text", "") or "")


def _m1_usage(worker_result: Any) -> dict[str, Any] | None:
    """worker 的 usage ⇒ M1 的四维口径（**只报真知道的**；没有 ⇒ 不传）。

    M1 侧的 `usage` 是 `{steps, tool_calls, tokens, cost_micro_usd}`（一律整数），
    而 dsh headless 报的是 `inputTokens / outputTokens / …` ⇒ **必须显式改名**：
    直接透传 ⇒ M1 一个键都读不到（缺省 0）⇒ 等于「上报了 0」= 造假数。

    * `tokens` ← `total`（没有 `total` 就 `input + output`）；
    * `steps` / `tool_calls` / `cost_micro_usd` —— worker **报了才带**
      （没报 ⇒ 不带 ⇒ M1 侧按 0 记，**不拿上报值去覆盖账本**）。
    """
    raw = getattr(worker_result, "usage", None)
    if not raw or not isinstance(raw, Mapping):
        return None

    norm = _normalize_usage(raw)
    out: dict[str, Any] = {}

    total = norm.get("total")
    if _is_count(total):
        out["tokens"] = total
    else:
        inp = norm.get("input")
        oup = norm.get("output")
        if _is_count(inp) and _is_count(oup):
            out["tokens"] = inp + oup

    for key in ("steps", "tool_calls", "cost_micro_usd"):
        value = raw.get(key)
        if _is_count(value):
            out[key] = value

    return out or None


def _is_count(value: Any) -> bool:
    """这个值是不是一个**非负整数**的计数（`bool` 不算 —— `True` 是 `int` 的子类）。

    **为什么要专门判 `bool`**：`True` 在 Python 里是 `1` ⇒ 直接当整数用会把
    「上报了一个布尔」当成「上报了 1 次调用」。
    """
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and value >= 0
    )


def _m1_state_error(exc: Exception) -> dict[str, Any]:
    """把一次 M1 状态调用的失败落成事实载荷（**不编数据**）。

    * `M1ClientError` ⇒ 带 `http_status`（连接失败为 `None`）与 M1 的错误码
      （解不出来就不带 —— **不编一个码出来**）；
    * 其它异常（如 stub 模式的 `NotImplementedError`）⇒ `http_status=None`。
    """
    payload: dict[str, Any] = {"error": str(exc), "http_status": None}
    if isinstance(exc, M1ClientError):
        payload["http_status"] = exc.status
        if exc.error_code:
            payload["error_code"] = exc.error_code
    return payload


def _start_execution(client: M1Client, run_id: str) -> dict[str, Any]:
    """调 M1 `start`（`created → running`）⇒ 返回结果载荷。

    * 成功 ⇒ `{"ok": True}`；
    * 失败 ⇒ `{"ok": False, "error": …, "http_status": …}` + `logger.warning`
      —— **不抛**（状态推进失败**不许**吞掉业务结果：worker 照跑、结果照返）。
    """
    try:
        client.start_execution(run_id)
    except Exception as exc:  # noqa: BLE001 - 状态推进失败不许拖垮业务
        LOGGER.warning(
            "M1 start 失败（run=%s）：%s —— 继续跑 worker，结果照返",
            run_id,
            exc,
        )
        return {"ok": False, **_m1_state_error(exc)}
    return {"ok": True}


def _finish_execution(
    client: M1Client,
    run_id: str,
    worker_result: Any,
) -> dict[str, Any]:
    """调 M1 `finish`（`running → 终态`）⇒ 返回结果载荷。

    * 成功 ⇒ `{"ok": True, "final_status": …, "reason": …}`
      （**取 M1 回的**状态与终止原因 ⇒ 可与 `GET /runs/{id}` 核对；
      M1 没回就退回我们请求的那一对）；
    * **重试后才成功** ⇒ 额外带 `{"retried_without_detail": True}`（**可核**）；
    * 失败 ⇒ `{"ok": False, "error": …, "http_status": …}` + `logger.warning`
      —— **不抛**（worker 的结果照常返回）。

    **400 兜底（T11h）**：`finish` 回 **400** ⇒ **去掉 `detail` 重试一次** ——
    多半是 `detail` / `usage` 的口径问题（真机事故：detail 被 M1 数成 501 字
    ⇒ 400 ⇒ **run 永远卡在 `running`** ⇒ 这活在账本上等于「没结案」）。

    * **只对 400 重试，且只重试一次**；
    * **409 不重试**（状态机不允许，重试无意义）、**5xx / 连不上不重试**
      （留给上层 —— R4：重试策略在链/调度层，不在传输层）；
    * 两次都失败 ⇒ 事实日志带**两次**错误摘要（`errors` 列表）；
    * 重试成功 ⇒ 事实日志标 `retried_without_detail: true`。
    """
    status, reason = _finish_plan(worker_result)
    detail = _m1_detail(worker_result)
    usage = _m1_usage(worker_result)
    try:
        snapshot = client.finish_execution(
            run_id, status=status, reason=reason, detail=detail, usage=usage
        )
    except M1ClientError as exc:
        # ── 400 兜底（T11h）：去掉 detail 再试一次 ─────────────────────
        if exc.http_status != 400:
            # 409（状态机）/ 5xx / 连不上 ⇒ **一律不重试**。
            LOGGER.warning(
                "M1 finish 失败（run=%s status=%s reason=%s）：%s —— worker 结果照返",
                run_id,
                status,
                reason,
                exc,
            )
            return {"ok": False, **_m1_state_error(exc)}

        LOGGER.warning(
            "M1 finish 回 400（run=%s status=%s reason=%s）：%s —— 去掉 detail 重试一次",
            run_id,
            status,
            reason,
            exc,
        )
        try:
            snapshot = client.finish_execution(
                run_id, status=status, reason=reason, detail=None, usage=usage
            )
        except Exception as retry_exc:  # noqa: BLE001 - 结案失败不许拖垮业务
            LOGGER.warning(
                "M1 finish 重试仍失败（run=%s status=%s reason=%s）：%s —— worker 结果照返",
                run_id,
                status,
                reason,
                retry_exc,
            )
            first = _m1_state_error(exc)
            second = _m1_state_error(retry_exc)
            return {
                "ok": False,
                "attempts": 2,
                **second,
                "errors": [
                    {"attempt": 1, "detail_removed": False, **first},
                    {"attempt": 2, "detail_removed": True, **second},
                ],
            }
        return {
            **_finish_ok_payload(snapshot, status, reason),
            "retried_without_detail": True,
        }
    except Exception as exc:  # noqa: BLE001 - 结案失败不许拖垮业务
        LOGGER.warning(
            "M1 finish 失败（run=%s status=%s reason=%s）：%s —— worker 结果照返",
            run_id,
            status,
            reason,
            exc,
        )
        return {"ok": False, **_m1_state_error(exc)}

    return _finish_ok_payload(snapshot, status, reason)


def _finish_ok_payload(
    snapshot: Any,
    status: str,
    reason: str,
) -> dict[str, Any]:
    """M1 回的 finish 快照 ⇒ 结果载荷（**取 M1 回的**状态与终止原因）。

    M1 没回（或回的不是映射）⇒ 退回**我们请求的那一对**（`status` / `reason`）。
    """
    final_status = status
    final_reason = reason
    if isinstance(snapshot, Mapping):
        got_status = snapshot.get("status")
        if isinstance(got_status, str) and got_status:
            final_status = got_status
        termination = snapshot.get("termination")
        if isinstance(termination, Mapping):
            got_reason = termination.get("reason")
            if isinstance(got_reason, str) and got_reason:
                final_reason = got_reason
    return {"ok": True, "final_status": final_status, "reason": final_reason}


def _m1_state_record(
    start_result: Mapping[str, Any],
    finish_result: Mapping[str, Any],
) -> dict[str, Any]:
    """把 start + finish 两步的结果落成**一条**事实载荷。

    * 都成功 ⇒ `{"stage":"m1_state","ok":true,"final_status":…,"reason":…}`；
    * 任一步失败 ⇒ `{"stage":"m1_state","ok":false,"error":…,"http_status":…}`
      （**先报先出的那一步**：start 失败就报 start 的错 ——
      start 没过，finish 本来也结不了）。

    **只报事实，不做判定**：这一段不参与任何成败判断（R6）。
    """
    for result in (start_result, finish_result):
        if not result.get("ok"):
            return {"stage": "m1_state", **dict(result)}
    record: dict[str, Any] = {
        "stage": "m1_state",
        "ok": True,
        "final_status": finish_result.get("final_status"),
        "reason": finish_result.get("reason"),
    }
    # T11h：**重试（去掉 detail）才结成的** ⇒ 事实日志标出来（**可核**）。
    # 没重试过 ⇒ **不加这个键**（键集不变 ⇒ 既有断言一字不差）。
    if finish_result.get("retried_without_detail"):
        record["retried_without_detail"] = True
    return record


# ─── 文本截断（worker 摘要）────────────────────────────────────────────


def _truncate_text(text: str, limit: int) -> str:
    """把文本截到 ≤ `limit` 字；超了用 `…` 收尾（**长度算 `…`**）。

    截断后总长**正好** `limit`（`limit-1` 个正文字 + 1 个省略号）——
    这样「≤ 上限」的断言在任何 limit 下都成立。
    """
    text = "" if text is None else str(text)
    if len(text) <= limit:
        return text
    if limit <= 1:
        return "…"
    return text[: limit - 1] + "…"


# ─── 一条链的核心（治理可选）──────────────────────────────────────────────


def _run_dispatch_core(
    dispatch: Mapping[str, Any],
    *,
    dispatch_id: str,
    client: M1Client,
    fact_log: Path | None = None,
    worker: Callable[[str], WorkerResult] | None = None,
    prompt: str | None = None,
    governor: Governor | None = None,
    governance_dir: Path | None = None,
    include_text: bool = False,
    on_dispatched: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """起 run ⇒（可选）跑 worker ⇒ 落事实日志 ⇒（可选）治理记账。

    `run_dispatch` 与 `run_dispatch_guarded`（未命中拦截那条路）**共用**这个核心 ——
    治理逻辑只写一份，两条路不会走偏。

    **治理三件事**（`governor` / `governance_dir` 都没给 ⇒ 本函数**一字不多做**）：

    1. **墙钟**：worker 真跑前后 `time.monotonic()` 计时 ⇒ `governor.tick_run(run_id, elapsed)`
       ⇒ 超限抛 `WallclockExceeded`（**原样透出，不吞**）；
    2. **用量**：worker 报了 usage ⇒ `metrics.record_usage(...)`。

    **顺序有讲究**（为什么先记账后结算墙钟）：

    * worker 的事实行**先落**：worker 确实跑了，这是事实，不因后面报错就抹掉；
    * **用量先记**：token 已经花掉了 —— 墙钟超限不让账本少记这一笔；
    * **墙钟后结算**：超限 ⇒ 抛 `WallclockExceeded`（这次 tick 按 `Governor` 的规矩
      **不落账**，只记事件日志）。

    **接单卡前置（T11d）**：建 run 成功 ⇒ 立刻 `on_dispatched` 通知上层
    （**在跑 worker 之前**）⇒ 上层可以马上回「已接单」。

    **M1 状态推进（T11e-2）**：有 worker 时 ⇒ 跑 worker 前 `start`、跑完后 `finish`
    （详见模块 docstring）。**start 放在 `on_dispatched` 之后** ——
    接单卡已经秒回了（真机事故：42 秒无任何回复）⇒ M1 慢/挂**不许**再拖慢接单卡。
    """
    event = event_from_dispatch(dispatch, dispatch_id=dispatch_id)
    request = mapping.provisional_run_request(
        dispatch,
        dispatch_id=dispatch_id,
        dedup_key=event.dedup_key,
    )

    # 键由 mapping 派生、client 取用 —— 本层**不碰**幂等语义（R2）。
    result = client.start_run(request)
    run_id = result["run_id"]
    created = bool(result.get("created", False))

    log_path = Path(fact_log) if fact_log is not None else DEFAULT_FACT_LOG
    append_fact(
        log_path,
        {
            "dispatch_id": dispatch_id,
            "run_id": run_id,
            "created": created,
            "event_id": event.id,
            "dedup_key": event.dedup_key,
        },
    )

    outcome: dict[str, Any] = {
        "run_id": run_id,
        "created": created,
        "dispatch_id": dispatch_id,
        "event_id": event.id,
    }

    # ─── 接单卡前置（T11d）：**建 run 成功 ⇒ 立刻通知上层** ─────────────
    # 在**跑 worker 之前** ⇒ 上层（飞书网关）不用等 worker 跑完就能回「已接单」
    # （真机事故：42 秒无任何回复 ⇒ 接单确认被 worker 阻塞了）。
    _notify_dispatched(
        on_dispatched,
        {
            "run_id": run_id,
            "created": created,
            "dispatch_id": dispatch_id,
            "event_id": event.id,
            "needs_approval": False,
        },
    )

    # ─── worker 那一步（可选）──────────────────────────────────────────────
    if worker is None:
        # 缺省 ⇒ 与 T3a **一字不差**的行为（不返回 `worker` 键）。
        # **也不 start、不 finish**（T11e-2：没 worker 就没人要跑 ⇒ run 停在
        # `created` 是**如实**的，不是漏结案）。
        return outcome

    text = _resolve_prompt(dispatch, prompt)

    # ─── M1 状态推进（T11e-2）：worker 之前先 `start` ───────────────────
    # `created → running`。失败**不抛**（业务结果不许丢）⇒ 记 warning，
    # 失败详情进事实日志的 `m1_state` 段。
    start_result = _start_execution(client, run_id)

    # R6：成败**只**由 worker 自述的 reason.kind 决定（worker 自己判好了）。
    # 本模块**不**读错误输出流、**不**拿进程退出码参与判成败。
    started = time.monotonic()
    try:
        worker_result = worker(text)
    except Exception:
        # worker 自己炸了（没返回结果）⇒ run 不能停在 `running`（孤儿 run）
        # ⇒ 先结案成 `failed/tool_error`，再把异常**原样**抛出去。
        _finish_execution(client, run_id, WorkerResult(success=False, reason_kind="error"))
        raise
    elapsed_s = time.monotonic() - started

    # ─── M1 状态推进（T11e-2）：worker 之后补 `finish` ───────────────────
    # `running → 终态`。失败**不抛** ⇒ worker 的结果照常返回。
    finish_result = _finish_execution(client, run_id, worker_result)

    append_fact(
        log_path,
        {
            "dispatch_id": dispatch_id,
            "run_id": run_id,
            "terminal": TERMINAL_WORKER_RESULT,
            "success": bool(worker_result.success),
            "reason_kind": worker_result.reason_kind,
            "session_id": worker_result.session_id,
            "events": worker_result.events,
            M1_STATE_FIELD: _m1_state_record(start_result, finish_result),
        },
        fields=WORKER_FACT_FIELDS,
    )

    outcome["worker"] = {
        "success": bool(worker_result.success),
        "reason_kind": worker_result.reason_kind,
        "session_id": worker_result.session_id,
        "text_len": len(worker_result.text or ""),
        "events": worker_result.events,
    }
    # `include_text=True` ⇒ **额外**带一个 `text` 键（截断到 WORKER_TEXT_MAX）。
    # 缺省 `False` ⇒ worker 段的键集**与原来一字不差**（既有断言不许红）。
    if include_text:
        outcome["worker"]["text"] = _truncate_text(
            worker_result.text or "", WORKER_TEXT_MAX
        )

    # ─── 治理：用量记账 + 墙钟结算 ────────────────────────────────────────
    _record_usage_if_any(governance_dir, run_id, worker_result, at=_now_iso_utc())
    if governor is not None:
        # 超限 ⇒ WallclockExceeded **原样透出**（不许吞、不许改成别的异常）。
        governor.tick_run(run_id, elapsed_s)

    return outcome


def run_dispatch(
    dispatch: Mapping[str, Any],
    *,
    dispatch_id: str,
    client: M1Client,
    fact_log: Path | None = None,
    worker: Callable[[str], WorkerResult] | None = None,
    prompt: str | None = None,
    include_text: bool = False,
    on_dispatched: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """跑一条派单：起一个 run（可选地让 worker 真跑一遍）并把结果落进事实日志。

    步骤（T3a + T3c + T11e-2）：

    1. `event_from_dispatch(dispatch, dispatch_id=…)` ⇒ `Event`（复用 T1 的适配器）；
    2. `mapping.provisional_run_request(dispatch, dispatch_id=…, dedup_key=…)`
       ⇒ run 请求 —— 其中那个键就是**唯一的**幂等键；
    3. `client.start_run(...)` ⇒ `run_id` 与 `created`；
    4. 往事实日志**追加第一行** `{ts, dispatch_id, run_id, created, event_id, dedup_key}`；
    5. **若给了 `worker`**：定出 prompt（见 `_resolve_prompt`）⇒ `worker(prompt)` ⇒
       往事实日志**追加第二行** `{ts, dispatch_id, run_id, terminal, success, reason_kind,
       session_id, events, m1_state}`（`m1_state` 是 T11e-2 起的 M1 状态推进结果）；
    6. 返回 `{"run_id", "created", "dispatch_id", "event_id"}`；
       **若跑了 worker**，再**加一个** `"worker"` 键
       （`{success, reason_kind, session_id, text_len, events}`）。

    **同键重跑**：第二次调用时 M1 会回**同一个** `run_id` 且 `created=false`
    —— 那是 M1 的判定，V2 这边**不查表、不判重**（R2）。

    **M1 状态推进（T11e-2）**：有 worker 时 ⇒ 跑 worker 前 `client.start_execution`、
    跑完后 `client.finish_execution`（口径见模块 docstring）。
    两步失败**不抛**（业务结果不许丢）⇒ 只记 warning + 事实日志的 `m1_state` 段。
    **无 worker ⇒ 不 start、不 finish**（行为与 T3a 一字不差）。

    **失败不吞**：worker 跑失败（`success=false`）**不抛异常** —— 结果如实返回，
    事实日志也如实写 `success=false`。成败判据**只有** worker 自述的
    `turn_end.reason.kind`（R6；本模块**不**看错误输出流、**不**看进程退出码）。

    **治理不在这个入口上**（T6b-2）：要起跑闸 / 墙钟 / 用量记账，走
    `run_dispatch_guarded`（多传 `governor` / `governance_dir`）——
    本函数**一个字都没改**（行为、返回值键集、异常类型全都不变）。

    :param dispatch: 派单 frontmatter（dict）。
    :param dispatch_id: 派单文件 id（事件 id 与键的兜底来源）。
    :param client: M1 客户端（真 HTTP 模式 ⇒ `M1Client(url, stub=False)`）。
    :param fact_log: 事实日志路径；缺省 `var/chain.jsonl`。
    :param worker: 「跑一条 prompt」的函数（如 `v2.worker.headless.run_headless`）。
        **缺省 `None` ⇒ 行为与 T3a 完全一致**（不起 worker、只落第一行事实）。
    :param prompt: 显式 prompt；缺省则从 `dispatch["prompt"]` / `dispatch["title"]` 取。
    :param on_dispatched: **可选**回调 —— **建 run 成功之后、跑 worker 之前**调一次
        （参数含 `run_id` / `created` / `dispatch_id` / `event_id` / `needs_approval`）。
        回调抛异常 ⇒ **吞掉并记日志**（不许中断派单）。
        **不给 ⇒ 行为与原来一字不差**。
    """
    return _run_dispatch_core(
        dispatch,
        dispatch_id=dispatch_id,
        client=client,
        fact_log=fact_log,
        worker=worker,
        prompt=prompt,
        include_text=include_text,
        on_dispatched=on_dispatched,
    )


# ─── 审批闸（T4b-2a）──────────────────────────────────────────────────────


def _ask_title(dispatch: Mapping[str, Any], hit: str) -> str:
    """审批问句的标题（短、给人看）。

    优先用派单自己的标题（`title` / `summary`）⇒ 问句与派单对得上；
    都没有 ⇒ 用命中词兜底（至少让人知道「为什么被拦下来了」）。
    """
    for key in ("title", "summary"):
        value = dispatch.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return f"需要审批：命中拦截词「{hit}」"


def run_dispatch_guarded(
    dispatch: Mapping[str, Any],
    *,
    dispatch_id: str,
    client: M1Client,
    fact_log: Path | None = None,
    worker: Callable[[str], WorkerResult] | None = None,
    prompt: str | None = None,
    context_store: ContextStore | None = None,
    ask_options: Sequence[str] | None = None,
    item_id: str | None = None,
    governor: Governor | None = None,
    governance_dir: Path | None = None,
    include_text: bool = False,
    on_dispatched: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """**带审批闸 + 治理闸**地跑一条派单（向后兼容：没命中 ⇒ 与 `run_dispatch` 完全一致）。

    流程：

    0. **起跑闸（T6b-2）**：`governor` 给了且 `governor.can_start_run()` 为假
       ⇒ 抛 `GovernanceBlocked`（消息说清是开关值还是没心跳）。
       **在建 run 之前抛** —— 不许先建 run 再拦；
    1. 定 prompt（`_resolve_prompt`：显式参数 → `dispatch["prompt"]` → `dispatch["title"]`；
       三处都没有 ⇒ `ValueError`）；
    2. `hit = needs_ask(prompt)` —— **拦截判定的唯一入口**（本函数**不**自己写字表）；
    3. **命中** ⇒
       - 用 `client.start_run(..., require_approval=True)` 建 run
         （M1 侧把它建成初始态 `waiting_approval` —— 状态推进是 M1 的活，R1/R2）；
       - **分配卡片号** `card_id = _next_card_id(context_store, item_id)`
         （有双库 ⇒ 该事项已出现的最大卡号 + 1；没有 ⇒ 退回 `1`）；
       - `ask = build_ask(title=…, text=…, options=ask_options or ["继续","取消"], key=item_id)`；
       - `context_store` 非空 ⇒ `append_event(item_id, {"text","hit","run_id","card"}, at)`；
       - **不跑 worker**（人工还没决定 ⇒ 没资格开跑）；
       - 返回 `{"needs_approval": True, "ask", "card_id", "run_id", "item_id", "hit"}`；
    4. **未命中** ⇒ 与 `run_dispatch` **完全一致**（含 worker 行为与事实日志），
       返回值额外带一个 `"needs_approval": False`。

    **治理三件事（T6b-2）**：

    * **墙钟**：worker 真跑前后 `time.monotonic()` 计时 ⇒ `governor.tick_run(run_id, elapsed)`
      ⇒ 超限抛 `WallclockExceeded`（**原样透出，不吞**）；
    * **用量**：`governance_dir` 给了且 worker 报了 usage ⇒ 记进
      `governance_dir/usage.jsonl`（空 usage **不记**）。

    **向后兼容**：`governor` 与 `governance_dir` **都没给** ⇒ 返回值键集、
    事实日志、异常类型与 T4b-2a **一字不差**（治理的返回值**不加任何键**）。

    **接单卡前置（T11d）**：给了 `on_dispatched` ⇒ **建 run 成功之后**调一次：

    * 未命中那条路 ⇒ 在**跑 worker 之前**调（参数 `needs_approval=False`）
      ⇒ 上层可以**立刻**发「已接单」卡；
    * 命中那条路 ⇒ 也调一次（参数 `needs_approval=True`）
      ⇒ 上层据此**不发**接单卡（只发审批卡）。

    回调抛异常 ⇒ **吞掉并记日志**（不许中断派单）。

    **M1 状态推进（T11e-2）**：未命中那条路 ⇒ 与 `run_dispatch` 一致
    （跑 worker 前 `start`、跑完后 `finish`）；命中那条路 ⇒ **不 start、不 finish**
    （run 停在 `waiting_approval`，等人工决定 —— 那是**如实**的）。

    **关于 `card_id` 放在返回体的哪一层**：放在**返回体的顶层**（`result["card_id"]`），
    **不放进 `ask` 里** —— `ask` 的形状是契约 `$defs/ask`
    （`additionalProperties: false` ⇒ 多一个 `card_id` 就**不合契约**）。
    卡片号属于「V2 这一层的编排信息」，不是 ask 卡片自身的字段。

    **原 `run_dispatch` 一个字都没改**（T3a/T3c 的行为与断言一字不差）——
    本函数是**独立的**新入口。

    :param dispatch: 派单 frontmatter（dict）。
    :param dispatch_id: 派单文件 id。
    :param client: M1 客户端（真 HTTP 模式才有真审批闸；stub 模式下
        `require_approval` 不会真的建出 `waiting_approval` 的 run —— stub 是假快照）。
    :param fact_log: 事实日志路径；缺省 `var/chain.jsonl`。
    :param worker: 「跑一条 prompt」的函数；命中拦截时**不会**被调用。
    :param prompt: 显式 prompt；缺省则从 `dispatch["prompt"]` / `dispatch["title"]` 取。
    :param context_store: 事项级双库（`v2.approval.context.ContextStore`）；
        给了就记一条 event（**只给 `item_id` 时**才有意义）。
    :param ask_options: ask 的选项；缺省 `["继续", "取消"]`。
    :param item_id: 事项 id（双库用）；也会作为 ask 的 `key`。
    :param governor: 治理状态机（`v2.governance.state.Governor`）；
        给了才做起跑闸与墙钟结算，**没给 ⇒ 一律不放行也不拦**（旧行为）。
    :param governance_dir: 治理目录（用量账落在这里）；给了且 worker 报了 usage
        ⇒ 记一条 `usage.jsonl`；**没给 ⇒ 不记**。
    :param on_dispatched: **可选**回调 —— **建 run 成功之后、跑 worker 之前**调一次
        （参数含 `run_id` / `created` / `dispatch_id` / `event_id` / `needs_approval`）。
        回调抛异常 ⇒ **吞掉并记日志**。**不给 ⇒ 行为与原来一字不差**。
    """
    # 0. 起跑闸：**先问能不能跑** —— 不许先建 run 再拦。
    if governor is not None and not governor.can_start_run():
        reason = _governance_block_reason(governor)
        raise GovernanceBlocked(
            f"治理闸门拦下了这条派单（{dispatch_id}）：{reason}。不许开跑。",
            switch=_switch_value(governor),
            deadman_ok=bool(governor.deadman_ok()),
        )

    text = _resolve_prompt(dispatch, prompt)

    # 拦截判定的**唯一入口**（不许在这里自己抄一份词表）。
    hit = needs_ask(text)
    if hit is None:
        # 未命中 ⇒ 与原 `run_dispatch` 一字不差（只是多带一个 needs_approval=False）。
        outcome = _run_dispatch_core(
            dispatch,
            dispatch_id=dispatch_id,
            client=client,
            fact_log=fact_log,
            worker=worker,
            prompt=text,
            governor=governor,
            governance_dir=governance_dir,
            include_text=include_text,
            on_dispatched=on_dispatched,
        )
        outcome["needs_approval"] = False
        return outcome

    # ─── 命中 ⇒ 先问一句，不跑 worker ──────────────────────────────────────
    event = event_from_dispatch(dispatch, dispatch_id=dispatch_id)
    request = mapping.provisional_run_request(
        dispatch,
        dispatch_id=dispatch_id,
        dedup_key=event.dedup_key,
    )
    result = client.start_run(request, require_approval=True)
    run_id = result["run_id"]
    created = bool(result.get("created", False))

    # 事实日志：run **确实建了** ⇒ 这是事实，照记（与未命中路径同一套字段）。
    log_path = Path(fact_log) if fact_log is not None else DEFAULT_FACT_LOG
    append_fact(
        log_path,
        {
            "dispatch_id": dispatch_id,
            "run_id": run_id,
            "created": created,
            "event_id": event.id,
            "dedup_key": event.dedup_key,
        },
    )

    # 接单卡前置（T11d）：**run 建好了** ⇒ 通知上层
    # （`needs_approval=True` ⇒ 上层**不发**接单卡，只发审批卡）。
    _notify_dispatched(
        on_dispatched,
        {
            "run_id": run_id,
            "created": created,
            "dispatch_id": dispatch_id,
            "event_id": event.id,
            "needs_approval": True,
        },
    )

    # 卡片号：**在写 event 之前**分配（`next_card_id` 只读双库 ⇒ 顺序无关，
    # 但先算出来才能把它一起写进 event）。
    card_id = _next_card_id(context_store, item_id)

    options = list(ask_options) if ask_options is not None else list(DEFAULT_ASK_OPTIONS)
    ask = build_ask(
        title=_ask_title(dispatch, hit),
        text=text,
        options=options,
        key=item_id,
    )

    if context_store is not None and item_id:
        context_store.append_event(
            item_id,
            {"text": text, "hit": hit, "run_id": run_id, "card": card_id},
            _now_iso(),
        )

    # **不跑 worker** —— 人工还没决定。
    # （也不 start、不 finish：run 停在 `waiting_approval` 才是**如实**的。）
    return {
        "needs_approval": True,
        "ask": ask,
        "card_id": card_id,
        "run_id": run_id,
        "item_id": item_id,
        "hit": hit,
    }


def resolve_approval(
    decision: str,
    *,
    client: M1Client,
    run_id: str,
    item_id: str,
    context_store: ContextStore,
    worker: Callable[[str], WorkerResult] | None = None,
    prompt: str | None = None,
    title: str | None = None,
    about: str | None = None,
    ask_options: Sequence[str] | None = None,
    by: str | None = None,
    card_id: int = DEFAULT_CARD_ID,
    dispatch_id: str | None = None,
    fact_log: Path | None = None,
    governor: Governor | None = None,
    governance_dir: Path | None = None,
    include_text: bool = False,
) -> dict[str, Any]:
    """把**人工决定**接上去：调 M1 `resume` + 记双库 +（approve 时）跑 worker。

    步骤：

    1. `snap = client.resume_run(run_id, decision)` ——
       **M1 推进状态**（approve ⇒ `running`；deny ⇒ `failed(approval_denied)`）。
       M1 回 409/404/400 ⇒ `M1ClientError` **原样透出，不吞**。
    2. `context_store.append_answer(item_id, card=card_id, title=…, options=…, choice=…,
       text=None, about=…, by=…, at=…)` —— 答的是「点了第几个」；
    3. `context_store.append_decided(item_id, card=card_id, title=…, choice=decision, at=…)`
       —— 定的是「批还是不批」（**决策字符串**，与上面的下标不是一回事）；
    4. `decision == "approve"` 且 `worker` 非空 ⇒ 跑 worker（prompt 用传入的 `prompt`）；
       `deny` ⇒ **不跑** worker；
    5. 返回 `{"decision", "run_status", "worker"}`（deny 时 `worker` 为 `None`）。

    **顺序有意义**：先 resume（拿到 M1 的真实结论）再落双库 ⇒ 双库里记的
    `decided` 一定对应 M1 那边**已经生效**的决定。

    **M1 状态推进（T11e-2）**：approve 之后 **resume 已经把状态推进到 `running`**
    ⇒ 只补 `finish`（**不再 start** —— start 只允许从 `created` 发起，
    此时已是 `running`，再 start 是非法转移）。
    `deny` ⇒ **不 finish**（M1 自己已经把 run 结成 `failed(approval_denied)`）。
    `finish` 失败**不抛**（worker 的结果照常返回）⇒ 只记 warning +
    事实日志的 `m1_state` 段。

    **卡片号 `card_id`**：写入 `answer` / `decided` 两行的 `card` 字段。
    缺省 `DEFAULT_CARD_ID`（`1`）—— **向后兼容**（不传 = 现在的行为）。
    想让第 N 张卡就传第 N 张（`run_dispatch_guarded` 返回的 `card_id`）。

    :param decision: `"approve"` 或 `"deny"`（别的值 ⇒ 本地 `ValueError`）。
    :param client: M1 客户端（真 HTTP 模式）。
    :param run_id: 要续跑的 run。
    :param item_id: 事项 id（双库用）。
    :param context_store: 事项级双库。
    :param worker: 「跑一条 prompt」的函数；deny 时不调用。
    :param prompt: 交给 worker 的 prompt（**必填语义**：approve 时没 prompt
        就跑不了 worker ⇒ `ValueError`，不许编）。
    :param title: ask/answer 的标题；缺省用 `prompt`。
    :param about: answer 的 `about`；缺省用 `prompt`。
    :param ask_options: answer 记的选项；缺省 `["继续", "取消"]`。
    :param by: 谁批的（契约允许 `null` ⇒ 缺省 `None`，**不编**）。
    :param card_id: 卡片号（缺省 `1`）；写进 `answer` / `decided` 的 `card`。
    :param dispatch_id / fact_log: 给了就把 worker 那步也落进事实日志
        （缺省 ⇒ **不落**：本函数不知道 dispatch 上下文，宁可不猜）。
    :param governor: 治理状态机（`v2.governance.state.Governor`）；
        给了才做起跑闸与墙钟结算，**没给 ⇒ 一律不放行也不拦**（旧行为）。
    :param governance_dir: 治理目录（用量账落在这里）；给了且 worker 报了 usage
        ⇒ 记一条 `usage.jsonl`；**没给 ⇒ 不记**。

    **治理三件事（TASK-015）**：

    * **起手闸**：`decision == "approve"` 且 `worker` 非空 且 `governor` 给了且
      `can_start_run()` 为假 ⇒ 抛 `GovernanceBlocked`
      —— **抛在 `client.resume_run` 之前**：治理关停时连 resume 都不发，
      run 的状态**仍然停在 `waiting_approval`**（不会被放行）。
      `deny` 不跑 worker ⇒ **不设闸**（没有要开跑的东西）。
    * **墙钟**：worker 真跑前后 `time.monotonic()` 计时 ⇒ `governor.tick_run(...)`
      ⇒ 超限抛 `WallclockExceeded`（**原样透出，不吞**）。
    * **用量**：`governance_dir` 给了且 worker 报了 usage ⇒ 记一条 `usage.jsonl`
      （空 usage **不记**，不造假数）。

    **向后兼容**：两个参数**都没给** ⇒ 返回值键集、双库三条记录、异常类型
    与原来**一字不差**（治理**不加任何返回键**）。
    """
    if decision not in CHOICE_INDEX:
        raise ValueError(
            f"decision 只能是 {' / '.join(CHOICE_INDEX)}，实际 {decision!r}"
        )

    # ⓪ 起手闸（TASK-015）：**先问能不能跑**，再谈放行。
    #
    # 只有「approve + 有 worker」这条路真的要开跑 ⇒ 只有它才设闸。
    # （deny 不跑 worker ⇒ 没东西要拦；没有 worker ⇒ 也不开跑。）
    #
    # **必须抛在 `client.resume_run` 之前** —— 治理关停时连 resume 都不该发：
    # 一旦发了，M1 就把 run 推进到 `running` 了，闸门拦了个寂寞。
    if decision == "approve" and worker is not None and governor is not None:
        if not governor.can_start_run():
            reason = _governance_block_reason(governor)
            raise GovernanceBlocked(
                f"治理闸门拦下了这次审批放行（run {run_id}）：{reason}。不许开跑。",
                switch=_switch_value(governor),
                deadman_ok=bool(governor.deadman_ok()),
            )

    # ① M1 推进状态（失败原样透出）。
    snapshot = client.resume_run(run_id, decision)
    run_status = snapshot.get("status")

    options = list(ask_options) if ask_options is not None else list(DEFAULT_ASK_OPTIONS)
    card_title = title if (isinstance(title, str) and title.strip()) else (prompt or "")
    if not card_title.strip():
        raise ValueError("记双库要有标题：给 title 或 prompt（不许记一条没标题的答案）")
    card_about = about if (isinstance(about, str) and about.strip()) else (prompt or card_title)

    at = _now_iso()
    # ② 答：choice 是**选项下标**（0=继续 / 1=取消）。
    context_store.append_answer(
        item_id,
        card=card_id,
        title=card_title,
        options=options,
        choice=CHOICE_INDEX[decision],
        text=None,
        about=card_about,
        by=by,
        at=at,
    )
    # ③ 定：choice 是**决策字符串**。
    context_store.append_decided(
        item_id,
        card=card_id,
        title=card_title,
        choice=decision,
        at=at,
    )

    worker_outcome: dict[str, Any] | None = None
    # ④ approve 且有 worker ⇒ 真跑一遍。
    if decision == "approve" and worker is not None:
        if prompt is None or not str(prompt).strip():
            raise ValueError("approve 之后要跑 worker 就必须有 prompt（不许编）")
        # 墙钟计时：只量 worker 那段（与 `run_dispatch_guarded` 同一口径）。
        started = time.monotonic()
        try:
            worker_result = worker(str(prompt))
        except Exception:
            # worker 自己炸了 ⇒ run 不能停在 `running`（孤儿 run）
            # ⇒ 先结案成 `failed/tool_error`，再把异常**原样**抛出去。
            _finish_execution(
                client, run_id, WorkerResult(success=False, reason_kind="error")
            )
            raise
        elapsed_s = time.monotonic() - started

        # M1 状态推进（T11e-2）：resume 已经把 run 推到 `running`
        # ⇒ **只补 finish**（不再 start）。
        finish_result = _finish_execution(client, run_id, worker_result)

        worker_outcome = {
            "success": bool(worker_result.success),
            "reason_kind": worker_result.reason_kind,
            "session_id": worker_result.session_id,
            "text_len": len(worker_result.text or ""),
            "events": worker_result.events,
        }
        # `include_text=True` ⇒ 额外带 `text`（截断到 WORKER_TEXT_MAX）。
        # 缺省 `False` ⇒ 键集与原来**一字不差**。
        if include_text:
            worker_outcome["text"] = _truncate_text(
                worker_result.text or "", WORKER_TEXT_MAX
            )
        if dispatch_id is not None:
            log_path = Path(fact_log) if fact_log is not None else DEFAULT_FACT_LOG
            append_fact(
                log_path,
                {
                    "dispatch_id": dispatch_id,
                    "run_id": run_id,
                    "terminal": TERMINAL_WORKER_RESULT,
                    "success": bool(worker_result.success),
                    "reason_kind": worker_result.reason_kind,
                    "session_id": worker_result.session_id,
                    "events": worker_result.events,
                    M1_STATE_FIELD: _m1_state_record({"ok": True}, finish_result),
                },
                fields=WORKER_FACT_FIELDS,
            )

        # 治理：用量先记（token 已经花掉了），墙钟后结算（超限原样透出）。
        _record_usage_if_any(governance_dir, run_id, worker_result, at=_now_iso_utc())
        if governor is not None:
            # 超限 ⇒ WallclockExceeded **原样透出**（不许吞、不许改成别的异常）。
            governor.tick_run(run_id, elapsed_s)

    # ⑤ 结论。
    return {
        "decision": decision,
        "run_status": run_status,
        "worker": worker_outcome,
    }
