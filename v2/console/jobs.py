"""控制台的**派活任务**（TASK-056 / T19c · Phase 2D；TASK-057 / T20a · 排队；
TASK-060 / T20d · 自动路由 + 失败回退链）。

## 这一层负责什么

把「老大在控制台里写一句话 ⇒ 交给 worker 跑 ⇒ 跑完能查」这条链**落地**：

| 文件 | 作用 |
|---|---|
| `var/console/jobs.jsonl` | 任务流水（**追加式**，每次状态变化追加一行） |

## 铁律（这一层的口径）

* **不落完整 prompt** —— 流水里只存 **前 200 字预览** + **sha256**
  （长文写进流水会把流水撑爆，也让流水变成一份「谁说了什么」的账）。
* **FIFO 队列（不是 409 busy）** —— 提交**直接入队**（`queued`），
  后台**单线程**按提交顺序**一条接一条**跑（不并发 ⇒ 不互踩额度 / 进程）。
  队列**满了**（上限 `MAX_QUEUE`，**含正在跑的那条**）才拒绝 ⇒ **429 `queue_full`**。
* **不许在请求线程里同步跑长活** —— 提交只入队（202），
  干活在**后台线程**里（`threading.Thread` + 一个 FIFO 队列）。
* **手派单不走这里** —— `hand:*` 一律 400 并说明「手派单走脑侧 TASK 卡」
  （手（Claude Code）由大脑派单，见 `.handoff/inbox/TASK-xxx.md`）。
* **自动路由 + 失败回退链（TASK-060 / T20d）** ——
  派活可以带一个**任务类型**（`kind`：`code` / `review` / `long` / `fast` / `default`），
  **路由表写死**在 `v2/console/router.py`（老大 2026-11-11 拍板）。
  * **给了 `executor`** ⇒ 按**显式**执行（`kind` **只做记录**，**不回退**）；
  * **只给 `kind`** ⇒ 用链路的**第一项**（其余是**回退顺序**）；
  * **失败 / 超时**且这条活**来自 kind** ⇒ **自动入队下一项**
    （**最多回退 2 次**，总尝试 ≤ **3** ⇒ **不许无限重试**），
    新 job 记 `fallback_of`（父 job 的 id）/ `attempt` / `route`；
  * **回退也要审计**（动作 `job.fallback`，写在 `audit.jsonl`）；
  * **队列语义不变**（FIFO、上限 20）⇒ **回退 job 排到队尾**。
* **分析型执行器（TASK-058 / T20b；TASK-059 / T20c 收敛）** ——
  `claude:<model>` / `kimi:<model>` / `deepseek:<model>`
  **只分析、不改文件**（`capability = "advisory"`）；
  **代码改动仍走脑侧 TASK 卡**，不进控制台。
  * **模型在白名单外 ⇒ 400**（白名单来自 `v2/console/registry.py`
    = **老大钦定的 6 档**，**写死的常量** ⇒ 派活校验既快又确定）；
  * 白名单**读不到** ⇒ **不校验**（口径与 worker profile 一致：
    **可选项读不到时不冤枉老大**）。
  * **ollama 已从派活里移除**（老大 2026-11-11 拍板「收敛、不要 ollama」）
    ⇒ `ollama:*` 一律 **400**（文案说清为什么）。
  * **本机不可用的模型**（如 `deepseek:deepseek-v4.1-flash`）⇒ **400**，
    且文案要写「**本机不可用，请用哪个**」（不是「不在清单里」）。
* **成败只由 worker 自述**（R6）—— 不拿子进程退出码判成败；
  `exit` 字段记的是 worker 报上来的 `reason.kind` 原文。
* **重启不自动重跑** —— 服务重启后遗留的 `queued` 一律标
  `failed(queue_lost_on_restart)`（**不静默丢**）。

## `position`（位次）的口径 —— **两种口径，别混**

| 在哪儿看 | `position` 是什么 |
|---|---|
| **提交响应**（202） | 你**刚入队那一刻**的位次：**前面还没跑完的条数 + 1**（含正在跑的那条） |
| **列表 / 详情**（`/api/jobs`） | 你**当前**在「排队中」这一组里的序号（**1 起**）；不在排队的（正在跑 / 已结束）⇒ **0** |

* 为什么提交响应用「含正在跑的那条」的口径：
  **连续提交 3 条 ⇒ 位次是 1 / 2 / 3**（判据 1）——
  若不算正在跑的那条，第 1 条一开跑，第 2、3 条就都变成「第 1 位」了。
* 为什么列表用「排队中这一组」的序号：**正在跑的**那条**不在排队序列里**
  ⇒ 排在最前面的那条**永远是第 1 位**（老大看着不别扭）。
* 位次会**随队列前进而变化**（前面跑完了，你的位次就往前挪）—— 这是活队列的常态。

## 任务类型（`kind`）与**路由链**的口径 —— **别混**

| 情况 | 用的执行器 | 失败会不会回退 |
|---|---|---|
| 只给 `executor` | 就是它 | **不会**（没有链路 ⇒ 无下一项） |
| 只给 `kind` | 链路的**第一项** | **会**（下一项自动入队，最多 2 次） |
| `executor` **和** `kind` 都给 | **显式的那个**（`kind` 只做记录） | **不会** |
| **两个都不给** | 注册表里的默认 worker profile（**TASK-057 的老口径，不变**） | **不会** |

* `kind=default` **显式给了** ⇒ 链路是 `deepseek:deepseek-flash`（路由表口径）；
  **两个都不给** ⇒ 仍是**默认 worker profile**（**不是** deepseek）
  —— 这一条是**故意保留**的老口径（派活默认走 worker 链路）。

## 命名纪律

本模块**不碰** M1 的账链、**不判幂等**、**不算预算**
⇒ 代码标识符里避开那三个词（`scripts/verify.py` 的 R2 检查扫 `v2/**`）。
流水文件里的 `audit_id` 字段名是**字符串字面量**（那是任务卡点名的字段名），
不是标识符 ⇒ R2 依然是绿的。
"""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
import os
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from v2.console import router as router_mod
from v2.touch import rotation

#: 本模块的日志器（**不打印任何凭据**）。
LOGGER = logging.getLogger("v2.console.jobs")

#: 任务流水的文件名（放在 `var/console/` 下面）。
JOBS_FILENAME = "jobs.jsonl"


def wait_state(job: Mapping[str, Any]) -> str:
    """把 job 状态压成可读等待语义：running 不等于 timed_out。"""
    status = str(job.get("status") or "")
    if status == STATUS_QUEUED:
        return "queued"
    if status == STATUS_RUNNING:
        return "running"
    if status == STATUS_TIMEOUT:
        return "timed_out"
    if status == STATUS_FAILED:
        return "failed"
    if status == STATUS_OK:
        return "done"
    return "unknown"

#: 流水缺省位置（相对当前工作目录 ⇒ 生产上是仓根的 `var/console/`）。
DEFAULT_LOG_PATH = Path("var") / "console" / JOBS_FILENAME

#: 流水轮转阈值（字节）与保留天数（与控制台操作流水同口径）。
MAX_BYTES = 8 * 1024 * 1024
KEEP_DAYS = rotation.DEFAULT_KEEP_DAYS

# ── 任务状态（**闭集**，页面按这几值上色）──────────────────────────
STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_OK = "ok"
STATUS_FAILED = "failed"
STATUS_TIMEOUT = "timeout"

#: 终态（跑完了的状态集合）。
TERMINAL_STATUSES: frozenset[str] = frozenset(
    {STATUS_OK, STATUS_FAILED, STATUS_TIMEOUT}
)

# ── 队列 ───────────────────────────────────────────────────────────
#: 队列上限（**含正在跑的那条**）—— 满了 ⇒ **429 `queue_full`**。
MAX_QUEUE = 20

#: 服务重启后，遗留的 `queued` 任务被标成失败时的**原因码**。
RESTART_LOST_REASON = "queue_lost_on_restart"

#: 手动取消排队中任务时的**原因码**（写进 job 的 `error` 字段）。
CANCEL_REASON = "canceled_by_user"

#: TASK-079：执行前密级复核拒绝时写进 job 的 `exit` 字段（`error` 里是具体原因）。
POLICY_BLOCKED_EXIT = "policy_blocked"

# ── prompt 的边界 ────────────────────────────────────────────────
#: prompt 的**最短**长度（1 字）。
PROMPT_MIN_LEN = 1
#: prompt 的**最长**长度（4000 字）。
PROMPT_MAX_LEN = 4000
#: 流水里存的**预览**长度（前 200 字）。
PREVIEW_MAX_CHARS = 200
#: 结果摘要的最大长度（200 字）。
SUMMARY_MAX_CHARS = 200

# ── 执行器的形状 ──────────────────────────────────────────────────
#: worker 执行器的前缀（`worker:<profile>`）。
EXECUTOR_WORKER = "worker"
EXECUTOR_AGENT = "agent"
#: 手执行器的前缀（`hand:<profile>`）—— **本层一律拒**。
EXECUTOR_HAND = "hand"

# ── 分析型执行器（TASK-058；TASK-059 收敛）───────────────────────
#: **分析型**执行器的前缀（`claude:<model>` / `kimi:<model>` / `deepseek:<model>`）。
#:
#: **口径**：这三个都**只分析、不改文件**（`capability = "advisory"`）；
#: 代码改动**仍走脑侧 TASK 卡**。
#:
#: ⚠️ **`ollama` 不在里面**（老大 2026-11-11 拍板「收敛、不要 ollama」）
#: ⇒ `ollama:*` 一律 **400**（见 `RETIRED_EXECUTORS`）。
ANALYTIC_EXECUTORS: tuple[str, ...] = ("claude", "kimi", "deepseek")

#: **已从派活里移除**的执行器 ⇒ 给一句**说清为什么**的文案（**400**）。
#:
#: **为什么写死**：老大 2026-11-11 20:52 拍板「**收敛、不要 ollama**」。
#: 适配器代码**留着**（诊断还能用）⇒ 但**派活这一层不再认它**。
RETIRED_EXECUTORS: dict[str, str] = {
    "ollama": (
        "Ollama 已从派活里移除（老大 2026-11-11 拍板「收敛、不要 ollama」）"
        "—— 派活下拉只留精选 6 档。"
    ),
}

#: 分析型执行器统一的能力口径（**只分析**）。
CAPABILITY_ADVISORY = "advisory"

#: worker 执行器的能力口径（**会跑活**，与分析型不同）。
CAPABILITY_WORKER = "worker"

#: 手派活被拒时的**固定文案**（页面直接显示这句话）。
HAND_REJECTION = (
    "手派单走脑侧 TASK 卡（.handoff/inbox/TASK-xxx.md）—— 控制台只派 worker，不派手。"
)

# ── 自动路由字段（TASK-060 / T20d）────────────────────────────────
#: job 记录里的**任务类型**字段名（`code` / `review` / `long` / `fast` / `default`）。
FIELD_KIND = "kind"
#: job 记录里的**路由链**字段名（执行器串的序列，**第一项优先**）。
FIELD_ROUTE = "route"
#: job 记录里的**第几次尝试**字段名（**1 起**）。
FIELD_ATTEMPT = "attempt"
#: job 记录里的**父 job id**字段名（**空串 / None** ⇒ 不是回退出来的）。
FIELD_FALLBACK_OF = "fallback_of"

# ── 超时与列表 ────────────────────────────────────────────────────
#: worker 自带的超时是 300 秒；任务超过这个数还没完 ⇒ 判 `timeout`。
DEFAULT_TIMEOUT_S = 360.0
#: 列表接口的缺省条数 / 上限。
DEFAULT_LIMIT = 20
MAX_LIMIT = 200


class JobInvalid(ValueError):
    """派活参数**不合法**（prompt 越界 / 执行器不认识 / profile 不在可选项里）。

    ⇒ HTTP **400**。
    """


class JobQueueFull(RuntimeError):
    """队列**满了**（上限 `MAX_QUEUE` 条，**含正在跑的那条**）。

    ⇒ HTTP **429** `queue_full`（**这是「拒绝」，不是静默丢**）。
    """


class JobNotFound(LookupError):
    """找不到这个 job ⇒ HTTP **404**。"""


class JobNotCancellable(RuntimeError):
    """这条**取消不了**（正在跑 / 已经结束了）⇒ HTTP **409**。"""


# ═══════════════════════════ 小工具 ═══════════════════════════


def now_iso() -> str:
    """当前时刻（秒级 ISO 8601，带时区 ⇒ 解析回来不丢偏移）。"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def prompt_sha256(prompt: str) -> str:
    """prompt 的 sha256（十六进制）—— **用来认「是不是同一条 prompt」，不还原内容**。"""
    return hashlib.sha256(str(prompt).encode("utf-8")).hexdigest()


def prompt_preview(prompt: str, *, limit: int = PREVIEW_MAX_CHARS) -> str:
    """prompt 的**预览**（前 N 字）—— 流水里**只有它**，没有全文。"""
    text = str(prompt or "")
    if len(text) <= limit:
        return text
    return text[:limit]


def _unavailable_note(executor: str) -> str:
    """这个执行器串**在本机不可用**吗 ⇒ 说明文案（**空串 = 可用**）。

    * 口径在 `v2/console/registry.py` 的 `UNAVAILABLE_MODELS`（**唯一真相源**）；
    * **延迟 import** —— 注册表模块 import 适配器模块 ⇒ 这里别在模块头 import
      （避免加载顺序上的环）。

    **为什么要单独一张表**：命中它时，文案**不能**是「不在清单里」
    （老大会以为是自己写错了）⇒ 要说清「**本机不可用，请用哪个**」。
    """
    try:
        from v2.console import registry as registry_mod

        return str(registry_mod.unavailable_model_note(executor) or "")
    except Exception:  # noqa: BLE001 - 读不到说明不该拦住派活（后面还有白名单闸）
        return ""


def parse_executor(
    executor: str,
    *,
    allowed_profiles: list[str] | None = None,
    allowed_models: Mapping[str, list[str]] | None = None,
) -> tuple[str, str]:
    """把执行器串拆成 `(种类, profile|模型)` ⇒ **不合法就抛 `JobInvalid`**。

    * `worker:<profile>` —— 跑活的 worker（**会执行任务**）；
    * `claude:<model>` / `kimi:<model>` / `deepseek:<model>` —— **分析型**
      （**只分析、不改文件**；代码改动走脑侧 TASK 卡）；
    * `hand:<profile>` —— **一律拒**（文案说明走脑侧 TASK 卡）；
    * `ollama:*` —— **已从派活里移除** ⇒ **拒**（文案说清为什么）；
    * 别的形状 —— 拒；
    * `allowed_profiles` **给了且非空** ⇒ profile 必须在里面
      （写了没法用的 profile 等于让老大自己去修 ⇒ 不接受）；
    * `allowed_models` **给了且某类非空** ⇒ 该类模型必须在里面
      （**白名单外 ⇒ 400**）；
    * **本机不可用的模型**（如 `deepseek:deepseek-v4.1-flash`）⇒ **400**，
      且文案是「**本机不可用，请用哪个**」（**不是**「不在清单里」）。

    :param allowed_profiles: 允许的 worker profile 名单；
        `None` 或**空列表** ⇒ **不校验成员**（可选项读不到时不冤枉老大）。
    :param allowed_models: `{claude: […], kimi: […], ollama: […]}` 的模型白名单；
        某一类**空列表或缺键** ⇒ 该类**不校验**（白名单读不到时不冤枉老大）。
    :raises JobInvalid: 形状不合法 / profile 或模型不在可选项里。
    """
    text = str(executor or "").strip()
    if not text:
        raise JobInvalid("executor 不能为空（缺省用注册表里的默认 worker）。")

    kind, sep, profile = text.partition(":")
    kind = kind.strip()
    profile = profile.strip()

    if kind == EXECUTOR_HAND:
        raise JobInvalid(HAND_REJECTION)

    if kind == EXECUTOR_AGENT:
        if not sep or not profile:
            raise JobInvalid(f"agent 执行器必须带 AgentCard id：{text!r}")
        return EXECUTOR_AGENT, profile

    # ── 已从派活里移除的执行器（ollama）—— 拒，并说清为什么 ──
    if kind in RETIRED_EXECUTORS:
        raise JobInvalid(f"执行器 {kind!r} 已从派活里移除：{RETIRED_EXECUTORS[kind]}")

    # ── 分析型执行器（claude / kimi / deepseek）—— 只分析，不改文件 ──
    if kind in ANALYTIC_EXECUTORS:
        if not sep or not profile:
            raise JobInvalid(
                f"分析型执行器必须带模型：{text!r}"
                f"（可选：{kind}:<模型>）。"
            )
        # **本机不可用的模型** ⇒ 先说「本机不可用，请用哪个」
        # （比「不在清单里」有用得多 —— 老大能照着改）。
        unavailable = _unavailable_note(text)
        if unavailable:
            raise JobInvalid(unavailable)
        allowed = list((allowed_models or {}).get(kind) or [])
        if allowed and profile not in allowed:
            raise JobInvalid(
                f"{kind} 模型 {profile!r} 不在可选项里"
                f"（可选：{'、'.join(allowed)}）。"
            )
        return kind, profile

    if not sep or kind != EXECUTOR_WORKER:
        raise JobInvalid(
            f"执行器不认识：{text!r} —— 只支持 agent:<id>、worker:<profile> 或"
            " claude:<model> / kimi:<model> / deepseek:<model>"
            "（手派单走脑侧 TASK 卡）。"
        )
    if not profile:
        raise JobInvalid(f"worker 执行器必须带 profile：{text!r}。")

    if allowed_profiles:
        if profile not in allowed_profiles:
            raise JobInvalid(
                f"worker profile {profile!r} 不在可选项里"
                f"（可选：{'、'.join(allowed_profiles)}）。"
            )
    return EXECUTOR_WORKER, profile


def summarize_result(result: Any) -> tuple[bool, str, str]:
    """把 worker 的返回值压成 `(成没成, reason.kind, 摘要)`。

    * 支持 `WorkerResult`（`v2/worker/headless.py` 的归一结果）
      与**字典**（单测的假 worker）两种形状；
    * **成败只由 worker 自述**（R6）—— 不看子进程退出码；
    * 摘要取前 200 字。
    """
    # **延迟 import**（适配器模块不 import 本模块 => 不会成环；
    #   延迟是为了不拖慢本模块的加载）。
    from v2.console import executors_adapters as adapters_mod

    ok = False
    reason = ""
    text = ""

    if result is None:
        return False, "", ""
    if isinstance(result, Mapping):
        ok = bool(result.get("success"))
        reason = str(result.get("reason_kind") or "")
        text = str(result.get("text") or "")
    elif isinstance(result, adapters_mod.AdapterResult):
        # **分析型适配器结果**（`AdapterResult`）——
        # `ok` 是适配器自己认定的；`reason` 用它的 `error`（失败时的真原因）。
        # WARNING: **显式判类**（不用 `hasattr` 鸭子类型）——
        #   否则将来某个带 `ok` 字段的结果对象会被误判成适配器结果。
        ok = bool(result.ok)
        reason = str(result.error or "")
        text = str(result.text or "")
    else:
        ok = bool(getattr(result, "success", False))
        reason = str(getattr(result, "reason_kind", "") or "")
        text = str(getattr(result, "text", "") or "")

    return ok, reason, text[:SUMMARY_MAX_CHARS]


# ═══════════════════════════ 任务流水 ═══════════════════════════


class JobStore:
    """任务流水（**追加式** JSONL）。

    * 每次**状态变化**追加一行（同一个 `job_id` 会有多行）；
    * 读的时候**按 `job_id` 归并**，**最后一条**就是当前状态；
    * **写盘失败只记 warning**（记不上账不该拦住干活 —— 账可以补，动作不能重来）。
    """

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path is not None else DEFAULT_LOG_PATH
        #: 进程内锁（同进程多线程写同一文件时不打架）。
        self._lock = threading.Lock()

    # ─── 写 ──────────────────────────────────────────────────────────

    def append(self, job: Mapping[str, Any]) -> None:
        """追加一条任务状态记录（**失败不抛**）。"""
        line = json.dumps(dict(job), ensure_ascii=False) + "\n"
        try:
            # 轮转（超 8MB 就改名存档）—— 与控制台操作流水同一口径。
            try:
                rotation.rotate_if_needed(
                    self.path, max_bytes=MAX_BYTES, keep_days=KEEP_DAYS, now=time.time()
                )
            except Exception:  # noqa: BLE001 - 轮转失败不许拖垮派活
                pass
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(line)
                    handle.flush()
                    try:
                        os.fsync(handle.fileno())
                    except OSError:
                        pass
        except OSError as exc:
            LOGGER.warning("写任务流水失败（已放弃这一条）：%s（%s）", self.path, exc)

    # ─── 读 ──────────────────────────────────────────────────────────

    def read_rows(self) -> list[dict[str, Any]]:
        """读流水里的**全部**记录（**当前文件 + 近 7 天的轮转备份**，旧的在前）。

        * 文件不存在 ⇒ `[]`（还没派过活，不是错）；
        * **坏行跳过**（一行脏数据不该让整份历史读不出来）。
        """
        try:
            rows = rotation.read_fact_log_lines(
                self.path, keep_days=rotation.DEFAULT_KEEP_DAYS
            )
        except rotation.FactLogUnavailable as exc:
            LOGGER.warning("读不到任务流水（当作空）：%s（%s）", self.path, exc)
            return []
        except OSError as exc:
            LOGGER.warning("读不到任务流水（当作空）：%s（%s）", self.path, exc)
            return []
        return [dict(row) for row in rows if isinstance(row, Mapping)]

    def read_latest(self) -> list[dict[str, Any]]:
        """读流水并**按 `job_id` 归并** ⇒ 每个 job 的**最新一条**。

        * 顺序按**首次出现**（流水是追加式 ⇒ 早期的在前）。
        """
        order: list[str] = []
        merged: dict[str, dict[str, Any]] = {}
        for row in self.read_rows():
            job_id = str(row.get("job_id") or "")
            if not job_id:
                continue
            if job_id not in merged:
                order.append(job_id)
            merged[job_id] = row
        return [merged[job_id] for job_id in order]


# ═══════════════════════════ 派活执行器 ═══════════════════════════


def _takes_keyword(func: Any, name: str) -> bool:
    """函数是否接受该关键字（用于可选的 workspace 注入）。"""
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


class JobRunner:
    """派活的**执行器**：提交入队，后台单线程**按 FIFO** 干活。

    ## 线程模型

    * 一个 **FIFO 队列**（`collections.deque`）；
    * 一个**后台线程**（按需启动，跑完最后一个就退出，下次提交再起）——
      ⇒ 「同一时刻只允许 1 个 job」这条规矩由**单线程**保证；
    * **请求线程绝不跑长活** —— 提交只入队并立刻回 202。

    ## 队头与「正在跑」的那条

    * **队头那条正在跑的时候，它仍留在队列里**（跑完才出队）——
      ⇒ 「队列里有几条」= 「还没跑完的有几条」，**含正在跑的那条**
      （这正是队列上限 `MAX_QUEUE` 的口径）；
    * 也因为它还在队里，**入队时的位次**（`position`）不会因为「前面开跑了」而乱跳。

    ## 「谁在跑」从哪儿知道 —— **从流水，不从内存标志位**

    * 流水里每条 job 的**最新一行**就是它的当前状态 ⇒ 「谁在跑」直接读它；
    * **不用内存标志位算位次** ⇒ 标志位与流水会有**一瞬间的不一致**
      （线程刚醒、还没写 `running` 那一下）⇒ 位次会算歪。
    * 内存标志位（`self._running_job_id`）只留一个用途：**取消时**判断
      「队头是不是正在跑」。

    ## 自动路由 + 回退（TASK-060 / T20d）

    * 提交时可以带一个**任务类型**（`kind`）⇒ 路由表（`v2/console/router.py`）
      给出**链路**（第一项优先，其余是回退顺序）；
    * **只给 `kind`** ⇒ 这条活**来自链路** ⇒ 失败/超时**自动入队下一项**
      （`fallback_of` 记父 job、`attempt` 记第几次、`route` 记链路）；
    * **给了 `executor`** ⇒ 链路**只有一项** ⇒ **没有下一项 ⇒ 不会回退**；
    * **回退 job 排到队尾**（队列语义不变：FIFO、上限 20）。

    ## 依赖都从这里进（⇒ 单测可以注入假 worker，不真跑 dsh）

    * `worker_factory` —— `(executor 串) ⇒ 跑一条 prompt 的函数`；
    * `analytic_factory` —— 分析型执行器的同一个形状（**只分析，不改文件**）；
    * `profiles_fn` —— 当前可用的 worker profile 名单；
    * `default_profile_fn` —— 注册表里的默认 worker profile；
    * `on_finish` —— 一个 job 跑完后的回调（server 用它记流水终态）；
    * `on_fallback` —— **回退入队**时的回调（server 用它写 `job.fallback` 审计
      + 给子 job 发一对新的流水 id）。
    """

    def __init__(
        self,
        *,
        store: JobStore | None = None,
        worker_factory: Callable[[str], Callable[[str], Any]] | None = None,
        analytic_factory: Callable[[str], Callable[[str], Any]] | None = None,
        profiles_fn: Callable[[], list[str]] | None = None,
        models_fn: Callable[[], Mapping[str, list[str]]] | None = None,
        default_profile_fn: Callable[[], str] | None = None,
        on_finish: Callable[[Mapping[str, Any]], None] | None = None,
        on_fallback: Callable[[Mapping[str, Any], dict[str, Any]], None] | None = None,
        on_state: Callable[[Mapping[str, Any]], None] | None = None,
        agent_factory: Callable[..., Callable[[str], Any]] | None = None,
        workspace_fn: Callable[[Mapping[str, Any]], Mapping[str, Any] | str | None] | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_queue: int = MAX_QUEUE,
        execution_gate: Callable[[Mapping[str, Any]], str] | None = None,
    ) -> None:
        self.store = store if store is not None else JobStore()
        self._worker_factory = worker_factory
        self._analytic_factory = analytic_factory
        self._profiles_fn = profiles_fn
        self._models_fn = models_fn
        self._default_profile_fn = default_profile_fn
        self._on_finish = on_finish
        self._on_fallback = on_fallback
        self._on_state = on_state
        self._agent_factory = agent_factory
        self._workspace_fn = workspace_fn
        #: TASK-079：执行前闸（`job ⇒ 拒绝原因`，空串放行）；None ⇒ 旧行为（不复核）。
        self._execution_gate = execution_gate
        self.timeout_s = float(timeout_s)
        #: 队列上限（**含正在跑的那条**）。
        self.max_queue = max(1, int(max_queue))
        #: 排队中的活（**FIFO**；**队头正在跑时仍留在队列里**）。
        self._pending: deque[dict[str, Any]] = deque()
        #: 队列锁（**入队 / 出队 / 位次计算**都在它里面 ⇒ 位次不会算串）。
        self._lock = threading.Lock()
        #: 现在正在跑的那条 job 的 id（**空串** ⇒ 现在没人跑）。
        self._running_job_id = ""
        #: 后台线程（`None` ⇒ 当前没有线程在跑）。
        self._thread: threading.Thread | None = None

    # ── 依赖解析 ────────────────────────────────────────────────────

    def set_on_state(self, callback: Callable[[Mapping[str, Any]], None] | None) -> None:
        """注入/替换状态回调（server 对**已注入的 runner**也接得上）。"""
        self._on_state = callback

    def _notify_state(self, job: Mapping[str, Any]) -> None:
        """状态变化回调（best-effort；回调炸了不许改 job 的结论）。"""
        if self._on_state is None:
            return
        try:
            self._on_state(dict(job))
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("job 状态回调失败：%s", exc)

    def profiles(self) -> list[str]:
        """当前可用的 worker profile 名单（**读不到 ⇒ 空列表**）。"""
        if self._profiles_fn is None:
            return []
        try:
            return list(self._profiles_fn() or [])
        except Exception as exc:  # noqa: BLE001 - 读不到就当没名单
            LOGGER.warning("读 worker profile 名单失败（当作空）：%s", exc)
            return []

    def models(self) -> dict[str, list[str]]:
        """当前可用的**分析型执行器模型白名单** ⇒ `{claude: […], …}`。

        * 读不到 ⇒ `{}`（**不校验模型**，口径与 profile 一致）。
        """
        if self._models_fn is None:
            return {}
        try:
            raw = self._models_fn() or {}
        except Exception as exc:  # noqa: BLE001 - 读不到就当没白名单
            LOGGER.warning("读模型白名单失败（当作空）：%s", exc)
            return {}
        return {
            str(kind): list(items or [])
            for kind, items in dict(raw).items()
        }

    def default_profile(self) -> str:
        """注册表里的默认 worker profile（**没设 ⇒ `headless`**）。"""
        if self._default_profile_fn is None:
            return "headless"
        try:
            value = str(self._default_profile_fn() or "").strip()
        except Exception as exc:  # noqa: BLE001 - 读不到就落回系统默认
            LOGGER.warning("读默认 worker profile 失败（落回 headless）：%s", exc)
            return "headless"
        return value or "headless"

    def resolve_executor(self, executor: str | None) -> tuple[str, str]:
        """把「页面传来的 executor（可空）」解析成 `(种类, profile)`。

        * 空 ⇒ 用注册表的默认 worker profile；
        * 非空 ⇒ 照 `parse_executor` 的口径校验。

        :raises JobInvalid: 参数不合法。
        """
        allowed = self.profiles()
        models = self.models()
        if executor is None or not str(executor).strip():
            profile = self.default_profile()
            return parse_executor(
                f"{EXECUTOR_WORKER}:{profile}",
                allowed_profiles=allowed,
                allowed_models=models,
            )
        return parse_executor(
            str(executor), allowed_profiles=allowed, allowed_models=models
        )

    # ── 路由（TASK-060 / T20d）──────────────────────────────────────

    @staticmethod
    def normalize_kind(kind: Any) -> str:
        """把任务类型**规整**成路由表里的名字（**空 ⇒ 空串**）。"""
        return router_mod.normalize_kind(kind)

    def chain_for(self, kind: Any) -> tuple[str, ...]:
        """这个任务类型的**链路**（执行器串序列；**查不到 ⇒ 空元组**）。"""
        return router_mod.chain_of(kind)

    def _plan_route(
        self, executor: str | None, kind: str | None
    ) -> tuple[str, str, list[str]]:
        """算出「这条活走哪条链路」⇒ `(执行器串, 任务类型, 链路)`。

        * **给了 `executor`** ⇒ 链路**只有它自己**（⇒ **不会回退**）；
          `kind` **只做记录**；
        * **只给 `kind`** ⇒ 链路 = 路由表里那条（**第一项优先**）；
        * **两个都不给** ⇒ 老口径：注册表里的默认 worker profile（**链路也只一项**）。

        :raises JobInvalid: `kind` 不在路由表里 / 链路的执行器不合法。
        """
        kind_name = router_mod.normalize_kind(kind)
        if kind_name and kind_name not in router_mod.KINDS:
            raise JobInvalid(
                f"不认识的任务类型：{kind!r}"
                f"（可选：{'、'.join(router_mod.KINDS)}）。"
            )

        explicit = str(executor or "").strip()
        if explicit:
            kind_id, profile = self.resolve_executor(explicit)
            return f"{kind_id}:{profile}", kind_name, [f"{kind_id}:{profile}"]

        if kind_name:
            chain = list(router_mod.chain_of(kind_name))
            if not chain:
                raise JobInvalid(f"任务类型 {kind_name!r} 没有路由链路。")
            kind_id, profile = self.resolve_executor(chain[0])
            return f"{kind_id}:{profile}", kind_name, chain

        kind_id, profile = self.resolve_executor(None)
        return f"{kind_id}:{profile}", kind_name, [f"{kind_id}:{profile}"]

    # ── 提交 ────────────────────────────────────────────────────────

    def submit(
        self,
        prompt: str,
        executor: str | None = None,
        *,
        kind: str | None = None,
        fields: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """提交一条活 ⇒ 返回**入队后**的任务记录（`status="queued"`）。

        :param executor: 显式执行器串（**给了就按它执行，不回退**）；
        :param kind: 任务类型（`code` / `review` / `long` / `fast` / `default`）——
            **只给 kind** ⇒ 走路由链路的**第一项**，失败**自动回退**；
        :raises JobInvalid: prompt 越界 / 执行器不合法 / 任务类型不认识。
        :raises JobQueueFull: 队列满了（上限 `max_queue` 条，**含正在跑的那条**）。
        """
        text = str(prompt or "")
        if len(text) < PROMPT_MIN_LEN:
            raise JobInvalid("prompt 不能为空。")
        if len(text) > PROMPT_MAX_LEN:
            raise JobInvalid(
                f"prompt 超长（{len(text)} 字）—— 上限 {PROMPT_MAX_LEN} 字。"
            )

        executor_id, kind_name, route = self._plan_route(executor, kind)
        kind_id, profile = parse_executor(
            executor_id, allowed_models=self.models()
        )

        job: dict[str, Any] = {
            "job_id": uuid.uuid4().hex[:12],
            "created_at": now_iso(),
            "started_at": None,
            "finished_at": None,
            "executor": executor_id,
            # **实际用的模型**（分析型执行器 ⇒ 就是模型名；worker ⇒ 空）。
            "model": profile if kind_id in ANALYTIC_EXECUTORS else "",
            # **能力口径**：分析型 = advisory（只分析）；worker = worker。
            "capability": (
                CAPABILITY_ADVISORY if kind_id in ANALYTIC_EXECUTORS else CAPABILITY_WORKER
            ),
            "prompt_sha256": prompt_sha256(text),
            "prompt_preview": prompt_preview(text),
            # 触发原因：manual / retry / cron / fallback / agent（可扩展，但不做枚举闸）。
            "trigger_reason": str(dict(fields or {}).get("trigger_reason") or "manual")[:32],
            "status": STATUS_QUEUED,
            "exit": None,
            "error": None,
            "duration_ms": None,
            "result_summary": "",
            # ── 自动路由字段（TASK-060）───────────────────────────────
            # `kind` —— 任务类型（**没给 ⇒ 空串**）。
            FIELD_KIND: kind_name,
            # `route` —— 链路（**第一项优先**；显式执行器 ⇒ **只有一项**）。
            FIELD_ROUTE: list(route),
            # `attempt` —— **第几次尝试**（1 起）。
            FIELD_ATTEMPT: 1,
            # `fallback_of` —— 父 job 的 id（**空串** ⇒ 不是回退出来的）。
            FIELD_FALLBACK_OF: "",
        }
        # `fields` 里可以带额外字段（如流水里的 `audit_id`）。
        for key, value in dict(fields or {}).items():
            job[str(key)] = value

        # **判容量 + 落盘 + 入队都在同一个锁里** ⇒
        #   ① 两条并发提交不可能都挤过上限；
        #   ② 流水里**先 queued 后 running**（顺序乱了，列表会一直显示 queued）。
        with self._lock:
            if len(self._pending) >= self.max_queue:
                raise JobQueueFull(
                    f"队列满了（上限 {self.max_queue} 条，含正在跑的那条）"
                    "—— 等前面的跑完再提交。"
                )
            # **位次**（刚入队那一刻：前面还没跑完的条数 + 1，**含正在跑的那条**）。
            job["position"] = len(self._pending) + 1
            self.store.append(job)
            self._pending.append({"job": job, "prompt": text})
            self._ensure_worker_locked()
        self._notify_state(job)
        return dict(job)

    # ── 取消 ────────────────────────────────────────────────────────

    def cancel(self, job_id: str) -> dict[str, Any]:
        """取消一条**排队中**的活（**正在跑的 / 已结束的取消不了**）。

        * 取消 ⇒ 状态记成 `failed`，`error` 写 `canceled_by_user`；
        * **真的把它从队列里拿走** ⇒ 后台线程不会再去跑它；
        * 判据只看**流水里的最新状态** ⇒ 只有 `queued` 的能取消。

        :raises JobInvalid: `job_id` 为空。
        :raises JobNotFound: 流水里根本没有这个 job。
        :raises JobNotCancellable: 正在跑 / 已经结束了。
        """
        wanted = str(job_id or "").strip()
        if not wanted:
            raise JobInvalid("job_id 不能为空。")

        with self._lock:
            known = self._latest_by_id().get(wanted)
            if known is None:
                raise JobNotFound(f"不知道这个任务：{wanted}")
            state = str(known.get("status") or "")
            if state != STATUS_QUEUED:
                raise JobNotCancellable(
                    f"这条现在不是排队中（{state or '未知'}），取消不了。"
                )
            if wanted == self._running_job_id:
                # **正在跑** ⇒ 取消不了（否则 worker 与流水会各写一个终态）。
                raise JobNotCancellable("这条已经在跑了，取消不了。")

            index: int | None = None
            for offset, payload in enumerate(self._pending):
                if str((payload.get("job") or {}).get("job_id") or "") == wanted:
                    index = offset
                    break
            if index is None:
                # 流水说它是 `queued`，但**不在队里** ⇒ 已经被线程领走了。
                raise JobNotCancellable("这条已经在跑了，取消不了。")

            payload = self._pending[index]
            del self._pending[index]
            job = dict(payload.get("job") or {})
            job["status"] = STATUS_FAILED
            job["finished_at"] = now_iso()
            job["exit"] = None
            job["error"] = CANCEL_REASON
            job["duration_ms"] = None
            job["result_summary"] = ""
            job["position"] = 0

        self.store.append(job)
        self._notify_state(job)
        if self._on_finish is not None:
            try:
                self._on_finish(dict(job))
            except Exception as exc:  # noqa: BLE001 - 回调炸了不许改 job 的结论
                LOGGER.warning("job 终态回调失败：%s", exc)
        return dict(job)

    # ── 后台线程 ────────────────────────────────────────────────────

    def _ensure_worker_locked(self) -> None:
        """确保后台线程在跑（**没有就起一个**）—— **必须持锁调用**。

        * 线程退出时会在锁里把 `self._thread` 置 `None`
          ⇒ 「提交时线程刚好退出」不会把活**丢在队里没人跑**。
        """
        thread = self._thread
        if thread is not None and thread.is_alive():
            return
        thread = threading.Thread(
            target=self._loop, name="console-job-runner", daemon=True
        )
        self._thread = thread
        thread.start()

    def _loop(self) -> None:
        """后台线程的主循环 —— **队头跑完一条再取下一条**（严格 FIFO）。

        * 队列空了 ⇒ **退出线程**（下次提交再起）；
        * 一个 job 崩了不许带死线程 ⇒ 异常只记 warning。
        """
        while True:
            with self._lock:
                if not self._pending:
                    self._thread = None
                    self._running_job_id = ""
                    return
                payload = self._pending[0]
                self._running_job_id = str(
                    (payload.get("job") or {}).get("job_id") or ""
                )
            try:
                self._run_one(payload)
            except Exception as exc:  # noqa: BLE001 - 一个 job 崩了不许带死线程
                LOGGER.warning("跑 job 时内部异常：%s", exc)
            finally:
                with self._lock:
                    # 队头那条跑完 ⇒ **出队**（下一条顶上来）。
                    if self._pending and self._pending[0] is payload:
                        self._pending.popleft()
                    self._running_job_id = ""

    def _run_one(self, payload: Mapping[str, Any]) -> None:
        """真跑一条活（**在后台线程里**）。

        * 跑之前先记一条 `running`；
        * 跑完记一条终态（`ok` / `failed` / `timeout`）；
        * **成败只看 worker 自述**（R6）—— 不拿退出码判成败；
        * **失败 / 超时 ⇒ 试一次自动回退**（TASK-060）。
        """
        job = dict(payload.get("job") or {})
        prompt = str(payload.get("prompt") or "")
        workspace: str | None = None

        # TASK-079：执行前（含回退子 job，它们也走这里）复核密级 —— 在准备工作区 / 造 worker 之前。
        # 拒绝或闸本身异常 ⇒ fail-closed：不建工作区、不跑 worker、不回退，job 记 failed 并收尾审计。
        blocker = self._execution_blocker(job)
        if blocker:
            job["status"] = STATUS_FAILED
            job["finished_at"] = now_iso()
            job["exit"] = POLICY_BLOCKED_EXIT
            job["error"] = blocker
            job["duration_ms"] = 0
            job["result_summary"] = ""
            job["position"] = 0
            self.store.append(job)
            self._notify_state(job)
            if self._on_finish is not None:
                try:
                    self._on_finish(dict(job))
                except Exception as callback_exc:  # noqa: BLE001
                    LOGGER.warning("job 终态回调失败：%s", callback_exc)
            return

        if self._workspace_fn is not None:
            try:
                prepared = self._workspace_fn(dict(job))
                if isinstance(prepared, Mapping):
                    workspace = str(prepared.get("path") or "") or None
                    for key in ("workspace", "branch", "lease_name", "lease_owner", "merge_target", "context_pack"):
                        if prepared.get(key):
                            job[key] = prepared[key]
                elif prepared:
                    workspace = str(prepared)
                    job["workspace"] = workspace
            except Exception as exc:  # noqa: BLE001 - 工作区准备失败 ⇒ 明确 job 失败
                job["status"] = STATUS_FAILED
                job["finished_at"] = now_iso()
                job["error"] = f"工作区准备失败：{type(exc).__name__}: {exc}"
                job["duration_ms"] = 0
                job["position"] = 0
                self.store.append(job)
                self._notify_state(job)
                if self._on_finish is not None:
                    try:
                        self._on_finish(dict(job))
                    except Exception as callback_exc:  # noqa: BLE001
                        LOGGER.warning("job 终态回调失败：%s", callback_exc)
                return

        job["status"] = STATUS_RUNNING
        job["started_at"] = now_iso()
        job["position"] = 0
        self.store.append(job)
        self._notify_state(job)

        started = time.monotonic()
        ok = False
        reason = ""
        summary = ""
        error: str | None = None
        result: Any = None
        try:
            # TASK-072：把任务类型一并传下去 ⇒ `review` 的 agent job 显式只读。
            worker = self._make_worker(
                str(job.get("executor") or ""),
                workspace,
                kind=str(job.get(FIELD_KIND) or ""),
            )
            worker_prompt = prompt
            if workspace:
                context_file = Path(str(workspace)) / ".bandi" / "context" / "context.md"
                if context_file.is_file():
                    worker_prompt = (
                        prompt + "\n\n[BANDI CONTEXT] 先读 .bandi/context/context.md；"
                        "只取与本任务相关的约束/决策/playbook，不要重读全量历史。"
                    )
            result = worker(worker_prompt)
            ok, reason, summary = summarize_result(result)
            if not ok:
                error = (
                    reason
                    or "worker 没干完（reason.kind=（没有 turn_end 事件））。"
                )
        except Exception as exc:  # noqa: BLE001 - 执行器炸了 ⇒ 记失败，不带崩线程
            error = f"{type(exc).__name__}: {exc}"

        duration_ms = int((time.monotonic() - started) * 1000)

        if duration_ms > self.timeout_s * 1000:
            status = STATUS_TIMEOUT
            error = error or f"超过 {int(self.timeout_s)} 秒还没结束（按看门狗判超时）。"
        elif ok:
            status = STATUS_OK
        else:
            status = STATUS_FAILED

        artifacts = getattr(result, "artifacts", None)
        if artifacts is None and isinstance(result, Mapping):
            artifacts = result.get("artifacts")
        if isinstance(artifacts, list):
            job["artifacts"] = artifacts
        job["status"] = status
        job["finished_at"] = now_iso()
        job["exit"] = reason or None
        job["error"] = error
        job["duration_ms"] = duration_ms
        job["result_summary"] = summary
        job["position"] = 0
        self.store.append(job)
        self._notify_state(job)

        if self._on_finish is not None:
            try:
                self._on_finish(dict(job))
            except Exception as exc:  # noqa: BLE001 - 回调炸了不许改 job 的结论
                LOGGER.warning("job 终态回调失败：%s", exc)

        # ── 失败 ⇒ **自动回退**（TASK-060 / T20d）────────────
        # 超时**不许回退**：副作用可能已经发生，重跑同一 prompt 会重复执行；
        # 超时停在 timeout，等人工/对账处理。
        if status == STATUS_FAILED:
            self._maybe_fallback(job, prompt)

    def _execution_blocker(self, job: Mapping[str, Any]) -> str:
        """TASK-079：调执行前闸 ⇒ 空串放行；闸返回非空或抛异常 ⇒ 拒绝原因（异常不默认放行）。"""
        if self._execution_gate is None:
            return ""
        try:
            return str(self._execution_gate(dict(job)) or "")
        except Exception as exc:  # noqa: BLE001 - 闸异常 ⇒ fail-closed
            return f"执行前密级复核异常（{type(exc).__name__}）：按 L3 拒绝执行"

    # ── 自动回退（TASK-060 / T20d）─────────────────────────────────

    def _maybe_fallback(self, job: Mapping[str, Any], prompt: str) -> None:
        """这条活失败 / 超时 ⇒ **把链路的下一项排进队**（**最多 2 次**）。

        * 链路**只有一项**（显式执行器 / 默认 worker）⇒ **没有下一项**
          ⇒ **不回退**（老大显式指定的执行器不该被悄悄换掉）；
        * `attempt` 已经到上限（`router.MAX_ATTEMPTS`）⇒ **不再回退**
          ⇒ **不许无限重试**；
        * 下一项**执行器不合法**（白名单外）⇒ **不回退**（只记 warning）。
        """
        route = [str(item) for item in (job.get(FIELD_ROUTE) or [])]
        attempt = int(job.get(FIELD_ATTEMPT) or 1)
        if not route:
            return
        if attempt >= router_mod.MAX_ATTEMPTS:
            LOGGER.warning(
                "job %s 已尝试 %s 次，不再回退（上限 %s 次）",
                job.get("job_id"),
                attempt,
                router_mod.MAX_ATTEMPTS,
            )
            return
        # `attempt` 是 1 起的 ⇒ 下一项的下标就是 `attempt`。
        next_index = attempt
        if next_index >= len(route):
            return
        next_executor = route[next_index]
        try:
            self.resolve_executor(next_executor)
        except JobInvalid as exc:
            LOGGER.warning("回退项 %s 不可用（不回退）：%s", next_executor, exc)
            return
        self._enqueue_fallback(job, prompt, next_executor, next_index + 1)

    def _enqueue_fallback(
        self,
        parent: Mapping[str, Any],
        prompt: str,
        next_executor: str,
        next_attempt: int,
    ) -> dict[str, Any] | None:
        """把链路的**下一项**排进队尾 ⇒ 返回新 job（**排不上 ⇒ `None`**）。

        * 新 job 有**新的 `job_id`**，`fallback_of` 指向**父 job**；
        * `attempt` 记**第几次**（父的 +1），`route` 沿用父的**同一条链路**；
        * **排到队尾**（队列语义不变：FIFO）；
        * **队列上限照旧**（父 job 马上出队 ⇒ 允许它占的那个位置）；
        * **回退也要审计** ⇒ 交给 `on_fallback` 回调（server 写 `job.fallback`）。
        """
        kind_id, profile = parse_executor(
            next_executor, allowed_models=self.models()
        )
        child: dict[str, Any] = dict(parent)
        child["job_id"] = uuid.uuid4().hex[:12]
        child["created_at"] = now_iso()
        child["started_at"] = None
        child["finished_at"] = None
        child["executor"] = next_executor
        child["model"] = profile if kind_id in ANALYTIC_EXECUTORS else ""
        child["capability"] = (
            CAPABILITY_ADVISORY if kind_id in ANALYTIC_EXECUTORS else CAPABILITY_WORKER
        )
        child["status"] = STATUS_QUEUED
        child["exit"] = None
        child["error"] = None
        child["duration_ms"] = None
        child["result_summary"] = ""
        child["position"] = 0
        child[FIELD_ATTEMPT] = int(next_attempt)
        child[FIELD_FALLBACK_OF] = str(parent.get("job_id") or "")
        # **子 job 自己的一对流水 id**（不能沿用父的 ⇒ 那会串账）。
        child["audit_id"] = ""

        # ── 回调先行（server 用它写 `job.fallback` 审计 + 派流水 id）──
        if self._on_fallback is not None:
            try:
                self._on_fallback(dict(parent), child)
            except Exception as exc:  # noqa: BLE001 - 回调炸了不许拦掉回退
                LOGGER.warning("回退回调失败（继续回退）：%s", exc)

        with self._lock:
            # **父 job 还在队里（队头）** ⇒ 它马上出队
            # ⇒ 允许队列再多占它那个位置（上限口径不变）。
            if len(self._pending) > self.max_queue:
                LOGGER.warning(
                    "回退没排上（队列满了）：job %s 的下一项 %s",
                    parent.get("job_id"),
                    next_executor,
                )
                return None
            child["position"] = len(self._pending) + 1
            self.store.append(child)
            self._pending.append({"job": child, "prompt": prompt})
            self._ensure_worker_locked()
        self._notify_state(child)
        return dict(child)

    def _make_worker(
        self, executor: str, workspace: str | None = None, kind: str = ""
    ) -> Callable[[str], Any]:
        """造一个「跑一条 prompt」的函数（**依赖从外面进** ⇒ 单测可注入）。

        * `worker:<profile>` ⇒ 交给 `worker_factory`（**会跑活**）；
        * `claude:<model>` / `kimi:<model>` / `deepseek:<model>` ⇒
          交给 `analytic_factory`（**只分析**，见 `v2/console/executors_adapters.py`）；
        * `agent:<id>` ⇒ 交给 `agent_factory`；**TASK-072**：任务类型 `kind == "review"`
          ⇒ 显式 `readonly=True`，其它 ⇒ `readonly=False`
          （仅当 factory 签名接受 `readonly` 才传 ⇒ 旧的两参 factory 照常可用）。
        """
        executor_kind, _profile = parse_executor(
            executor, allowed_models=self.models()
        )
        if executor_kind == EXECUTOR_AGENT:
            if self._agent_factory is None:
                raise JobInvalid("没配 Agent 执行器（控制台派活跑不起来）。")
            agent_kwargs: dict[str, Any] = {}
            if workspace is not None and _takes_keyword(self._agent_factory, "workspace"):
                agent_kwargs["workspace"] = workspace
            if _takes_keyword(self._agent_factory, "readonly"):
                # 评审角色 = 真实只读权限（不是路由名字）。
                agent_kwargs["readonly"] = (
                    router_mod.normalize_kind(kind) == router_mod.KIND_REVIEW
                )
            return self._agent_factory(str(_profile), **agent_kwargs)
        kind = executor_kind
        if kind in ANALYTIC_EXECUTORS:
            if self._analytic_factory is None:
                raise JobInvalid(
                    "没配分析型执行器（控制台派活跑不起来）。"
                )
            if workspace is not None and _takes_keyword(self._analytic_factory, "workspace"):
                return self._analytic_factory(executor, workspace=workspace)
            return self._analytic_factory(executor)
        if self._worker_factory is None:
            raise JobInvalid("没配 worker 执行器（控制台派活跑不起来）。")
        if workspace is not None and _takes_keyword(self._worker_factory, "workspace"):
            return self._worker_factory(executor, workspace=workspace)
        return self._worker_factory(executor)

    # ── 重启恢复 ────────────────────────────────────────────────────

    def recover_orphans(self) -> list[dict[str, Any]]:
        """服务重启后：把遗留的 `queued` 标成 `failed(queue_lost_on_restart)`。

        * **不自动重跑**（避免重启风暴 —— 一重启就把老活全放出去）；
        * **不静默丢** —— 每条都写一条终态流水（调用方再补一条审计）。

        :returns: 被恢复的 job 记录（**空的列表** ⇒ 没有遗留）。
        """
        recovered: list[dict[str, Any]] = []
        for row in self.store.read_latest():
            if str(row.get("status") or "") != STATUS_QUEUED:
                continue
            job = dict(row)
            job["status"] = STATUS_FAILED
            job["finished_at"] = now_iso()
            job["exit"] = None
            job["error"] = RESTART_LOST_REASON
            job["duration_ms"] = None
            job["position"] = 0
            self.store.append(job)
            recovered.append(job)
        return recovered

    # ── 查询 ────────────────────────────────────────────────────────

    def get(self, job_id: str) -> dict[str, Any] | None:
        """查一个 job（**查不到 ⇒ `None`**）。"""
        wanted = str(job_id or "").strip()
        if not wanted:
            return None
        rows = self.store.read_latest()
        positions = self._positions(rows)
        for row in rows:
            if str(row.get("job_id") or "") == wanted:
                return self._effective(row, positions)
        return None

    def list(self, limit: int = DEFAULT_LIMIT) -> list[dict[str, Any]]:
        """列最近的 job（**新的在前**）。"""
        try:
            count = int(limit)
        except (TypeError, ValueError):
            count = DEFAULT_LIMIT
        count = max(0, min(count, MAX_LIMIT))
        rows = self.store.read_latest()
        positions = self._positions(rows)
        rows.reverse()  # 追加式流水 ⇒ 末尾最新 ⇒ 倒序就是「新的在前」
        return [self._effective(row, positions) for row in rows[:count]]

    def positions(self) -> dict[str, int]:
        """当前排队中的 job ⇒ **排队序号（1 起）**（对外的只读视图）。"""
        return self._positions(self.store.read_latest())

    def _latest_by_id(self) -> dict[str, dict[str, Any]]:
        """流水里每个 job 的**最新一条**（按 `job_id` 索引）。"""
        out: dict[str, dict[str, Any]] = {}
        for row in self.store.read_latest():
            job_id = str(row.get("job_id") or "")
            if job_id:
                out[job_id] = row
        return out

    def _positions(self, rows: list[dict[str, Any]]) -> dict[str, int]:
        """排队中的 job ⇒ **排队序号（1 起）**；不在排队的 ⇒ 0。

        * **正在跑的那条不在排队序列里** ⇒ 它的序号是 0；
        * 剩下的排队中的活按 FIFO 顺序从 1 开始排；
        * 「谁在跑」**看流水里的最新状态**（`status == running`）
          ⇒ 不会算歪（内存标志位与流水有一瞬间的不一致）。
        """
        statuses = {
            str(row.get("job_id") or ""): str(row.get("status") or "")
            for row in rows
        }
        with self._lock:
            items = list(self._pending)
        out: dict[str, int] = {}
        rank = 0
        for payload in items:
            job_id = str((payload.get("job") or {}).get("job_id") or "")
            if statuses.get(job_id) == STATUS_RUNNING:
                out[job_id] = 0
                continue
            rank += 1
            out[job_id] = rank
        return out

    def _effective(
        self, row: Mapping[str, Any], positions: Mapping[str, int]
    ) -> dict[str, Any]:
        """把一条流水记录变成「现在看到的样子」。

        * **位次**：排队中的按**当前排队序号**（1 起）；其它（正在跑 / 已结束）⇒ **0**；
        * **惰性超时判定**：还在 `running`、但已经超过看门狗时限
          ⇒ 显示成 `timeout`（**不等后台线程自己醒**）。
        """
        job = dict(row)
        status = str(job.get("status") or "")
        if status == STATUS_QUEUED:
            job["position"] = int(positions.get(str(job.get("job_id") or ""), 0))
        else:
            job["position"] = 0
        if status == STATUS_RUNNING:
            started = job.get("started_at")
            elapsed = self._elapsed_s(started)
            if elapsed is not None and elapsed > self.timeout_s:
                job["status"] = STATUS_TIMEOUT
                job["error"] = job.get("error") or (
                    f"超过 {int(self.timeout_s)} 秒还没结束（按看门狗判超时）。"
                )
                job["position"] = 0
                job["finished_at"] = job.get("finished_at") or now_iso()
                # 不只在返回值里显示 timeout；补一条终态流水，账上也有 finished_at。
                try:
                    self.store.append(job)
                except OSError:
                    pass
        job["wait_state"] = wait_state(job)
        return job

    def _elapsed_s(self, started_at: Any) -> float | None:
        """从 `started_at` 到现在过了多少秒（**算不出来 ⇒ `None`**）。"""
        text = str(started_at or "").strip()
        if not text:
            return None
        try:
            stamp = datetime.fromisoformat(text)
        except ValueError:
            return None
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - stamp).total_seconds()


__all__ = [
    "ANALYTIC_EXECUTORS",
    "CAPABILITY_ADVISORY",
    "CAPABILITY_WORKER",
    "CANCEL_REASON",
    "POLICY_BLOCKED_EXIT",
    "DEFAULT_LIMIT",
    "DEFAULT_LOG_PATH",
    "DEFAULT_TIMEOUT_S",
    "EXECUTOR_HAND",
    "EXECUTOR_WORKER",
    "FIELD_ATTEMPT",
    "FIELD_FALLBACK_OF",
    "FIELD_KIND",
    "FIELD_ROUTE",
    "HAND_REJECTION",
    "JOBS_FILENAME",
    "KEEP_DAYS",
    "MAX_BYTES",
    "MAX_LIMIT",
    "MAX_QUEUE",
    "PREVIEW_MAX_CHARS",
    "PROMPT_MAX_LEN",
    "PROMPT_MIN_LEN",
    "RESTART_LOST_REASON",
    "RETIRED_EXECUTORS",
    "STATUS_FAILED",
    "STATUS_OK",
    "STATUS_QUEUED",
    "STATUS_RUNNING",
    "STATUS_TIMEOUT",
    "SUMMARY_MAX_CHARS",
    "TERMINAL_STATUSES",
    "JobInvalid",
    "JobNotCancellable",
    "JobNotFound",
    "JobQueueFull",
    "JobRunner",
    "JobStore",
    "now_iso",
    "parse_executor",
    "prompt_preview",
    "prompt_sha256",
    "summarize_result",
]
