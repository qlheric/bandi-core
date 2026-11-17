"""飞书网关 CLI —— 一条命令把网关跑起来。

```bash
python scripts/feishu_gateway.py start            # 常驻（长连接）
python scripts/feishu_gateway.py send-test "hi"   # 给引导 chat 发一条文本（自检）
python scripts/feishu_gateway.py show-owner       # 打印已记录的 first sender / allow 配置（不含 secret）
```

**`start` 干了什么**

1. 读配置（凭据文件 + 环境变量 + 白名单文件）⇒ `FeishuConfig`；
2. 构造 `FeishuApi`（发消息）、`M1Client`（真 HTTP，`stub=False`）、
   `Gateway`（业务网关）；
3. **真链**：`runner` = `run_dispatch_guarded(dispatch, dispatch_id=event_id, client=…, …)`；
4. **真审批**：`resolver_with_run_id` = `resolve_approval(decision, *, client, run_id, item_id, …)`
   —— `decision` 由 `approved` 推（`True` ⇒ `approve`）；
5. 起长连接（`v2.touch.ws.run_long_connection`）⇒ 收消息、派单、回卡；
6. 打印启动摘要（**不回显 secret**）；SIGINT 优雅退出。

**入站闸（`admit_message`）** —— 在调网关**之前**跑：

* **会话白名单** —— `allowed_chat_ids` 非空 ⇒ 只收名单内的；
  为空 ⇒ **引导期**，只收 `var/feishu-bootstrap-chat.txt` 里那一个会话；
* **首个发送者记录** —— 引导期第一条消息到达时，把发送者的**完整 open_id**
  记到 `var/feishu-first-sender.json`（供老大确认后写进 `owner_open_ids` 锁死）。

**红线**

* **凭据只在内存** —— 不落盘、不打印（`repr` 也不含 secret）；
* **去重表用绝对路径** —— `Path(__file__).resolve().parents[1] / "var" / …`
  （相对路径会因为换 cwd 另起一张表 ⇒ 去重失效，RESULT-021 §6.3 已警告）；
* **真链不吞异常** —— M1 报错原样透出，由 `Gateway` 兜住并回一句失败文本；
* **Windows 终端是 GBK** —— 本模块的 `print` 走 **UTF-8 包装的 stdout**
  （否则一个 `⇒` 就能让 CLI 崩掉 —— 2026-11-06 真机实测踩到）。

**worker**：`--worker` 开关（默认**不跑**）。T11c 起接上了：

* **凭据注入** —— 从 `G:\\DSH-Home\\.credentials.yaml` 的 `DEEPSEEK_API_KEY`
  （或环境变量 `DEEPSEEK_API_KEY`）读出 key，塞进子进程的 `env_extra`；
  **只进内存，不打印、不落盘**；读不到 ⇒ **打警告并继续**（dsh 可能用它自己的配置）；
* **结果卡** —— runner 用 `run_dispatch_guarded(..., include_text=True)`
  ⇒ worker 跑完的文本摘要能进结果卡；
* **启动摘要** —— `worker：开` 时打印 `profile` / `timeout` / **凭据来源（名称，不含值）**。

**T11f：开机常驻 + 日志轮转（免管理员）**

* `--log-file PATH` —— 给了就**把日志写进文件**（`start` 子命令上）；
  不给 ⇒ **保持原来的 stdout 行为**（既有日志内容一个字都不许变）；
* `--log-max-bytes N` —— 轮转阈值（**缺省 5 MB**）；
  超阈值 ⇒ 旧的进 `<日志>.1`（**只留一份** ⇒ 再超就覆盖 `.1`）；
* SDK 那行 `connected to wss://…`（`lark_oapi` 自己的 logger `"Lark"`）
  也**一起进文件**（否则真机核对「重连」时抓不到那行）。

**T11d：接单卡必须「秒回」（ack 前置）**

真机事故（2026-11-06 11:24）：老板发完消息 **42 秒没有任何回复** ——
**接单卡被 worker 阻塞了**（worker 跑完才发卡）。

现在：

* `runner` **多收一个 `on_dispatched` 关键字**（`v2.chain` 在**建 run 成功、
  跑 worker 之前**调它）⇒ 网关**立刻**回「已接单」卡 ⇒ **不等 worker**；
* **四步日志**（每步一行、带时间 —— 下次事故一眼定位）：
  ① 收到消息 → ② 已发接单卡（run=…）→ ③ worker 开始 → ④ worker 完成
  （success/reason/耗时）→ ⑤ 已发结果卡。

**T13-3c：结果卡补「耗时 + 用量」+ 审批卡超时提醒**

* **结果卡**：网关把 **M1 客户端**注入 `Gateway` ⇒ worker 跑完后
  best-effort `GET /runs/{run_id}` 取 `budget.used_tokens`（**取不到就不显示**）；
  耗时由网关侧实测（run 开始 → worker 结束）。
* **审批卡超时提醒**：`--approval-remind-minutes`（**缺省 15 分钟**，`0` ⇒ 关闭）
  ⇒ 起一个 **daemon 后台线程**（`v2.touch.gateway.ApprovalReminder`），
  每 60s 扫 `var/feishu-approvals.jsonl` ⇒ 给「创建超过阈值还没拍板」的卡
  发一张**无按钮**提醒卡 ⇒ **每张卡最多提醒 1 次**。
"""

from __future__ import annotations

import argparse
import io
import logging
import logging.handlers
import os
import signal
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

#: 仓根（本文件在 `scripts/` 下 ⇒ 上一级就是仓根）。
REPO_ROOT = Path(__file__).resolve().parents[1]

#: 运行产物目录（**绝对路径** —— 见模块 docstring 的红线）。
VAR_DIR = REPO_ROOT / "var"

#: 凭据文件的缺省位置（与 `docs/feishu-touch.md` §5 一致）。
DEFAULT_CREDENTIALS = Path(r"G:\DSH-Home\.credentials.yaml")

#: 日志格式（简洁 + 中文）。
LOG_FORMAT = "%(asctime)s %(levelname)-5s %(name)s：%(message)s"

#: 日志轮转阈值（**缺省 5 MB** —— TASK-028 §2.3）。
DEFAULT_LOG_MAX_BYTES = 5 * 1024 * 1024

#: 轮转后保留的备份份数（**只留一份 `.1`** —— TASK-028 §2.2）。
LOG_BACKUP_COUNT = 1

#: 审批卡超时提醒的**缺省阈值（分钟）**（T13-3c §1.3）。
DEFAULT_APPROVAL_REMIND_MINUTES = 15

#: 运行账（去重表 / 审批账）轮转备份的**缺省保留天数**（T17a）。
DEFAULT_ROTATE_KEEP_DAYS = 7

#: 去重表的**缺省轮转阈值（MB）**（T17c 起 CLI 可配）。
DEFAULT_DEDUPE_MAX_MB = 8

#: 审批状态账的**缺省轮转阈值（MB）**（T17c 起 CLI 可配）。
DEFAULT_APPROVAL_MAX_MB = 2

#: 被替换掉的 stdout/stderr 包装器 —— **全局持有**，不许让它被 GC
#: （`TextIOWrapper` 被回收时会**关掉底层 buffer** ⇒ pytest 的捕获临时文件
#: 会因此提前关闭 ⇒ 后续写入报 "I/O operation on closed file"）。
_STDOUT_WRAPPERS: list[Any] = []


def _force_utf8_stdout() -> None:
    """把 stdout/stderr 弄成 **UTF-8 且 errors="replace"**（Windows GBK 终端不再崩）。

    **为什么必须有这层**（TASK-041）：
    ① GBK 控制台上 `print("… ⇒ …")` 会抛 `UnicodeEncodeError`（2026-11-06 实测）；
    ② **argparse 打印 help 时用的是当前 stdout 的编码** ⇒ 只要终端是 GBK，
    `--help` 里那个 `⇒`（U+21D2，GBK 里没有）就会让 CLI **直接崩掉**
    （2026-11-07 实测：`UnicodeEncodeError: 'gbk' codec can't encode character '\u21d2'`）。

    **做法**：
    * **优先用 `reconfigure`**（Python 3.7+）—— 原地改编码，**不换对象**
      ⇒ 不碰底层 buffer ⇒ 不会把 pytest 的捕获临时文件提前关掉；
    * **没有 `reconfigure` 才退回 `TextIOWrapper`**（并把包装器**全局持有**，
      防 GC 关掉底层 buffer）。

    **已经是 UTF-8 的流不动**（pytest 的捕获流就是 UTF-8）。
    """
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is None:
            continue
        encoding = (getattr(stream, "encoding", "") or "").lower().replace("-", "")
        if encoding in ("utf8", "utf_8"):
            continue  # 已经是 UTF-8 ⇒ 不动
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
                continue
            except (ValueError, OSError, io.UnsupportedOperation):
                pass  # 这个流不支持 reconfigure ⇒ 走下面的包装器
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


def _rotate_if_needed(path: Path, max_bytes: int) -> bool:
    """日志超过阈值 ⇒ 轮转（**只留一份 `.1`**）；没超 ⇒ 什么都不做。

    * 返回 `True` 表示**这次真的轮转了**（便于调用方/测试断言）；
    * `.1` 已存在 ⇒ **覆盖**它（只保一份，不留 `.2`、`.3`…）；
    * 轮转后**原文件被清空**（保留同一个路径 ⇒ 看门狗的 `>>` 重定向不用改）。

    **为什么不直接用 `RotatingFileHandler`**：它按「写入时」判断，
    单条日志就能把文件顶过阈值；这里要的是「启动前检查一次」的语义
    （TASK-028 §2.2 的 `:rotate`），**纯文件级、可单测、不依赖 handler 状态**。
    """
    if max_bytes <= 0:
        return False
    try:
        if not path.exists():
            return False
        size = path.stat().st_size
    except OSError:
        return False
    if size <= max_bytes:
        return False

    backup = path.with_name(path.name + ".1")
    try:
        # **复制**而不是 `rename`：Windows 上文件被打开（logger 句柄）时
        # `rename` 会直接失败 ⇒ 轮转会永远不生效 ⇒ 用「读出来写进 .1 + 原文件截断」
        # （原路径仍是同一个文件 ⇒ 看门狗的 `>>` 重定向不用改）。
        backup.write_bytes(path.read_bytes())
        # 原文件**清空**（不是删掉）⇒ 看门狗的 `>>` 重定向照样能用。
        with path.open("wb"):
            pass
    except OSError:
        return False
    return True


def _setup_logging(level: str = "INFO", log_file: str | Path | None = None,
                   log_max_bytes: int = DEFAULT_LOG_MAX_BYTES) -> None:
    """配好日志（**不打印凭据**）。

    * `log_file` 给了 ⇒ 日志**写文件**（并按 `log_max_bytes` 轮转）；
      不给 ⇒ **保持原来的 stdout 行为**（不许改既有日志内容）。

    **为什么连 SDK 的 `Lark` logger 一起收编**：`lark_oapi`
    的 `connected to wss://…` 那行是 SDK 用自己的 logger
    （`"Lark"`）打的 ⇒ 只配 root handler 的话，那行**不会**进我们的日志文件
    ⇒ 判据 3「重连那一行」就抓不到。
    """
    root = logging.getLogger()
    root.setLevel(getattr(logging, str(level).upper(), logging.INFO))

    if not log_file:
        # 缺省：**保持既有行为**（basicConfig ⇒ stdout）。
        # ⚠️ 这里**不动** SDK 的 logger —— 既有 stdout 行为一个字都不许变。
        logging.basicConfig(
            level=getattr(logging, str(level).upper(), logging.INFO),
            format=LOG_FORMAT,
        )
        return

    path = Path(log_file)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    # 启动前先轮转一次（超阈值 ⇒ 旧的进 `.1`）。
    _rotate_if_needed(path, log_max_bytes)

    # `maxBytes=0` ⇒ **禁用**轮转（RotatingFileHandler 的约定）。
    # 负数没有意义 ⇒ 归一成 0（禁用），不许当成「每条都滚」的怪阈值。
    max_bytes = int(log_max_bytes)
    if max_bytes < 0:
        max_bytes = 0
    handler = logging.handlers.RotatingFileHandler(
        path,
        maxBytes=max_bytes,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    root.handlers = [handler]
    root.setLevel(getattr(logging, str(level).upper(), logging.INFO))

    # 只有「落文件」这一路才收编 SDK 的 logger（stdout 那一路不许动）。
    _adopt_sdk_logger()


def _adopt_sdk_logger() -> None:
    """把 SDK 的 logger（`"Lark"`）收进 root ⇒ 它的日志也进我们的日志文件。

    **为什么要收编**：`lark_oapi` 的 `connected to wss://…` 那行是 SDK 用
    自己的 logger 打的 ⇒ 只配 root handler 的话，那行**不会**进日志文件
    ⇒ 判据「重启后重新连上」就抓不到那行。

    **为什么要先 import**：SDK 是在 `import lark_oapi` 时给 `"Lark"` 挂上
    自己的 stdout handler 的 ⇒ 不先 import 就清，清的是**空的**（等于没清）
    ⇒ 那行会**同时**进 stdout 和文件（看门狗的 `>>` 会让它在文件里出现两次）。

    **为什么清 handler 而不是只设 propagate**：SDK 那个 handler 是
    `StreamHandler(sys.stdout)` ⇒ 不清 ⇒ 日志会跑到 stdout ⇒ 落不进文件。
    """
    try:
        import lark_oapi  # noqa: F401 - 只为触发 SDK 的 logger 初始化
    except Exception:  # noqa: BLE001 - SDK 没装也不该因此起不来
        pass
    sdk_logger = logging.getLogger("Lark")
    sdk_logger.handlers = []
    sdk_logger.propagate = True


def build_logger(level: str = "INFO", log_file: str | Path | None = None,
                 log_max_bytes: int = DEFAULT_LOG_MAX_BYTES) -> logging.Logger:
    """**公共入口**：配好日志并返回网关的 logger。

    * `log_file` 给了 ⇒ 日志**写文件**（按 `log_max_bytes` 轮转，**只留 `.1`**）；
      不给 ⇒ **保持原来的 stdout 行为**（既有日志内容一个字都不许变）。

    返回的是 `logging.getLogger("feishu_gateway")` —— 业务代码照旧用它打日志。
    """
    _setup_logging(level, log_file, log_max_bytes)
    return logging.getLogger("feishu_gateway")


def _ensure_repo_on_path() -> None:
    """把仓根塞进 `sys.path`（直接 `python scripts/feishu_gateway.py` 时用）。"""
    root = str(REPO_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)


def _load_config(args: argparse.Namespace) -> Any:
    """读配置（凭据文件 / 白名单文件 / 环境变量）。"""
    _ensure_repo_on_path()
    from v2.touch.config import load_config_with_dir

    return load_config_with_dir(
        data_dir=VAR_DIR,
        credentials=Path(args.credentials),
        allow_file=Path(args.allow) if args.allow else None,
    )


def _build_api(config: Any) -> Any:
    """构造 `FeishuApi`（发送端）。"""
    _ensure_repo_on_path()
    from v2.touch.feishu_api import FeishuApi

    return FeishuApi(config.app_id, config.app_secret)


def _build_m1_client(config: Any) -> Any:
    """构造 M1 客户端（**真 HTTP** —— `stub=False`）。"""
    _ensure_repo_on_path()
    from v2.bridge.client import M1Client

    return M1Client(config.m1_base_url, stub=False)


def _build_governor(governance_dir: Path) -> Any:
    """构造治理闸（**fail-closed** —— 没有心跳就不许开跑）。"""
    _ensure_repo_on_path()
    from v2.governance.state import Governor

    return Governor(governance_dir)


def _build_admit_hook(config: Any, logger: logging.Logger) -> Any:
    """造**入站闸**：会话白名单 + 引导期记录首个发送者。

    * 会话不在白名单 ⇒ 拒收（**不进门**，不占去重表）；
    * 引导期第一条消息 ⇒ 记下发送者的完整 open_id（供老大确认后锁死）。

    **注意**：鉴权（owner 白名单）是**网关层**的事（`Gateway.handle_message`）；
    本闸只管**会话**（哪个群/单聊能收）。
    """

    def _admit(msg: Any) -> bool:
        # ── 四步日志之①：收到消息（带时间）──
        logger.info(
            "① 收到消息：event_id=%s chat_id=%s message_id=%s",
            getattr(msg, "event_id", ""),
            getattr(msg, "chat_id", ""),
            getattr(msg, "message_id", ""),
        )
        if not config.is_chat_allowed(msg.chat_id):
            logger.info(
                "会话不在白名单 ⇒ 拒收：chat_id=%s open_id=%s",
                msg.chat_id,
                msg.open_id,
            )
            return False
        # 引导期 ⇒ 记下首个发送者（**只记第一回**）
        try:
            path = config.record_first_sender(
                msg.open_id,
                chat_id=msg.chat_id,
                at=datetime.now().isoformat(timespec="seconds"),
            )
            if path.exists():
                logger.info(
                    "首个发送者已记录：%s（老大确认后写进 var/feishu-allow.json 的 owner_open_ids）",
                    path,
                )
        except OSError as exc:
            logger.warning("记首个发送者失败（不影响业务）：%s", exc)
        return True

    return _admit


def _build_gateway(
    *,
    config: Any,
    api: Any,
    client: Any,
    runner_worker: Any = None,
    governance_dir: Path | None = None,
    logger: logging.Logger | None = None,
    rotate_keep_days: int = DEFAULT_ROTATE_KEEP_DAYS,
    dedupe_max_bytes: int = DEFAULT_DEDUPE_MAX_MB * 1024 * 1024,
    approval_max_bytes: int = DEFAULT_APPROVAL_MAX_MB * 1024 * 1024,
) -> Any:
    """把 `Gateway` 的三个注入点接到**真实现**上。

    * `runner` —— `run_dispatch_guarded`（真链，**T11d 起支持 `on_dispatched`**）；
    * `resolver_with_run_id` —— `resolve_approval`（真审批）；
    * `resolver` —— 保留三参版（**没有 run_id 上下文 ⇒ 明确报错**，
      不许猜一个 run_id 去续跑）；
    * `m1_client` —— **T13-3c**：注入 M1 客户端 ⇒ 结果卡能 best-effort
      取 `budget.used_tokens`（**取不到就不显示，绝不造数**）。
    * `rotate_keep_days` —— **T17a**：运行账轮转备份的保留天数
      （**T17c**：同时是 `.bak` 的读窗口 ⇒ 留几天就读几天的备份）。
    * `dedupe_max_bytes` / `approval_max_bytes` —— **T17c**：轮转阈值（字节）。
    """
    _ensure_repo_on_path()
    from v2.approval.context import ContextStore
    from v2.chain import resolve_approval, run_dispatch_guarded
    from v2.console import tasks as tasks_mod
    from v2.touch.gateway import Gateway, GatewayConfig

    log = logger if logger is not None else logging.getLogger("feishu_gateway")
    context_store = ContextStore(config.data_dir / "context")
    governor = _build_governor(governance_dir) if governance_dir else None

    def _runner(
        dispatch: dict,
        event_id: str,
        *,
        on_dispatched: Any = None,
    ) -> dict:
        """**真链**：起 run（可能命中审批闸 ⇒ 建 `waiting_approval` 的 run）。

        `include_text=True` ⇒ worker 跑完的**文本摘要**随结果一起回来
        ⇒ 网关能把它放进**结果卡**（T11c）。

        **`on_dispatched`**（T11d）：`v2.chain` 在**建 run 成功、跑 worker 之前**
        调它 ⇒ 网关**立刻**回「已接单」卡 ⇒ **不等 worker**
        （真机事故：42 秒无任何回复）。
        """
        return run_dispatch_guarded(
            dispatch,
            dispatch_id=event_id,
            client=client,
            fact_log=config.data_dir / "feishu-chain.jsonl",
            worker=runner_worker,
            context_store=context_store,
            item_id=event_id,
            governor=governor,
            governance_dir=governance_dir,
            include_text=True,
            on_dispatched=on_dispatched,
        )

    def _runner_with_retry(
        dispatch: dict,
        event_id: str,
        *,
        on_dispatched: Any = None,
    ) -> dict:
        """受控重试一次：worker 失败（含 tool_error）才重试；审批不动。

        只重试一次，且第二次不再发接单卡，避免老板看到两张接单卡。
        """
        result = _runner(dispatch, event_id, on_dispatched=on_dispatched)
        worker = result.get("worker") if isinstance(result, dict) else None
        if not isinstance(worker, dict):
            return result
        if worker.get("success") is not False and worker.get("ok") is not False:
            return result
        # 超时不是可重试的瞬时错误：重跑很可能再次耗满 900s，且会产生第二条 run。
        if "timeout" in str(worker.get("reason_kind") or "").lower():
            log.warning("worker 超时，不自动重试：run=%s", str(result.get("run_id") or ""))
            return result
        retry_event = f"{event_id}:retry1"
        log.warning(
            "worker 失败，自动重试一次：run=%s reason=%s",
            str(result.get("run_id") or ""), worker.get("reason_kind") or "",
        )
        retry_dispatch = dict(dispatch)
        retry_dispatch["dedup_key"] = "feishu:" + retry_event
        retry_dispatch["m1_run_id"] = ""
        retried = _runner(retry_dispatch, retry_event, on_dispatched=None)
        retry_worker = retried.get("worker") if isinstance(retried, dict) else None
        retry_ok = isinstance(retry_worker, dict) and retry_worker.get("success") is not False
        try:
            from v2.touch.retry_log import append_retry
            append_retry(
                Path(config.data_dir),
                run_id=str(result.get("run_id") or ""),
                reason=str(worker.get("reason_kind") or "tool_error"),
                success=retry_ok,
                retry_run_id=str(retried.get("run_id") or "") if isinstance(retried, dict) else "",
            )
        except Exception as exc:  # noqa: BLE001 - 观测账不许拖垮重试
            log.warning("重试观测写入失败：%s", exc)
        if isinstance(retried, dict) and isinstance(retried.get("worker"), dict):
            return retried
        return result

    def _prompt_for_item(item_id: str) -> str:
        """从**双库**里取这个事项的正文（审批放行后要交给 worker 的 prompt）。

        双库里派单时就记过 `{"text": …}`（见 `run_dispatch_guarded` 的
        `context_store.append_event`）⇒ **不用**另存一份，也不猜。

        取不到 ⇒ 空串（调用方据此**不跑 worker** —— 不许编一个 prompt）。
        """
        try:
            records = context_store.load(item_id)
        except (OSError, ValueError):
            return ""
        for record in records:
            if record.get("kind") != "event":
                continue
            payload = record.get("payload")
            if not isinstance(payload, dict):
                continue
            text = str(payload.get("text") or "")
            if text.strip():
                return text
        return ""

    def _resolver_with_run_id(
        card_id: int,
        item_id: str,
        approved: bool,
        run_id: str,
    ) -> dict:
        """**真审批**：`resolve_approval(decision, *, client, run_id, item_id, …)`。

        **`run_id` 必须有** —— 没有它就不知道该续哪个 run ⇒ 明确报错，
        **不许猜**（TASK-022 §3.0 的硬要求）。

        **T11c**：approve 且有 worker ⇒ 跑 worker 并把**文本摘要**带回来
        ⇒ 网关据此发**结果卡**（点「继续」后老板能看到执行结果）。
        取不到正文 ⇒ **不跑 worker**（不许编 prompt）。
        """
        if not run_id:
            raise ValueError(
                "审批没有 run_id：按钮 value 里没带 run_id"
                "（卡片是旧版发的？请重发一张审批卡）"
            )
        decision = "approve" if approved else "deny"
        prompt = _prompt_for_item(item_id)
        # 有正文才跑 worker（没正文 ⇒ 不许编一个 prompt 出来）。
        worker = runner_worker if (prompt and approved) else None
        return resolve_approval(
            decision,
            client=client,
            run_id=run_id,
            item_id=item_id,
            context_store=context_store,
            card_id=card_id,
            worker=worker,
            prompt=prompt or None,
            title=prompt or "（双库里没有这个事项的正文）",
            governor=governor,
            governance_dir=governance_dir,
            include_text=True,
        )

    def _resolver(card_id: int, item_id: str, approved: bool) -> dict:
        """三参版 resolver —— **没有 run_id 上下文** ⇒ 明确报错（不猜）。"""
        raise ValueError(
            "三参 resolver 没有 run_id 上下文：请用 resolver_with_run_id"
        )

    def _task_recorder(action: str, payload: dict) -> Any:
        """飞书消息 → 统一任务账（best-effort；账坏了不拖垮消息）。"""
        data_dir = Path(config.data_dir)
        try:
            if action == "created":
                run_id = str(payload.get("run_id") or "")
                existing = (
                    tasks_mod.find_task_by_run(data_dir, run_id, preferred_source="")
                    if run_id else None
                )
                made = tasks_mod.create_task(
                    data_dir,
                    title=str(payload.get("title") or "飞书任务"),
                    source="feishu",
                    prompt_preview=str(payload.get("prompt_preview") or ""),
                    run_id=run_id,
                    idempotency_key="feishu:" + str(payload.get("event_id") or ""),
                )
                made_id = made["task"]["id"]
                if (
                    existing
                    and existing.get("id") != made_id
                    and str(existing.get("source") or "") == "m1"
                ):
                    try:
                        tasks_mod.append_event(
                            data_dir, str(existing["id"]), "rejected",
                            actor="gateway",
                            note=f"同一 run 已由飞书任务 {made_id} 接管，占位单关闭",
                        )
                    except Exception as exc:  # noqa: BLE001 - 占位单收口失败不拖垮任务
                        log.warning("占位任务收口失败：%s", exc)
                return made_id
            if action == "event":
                run_id = str(payload.get("run_id") or "")
                task_id = str(payload.get("task_id") or "")
                if not run_id and not task_id:
                    return None
                task = tasks_mod.get_task(data_dir, task_id) if task_id else None
                if task is None:
                    task = tasks_mod.find_task_by_run(data_dir, run_id)
                if task is None:
                    return None
                tasks_mod.append_event(
                    data_dir,
                    task["id"],
                    str(payload.get("type") or "note"),
                    note=str(payload.get("note") or ""),
                )
                return task["id"]
        except Exception as exc:  # noqa: BLE001 - 任务账失败不阻塞飞书
            log.warning("任务账写入失败（action=%s）：%s", action, exc)
            return None
        return None

    gateway_config = GatewayConfig(
        owner_open_ids=config.owner_open_ids,
        dedupe_path=config.data_dir / "feishu-events.jsonl",
    )
    return Gateway(
        api,
        runner=_runner_with_retry,
        resolver=_resolver,
        resolver_with_run_id=_resolver_with_run_id,
        config=gateway_config,
        # T13-3c：注入 M1 客户端 ⇒ 结果卡能 best-effort 取 tokens。
        m1_client=client,
        # T17a：运行账轮转（去重表 / 审批账超限就改名存档）。
        # T17c：阈值与保留天数**可配**（CLI 开关）。
        keep_days=int(rotate_keep_days),
        dedupe_max_bytes=int(dedupe_max_bytes),
        approval_max_bytes=int(approval_max_bytes),
        task_recorder=_task_recorder,
    )


def _read_deepseek_key(credentials: Path) -> tuple[str, str]:
    """读 `DEEPSEEK_API_KEY` ⇒ 返回 `(key, 来源名称)`。

    **来源名称**只说「从哪儿来的」（如「环境变量 DEEPSEEK_API_KEY」/「凭据文件」），
    **绝不含值** —— 启动摘要会打它。

    优先级：**环境变量** > **凭据文件**（环境变量是本机临时覆盖，更近）。
    两处都没有 ⇒ 返回 `("", "（无）")`。
    """
    env_value = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if env_value:
        return env_value, "环境变量 DEEPSEEK_API_KEY"

    _ensure_repo_on_path()
    from v2.touch.config import read_credentials_file

    try:
        creds = read_credentials_file(Path(credentials))
    except Exception:  # noqa: BLE001 - 读不到凭据不该起不来
        return "", "（无）"
    value = str(creds.get("DEEPSEEK_API_KEY", "") or "").strip()
    if value:
        return value, f"凭据文件 {credentials}"
    return "", "（无）"


def _make_worker(
    *,
    credentials: Path | None = None,
    profile: str = "headless",
    timeout_s: float = 900.0,
    logger: logging.Logger | None = None,
) -> tuple[Any, dict[str, Any]]:
    """造 worker（`dsh headless` 真跑）⇒ 返回 `(worker 函数, 摘要信息)`。

    **凭据注入**：key 只进子进程的 `env_extra` —— **不打印、不落盘**。
    读不到 key ⇒ **打警告并继续**（dsh 可能用它自己的配置，不该因此起不来）。

    **T11d 日志**：worker 跑之前打「③ worker 开始」，跑完打
    「④ worker 完成（success / reason / 耗时）」—— 四步日志的中间两步。

    :param credentials: 凭据文件路径；缺省用 `DEFAULT_CREDENTIALS`。
    :param profile: dsh profile 名（缺省 `headless`）。
    :param timeout_s: 单次跑的超时（秒）。
    :param logger: 打日志用的日志器（缺省用模块级 `logging.getLogger`）。
    """
    _ensure_repo_on_path()
    from v2.worker.headless import run_headless

    log = logger if logger is not None else logging.getLogger("feishu_gateway")
    creds_path = Path(credentials) if credentials is not None else DEFAULT_CREDENTIALS
    key, source = _read_deepseek_key(creds_path)

    if key:
        env_extra = {"DEEPSEEK_API_KEY": key}
    else:
        env_extra = {}
        log.warning(
            "取不到 DEEPSEEK_API_KEY（环境变量与凭据文件 %s 都没有）⇒ "
            "**照常继续**：dsh 可能用它自己的配置。",
            creds_path,
        )

    def _worker(prompt: str) -> Any:
        # ── 四步日志之③：worker 开始（带时间）──
        log.info("③ worker 开始（profile=%s timeout=%ss）…", profile, timeout_s)
        started = time.monotonic()
        result = run_headless(
            prompt, profile=profile, timeout_s=timeout_s, env_extra=env_extra
        )
        elapsed = time.monotonic() - started
        # ── 四步日志之④：worker 完成（成败只看 worker 自述 —— R6）──
        log.info(
            "④ worker 完成：success=%s reason_kind=%s 耗时=%.1fs",
            getattr(result, "success", None),
            getattr(result, "reason_kind", "") or "（空）",
            elapsed,
        )
        return result

    info = {
        "profile": profile,
        "timeout_s": timeout_s,
        "credential_source": source,
        "has_key": bool(key),
        "dsh_cli": os.environ.get("DSH_CLI", "(用内置默认路径)"),
    }
    return _worker, info


def _build_reminder(
    *,
    api: Any,
    data_dir: Path,
    remind_minutes: int,
    logger: logging.Logger | None = None,
    rotate_keep_days: int = DEFAULT_ROTATE_KEEP_DAYS,
) -> Any:
    """造**审批卡超时提醒器**（T13-3c §1.2）。

    * 阈值 `0` ⇒ **关闭**（不提醒）⇒ 返回 `None`；
    * 线程是 **daemon** ⇒ 随网关进程退出（不许挂住网关）。
    * `rotate_keep_days` —— **T17c**：审批账备份的保留天数
      （**同时是 pending 扫描的读窗口** ⇒ 轮转过的卡**不会漏提醒**）。
    """
    _ensure_repo_on_path()
    from v2.touch.gateway import ApprovalReminder

    if int(remind_minutes) <= 0:
        return None
    return ApprovalReminder(
        api,
        data_dir=Path(data_dir),
        remind_minutes=int(remind_minutes),
        logger=logger,
        rotate_keep_days=int(rotate_keep_days),
    )


def cmd_start(args: argparse.Namespace) -> int:
    """`start` —— 起网关（常驻）。"""
    _force_utf8_stdout()
    # `--log-file` 给了 ⇒ 日志落文件（按 `--log-max-bytes` 轮转）；
    # 不给 ⇒ **保持既有 stdout 行为**（一个字的日志内容都不许变）。
    logger = build_logger(
        args.log_level,
        getattr(args, "log_file", "") or None,
        getattr(args, "log_max_bytes", DEFAULT_LOG_MAX_BYTES),
    )
    _ensure_repo_on_path()

    config = _load_config(args)
    api = _build_api(config)
    client = _build_m1_client(config)

    worker_info: dict[str, Any] = {}
    worker = None
    if args.worker:
        worker, worker_info = _make_worker(
            credentials=Path(args.credentials),
            profile=args.worker_profile,
            timeout_s=args.worker_timeout,
            logger=logger,
        )
    keep_days = int(getattr(args, "keep_days", DEFAULT_ROTATE_KEEP_DAYS))
    dedupe_max_mb = int(getattr(args, "dedupe_max_mb", DEFAULT_DEDUPE_MAX_MB))
    approval_max_mb = int(getattr(args, "approval_max_mb", DEFAULT_APPROVAL_MAX_MB))
    gateway = _build_gateway(
        config=config,
        api=api,
        client=client,
        runner_worker=worker,
        governance_dir=VAR_DIR / "governance" if args.governor else None,
        logger=logger,
        rotate_keep_days=keep_days,
        dedupe_max_bytes=dedupe_max_mb * 1024 * 1024,
        approval_max_bytes=approval_max_mb * 1024 * 1024,
    )

    # ── 崩溃重放：启动时把超过阈值的 pending 消息重派一次 ──
    replay_min_age = float(getattr(args, "replay_min_age", 600.0))
    if replay_min_age > 0:
        try:
            replayed = gateway.replay_pending(min_age_s=replay_min_age)
            if replayed:
                logger.warning("inbox 重放：%s 条超时未完成消息已重派", replayed)
            else:
                logger.info("inbox 重放：无超时 pending（阈值 %ss）", replay_min_age)
        except Exception as exc:  # noqa: BLE001 - 重放失败不许阻止网关起
            logger.warning("inbox 重放失败（网关继续起）：%s", exc)

    # ── 启动摘要（**不回显 secret**）──
    from v2.touch.config import describe_config

    summary = describe_config(config)
    logger.info("── 启动摘要 ──")
    logger.info("  app_id：%s", summary["app_id"])
    logger.info("  app_secret：%s（已脱敏）", summary["app_secret"])
    logger.info("  chat 白名单：%s", summary["allowed_chat_ids"] or "（空 ⇒ 引导期）")
    logger.info("  owner 白名单：%s", summary["owner_open_ids"] or "（空 ⇒ 仅引导会话可用）")
    logger.info("  引导会话：%s", summary["bootstrap_chat_id"] or "（未设）")
    logger.info("  M1_BASE_URL：%s", summary["m1_base_url"])
    logger.info("  数据目录：%s", summary["data_dir"])
    if worker:
        logger.info("  worker：开（dsh headless）")
        logger.info("    profile：%s", worker_info.get("profile"))
        logger.info("    timeout：%ss", worker_info.get("timeout_s"))
        logger.info("    凭据来源：%s", worker_info.get("credential_source"))
        logger.info("    dsh CLI：%s", worker_info.get("dsh_cli"))
    else:
        logger.info("  worker：关（只建 run + 回确认卡）")
    logger.info("  治理闸：%s", "开" if args.governor else "关")
    logger.info(
        "  日志：%s",
        getattr(args, "log_file", "") or "（stdout）",
    )
    logger.info(
        "  接单卡：秒回（建 run 后立刻发，不等 worker —— T11d）"
    )
    logger.info(
        "  结果卡：补耗时/用量（用量取不到就不显示 —— T13-3c）"
    )
    logger.info(
        "  运行账 · 备份保留：%s 天（.bak 读窗口同口径 ⇒ 重启后旧键仍判重 —— T17c）",
        keep_days,
    )
    logger.info(
        "  运行账 · 去重表轮转阈值：%s MB（超限就改名存档 —— T17c）",
        dedupe_max_mb,
    )
    logger.info(
        "  运行账 · 审批账轮转阈值：%s MB（超限就改名存档 —— T17c）",
        approval_max_mb,
    )
    remind_minutes = int(getattr(args, "approval_remind_minutes", 0))
    logger.info(
        "  审批提醒：%s",
        (
            f"开（超过 {remind_minutes} 分钟没拍板 ⇒ 提醒一次）"
            if remind_minutes > 0
            else "关"
        ),
    )

    # ── 审批卡超时提醒线程（daemon ⇒ 随网关退出）──
    reminder = _build_reminder(
        api=api,
        data_dir=config.data_dir,
        remind_minutes=remind_minutes,
        logger=logger,
        rotate_keep_days=keep_days,
    )
    if reminder is not None and reminder.start():
        logger.info("  审批提醒线程：已起（每 60s 扫一次）")

    if not config.owner_open_ids:
        bootstrap = config.bootstrap_chat_id
        if bootstrap:
            logger.warning(
                "引导期：owner 白名单为空 ⇒ **只放行引导会话 %s 的消息**（认领即用）；"
                "其他会话仍会被「无权限」拒绝。首个发送者的 open_id 会记到 %s，"
                "确认是本人后跑 `python scripts/feishu_allow.py --confirm` 锁死。",
                bootstrap,
                config.first_sender_path,
            )
        else:
            logger.warning(
                "owner 白名单为空且**未设引导会话** ⇒ 所有入站都会被「无权限」拒绝；"
                "请在 %s 写入引导会话 chat_id，或直接配置 var/feishu-allow.json。",
                config.data_dir / "feishu-bootstrap-chat.txt",
            )

    # ── SIGINT 优雅退出 ──
    from v2.touch.ws import run_long_connection

    def _on_sigint(signum: int, frame: Any) -> None:
        logger.info("收到 SIGINT ⇒ 退出（SIGTERM 同理）")
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, _on_sigint)
    try:
        signal.signal(signal.SIGTERM, _on_sigint)
    except (AttributeError, ValueError):
        # Windows 上 SIGTERM 可能不可用 ⇒ 不许因此起不来。
        pass

    logger.info("起长连接…")
    try:
        run_long_connection(
            config=config,
            gateway=gateway,
            log_level=args.log_level,
            admit_message=_build_admit_hook(config, logger),
            heartbeat_path=Path(config.data_dir) / "feishu-heartbeat.json",
        )
    except KeyboardInterrupt:
        logger.info("已退出。")
        return 0
    except Exception as exc:  # noqa: BLE001 - 起连接失败要说得清
        logger.error("长连接起不来：%s: %s", type(exc).__name__, exc)
        return 1
    finally:
        if reminder is not None:
            reminder.stop()
    return 0


def cmd_send_test(args: argparse.Namespace) -> int:
    """`send-test` —— 给引导会话发一条文本（自检出站）。"""
    _force_utf8_stdout()
    _setup_logging(args.log_level)
    _ensure_repo_on_path()
    logger = logging.getLogger("feishu_gateway")

    config = _load_config(args)
    api = _build_api(config)

    chat_id = args.chat_id or config.bootstrap_chat_id
    if not chat_id:
        logger.error(
            "不知道发给哪个会话：没有 %s 文件，也没给 --chat-id",
            "var/feishu-bootstrap-chat.txt",
        )
        return 1

    text = args.text or "（自检）网关已上线。"
    try:
        message_id = api.send_text(chat_id, text)
    except Exception as exc:  # noqa: BLE001 - 自检失败要说清
        logger.error("发送失败：%s: %s", type(exc).__name__, exc)
        return 1
    logger.info("已发给 %s：message_id=%s", chat_id, message_id)
    return 0


def cmd_show_owner(args: argparse.Namespace) -> int:
    """`show-owner` —— 打印 first sender / 白名单（**不含 secret**）。"""
    _force_utf8_stdout()
    _setup_logging(args.log_level)
    _ensure_repo_on_path()

    config = _load_config(args)
    from v2.touch.config import describe_config

    summary = describe_config(config)

    print("── 白名单配置（不含 secret）──")
    print(f"  app_id：{summary['app_id']}")
    print(f"  app_secret：{summary['app_secret']}（已脱敏）")
    print(f"  owner_open_ids：{summary['owner_open_ids'] or '（空）'}")
    print(f"  allowed_chat_ids：{summary['allowed_chat_ids'] or '（空 ⇒ 引导期）'}")
    print(f"  引导会话：{summary['bootstrap_chat_id'] or '（未设）'}")
    print(f"  M1_BASE_URL：{summary['m1_base_url']}")
    print(f"  数据目录：{summary['data_dir']}")

    first_sender = config.first_sender_path
    print("── 首个发送者记录 ──")
    if first_sender.exists():
        print(f"  文件：{first_sender}")
        print(f"  内容：{first_sender.read_text(encoding='utf-8').strip()}")
        print("  ⇒ 老大确认后，把它写进 var/feishu-allow.json 的 owner_open_ids 里锁死。")
    else:
        print(f"  还没有记录（文件 {first_sender} 不存在）")
        print("  ⇒ 引导期第一条消息到达后会自动记录。")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """造参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="feishu_gateway.py",
        description="飞书网关：收消息 ⇒ 派单 ⇒ 回卡；点按钮 ⇒ 落地审批",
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
        "--log-level",
        default="INFO",
        help="日志级别（INFO / DEBUG / …）",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    p_start = sub.add_parser("start", help="起网关（常驻，长连接）")
    p_start.add_argument(
        "--log-file",
        default="",
        help="日志文件路径 —— 给了就**写文件**（按 --log-max-bytes 轮转）；"
             "不给 ⇒ 保持 stdout 行为",
    )
    p_start.add_argument(
        "--log-max-bytes",
        type=int,
        default=DEFAULT_LOG_MAX_BYTES,
        help=f"日志轮转阈值（字节）—— 缺省 {DEFAULT_LOG_MAX_BYTES}（5MB）；"
             "0 ⇒ 不轮转",
    )
    p_start.add_argument(
        "--worker",
        action="store_true",
        help="顺带跑 worker（dsh headless）—— 需要凭据环境；默认不跑",
    )
    p_start.add_argument(
        "--governor",
        action="store_true",
        help="接治理闸（fail-closed）—— 默认不接",
    )
    p_start.add_argument(
        "--worker-profile",
        default="headless",
        help="dsh profile 名（--worker 时用）—— 缺省 headless",
    )
    p_start.add_argument(
        "--worker-timeout",
        type=float,
        default=900.0,
        help="worker 单次跑的超时秒数（--worker 时用）—— 缺省 900",
    )
    p_start.add_argument(
        "--replay-min-age",
        type=float,
        default=600.0,
        help="启动时重放超过多少秒仍未完成的入站消息（0=不重放）—— 缺省 600",
    )
    p_start.add_argument(
        "--keep-days",
        type=int,
        default=DEFAULT_ROTATE_KEEP_DAYS,
        help=f"运行账（去重表 / 审批账）轮转备份的保留天数 —— 缺省 "
             f"{DEFAULT_ROTATE_KEEP_DAYS}；0 ⇒ 不删旧备份",
    )
    p_start.add_argument(
        "--dedupe-max-mb",
        type=int,
        default=DEFAULT_DEDUPE_MAX_MB,
        help=f"去重表轮转阈值（MB）—— 缺省 {DEFAULT_DEDUPE_MAX_MB}（8MB）；"
             "0 ⇒ 不轮转",
    )
    p_start.add_argument(
        "--approval-max-mb",
        type=int,
        default=DEFAULT_APPROVAL_MAX_MB,
        help=f"审批状态账轮转阈值（MB）—— 缺省 {DEFAULT_APPROVAL_MAX_MB}（2MB）；"
             "0 ⇒ 不轮转",
    )
    p_start.add_argument(
        "--approval-remind-minutes",
        type=int,
        default=DEFAULT_APPROVAL_REMIND_MINUTES,
        help=f"审批卡超时提醒阈值（分钟）—— 缺省 {DEFAULT_APPROVAL_REMIND_MINUTES}；"
             "0 ⇒ 关闭提醒",
    )
    p_start.set_defaults(func=cmd_start)

    p_send = sub.add_parser("send-test", help="给引导会话发一条文本（自检）")
    p_send.add_argument("text", nargs="?", default="", help="要发的文本")
    p_send.add_argument("--chat-id", default="", help="目标会话 id（缺省用引导会话）")
    p_send.set_defaults(func=cmd_send_test)

    p_show = sub.add_parser("show-owner", help="打印 first sender / 白名单")
    p_show.set_defaults(func=cmd_show_owner)

    return parser


def main(argv: list[str] | None = None) -> int:
    """入口。

    **先修 stdout/stderr 编码，再造解析器**（TASK-041）：
    `argparse` 打印 help（`--help` / 出错用法）时用的是**当前 stdout 的编码**
    ⇒ GBK 终端上遇到 `⇒`（U+21D2）就崩 ⇒ **必须先**把流弄成 UTF-8。
    """
    _force_utf8_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
