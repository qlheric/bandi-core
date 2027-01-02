#!/usr/bin/env python
"""两级验收脚本：运行层（runtime）+ 制度层（policy）。

* **runtime 层**（运行层）：契约指纹 / conformance 全绿 / M1 真健康 / 端到端投一条事件。
  **T10a-2 已实现** —— 四项都是**真跑**（真起子进程、真发 HTTP、真计时），
  没有一项是「假装验过了」。
* **policy 层**（制度层）：**T10a-1 已实现** —— 四条制度红线（R1 / R2 / R6）
  + 回执在位 + 凭据零命中。

## 用法

```bash
python scripts/verify.py --level policy    # 只跑制度层
python scripts/verify.py --level runtime   # 只跑运行层
python scripts/verify.py --level all       # 两层（两层都全绿才 exit 0）
python scripts/verify.py --root DIR        # 指定被检查的仓根（默认：仓根）
python scripts/verify.py --checks m1,event-e2e   # 只跑运行层的某几项
python scripts/verify.py --m1-base-url http://127.0.0.1:18085   # 覆盖 M1 地址
```

退出码：**0** 全绿 · **2** 有红（**有效结论**，不是脚本坏了）· **1** 环境/用法错误。

> **不再有 exit 3**：T10a-1 时期运行层是「故意未实现 ⇒ exit 3」，
> T10a-2 把它填成真的 ⇒ 未实现这个状态**不存在了** ⇒ 3 这个码作废。
> （留在那儿会让「跑不动」和「跑红了」分不清 —— 前者是环境问题，该是 1。）

## 运行层四项的判据与口径（逐条写清，避免「凭感觉绿」）

| id | 判据 | 口径（实现口径 = 本表的说明） |
|----|------|------------------------------|
| `contract` | 契约指纹一致 | **子进程**跑 `scripts/check_contract_drift.py --root <root>`，取**真实 exit code**：0 ⇒ OK；2 ⇒ FAIL（漂移）；其它 ⇒ FAIL。 |
| `conformance` | conformance 全绿 | **子进程**跑 `<venv python> -m pytest tests/conformance -q`（cwd = root），exit 0 ⇒ OK，并打印 pytest 的**摘要行**（如 `18 passed in 1.20s`）。 |
| `m1` | M1 真健康 | GET `<M1_BASE_URL>/healthz` ⇒ **200** 且 `ok` 为 `true` 且**不处于降级态**（`degraded` 显式为 `true` ⇒ FAIL；该字段**缺失**按「未降级」处理 —— 早期 M1 没这个字段）。**连不上 ⇒ FAIL 并提示「先起 M1（scripts/dev_up.ps1）」** —— **不许 SKIP 假装绿**（M1 没起就是没起，验过 = 没验过）。 |
| `event-e2e` | 一个事件端到端 | 用 `v2.chain.run_dispatch_guarded`（**不传 worker** ⇒ 不联网跑 LLM）对**真 M1** 投一条 dispatch，**计时**；成功且 `elapsed < 30s` ⇒ OK（打印 `run_id` 与耗时）。 |

**M1 地址**：`--m1-base-url` > 环境变量 `M1_BASE_URL` > 缺省 `http://127.0.0.1:18085`。
**地址非法**（不是 http/https 或没有主机名）⇒ **环境错误 ⇒ exit 1**（不是「判红」）。

### 运行层的「不许假绿」

* M1 没起 ⇒ `m1` 项 **FAIL**（不是 SKIP、不是 OK）；`event-e2e` 也会 FAIL。
* 契约漂移 ⇒ `contract` 项 FAIL（exit 2，**不是**脚本坏了）。
* conformance 红了 ⇒ FAIL。
* 环境错误（**venv 不在**、`M1_BASE_URL` 非法、仓根不像本仓）⇒ **exit 1**。

### `--checks`（只跑运行层的某几项）

**为什么有它**：运行层里 `conformance` 要跑一次全量测试（几十秒），
`contract`/`m1`/`event-e2e` 各只要几秒 —— 调试单项时不必每次都等全量。
**不许拿它骗人**：没被选中的项会打印成 `[SKIP] <id> 未选中`，且**不计入通过数**；
拿它当「全绿」用就是自己骗自己。

**venv 只在「要起 python 子进程」的项里才找**（`contract` / `conformance`）——
只跑 `m1` / `event-e2e` **不需要** venv 存在（那两项只发 HTTP）。
（反过来说：选了 `contract`/`conformance` 而 venv 不在 ⇒ 环境错误 ⇒ exit 1。）

## 制度层五项的判据与口径（逐条写清，避免「凭感觉绿」）

| id | 判据 | 口径（实现口径 = 本表的说明） |
|----|------|------------------------------|
| `R1` | 不得有第二个 run 状态机 | 扫 `v2/**`（**除 `v2/bridge/**`**）的 `.py`：用 `ast` 解析（**注释与文档字符串天然不可见**）。命中判据 = ① 属性访问 `run.status`（含 `self.run.status`）；② 标识符 `run_status` / `run_state` 被**赋值**，且赋值来源**不是**「从外部快照读 status 的只读回传」（`X.get("status")` / `X["status"]`）；③ 定义了 `RunState` / `RunStatus` / `RunMachine` 类。**只读展示处**（把 M1 给的 status 原样读出并回传）**不算**违规 —— README R1 原话：「`run.status` 只许出现在 `v2/bridge/` 与**只读展示处**」。 |
| `R2` | 幂等 / 预算 / 审计只在 M1 | 扫 `v2/**`（**除 `v2/bridge/**`**）的 `.py`：用 `tokenize` 取**代码标识符**（NAME token），检查是否含 `idempot` / `budget` / `audit`。**注释（COMMENT）与字符串字面量（docstring、提示词）不算** —— 只有「实现级」标识符才算。 |
| `R6` | 判 Agent 成败只许看 `turn_end.reason.kind`，禁用「stderr 非空 = 失败」 | 扫 `v2/**`（**含 `v2/bridge/**`**）的 `.py`，**文件级 AND**：同一文件里既出现 `stderr`，又出现 `returncode` 或 `success=` ⇒ 违规。R6 不是「不许出现 stderr」——单看 stderr 不红；**拿 stderr 和 returncode/success 并列判成败**才红。 |
| `RECEIPTS` | 每单回执在位 | 扫 `<root>/.handoff/inbox/TASK-*.md` 的「状态」行；**状态含「已完成」**的卡，要求该卡的交付证据**在磁盘上存在**：<br>① 首选 `<root>/.handoff/outbox/RESULT-<同号>.md`（卡号归一化同 `delivery_gate.card_number`：`TASK-006a` ⇒ `006a`；`TASK-3` ⇒ `003`）；<br>② **或**该卡「状态」单元里**点名**的替代件（形如 `` `TASK-014b-verdict.md` ``）**确实存在于磁盘**（`outbox/` 或仓根下）—— 脑侧代跑收尾时脑会把单据名写进卡里，点名的文件在 = 证据在位。<br>缺失 ⇒ 红，并**列出缺失的卡号**。用了 ② 会在 detail 里点名用的是哪份单据（**不静默**）。 |
| `CREDENTIALS` | 凭据零命中 | 内部 `import` `touchstone` 模块（**非 subprocess**）扫 `<root>`；**有命中 ⇒ 红**（只报位置，不回显内容）。口径与 `scripts/touchstone.py` 完全一致（**同一份实现，不复制规则**）。 |

### 关于 `RECEIPTS` 的 ② 号口径（**这是判断题，需要拍板**）

仓里有一张 `TASK-015` 卡，状态写着「已完成」，但 `RESULT-015.md` **没落盘** ——
脑侧 verdict（`TASK-014b-verdict.md`）里如实记着「回执未由手产出（本 verdict 代替）」。

口径 ② 就是为这种「**脑在卡里点名了替代单据、且该单据确实在磁盘上**」的情形留的口子：
证据在位 ⇒ 算在位，但**必须点名**（不静默放行）。
若脑认为「没落 RESULT 就是没发生，不许有口子」，删掉 `_named_artifacts` /
`_artifact_exists` 两个函数与 `check_receipts` 里调用它们的那几行即可。

## 退出码的语义（别混）

* `0` = 被跑的那几层**全绿**。
* `2` = 有红（**这是有效结论，不是脚本坏了**）。
* `1` = 环境/用法错误（root 不存在、venv 不在、`M1_BASE_URL` 非法、仓根不像本仓）。

## 嵌套哨兵（`V2_VERIFY_NESTED`）—— 防递归，**不是**功能开关

`conformance` 那项会起一个 pytest 子进程；而 pytest 里的 `test_packaging.py`
又会**反过来调**本脚本的 CLI ⇒ 不设防 ⇒ **无限递归**（套娃到栈溢出）。

⇒ 起 pytest 子进程时注入 `V2_VERIFY_NESTED=1`；本脚本看到它 ⇒
`conformance` 项记成 `[SKIP]`（**不算红，也不算绿**）⇒ 递归到此为止。

**为什么不用「不跑」**：不跑会让内层 verify 的结论看起来像「全绿」——
那正是本脚本要防的假绿。SKIP 明说「这一项没验」。
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import time
import tokenize
import urllib.error
import urllib.request
from pathlib import Path
from typing import NamedTuple, Sequence

# ────────────────────────────── 常量 ──────────────────────────────

#: 运行层四项的 id（**顺序 = 打印与执行顺序**）。
RUNTIME_CHECK_IDS: tuple[str, ...] = ("contract", "conformance", "m1", "event-e2e")

#: 运行层里**需要本仓 venv 的 python** 的项（其余两项只发 HTTP，不需要 venv）。
RUNTIME_NEEDS_VENV: frozenset[str] = frozenset({"contract", "conformance"})

#: 制度层五项（见模块 docstring 的判据表）。
POLICY_CHECKS: tuple[str, ...] = (
    "R1 无第二个 run 状态机",
    "R2 幂等/预算/审计只在 M1",
    "R6 判成败只看 turn_end.reason.kind（全仓 grep stderr 无判成败逻辑）",
    "每单 RESULT 回执在位",
    "凭据扫描零命中（touchstone）",
)

#: M1 的缺省地址（**显式端口 18085** —— 默认 18080 在本机被别的项目占用）。
DEFAULT_M1_BASE_URL = "http://127.0.0.1:18085"

#: 环境变量名（与 CLI 参数 `--m1-base-url` 同义，CLI 优先）。
M1_BASE_URL_ENV = "M1_BASE_URL"

#: 嵌套哨兵的环境变量名（见「嵌套哨兵」一节）。
NESTED_ENV = "V2_VERIFY_NESTED"

#: 端到端那项的时限（**秒**）：超过就不算「30 秒内跑完」。
EVENT_E2E_MAX_SECONDS = 30.0

#: R2 的实现级关键字（只在**代码标识符**里查；注释/docstring 不算）。
R2_KEYWORDS: tuple[str, ...] = ("idempot", "budget", "audit")
#: R2 **显式白名单**：路径 -> 允许的标识符 -> 理由。
#: 只豁免本地任务账去重、控制台/记忆/门户业务审计、摘要预算，以及给 M1 的预算透传；
#: run 级 `run_idempotency` / `run_budget` / `run_audit` 不在此列，仍会红。
R2_ALLOWED: dict[str, dict[str, str]] = {
    "v2/console/fde_routes_common.py": {
        "audit": "FDE HTTP 写操作流水模块直导（非 M1 run 级审计链）",
    },
    "v2/console/policy.py": {"run_budget": "生成给 M1 的预算请求"},
    "v2/console/tasks.py": {"idempotency_key": "任务账事件去重，非 run 级幂等"},
    "v2/fde/clause_registry.py": {
        "append_audit": "合同业务条款注册表变更业务审计写入（D-065），非 M1 run 级审计链",
    },
    "v2/fde/http_app.py": {
        "audit": "FDE HTTP 写操作流水模块直导（非 M1 run 级审计链）",
    },
    "v2/fde/routes/deps.py": {
        "audit": "原生 FastAPI 路由写操作流水模块直导（非 M1 run 级审计链）",
    },
    "v2/fde/template_store.py": {
        "idempotent": "Template Catalog 不可变版本同内容保存返回标志，非 M1 run 级幂等",
    },
    "v2/memory/store.py": {"_audit": "记忆审计", "list_audit": "记忆审计只读", "token_budget": "记忆摘要预算"},
    "v2/portal/__init__.py": {
        "append_audit": "Client Portal 客户业务审计导出（D-065），非 M1 run 审计链",
        "read_audit": "Client Portal 客户业务审计只读导出",
    },
    "v2/portal/accounts.py": {
        "append_audit": "Client Portal 账号与核验码业务审计写入（D-065），非 M1 run 审计链",
    },
    "v2/portal/admin.py": {
        "append_audit": "Client Portal 管理员操作业务审计（D-065），非 M1 run 审计链",
    },
    "v2/portal/approvals.py": {
        "_audit": "Client Portal 客户审批业务审计封装（D-065），非 M1 run 审计链",
        "append_audit": "Client Portal 客户审批业务审计写入（D-065），非 M1 run 审计链",
    },
    "v2/portal/auth.py": {
        "append_audit": "Client Portal 认证与会话业务审计写入（D-065），非 M1 run 审计链",
        "append_audit_line": "Client Portal 业务审计 JSONL 追加（D-065），非 M1 run 审计链",
        "audit_process_lock": "Client Portal 业务审计跨进程锁，非 M1 run 审计链",
        "audit_request_context": "Client Portal 业务审计请求脱敏上下文，非 M1 run 审计链",
        "flush_pending_audits": "Client Portal 业务审计 outbox 补写，非 M1 run 审计链",
        "read_audit": "Client Portal 业务审计只读，非 M1 run 审计链",
        "read_audit_lines": "Client Portal 业务审计行只读，非 M1 run 审计链",
    },
    "v2/portal/change_requests.py": {
        "_audit": "Client Portal 变更单业务审计封装（D-065），非 M1 run 审计链",
        "append_audit": "Client Portal 变更单业务审计写入（D-065），非 M1 run 审计链",
    },
    "v2/portal/http_api.py": {
        "append_audit": "Client Portal HTTP 层业务审计写入（D-065），非 M1 run 审计链",
        "audit_request_context": "Client Portal HTTP 层业务审计请求上下文（D-065），非 M1 run 审计链",
    },
    "v2/portal/milestones.py": {
        "append_audit": "Client Portal 分期里程碑业务审计写入（D-065），非 M1 run 审计链",
    },
    "v2/portal/otp.py": {
        "append_audit": "Client Portal OTP 业务审计写入（D-065），非 M1 run 审计链",
    },
    "v2/portal/prototypes.py": {
        "append_audit": "Client Portal 沙箱原型托管业务审计写入（D-065），非 M1 run 审计链",
    },
    "v2/portal/store.py": {
        "append_audit_line": "Client Portal 业务审计存储追加（D-065），非 M1 run 审计链",
        "audit_lock_path": "Client Portal 业务审计锁路径，非 M1 run 审计链",
        "audit_outbox_dir": "Client Portal 业务审计 outbox 目录，非 M1 run 审计链",
        "audit_path": "Client Portal 业务审计文件路径，非 M1 run 审计链",
        "audit_process_lock": "Client Portal 业务审计跨进程锁，非 M1 run 审计链",
        "read_audit_lines": "Client Portal 业务审计只读，非 M1 run 审计链",
    },
    "v2/portal/uploads.py": {
        "_audit": "Client Portal 上传隔离业务审计封装（D-065），非 M1 run 审计链",
        "append_audit": "Client Portal 上传隔离业务审计写入（D-065），非 M1 run 审计链",
    },
}

#: v4.5.1 契约参考包冻结隔离边界：保留原目录以守护 tests/conformance 12/12，
#: 同时禁止 v2/fde、v2/harness、v2/portal 新增导入以下冻结参考包。
FROZEN_CONFORMANCE_PREFIXES: tuple[str, ...] = (
    "v2.approval",
    "v2.domain",
    "v2.gate",
    "v2.governance",
    "v2.memory",
    "v2.scheduler",
    "v2.worker",
)

#: 受冻结边界约束的活跃业务与 Harness 目录。
FROZEN_BOUNDARY_DIRS: tuple[str, ...] = ("v2/fde", "v2/harness", "v2/harness_track2", "v2/portal")

#: v4.6.0 Track 1 内置 Harness 宪法限高常量。
HARNESS_CORE_MAX_LOC = 1500
HARNESS_MAX_TOOL_PRIMITIVES = 6

#: v4.9.0 Track 2 平行隔离包宪法限高（含 agy acp_stdio 交互桥接层）与禁用危险开关常量。
TRACK2_CORE_MAX_LOC = 1400
TRACK2_BANNED_FLAGS: tuple[str, ...] = (
    "--dangerously-skip-permissions",
    "--dangerously-bypass-approvals-and-sandbox",
)

#: R6 **显式白名单**：本地 CLI / git 子进程没有 DSH 的 turn_end，不能按 Agent 判定口径算。
R6_ALLOWED: dict[str, str] = {
    "v2/portal/scanner.py": "ClamAV CLI 病毒扫描子进程（退出码 0/1 判定），不是 Agent turn_end 判定",
}


#: R6 **明确不覆盖**的本地 Agent 路径（历史契约兼容项；该文件已于 v3.3.0 退役，实际仓内不触发）。
R6_OUT_OF_SCOPE: dict[str, str] = {
    "v2/console/agent_adapters.py": "本地 CLI Agent 无 DSH turn_end；R6 不覆盖，不能用 returncode 宣称绿",
}

#: R1 里表示「自建 run 状态机」的类名（**确切名字**，不做前缀匹配）。
R1_STATE_CLASSES: frozenset[str] = frozenset({"RunState", "RunStatus", "RunMachine"})

#: R1 里表示 run 状态的可疑标识符。
R1_STATE_NAMES: frozenset[str] = frozenset({"run_status", "run_state"})

#: R6 的判据：文件里同时出现这两类东西 ⇒ 用 stderr 判成败了。
R6_STDERR_TOKEN = "stderr"
R6_VERDICT_TOKENS: tuple[str, ...] = ("returncode", "success=")

#: 扫描 `v2/` 时要排除的子目录（bridge 是调 M1 的地方，红线不管它）。
V2_EXCLUDED_DIRS: tuple[str, ...] = ("bridge",)

#: M1 没起时给的那句提示（**必须出现**，否则人不知道下一步干什么）。
M1_HINT = "先起 M1（scripts/dev_up.ps1）"


class EnvError(RuntimeError):
    """环境 / 用法错误 ⇒ 退出码 1（与「判红」的退出码 2 要分得开）。"""


# ──────────────────────────── 数据结构 ────────────────────────────


class CheckResult(NamedTuple):
    """一项检查的结果。

    :param cid: 检查 id（`R1` / `R2` / `R6` / `RECEIPTS` / `CREDENTIALS` /
        `contract` / `conformance` / `m1` / `event-e2e`）。
    :param ok: 是否通过。
    :param detail: 说明（**只报位置，不回显命中内容**）。
    :param skipped: 是否**没跑**（`--checks` 没选中 / 嵌套哨兵）。
        **SKIP 不算绿** —— 打印成 `[SKIP]`，且不计入通过数。
    """

    cid: str
    ok: bool
    detail: str
    skipped: bool = False

    def as_text(self) -> str:
        if self.skipped:
            return f"[SKIP] {self.cid} {self.detail}"
        return f"[{'OK' if self.ok else 'FAIL'}] {self.cid} {self.detail}"


# ──────────────────────────── 通用工具 ────────────────────────────


def _force_utf8_stdio() -> None:
    """把 stdout/stderr 强制成 UTF-8（容错）。

    **为什么必须**：Windows 控制台默认编码是 GBK(cp936)，而本脚本会打印
    `⇒` 这类**不在 GBK 字符集里**的符号 —— 不设这个，打印那一刻直接
    `UnicodeEncodeError` 崩掉（不是输出难看，是**脚本挂掉、退出码变 1**）。
    （2026-11-05 实测踩到：`--level all` 因一个 `⇒` 崩成 exit 1。）
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):  # pragma: no cover - 已被重定向到别处
                pass


def default_root() -> Path:
    """默认仓根（本文件在 `<仓根>/scripts/` 下 ⇒ 上两级）。"""
    return Path(__file__).resolve().parent.parent


def _rel(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:  # pragma: no cover - 防御性
        return path.as_posix()


def _ensure_import_path(root: Path) -> None:
    """把仓根放进 `sys.path`（让 `import v2.…` 能找到）。

    * 先放 `<root>`（被检查的那个仓）—— 它才是要跑的代码；
    * 再放**本脚本所在的仓根** —— 脚本自己总在某个仓里，
      `v2` 找不到时至少还有一份可用的。
    """
    for base in (root, default_root()):
        text = str(base)
        if base.is_dir() and text not in sys.path:
            sys.path.insert(0, text)


def is_nested() -> bool:
    """现在是不是「被 pytest 套娃调进来的」那一层？

    `conformance` 项会起 pytest 子进程；pytest 里的 `test_packaging.py` 又会
    调本脚本的 CLI ⇒ 不设防就是**无限递归**。见模块 docstring「嵌套哨兵」。
    """
    return os.environ.get(NESTED_ENV, "").strip() == "1"


# ────────────────────────────── R1 ──────────────────────────────


def _v2_files(root: Path, *, include_bridge: bool = False) -> list[Path]:
    """列出 `v2/` 下要扫的 `.py` 文件。

    :param include_bridge: True ⇒ 连 `v2/bridge/` 一起扫（R6 要）；
        False ⇒ 排除 `v2/bridge/`（R1 / R2 要）。
    """
    v2 = root / "v2"
    if not v2.is_dir():
        return []
    files: list[Path] = []
    for path in sorted(v2.rglob("*.py")):
        rel = path.relative_to(v2)
        if not include_bridge and rel.parts and rel.parts[0] in V2_EXCLUDED_DIRS:
            continue
        files.append(path)
    return files


def _read_text(path: Path) -> str | None:
    """读文本文件；读不了 / 是二进制 ⇒ None（跳过，不算红）。"""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in data[:8000]:
        return None
    return data.decode("utf-8", errors="replace")


def _is_snapshot_read(node: ast.AST) -> bool:
    """这个表达式是不是「从外部对象读 status 的只读回传」？

    两种形状：
      * ``X.get("status")`` —— 调 M1 快照的 get；
      * ``X["status"]`` —— 取快照字典的 status 键。

    这两种**不构成第二个状态机**（只读 M1 给的值、原样回传），所以豁免。
    """
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "get":
            for arg in node.args:
                if isinstance(arg, ast.Constant) and arg.value == "status":
                    return True
    if isinstance(node, ast.Subscript):
        sl = node.slice
        if isinstance(sl, ast.Constant) and sl.value == "status":
            return True
    if isinstance(node, ast.IfExp):
        # `run_status = snapshot.get("status") if cond else None` 仍是只读回传。
        # 只有一边是快照读取、另一边是 None 才豁免；`else "running"` 仍要红。
        def _none(expr: ast.AST) -> bool:
            return isinstance(expr, ast.Constant) and expr.value is None
        body_read = _is_snapshot_read(node.body)
        else_read = _is_snapshot_read(node.orelse)
        if (body_read and _none(node.orelse)) or (else_read and _none(node.body)):
            return True
    return False


def check_r1(root: Path) -> CheckResult:
    """R1：`v2/`（除 bridge）里不许有第二个 run 状态机。"""
    hits: list[str] = []
    for path in _v2_files(root, include_bridge=False):
        text = _read_text(path)
        if text is None:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        rel = _rel(root, path)
        for node in ast.walk(tree):
            # ① `run.status` 属性访问（含 `self.run.status`）。
            if isinstance(node, ast.Attribute) and node.attr == "status":
                value = node.value
                if isinstance(value, ast.Name) and value.id == "run":
                    hits.append(f"{rel}:{node.lineno} [run-status-attr]")
                elif (
                    isinstance(value, ast.Attribute)
                    and value.attr == "run"
                    and isinstance(value.value, ast.Name)
                    and value.value.id == "self"
                ):
                    hits.append(f"{rel}:{node.lineno} [run-status-attr]")
            # ③ 自建状态机类。
            if isinstance(node, ast.ClassDef) and node.name in R1_STATE_CLASSES:
                hits.append(f"{rel}:{node.lineno} [run-state-class]")
            # ② `run_status` 被赋值 —— 且不是只读快照回传。
            if isinstance(node, ast.Assign):
                names = [
                    t.id
                    for t in node.targets
                    if isinstance(t, ast.Name) and t.id in R1_STATE_NAMES
                ] + [
                    t.attr
                    for t in node.targets
                    if isinstance(t, ast.Attribute) and t.attr in R1_STATE_NAMES
                ]
                if names and not _is_snapshot_read(node.value):
                    hits.append(f"{rel}:{node.lineno} [run-status-assign]")

    if hits:
        return CheckResult(
            "R1", False, f"发现 {len(hits)} 处疑似第二个 run 状态机：" + "、".join(hits[:20])
        )
    return CheckResult("R1", True, "v2/（除 bridge）无第二个 run 状态机")


# ────────────────────────────── R2 ──────────────────────────────


def _code_identifiers(text: str) -> list[tuple[int, str]]:
    """取源码里的**代码标识符**及其行号（NAME token）。

    注释（COMMENT）与字符串字面量（docstring / 提示词）**不在其中** ——
    这正是 R2 要的「实现级」口径：写在注释里的 “budget” 不算自己实现了预算。

    **整文件 tokenize**（不是逐行）：逐行 tokenize 遇到缩进块会抛 IndentationError，
    标识符会整段漏掉（假阴性）。tokenize 自己按 INDENT/DEDENT 处理缩进。
    """
    found: list[tuple[int, str]] = []
    try:
        tokens = tokenize.generate_tokens(io.StringIO(text).readline)
        for tok in tokens:
            if tok.type == tokenize.NAME:
                found.append((tok.start[0], tok.string))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        # 语法坏掉的文件：返回**已经拿到的**部分（不吞、不假装干净）。
        pass
    return found


def check_r2(root: Path) -> CheckResult:
    """R2：幂等 / 预算 / 审计**不许**在 `v2/` 里自己实现（bridge 除外）。"""
    hits: list[str] = []
    allowed: list[str] = []
    for path in _v2_files(root, include_bridge=False):
        text = _read_text(path)
        if text is None:
            continue
        rel = _rel(root, path)
        for lineno, name in _code_identifiers(text):
            low = name.lower()
            for kw in R2_KEYWORDS:
                if kw in low:
                    reason = R2_ALLOWED.get(rel, {}).get(name)
                    if reason and name == "run_budget":
                        # policy.py 只豁免函数定义；gateway.py 只豁免调用透传。
                        # `run_budget = 1` / `x = run_budget` 仍红。
                        line = text.splitlines()[lineno - 1] if lineno - 1 < len(text.splitlines()) else ""
                        if rel.endswith("policy.py"):
                            if not __import__("re").match(r"\s*(?:async\s+)?def\s+run_budget\b", line):
                                reason = None
                        elif rel.endswith("gateway.py"):
                            if not __import__("re").search(r"run_budget\s*\(", line):
                                reason = None
                        else:
                            reason = None
                    if reason:
                        allowed.append(f"{rel}:{lineno} [{name}]（{reason}）")
                    else:
                        hits.append(f"{rel}:{lineno} [{name}]")

    if hits:
        detail = f"发现 {len(hits)} 处实现级关键字：" + "、".join(hits[:20])
        if allowed:
            detail += f"；另有 {len(allowed)} 处显式白名单（本地账本/透传，非 run 级）"
        return CheckResult("R2", False, detail)
    suffix = f"；{len(allowed)} 处本地账本/透传已显式白名单（非 run 级）" if allowed else ""
    return CheckResult("R2", True, "v2/（除 bridge）无自己实现的 run 级幂等/预算/审计" + suffix)


# ────────────────────────────── R6 ──────────────────────────────


def check_r6(root: Path) -> CheckResult:
    """R6：不许拿 stderr 和 returncode/success 并列判成败（**文件级**）。"""
    hits: list[str] = []
    allowed: list[str] = []
    out_of_scope: list[str] = []
    for path in _v2_files(root, include_bridge=True):
        text = _read_text(path)
        if text is None:
            continue
        if R6_STDERR_TOKEN not in text:
            continue
        if any(tok in text for tok in R6_VERDICT_TOKENS):
            rel = _rel(root, path)
            if rel in R6_OUT_OF_SCOPE:
                out_of_scope.append(f"{rel}（{R6_OUT_OF_SCOPE[rel]}）")
                continue
            reason = R6_ALLOWED.get(rel)
            if reason:
                allowed.append(f"{rel}（{reason}）")
            else:
                hits.append(rel)

    scope_note = ""
    if out_of_scope:
        scope_note = "；R6 未覆盖（不宣称绿）：" + "、".join(out_of_scope)
    if hits:
        detail = f"{len(hits)} 个文件同时出现 stderr 与 returncode/success（拿 stderr 判成败）：" + "、".join(hits[:20])
        if allowed:
            detail += f"；另有 {len(allowed)} 个本地子进程路径显式白名单"
        detail += scope_note
        return CheckResult("R6", False, detail)
    suffix = f"；{len(allowed)} 个本地子进程路径已显式白名单（非 Agent turn_end）" if allowed else ""
    return CheckResult("R6", True, "v2/ 无「stderr + returncode/success」并列判成败的写法" + suffix + scope_note)


# ──────────────────────────── 回执在位 ────────────────────────────


def card_number(path: Path) -> str:
    """卡号（用于找对应回执）：`TASK-006a.md` ⇒ `006a`；`TASK-3.md` ⇒ `003`。

    与 `delivery_gate.card_number` 同口径（零填充到 3 位 + 原样保留字母后缀）。
    """
    match = re.search(r"TASK-(\d+)([a-z]*)", path.stem)
    if not match:
        return path.stem
    return f"{int(match.group(1)):03d}{match.group(2)}"


def read_status(card_text: str) -> str:
    """读 TASK 卡表格里的「状态」那一格（`| 状态 | xxx |`）。"""
    for line in card_text.splitlines():
        if line.strip().startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) >= 2 and cells[0] == "状态":
                return cells[1]
    return ""


def _named_artifacts(status_cell: str) -> list[str]:
    """从「状态」单元里抠出被点名的单据文件名（反引号包着的 `.md`）。

    脑侧代跑收尾时脑会把替代单据名写进状态单元（形如 `` `TASK-014b-verdict.md` ``）。
    """
    return re.findall(r"`([^`]*\.md)`", status_cell)


def _artifact_exists(root: Path, name: str) -> bool:
    """点名的单据是不是真的在磁盘上（在 `outbox/` 或仓根下都找）。"""
    if (root / ".handoff" / "outbox" / name).exists():
        return True
    return (root / name).exists()


def check_receipts(root: Path) -> CheckResult:
    """每单「已完成」的卡都要有交付证据在位（见模块 docstring 的 RECEIPTS 口径）。"""
    inbox = root / ".handoff" / "inbox"
    outbox = root / ".handoff" / "outbox"
    if not inbox.is_dir():
        return CheckResult("RECEIPTS", True, "没有 .handoff/inbox/，无回执可查")

    missing: list[str] = []
    substituted: list[str] = []
    done = 0
    for card in sorted(inbox.glob("TASK-*.md")):
        text = _read_text(card)
        if text is None:
            continue
        status = read_status(text)
        if "已完成" not in status:
            continue
        done += 1
        num = card_number(card)
        if (outbox / f"RESULT-{num}.md").exists():
            continue
        # ② 号口径：卡里点名的替代单据**确实在磁盘上** ⇒ 证据在位（但要点名，不静默）。
        alt = [name for name in _named_artifacts(status) if _artifact_exists(root, name)]
        if alt:
            substituted.append(f"{num} 用卡内点名的 {'、'.join(alt)} 代替 RESULT-{num}.md")
            continue
        missing.append(num)

    if missing:
        detail = f"{done} 张已完成卡里缺 {len(missing)} 份回执，缺失卡号：{'、'.join(missing)}"
        if substituted:
            detail += "；" + "；".join(substituted)
        return CheckResult("RECEIPTS", False, detail)
    ok_detail = f"{done} 张已完成卡的交付证据全部在位"
    if substituted:
        ok_detail += "；" + "；".join(substituted)
    return CheckResult("RECEIPTS", True, ok_detail)


# ────────────────────────── 凭据零命中 ──────────────────────────


def _load_touchstone():
    """按文件路径加载 `touchstone` 模块（**不** subprocess，保证同一份规则）。"""
    path = Path(__file__).resolve().parent / "touchstone.py"
    spec = importlib.util.spec_from_file_location("_v2_touchstone", path)
    if spec is None or spec.loader is None:  # pragma: no cover - 防御性
        raise EnvError(f"加载不到 touchstone：{path}")
    module = importlib.util.module_from_spec(spec)
    # **必须**先注册进 sys.modules：`@dataclass` 解析时会回查
    # `sys.modules[cls.__module__].__dict__`，没注册会炸 AttributeError。
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def check_credentials(root: Path) -> CheckResult:
    """凭据零命中（内部调用 touchstone 的实现，**同一份规则**）。"""
    try:
        touchstone = _load_touchstone()
    except (EnvError, OSError) as exc:
        raise EnvError(f"加载 touchstone 失败：{exc}") from exc
    findings = touchstone.scan(root)
    if findings:
        shown = "、".join(f.as_text() for f in findings[:20])
        more = f"（共 {len(findings)} 处，仅列前 20）" if len(findings) > 20 else ""
        return CheckResult("CREDENTIALS", False, f"命中 {len(findings)} 处疑似凭据{more}：{shown}")
    return CheckResult("CREDENTIALS", True, "凭据扫描零命中")


# ──────────────────────────── 制度层编排 ────────────────────────────


def run_policy(root: Path) -> list[CheckResult]:
    """跑制度层五项，返回结果列表（**一项红也继续跑完**，便于一次看到全部问题）。"""
    return [
        check_r1(root),
        check_r2(root),
        check_r6(root),
        check_receipts(root),
        check_credentials(root),
    ]


# ──────────────────── 架构边界与 Harness 宪法限高（v4.5.1） ────────────────────


def _matches_frozen_prefix(mod_name: str) -> str | None:
    clean = str(mod_name or "").strip()
    for pref in FROZEN_CONFORMANCE_PREFIXES:
        if clean == pref or clean.startswith(pref + "."):
            return pref
    return None


def check_frozen_conformance_boundary(root: Path) -> CheckResult:
    """AST 守卫：禁止 v2/fde、v2/harness、v2/portal 导入已冻结的历史契约参考包。"""
    hits: list[str] = []
    for rel_dir in FROZEN_BOUNDARY_DIRS:
        base = root / rel_dir
        if not base.is_dir():
            continue
        for py_file in sorted(base.rglob("*.py")):
            if "__pycache__" in py_file.parts:
                continue
            text = _read_text(py_file)
            if text is None:
                continue
            try:
                tree = ast.parse(text, filename=str(py_file))
            except SyntaxError:
                continue
            rel = _rel(root, py_file)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        matched = _matches_frozen_prefix(alias.name)
                        if matched:
                            hits.append(f"{rel}:{node.lineno} [{matched}]")
                elif isinstance(node, ast.ImportFrom):
                    mod_name = str(node.module or "")
                    if node.level > 0:
                        rel_parts = list(py_file.relative_to(root).with_suffix("").parts)
                        pkg_parts = rel_parts[:-1]
                        base_parts = pkg_parts[: max(0, len(pkg_parts) - node.level + 1)]
                        mod_name = ".".join(base_parts + ([mod_name] if mod_name else []))
                    matched_base = _matches_frozen_prefix(mod_name)
                    if matched_base:
                        hits.append(f"{rel}:{node.lineno} [{matched_base}]")
                        continue
                    for alias in node.names:
                        full = f"{mod_name}.{alias.name}" if mod_name else str(alias.name)
                        matched_full = _matches_frozen_prefix(full)
                        if matched_full:
                            hits.append(f"{rel}:{node.lineno} [{matched_full}]")

    if hits:
        return CheckResult(
            "FROZEN_BOUNDARY",
            False,
            f"发现 {len(hits)} 处活跃模块违规导入冻结契约参考包：" + "、".join(hits[:20]),
        )
    return CheckResult("FROZEN_BOUNDARY", True, "v2/fde、v2/harness、v2/portal 零导入冻结契约参考包")


def check_harness_constitutional_caps(root: Path) -> CheckResult:
    """v4.6.0 Track 1 宪法限高门禁：核心代码 <= 1,500 行、原语 <= 6 个、禁止裸透传 os.environ。"""
    harness_dir = root / "v2" / "harness"
    if not harness_dir.is_dir():
        return CheckResult("HARNESS_CAP", True, "v2/harness/ 尚未建立（Phase 2 宪法限高门禁已预置就绪）")

    py_files = [
        p
        for p in sorted(harness_dir.rglob("*.py"))
        if "__pycache__" not in p.parts and not p.name.startswith("test_")
    ]
    total_loc = 0
    primitive_count: int | None = None
    env_passthrough_hits: list[str] = []

    for py_file in py_files:
        text = _read_text(py_file)
        if text is None:
            continue
        total_loc += len(text.splitlines())
        rel = _rel(root, py_file)
        try:
            tree = ast.parse(text, filename=str(py_file))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in ("HARNESS_TOOL_PRIMITIVES", "TOOL_PRIMITIVES"):
                        if isinstance(node.value, (ast.Tuple, ast.List, ast.Set, ast.Dict)):
                            count = len(node.value.keys) if isinstance(node.value, ast.Dict) else len(node.value.elts)
                            primitive_count = max(primitive_count or 0, count)
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                if node.target.id in ("HARNESS_TOOL_PRIMITIVES", "TOOL_PRIMITIVES") and isinstance(
                    node.value, (ast.Tuple, ast.List, ast.Set, ast.Dict)
                ):
                    count = len(node.value.keys) if isinstance(node.value, ast.Dict) else len(node.value.elts)
                    primitive_count = max(primitive_count or 0, count)
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg != "env":
                        continue
                    val = kw.value
                    is_raw_env = (
                        (isinstance(val, ast.Attribute) and val.attr == "environ")
                        or (
                            isinstance(val, ast.Call)
                            and isinstance(val.func, ast.Attribute)
                            and val.func.attr == "copy"
                            and isinstance(val.func.value, ast.Attribute)
                            and val.func.value.attr == "environ"
                        )
                        or (
                            isinstance(val, ast.Call)
                            and isinstance(val.func, ast.Name)
                            and val.func.id == "dict"
                            and val.args
                            and isinstance(val.args[0], ast.Attribute)
                            and val.args[0].attr == "environ"
                        )
                    )
                    if is_raw_env:
                        env_passthrough_hits.append(f"{rel}:{node.lineno}")

    violations: list[str] = []
    if total_loc > HARNESS_CORE_MAX_LOC:
        violations.append(f"LOC 超限（{total_loc} > {HARNESS_CORE_MAX_LOC}）")
    if primitive_count is not None and primitive_count > HARNESS_MAX_TOOL_PRIMITIVES:
        violations.append(f"工具原语超限（{primitive_count} > {HARNESS_MAX_TOOL_PRIMITIVES}）")
    if env_passthrough_hits:
        violations.append("禁止向子进程裸透传 os.environ：" + "、".join(env_passthrough_hits[:10]))

    if violations:
        return CheckResult("HARNESS_CAP", False, "；".join(violations))
    prim_note = f"，工具原语 {primitive_count}/{HARNESS_MAX_TOOL_PRIMITIVES}" if primitive_count is not None else ""
    return CheckResult("HARNESS_CAP", True, f"v2/harness/ 符合宪法限高（{total_loc}/{HARNESS_CORE_MAX_LOC} 行{prim_note}）")


def check_visible_copy_gate(root: Path) -> CheckResult:
    """用户可见文案与引导模板卫生守卫（复用 scripts/check_visible_copy.py）。"""
    script = root / "scripts" / "check_visible_copy.py"
    if not script.is_file():
        return CheckResult("VISIBLE_COPY", True, "未检测到 check_visible_copy.py（跳过）")
    import importlib.util

    spec = importlib.util.spec_from_file_location("_bandi_visible_copy_gate", script)
    if spec is None or spec.loader is None:
        return CheckResult("VISIBLE_COPY", False, "无法加载 check_visible_copy.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    report = mod.scan_repo_visible_copy(root)
    if report["ok"]:
        return CheckResult("VISIBLE_COPY", True, f"已扫 {report['checked_files']} 个前端/引导模板文件，零文案违规")
    sample = "、".join(f"{v['file']}:{v['line']}[{v['match']}]" for v in report["violations"][:8])
    return CheckResult("VISIBLE_COPY", False, f"发现 {report['violation_count']} 处文案违规：{sample}")


def check_track2_constitutional_caps(root: Path) -> CheckResult:
    """v4.9.0 Track 2 平行隔离门禁：<= 1,400 行、v2/harness 零反向导入、禁危险跳过权限参数、禁裸 os.environ。"""
    t2_dir = root / "v2" / "harness_track2"
    if not t2_dir.is_dir():
        return CheckResult("TRACK2_CAP", True, "v2/harness_track2/ 尚未建立（跳过）")

    py_files = [p for p in sorted(t2_dir.rglob("*.py")) if "__pycache__" not in p.parts and not p.name.startswith("test_")]
    total_loc = 0
    banned_hits: list[str] = []
    raw_env_hits: list[str] = []
    reverse_import_hits: list[str] = []

    for py_file in py_files:
        text = _read_text(py_file)
        if text is None:
            continue
        total_loc += len(text.splitlines())
        rel = _rel(root, py_file)
        for flag in TRACK2_BANNED_FLAGS:
            if flag in text:
                banned_hits.append(f"{rel}[{flag}]")
        try:
            tree = ast.parse(text, filename=str(py_file))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg != "env":
                        continue
                    val = kw.value
                    is_raw = (
                        (isinstance(val, ast.Attribute) and val.attr == "environ")
                        or (isinstance(val, ast.Call) and isinstance(val.func, ast.Attribute) and val.func.attr == "copy" and isinstance(val.func.value, ast.Attribute) and val.func.value.attr == "environ")
                        or (isinstance(val, ast.Call) and isinstance(val.func, ast.Name) and val.func.id == "dict" and val.args and isinstance(val.args[0], ast.Attribute) and val.args[0].attr == "environ")
                    )
                    if is_raw:
                        raw_env_hits.append(f"{rel}:{node.lineno}")

    t1_dir = root / "v2" / "harness"
    if t1_dir.is_dir():
        for py_file in sorted(t1_dir.rglob("*.py")):
            if "__pycache__" in py_file.parts:
                continue
            text = _read_text(py_file)
            if text and "harness_track2" in text:
                reverse_import_hits.append(_rel(root, py_file))

    violations: list[str] = []
    if total_loc > TRACK2_CORE_MAX_LOC:
        violations.append(f"LOC 超限（{total_loc} > {TRACK2_CORE_MAX_LOC}）")
    if banned_hits:
        violations.append("禁止危险跳过权限参数：" + "、".join(banned_hits[:6]))
    if raw_env_hits:
        violations.append("禁止裸透传 os.environ：" + "、".join(raw_env_hits[:6]))
    if reverse_import_hits:
        violations.append("v2/harness/ 严禁反向导入 harness_track2：" + "、".join(reverse_import_hits[:6]))

    if violations:
        return CheckResult("TRACK2_CAP", False, "；".join(violations))
    return CheckResult("TRACK2_CAP", True, f"v2/harness_track2/ 符合隔离限高（{total_loc}/{TRACK2_CORE_MAX_LOC} 行，单向隔离，零危险开关）")


def run_architecture(root: Path) -> list[CheckResult]:
    """跑架构边界、Harness 轨道 1/2 宪法限高与可见文案门禁。"""
    return [
        check_frozen_conformance_boundary(root),
        check_harness_constitutional_caps(root),
        check_track2_constitutional_caps(root),
        check_visible_copy_gate(root),
    ]


# ══════════════════════ 运行层（T10a-2）══════════════════════


def _venv_python(root: Path) -> Path:
    """找本仓 venv 里的 python；**找不到 ⇒ EnvError**（环境错误 ⇒ exit 1）。

    **为什么必须报错而不是退而用 `sys.executable`**：那台机器的全局 python
    可能没装 `jsonschema`/`pytest` ⇒ conformance 会红，但根因是「venv 不在」
    （环境问题，exit 1），不是「契约测试没过」（判红，exit 2）。两码不能混。
    """
    candidates = (
        root / ".venv" / "Scripts" / "python.exe",
        root / ".venv" / "bin" / "python",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise EnvError(
        f"本仓 venv 不在（{candidates[0]}）—— 先建："
        "python -m venv .venv，再 .venv\\Scripts\\pip install -e ."
    )


def _contract_script(root: Path) -> Path:
    """契约漂移脚本的位置：优先 `<root>/scripts/`，否则用本脚本旁边的那个。"""
    candidate = root / "scripts" / "check_contract_drift.py"
    if candidate.is_file():
        return candidate
    return default_root() / "scripts" / "check_contract_drift.py"


def _tail(text: str, limit: int = 3) -> str:
    """取文本末尾几行（非空行），拼成一行摘要。"""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    return " / ".join(lines[-limit:])


def check_contract(root: Path, python: Path) -> CheckResult:
    """`contract`：子进程跑契约漂移检查，取**真实 exit code**。"""
    script = _contract_script(root)
    if not script.is_file():
        return CheckResult("contract", False, f"找不到契约漂移脚本：{script}")
    proc = subprocess.run(
        [str(python), str(script), "--root", str(root)],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    combined = (proc.stdout or "") + (proc.stderr or "")
    summary = _tail(combined)
    if proc.returncode == 0:
        return CheckResult("contract", True, summary or "vendor/ 与 FREEZE.sha256 一致")
    if proc.returncode == 2:
        return CheckResult("contract", False, f"契约漂移（exit 2）：{summary}")
    return CheckResult("contract", False, f"契约校验异常（exit {proc.returncode}）：{summary}")


def check_conformance(root: Path, python: Path) -> CheckResult:
    """`conformance`：子进程跑 `pytest tests/conformance -q`，exit 0 ⇒ 通过。

    **跑的是 `tests/conformance`**（不是全仓）：集成测试要真起 M1 JVM，
    那是 `dev_up.ps1` 与集成套件的活，不该混进「这个仓装好了没有」的门禁里。

    **注入 `V2_VERIFY_NESTED=1`** —— 防套娃：pytest 里的 `test_packaging.py`
    会反过来调本脚本的 CLI，不设防就是无限递归（见模块 docstring「嵌套哨兵」）。
    """
    if not (root / "tests" / "conformance").is_dir():
        return CheckResult(
            "conformance", False, f"没有 {root / 'tests' / 'conformance'}（这不像本仓）"
        )
    env = dict(os.environ)
    env[NESTED_ENV] = "1"
    proc = subprocess.run(
        [str(python), "-m", "pytest", "tests/conformance", "-q"],
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    summary = _tail(proc.stdout or proc.stderr)
    if proc.returncode == 0:
        return CheckResult("conformance", True, f"conformance 全绿（{summary}）")
    return CheckResult(
        "conformance", False, f"conformance 红了（exit {proc.returncode}）：{summary}"
    )


def validate_m1_base_url(base_url: str) -> str:
    """校验 M1 地址 ⇒ 归一化后的地址；**非法 ⇒ EnvError**（exit 1）。"""
    text = (base_url or "").strip()
    if not text:
        raise EnvError("M1 地址是空的（用 --m1-base-url 或环境变量 M1_BASE_URL 给一个）")
    match = re.match(r"^(https?)://([^/\s]+)", text)
    if not match:
        raise EnvError(
            f"M1 地址不合法：{base_url!r}（要 http://主机:端口，形如 {DEFAULT_M1_BASE_URL}）"
        )
    scheme, host = match.group(1), match.group(2)
    if not host or host.startswith(":") or host.endswith(":"):
        raise EnvError(f"M1 地址不合法：{base_url!r}（没有主机名）")
    return f"{scheme}://{host}"


def check_m1(base_url: str, *, timeout_s: float = 5.0) -> CheckResult:
    """`m1`：打 `/healthz` ⇒ 200 且 `ok=true` 且未降级。

    **连不上 ⇒ FAIL（不是 SKIP）**：M1 没起就是没起 —— 报成 SKIP 等于
    「没验过但看起来像验过了」，那是最坏的一种绿。
    """
    url = base_url.rstrip("/") + "/healthz"
    try:
        request = urllib.request.Request(
            url, headers={"Accept": "application/json"}, method="GET"
        )
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            status = int(response.status)
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return CheckResult(
            "m1",
            False,
            f"M1 /healthz 回 HTTP {exc.code}（{_tail(body, 1)}）—— {M1_HINT}",
        )
    except (urllib.error.URLError, OSError) as exc:
        return CheckResult("m1", False, f"M1 连不上（{url}）：{exc} —— {M1_HINT}")

    if status != 200:
        return CheckResult("m1", False, f"M1 /healthz 回了 {status}（要 200）—— {M1_HINT}")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        return CheckResult("m1", False, f"M1 /healthz 的响应不是 JSON：{exc} —— {M1_HINT}")
    if not isinstance(payload, dict):
        return CheckResult("m1", False, "M1 /healthz 的响应不是 JSON 对象 —— " + M1_HINT)
    if payload.get("ok") is not True:
        return CheckResult(
            "m1", False, f"M1 /healthz 的 ok 不是 true（{payload.get('ok')!r}）—— {M1_HINT}"
        )
    # `degraded` 显式为 true ⇒ 降级态 ⇒ 不算健康。
    # **缺失按「未降级」处理**：早期 M1 的 /healthz 没有这个字段（它随 T9c 才加）。
    if payload.get("degraded", False):
        return CheckResult("m1", False, f"M1 处于降级态（degraded=true）—— {M1_HINT}")
    return CheckResult("m1", True, f"{url} ⇒ 200，ok=true，未降级")


def check_event_e2e(
    base_url: str,
    root: Path,
    *,
    max_seconds: float = EVENT_E2E_MAX_SECONDS,
) -> CheckResult:
    """`event-e2e`：用 `v2.chain.run_dispatch_guarded`（**不传 worker**）对真 M1 投一条。

    * **不传 worker** ⇒ 不联网跑 LLM（T0–T2 不联网）；这一项验的是
      「派单 → 事件 → M1 建 run」这条**翻译层**链能不能真跑通、多快。
    * **幂等键固定** ⇒ 反复跑验的是**同一个** run（不会在 M1 里堆一堆 run）。
    * **计时**用 `time.monotonic()`（墙钟，跨 run 不会倒退）。
    """
    _ensure_import_path(root)
    try:
        from v2.bridge.client import M1Client
        from v2.chain import run_dispatch_guarded
    except ImportError as exc:
        raise EnvError(f"导入 v2 失败（venv 装好了吗？）：{exc}") from exc

    dispatch = {
        "status": "pending",
        "title": "verify 运行层自检事件",
        "to": "verify",
    }
    dispatch_id = "verify-runtime-selfcheck"
    fact_log = root / "var" / "verify-runtime-chain.jsonl"
    client = M1Client(base_url, stub=False, timeout_s=max_seconds)

    started = time.monotonic()
    try:
        outcome = run_dispatch_guarded(
            dispatch,
            dispatch_id=dispatch_id,
            client=client,
            fact_log=fact_log,
        )
    except Exception as exc:  # M1 挂了/拒了 ⇒ FAIL（不吞、不假装成功）
        elapsed = time.monotonic() - started
        return CheckResult(
            "event-e2e", False, f"投事件失败（{elapsed:.2f}s）：{exc} —— {M1_HINT}"
        )
    elapsed = time.monotonic() - started

    run_id = outcome.get("run_id")
    if not run_id:
        return CheckResult("event-e2e", False, f"M1 没回 run_id（{elapsed:.2f}s）—— {M1_HINT}")
    if elapsed >= max_seconds:
        return CheckResult(
            "event-e2e",
            False,
            f"端到端耗时 {elapsed:.2f}s ≥ {max_seconds:.0f}s（run_id={run_id}）",
        )
    return CheckResult(
        "event-e2e",
        True,
        f"run_id={run_id}，耗时 {elapsed:.2f}s（< {max_seconds:.0f}s）",
    )


def run_runtime(
    root: Path,
    *,
    m1_base_url: str,
    checks: Sequence[str],
) -> list[CheckResult]:
    """跑运行层，返回结果列表（**一项红也继续跑完**）。

    :param checks: 要跑哪几项（`RUNTIME_CHECK_IDS` 的子集）；没选中的项
        记成 `[SKIP]`（**不计入通过数**）。
    """
    selected = set(checks)
    results: list[CheckResult] = []

    # M1 地址是**环境**：不对就直接 EnvError（exit 1），别硬跑。
    base_url = validate_m1_base_url(m1_base_url)

    # venv **只在要起 python 子进程的项里**才找（contract / conformance）。
    # 只跑 m1 / event-e2e（只发 HTTP）时**不需要** venv ⇒ 不该被 venv 绑死。
    python: Path | None = None
    if selected & RUNTIME_NEEDS_VENV:
        python = _venv_python(root)

    for cid in RUNTIME_CHECK_IDS:
        if cid not in selected:
            results.append(CheckResult(cid, False, "未选中（--checks 过滤）", skipped=True))
            continue
        if cid == "contract":
            assert python is not None  # nosec - 上面的 RUNTIME_NEEDS_VENV 保证
            results.append(check_contract(root, python))
        elif cid == "conformance":
            if is_nested():
                # 套娃层 ⇒ 不跑 pytest（否则无限递归）；**明说没验**，不算绿。
                results.append(
                    CheckResult(
                        "conformance",
                        False,
                        "嵌套调用（pytest 套娃），本项未验 —— 不计入通过数",
                        skipped=True,
                    )
                )
            else:
                assert python is not None  # nosec - 同上
                results.append(check_conformance(root, python))
        elif cid == "m1":
            results.append(check_m1(base_url))
        elif cid == "event-e2e":
            results.append(check_event_e2e(base_url, root))
    return results


# ────────────────────────────── CLI ──────────────────────────────


def _resolve_m1_base_url(cli_value: str | None) -> str:
    """M1 地址的优先级：CLI > 环境变量 `M1_BASE_URL` > 缺省。"""
    if cli_value:
        return cli_value
    from_env = os.environ.get(M1_BASE_URL_ENV, "").strip()
    return from_env or DEFAULT_M1_BASE_URL


def _parse_checks(raw: str | None) -> list[str]:
    """解析 `--checks`：逗号分隔的运行层项 id；`all` / 空 ⇒ 全部。"""
    if raw is None or not raw.strip() or raw.strip().lower() == "all":
        return list(RUNTIME_CHECK_IDS)
    picked: list[str] = []
    unknown: list[str] = []
    for piece in raw.split(","):
        cid = piece.strip()
        if not cid:
            continue
        if cid not in RUNTIME_CHECK_IDS:
            unknown.append(cid)
        elif cid not in picked:
            picked.append(cid)
    if unknown:
        raise EnvError(
            f"--checks 里有不认识的项：{'、'.join(unknown)}"
            f"（可选：{'、'.join(RUNTIME_CHECK_IDS)} 或 all）"
        )
    if not picked:
        raise EnvError("--checks 解析后一项都不剩（要给逗号分隔的项名，或 all）")
    return picked


def _print_results(results: list[CheckResult]) -> tuple[int, int, int]:
    """打印结果 ⇒ 返回 `(通过数, 失败数, 跳过数)`。"""
    passed = failed = skipped = 0
    for result in results:
        print(result.as_text())
        if result.skipped:
            skipped += 1
        elif result.ok:
            passed += 1
        else:
            failed += 1
    return passed, failed, skipped


def main(argv: list[str] | None = None) -> int:
    _force_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="两级验收：runtime（真跑：契约/conformance/M1/端到端）/ policy（制度层五项）。",
        epilog=(
            "运行层判据：contract=check_contract_drift.py exit 0；"
            "conformance=pytest tests/conformance -q exit 0；"
            "m1=/healthz 200 且 ok=true 且未降级（连不上 ⇒ FAIL，不许 SKIP 假装绿）；"
            "event-e2e=run_dispatch_guarded 投一条且耗时 <30s。"
            "制度层判据：R1=v2/(除bridge)无第二个 run 状态机；"
            "R2=v2/(除bridge)无实现级 idempot/budget/audit（注释与 docstring 不算）；"
            "R6=同文件同时出现 stderr 与 returncode/success=（拿 stderr 判成败）；"
            "RECEIPTS=每张「已完成」卡都有交付证据（同号 RESULT，或卡内点名且在磁盘上的单据）；"
            "CREDENTIALS=touchstone 零命中。"
            "退出码：0 全绿 / 2 有红 / 1 环境或用法错误。"
        ),
    )
    parser.add_argument(
        "--level",
        default="all",
        help="验哪一层：runtime（运行层）/ policy（制度层）/ all（两层，默认）",
    )
    parser.add_argument("--root", default=None, help="被检查的仓根（默认：仓根）")
    parser.add_argument(
        "--m1-base-url",
        default=None,
        help=f"M1 地址（缺省取环境变量 {M1_BASE_URL_ENV}，再缺省 {DEFAULT_M1_BASE_URL}）",
    )
    parser.add_argument(
        "--checks",
        default=None,
        help="只跑运行层的某几项（逗号分隔："
        f"{'、'.join(RUNTIME_CHECK_IDS)}；默认全跑）",
    )
    args = parser.parse_args(argv)

    # ── 用法检查（非法 ⇒ exit 1，与「判红」的 2 分开）────────────────────
    if args.level not in ("runtime", "policy", "all"):
        print(
            f"verify: --level 取值非法：{args.level!r}（要 runtime / policy / all）",
            file=sys.stderr,
        )
        return 1
    try:
        checks = _parse_checks(args.checks)
    except EnvError as exc:
        print(f"verify: {exc}", file=sys.stderr)
        return 1

    root = Path(args.root).resolve() if args.root else default_root()
    if not root.is_dir():
        print(f"verify: root 不存在或不是目录：{root}", file=sys.stderr)
        return 1

    policy_results: list[CheckResult] = []
    arch_results: list[CheckResult] = []
    runtime_results: list[CheckResult] = []
    env_failed = False

    # ── 制度层 + 架构边界守卫 ──
    if args.level in ("policy", "all"):
        try:
            policy_results = run_policy(root)
            arch_results = run_architecture(root)
        except EnvError as exc:
            print(f"verify: {exc}", file=sys.stderr)
            return 1
        except OSError as exc:
            print(f"verify: 环境错误：{exc}", file=sys.stderr)
            return 1

    # ── 运行层 ──
    if args.level in ("runtime", "all"):
        try:
            runtime_results = run_runtime(
                root,
                m1_base_url=_resolve_m1_base_url(args.m1_base_url),
                checks=checks,
            )
        except EnvError as exc:
            print(f"verify: {exc}", file=sys.stderr)
            env_failed = True
        except OSError as exc:
            print(f"verify: 环境错误：{exc}", file=sys.stderr)
            env_failed = True

    # ── 打印 + 判退出码 ──
    if policy_results:
        passed, failed, skipped = _print_results(policy_results)
        print(f"制度层：{passed}/{len(policy_results) - skipped} 项通过")
        if failed:
            print(
                f"未通过：{'、'.join(r.cid for r in policy_results if not r.ok and not r.skipped)}"
            )

    if arch_results:
        passed, failed, skipped = _print_results(arch_results)
        print(f"架构边界：{passed}/{len(arch_results) - skipped} 项通过")
        if failed:
            print(
                f"架构未通过：{'、'.join(r.cid for r in arch_results if not r.ok and not r.skipped)}"
            )

    if runtime_results:
        passed, failed, skipped = _print_results(runtime_results)
        total = len(runtime_results) - skipped
        line = f"运行层：{passed}/{total} 项通过"
        if skipped:
            line += f"（另有 {skipped} 项未选中，不计入通过数）"
        print(line)
        if failed:
            print(
                f"未通过：{'、'.join(r.cid for r in runtime_results if not r.ok and not r.skipped)}"
            )

    if env_failed:
        return 1

    all_failed = [r for r in policy_results + arch_results + runtime_results if not r.ok and not r.skipped]
    return 2 if all_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

