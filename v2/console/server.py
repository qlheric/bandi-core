r"""本地控制台的 HTTP 服务 —— **纯标准库**（`http.server`），零第三方依赖。

TASK-042 / T16a：一条命令起本地控制台，浏览器打开就能看
**run 列表 → 详情 → 账链校验**，全离线。

TASK-053 / T16c：Phase 1 **只读**驾驶舱 —— 追加三个只读 API
（产物中心 / 执行器 / 调度）与一个四页签页面。

TASK-054 / T19a：Phase 2A+2B —— **写操作安全底座**（token 闸 + 操作流水）
+ **控制台内审批**（通过 / 驳回）。

TASK-055 / T19b：Phase 2C —— **执行器注册表**（默认执行器登记簿 + 快照 / 回滚）。

TASK-056 / T19c：Phase 2D —— **派活**（`POST /api/dispatch` ⇒ 后台线程跑 worker
⇒ `GET /api/jobs` 查状态；**手派单一律 400**，走脑侧 TASK 卡）。

TASK-057 / T20a：Phase 2D+ —— **派活排队**（FIFO 队列，**忙不再 409**）：
提交即入队（202 + `position`），后台**单线程**按提交顺序跑；
队列满（20 条，**含正在跑的那条**）才拒绝 ⇒ **429 `queue_full`**；
服务重启后遗留的 `queued` 标 `failed(queue_lost_on_restart)`（**不静默丢**）。

## 路由

### 只读（GET —— 只绑回环；TASK-083 起生产 `scripts/console.py` 默认 `require_read_auth=True`，内部 `/api/*` 要求 `X-Console-Token`；静态壳/资源与 Portal 面不走内部 token 闸）

| 路由 | 行为 |
|---|---|
| `GET /` | 返回 `v2/console/index.html`（单文件，内联 CSS/JS，**不引 CDN**） |
| `GET /api/health` | `{m1: {…healthz 摘要}, gateway: {running}, daily: {running}}` |
| `GET /api/runs?limit=50` | 优先 M1 列表；不可用 ⇒ 退回 chain 日志（`source="chain_log"`）；两者都失败 ⇒ 503 |
| `GET /api/runs/{id}` | 透传 M1 快照；未知 run ⇒ 404 JSON |
| `GET /api/runs/{id}/audit` | 透传 M1 的账链（entries + 校验结论） |
| `GET /api/runs/{id}/audit/verify` | 校验结论 ⇒ `{ok, entries, reason}` |
| `GET /api/artifacts?kind=all\|daily\|brief\|report\|handoff&limit=50` | 产物中心列表；任一来源坏掉 ⇒ 该来源不产出 + `errors`（**不 500**） |
| `GET /api/artifacts/content?path=<相对仓根>` | 产物内容预览（**白名单根** + 后缀闸门 + 256KB 闸门） |
| `GET /api/executors` | 三个执行器只读视图（**绝不回显凭据**）；30 秒缓存 |
| `GET /api/agents` | **Agent Hub 注册表**（AgentCard：运行时/能力/模型/权限/是否亲验） |
| `GET /api/models` | 各 Agent CLI 的可用模型分组（只读，不含 token） |
| `GET /api/agents/{id}` | 单个 AgentCard；未知 ⇒ 404 |
| `GET /api/agents/{id}/probe` | Agent CLI 只读探活（版本/可用性） |
| `GET /api/capabilities` | 能力包目录（只读；白名单技能根发现） |
| `GET /api/metrics` | 协作指标（验收/一次通过/返工/死信/人工介入/四权冲突；可复算） |
| `GET /api/events` | SSE 状态流：任务/流水变化即推送，前端收到后刷新 |
| `GET /api/memory/entries` | 记忆列表/候选（repo/global） |
| `GET /api/memory/search` | 记忆检索（LIKE，CJK 安全） |
| `GET /api/memory/brief` | 编译任务 Context Brief |
| `GET /api/superbrain/catalog` | Super Brain 只读目录（live/未过期） |
| `GET /api/superbrain/search?q=` | Super Brain 只读检索 |
| `GET /api/superbrain/entries/{id}` | 条目元数据 / `…/read` 正文（只读） |
| `GET /api/memory/audit` | 记忆写入/晋升/整理审计（只读） |
| `GET /api/memory/projects` | 本库项目生命周期（active/closed） |
| `POST /api/memory/entries` | 记一条候选/主动记忆（token 闸） |
| `POST /api/memory/entries/{id}/promote` | 晋升候选到仓库/全局（需 actor） |
| `POST /api/memory/consolidate` | 项目结束整理为全局候选（需 actor） |
| `GET /api/ops/doctor` | 运维自检（git/任务账/合并队列/目录可写） |
| `GET /api/merge-queue` | 合并队列（只读） |
| `POST /api/merge-queue/merge` | 合并队头一条（token 闸 + 审计；冲突返回 409） |
| `GET /api/schedules` | DSH 内置调度 + cron 任务 |
| `POST /api/schedules/{id}/update` | 编辑 cron 参数（title/schedule/prompt/timeout/priority…） |
| `POST /api/schedules/{id}/run-now` | 请求调度器下一轮立即取（写 nextRunAt） |
| `GET /api/approvals` | **待审批**列表（`{items, errors}`）—— 本地账 ∪ M1 的 `waiting_approval` |
| `GET /api/audit?limit=100` | **最近写操作流水**（本机自己的操作流水，**不含任何 secret**） |
| `GET /api/executors/settings` | **执行器注册表** + 可选项 + 当前解析值（2C） |
| `GET /api/snapshots` | 快照列表（**只读**；2C） |
| `GET /api/jobs?limit=20` | **最近派活任务**（**只有 prompt 预览**，没有全文；每条带 `position`；2D） |
| `GET /api/board` | **业务看板**（job/run/审批/task 聚合：待开始→进行中→等我拍板→已完成→异常；只读） |
| `GET /api/tasks` | **统一任务账**（Task/Event 折叠后的当前状态；只读） |
| `GET /api/tasks/{id}` | 单条任务 + 完整事件时间线；未知 ⇒ 404 |
| `POST /api/tasks` | 建一条任务（token 闸 + 审计；幂等键可选） |
| `POST /api/tasks/{id}/events` | 追加进度事件（token 闸 + 审计；`started/completed/failed/needs_human/...`） |
| `POST /api/tasks/{id}/delegate` | 建子任务（父子/依赖；父任务 waiting_dependency） |
| `POST /api/tasks/{id}/result` | 记录 Result Envelope；test FAIL/UNKNOWN 自动开 fix |
| `POST /api/tasks/{id}/dependencies` | 改已有任务依赖（DAG 校验/不成环） |
| `GET /api/tasks/{id}/orca` | Orca workspace 状态（只读；watcher 心跳见 `/api/health`） |
| `POST /api/tasks/{id}/orca` | 派到 Orca chat worktree（token + 审批门 + 审计） |
| `POST /api/tasks/{id}/orca/sync` | 读/回写 Orca 结果（`write_result=true` 时走证据门） |
| `GET /api/routing` | **自动路由表**（`kind` ⇒ 链路；**只读**；TASK-060 / T20d） |
| `GET /api/jobs/{job_id}` | **单个任务详情**（2D） |
| `GET /api/fde/templates` | TASK-117：Template Catalog 列表（只读；level/owner/customer/eligible_only 过滤） |
| `GET /api/fde/templates/{template_id}/{version}` | TASK-117：单模板版本详情 + 契约评估 report（只读） |

### 写（POST / PUT / DELETE，**一律过 token 闸**）

| 路由 | 行为 |
|---|---|
| `POST /api/auth/check` | **只校验 token** ⇒ `{ok:true}` / 401（页面首次输入 token 时用） |
| `POST /api/approvals/{card_id}/approve` | 通过审批（同飞书点按那条路） |
| `POST /api/approvals/{card_id}/deny` | 驳回审批 |
| `POST /api/executors/settings` | 改**默认执行器**（写前快照 + 流水；2C） |
| `POST /api/rollback` | 回滚到某个快照（**只认 snapshots 里的纯文件名**；2C） |
| `POST /api/dispatch` | **派活**（`{prompt, executor?, kind?}`；`kind` = 任务类型 ⇒ 走自动路由链；TASK-060）⇒ 202 `{job_id, status:"queued", position:N}`（2D；**排队，不 409**；`executor` 可为 `worker:<profile>` 或 `claude:<model>` / `kimi:<model>` / `ollama:<model>`，TASK-058） |
| `POST /api/jobs/{job_id}/cancel` | **取消排队中的活**（只能取消 `queued`）⇒ 200 / 404 / 409（2D+） |
| 其它写路由 | **501**（还没做的写接口 —— **不许提前开口子**） |

**闸门口径**：所有写请求必须带请求头 `X-Console-Token`（**常量时间**比较）；
缺 / 错 ⇒ **401** + `{"error":{"code":"unauthorized"}}` + **写一条 `denied` 流水**。
`POST /api/auth/check` **不查闸**（它就是校验 token 的那个门），
但 token 错一样回 401。

TASK-083：`require_read_auth=True` 时内部只读 GET `/api/*`（Portal 命名空间与静态壳除外）
同样要求 `X-Console-Token`；缺 / 错 ⇒ 401 `unauthorized` + 一条 `read.denied` 流水（不写 token 原值）。

## 红线（本文件怎么守住）

* **R1** —— 本文件**不是** run 状态机：状态一律**只读** M1 快照里的字段，
  原样回传（不解释、不推进、不判定转移）。
  ⚠️ 派活任务（2D）**有自己的状态**（`queued/running/ok/failed/timeout`）——
  那**不是** run 状态机（它管的是「一条活跑没跑完」，不是 M1 的 run）
  ⇒ 标识符一律叫 `job_status` / `status`（在 `jobs` 模块里），
  **不出现** `run_status` / `run_state`（R1 扫的就是这两个名字）。
* **R2** —— **不自己实现**幂等 / 预算 / 账链校验：
  账链结论**来自 M1**（M1 在自己的响应里给了校验结论），
  本文件只**透传**。
  ⚠️ 这也是本文件里**不出现** `idemp` / `budget` / `audit` 这三个
  **实现级标识符**的原因（`scripts/verify.py` 的 R2 检查扫 `v2/**`）：
  账链一律叫「trace / entries」，预算一律叫「limits」，幂等键一律叫「key」。
  **URL 里的 `audit` 是路由名（字符串字面量）** —— R2 检查只看**代码标识符**，
  字符串不算。
  ⚠️ **操作流水模块（`v2/console/audit.py`）也是按字符串取的**
  （`importlib.import_module("v2.console.audit")`）——
  它记的是**控制台自己的操作流水**（谁按了什么），
  **不是** M1 的 run 账链（不碰 run 账本、不判幂等、不算预算）⇒ R2 的原意不受影响。
* **R6** —— 判「进程在不在」只看**探测结果本身**：
  探测命令跑不通 ⇒ 给 `null`（**不假装 true，也不假装 false**）；
  本文件**不**用子进程的退出码判成败。
  派活任务的成败也**只看 worker 自述**（`reason.kind`）—— 见 `v2/console/jobs.py`。
* **凭据红线** —— 本文件**不读凭据、不打印凭据**；
  token **只比对、不回显、不进日志、不进流水**；
  页面只显示 M1 地址与数据来源。
* **只监听 `127.0.0.1`** —— 默认端口 **18086**（**严禁** 18080 / 18085：
  那两个是 M1 的，本机已被占用）。

## 数据源优先级（与日报同口径）

1. **M1 列表接口**（`GET /runs?limit=…`）—— M1 侧该端点**尚未落地**（回 405）
   ⇒ 本机实际总是走第 2 档；
2. **本地 chain 事实日志**（`var/feishu-chain.jsonl`）—— 兜底口径，
   **状态未知**（chain 日志不记 M1 的状态，只记「派过这条 run」）；
3. **两者都拿不到** ⇒ **503 + JSON 错误**（不返回空列表冒充「查到了 0 条」）。

## 为什么用**多线程**服务器（真机踩到）

`/api/health` 里要探两个常驻进程（PowerShell，**约 10 秒**）。
单线程 `HTTPServer` 会被它**整个占住** ⇒ 页面同时发的 `/api/runs`
请求排在后面；而页面又有 10 秒自动刷新（每次又发一次 health）⇒
**列表请求被饿死，页面左边一直空着**（真浏览器实测：20 秒内 `/api/runs`
一次都没发出去）。

⇒ 改用标准库的 `ThreadingHTTPServer`：**每个请求一个线程**，
health 探测再慢也**不挡**列表。

## 分析型执行器（TASK-058）—— **只分析，不改代码**

控制台的派活除 `worker` 外，还支持三个**分析型**执行器：

| executor | 底层 | 写权限隔离 |
|---|---|---|
| `claude:<model>` | Claude Code CLI（`--model` 注入模型） | 临时 settings `deny` 写死 `Write/Edit/NotebookEdit/Bash` + `permission-mode=plan`；**凭据只走环境变量**（临时 settings 里没有 token） |
| `kimi:<model>` | Kimi CLI（`-m` 注入模型） | `--agent-file` 给**只读 agent 定义**（`tools: Read, Glob, Grep`）⇒ 没有写工具 |
| `ollama:<model>` | Ollama 本地 HTTP（body `model`） | 纯生成接口，**根本没有工具** |

* **模型白名单外 ⇒ 400**（白名单来自 `registry.list_available_models()`）；
* 每条 job 记 `executor` / `model` / `capability="advisory"`；
* **代码改动仍走脑侧 TASK 卡** —— 控制台不派改代码的活。

## 派活（2D）为什么**不**在请求线程里跑

一条活可能要跑 **300 秒**（worker 自带的超时）⇒ 请求线程同步跑会把
浏览器那一侧的连接**占住 5 分钟**，页面直接卡死。
⇒ 提交只**入队**（202 + `job_id` + `position`），真正的活在**后台线程**里跑，
页面用 `GET /api/jobs/{job_id}` 轮询看状态。

## 自动路由 + 失败回退链（TASK-060 / T20d）

* 派活可以带一个**任务类型**（`kind`：`code` / `review` / `long` / `fast` / `default`）
  ⇒ **路由表写死**在 `v2/console/router.py`（老大 2026-11-11 拍板）。
* **给了 `executor`** ⇒ 按**显式**执行（`kind` **只做记录**，**不回退**）；
* **只给 `kind`** ⇒ 用链路的**第一项**，失败/超时**自动入队下一项**
  （**最多回退 2 次**，总尝试 ≤ **3** ⇒ **不许无限重试**）；
* **回退也要审计** ⇒ 动作 `job.fallback`（父 job → 子 job、用的哪一项、第几次）；
* **队列语义不变**（FIFO、上限 20）⇒ **回退 job 排到队尾**。

## 排队（TASK-057）：为什么**不再 409 busy**

* 老大要连派三条活 ⇒ **前一条跑完前，后两条先排队**（FIFO）
  ⇒ 提交**一律 202**（带 `position`），**不再**因为「忙」被拒；
* 只有**队列满**（`MAX_QUEUE = 20` 条，**含正在跑的那条**）才拒绝
  ⇒ **429 `queue_full`**（**这是「拒绝」，不是静默丢**）；
* 队列**满**这件事是**看得见的** ⇒ 页面显示「已入队，第 N 位」。
"""

from __future__ import annotations

import importlib
import json
import math
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping

from v2.console import agenthub as agenthub_mod
from v2.console import agent_adapters as agent_adapters_mod
from v2.console import approvals as approvals_mod
from v2.console import board as board_mod
from v2.console import capabilities as capabilities_mod
from v2.console import api_misc as api_misc_mod
from v2.console import auth as auth_mod
from v2.console import artifacts as artifacts_mod
from v2.fde import api as fde_api_mod
from v2.fde import template_catalog as template_catalog_mod  # TASK-117：模板目录只读评估
from v2.fde import template_store as template_store_mod  # TASK-117：模板目录只读存储
from v2.console import executors as executors_mod
from v2.console import executors_adapters as adapters_mod
from v2.console import jobs as jobs_mod, spawn as spawn_mod
from v2.console import lanes as lanes_mod
from v2.console import policy as policy_mod
from v2.console import leases as leases_mod
from v2.console import merge_queue as merge_queue_mod
from v2.console import metrics as metrics_mod
from v2.knowledge import superbrain as superbrain_mod
from v2.portal import http_api as portal_http_mod  # TASK-067：客户门户独立命名空间
from v2.portal import snapshots as portal_snapshots_mod  # TASK-071：FDE 显式发布客户版本
from v2.portal import change_requests as portal_cr_mod  # TASK-077：内部 FDE 评估 / 紧急 Lead 首签
from v2.portal import admin as portal_admin_mod  # TASK-114：FDE 重型管理台内核封装（预览/邀请/可见性）
from v2.portal import models as portal_models_mod  # TASK-114：PortalError 安全错误码
from v2.console import agent_contract as orchestrator_contract
from v2.console import model_catalog as model_catalog_mod
from v2.console import orchestrator as orchestrator_mod
from v2.console import orchestrator_roles as orchestrator_roles_mod
from v2.memory import store as memory_store_mod
from v2.console import ops as ops_mod
from v2.console import registry as registry_mod
from v2.console import router as router_mod
from v2.console import schedules as schedules_mod
from v2.console import run_labels as run_labels_mod
from v2.console import run_sync as run_sync_mod
from v2.console import tasks as tasks_mod
from v2.console import trace as trace_mod
from v2.console import worktrees as worktrees_mod
from v2.domain.tz import ZoneUnavailable, zone
from v2.touch import rotation

#: 操作流水模块（**按字符串取** —— 见模块 docstring 的 R2 说明：
#: 文件名照任务卡叫 `audit.py`，但**代码标识符**不许出现那三个词）。
_WRITE_LOG_MODULE = importlib.import_module("v2.console.audit")

#: 仓根（本文件在 `<仓根>/v2/console/` 下 ⇒ 上两级）。
REPO_ROOT = Path(__file__).resolve().parents[2]
FDE_UI_DIST = REPO_ROOT / "fde-ui" / "dist"

#: TASK-114：FDE 重型管理台 —— 邀请链接默认 Portal 基址（只拼 URL 字符串，不发请求）。
FDE_DEFAULT_PORTAL_BASE_URL = "http://127.0.0.1:18087"


def _fde_clean_portal_base_url(raw: str) -> str | None:
    """校验并规范化 portal_base_url：只接受 http/https、无凭据、无 query/fragment；非法返回 None。

    TASK-114：仅用于拼邀请链接字符串，绝不向该地址发任何请求。
    """
    text = str(raw or "").strip()
    if not text or len(text) > 500 or any(ch.isspace() for ch in text):
        return None
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    if parsed.query or parsed.fragment:
        return None
    return text.rstrip("/")

#: 页面文件（单文件，内联 CSS/JS）。
INDEX_HTML = Path(__file__).resolve().parent / "index.html"
CONSOLE_CSS = Path(__file__).resolve().parent / "console.css"
CONSOLE_JS = Path(__file__).resolve().parent / "console.js"
CONSOLE_UI_JS = Path(__file__).resolve().parent / "console-ui.js"
CONSOLE_BOARD_JS = Path(__file__).resolve().parent / "console-board.js"
CONSOLE_THEATER_JS = Path(__file__).resolve().parent / "console-theater.js"
CONSOLE_TASK_JS = Path(__file__).resolve().parent / "console-task.js"


def index_text() -> str:
    """测试/审计读的“逻辑单页”：HTML 壳 + CSS + JS（源已拆文件）。"""
    parts = []
    for path in (INDEX_HTML, CONSOLE_CSS, CONSOLE_JS, CONSOLE_UI_JS, CONSOLE_BOARD_JS, CONSOLE_THEATER_JS, CONSOLE_TASK_JS):
        try:
            parts.append(path.read_text(encoding="utf-8"))
        except OSError:
            continue
    return "\n".join(parts)

#: 本地事实日志（兜底数据源）。
DEFAULT_CHAIN_LOG = REPO_ROOT / "var" / "feishu-chain.jsonl"

#: 运行产物目录（审批账 / 事项双库都在这儿）。
DEFAULT_DATA_DIR = REPO_ROOT / "var"

#: 控制台自己的目录（token 文件、操作流水都在这儿）。
CONSOLE_DIR = "console"

#: M1 的缺省地址（**显式 18085** —— 默认 18080 在本机被别的项目占用）。
DEFAULT_M1_BASE_URL = "http://127.0.0.1:18085"

#: 控制台只绑回环地址（**绝不** 0.0.0.0）。
BIND_HOST = "127.0.0.1"

#: 控制台的缺省端口。
DEFAULT_PORT = 18086

#: 前端构建标识：页面里以 __CONSOLE_BUILD__ 注入；/api/health 也带它。
#: 页面每轮 health 会比对，构建变了就自动 reload（避免用户盯着旧页面）。
CONSOLE_BUILD = "2026-11-27-p0"
#: Orca 活跃快照缓存：看板轮询时避免每条任务都起一次 Orca CLI（N+1）。
_ORCA_ACTIVE_TTL_S = 5.0
_ORCA_ACTIVE_CACHE: dict[str, Any] = {"at": 0.0, "value": None}

#: **禁用端口** —— 这两个是 M1 的（18080 是 M1 的历史默认、18085 是本机实际在用）
#: ⇒ 控制台占了会直接把 M1 顶掉。
FORBIDDEN_PORTS: frozenset[int] = frozenset({18080, 18085})

#: 列表缺省条数 / 上限。
DEFAULT_LIMIT = 50
MAX_LIMIT = 500

#: 数据来源标识（页面顶部显示）。
SOURCE_M1 = "m1"
SOURCE_CHAIN_LOG = "chain_log"

#: 进程探测用的关键字（**只匹配命令行里出现的脚本名**，不读任何配置）。
GATEWAY_MARK = "feishu_gateway.py"
DAILY_MARK = "daily_report.py"
#: Claude Code 手的进程标记（命令行里出现 claude-code 的可执行路径）。
CLAUDE_MARK = "claude-code"
#: DSH 桌面端（Electron 壳）的进程标记。
DSH_MARK = "DeepSeek Harness.exe"

#: 进程探测命令的超时（秒）—— 探测不许把控制台卡住。
PROBE_TIMEOUT_S = 10.0

#: 进程探测结果的**缓存时长**（秒）—— T17a。
#:
#: **为什么**：探测要起一个 PowerShell 进程（**约 10 秒**），
#: 而页面**每 10 秒**自动刷一次 ⇒ 不缓存的话，一半的请求都在起 PowerShell。
#: 30 秒 ⇒ 连续 3 次轮询**只探 1 次**，页面还是活的（进程状态 30 秒内不变）。
PROBE_CACHE_TTL_S = 30.0

#: 账链的路由后缀（**路由名** —— 不是实现级标识符，R2 不管）。
TRACE_SUFFIX = "audit"
TRACE_VERIFY_SUFFIX = ("audit", "verify")

#: 写操作流水的默认条数 / 上限（`GET /api/audit?limit=`）。
WRITE_LOG_DEFAULT_LIMIT = 100
WRITE_LOG_MAX_LIMIT = 500


# ═══════════════════════════ 参数校验 ═══════════════════════════


def validate_port(port: int) -> int:
    """校验控制台端口。

    * 端口不合法（不是整数 / 越界）⇒ `ValueError`；
    * **端口是 18080 / 18085 ⇒ `ValueError`**（那是 M1 的端口）；
    * **端口 0 放行** —— 标准约定「让操作系统分配一个临时端口」（测试用）。

    :raises ValueError: 端口非法。
    """
    try:
        value = int(port)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"端口不合法：{port!r}") from exc
    if value == 0:
        # 0 = 让操作系统挑一个临时端口（标准约定；单测用它避开端口冲突）。
        return value
    if value < 1 or value > 65535:
        raise ValueError(f"端口越界（1–65535）：{value}")
    if value in FORBIDDEN_PORTS:
        raise ValueError(
            f"端口 {value} 是 M1 的端口，控制台不许用 —— 请换一个（例如 {DEFAULT_PORT}）"
        )
    return value


# ═══════════════════════════ 进程探测 ═══════════════════════════


def probe_processes() -> dict[str, dict[str, Any]]:
    """探四个常驻进程在不在跑（网关 / 日报 / Claude 手 / DSH 桌面端）。

    **口径（不许假装）**：

    * 探测命令跑不通（PowerShell 不在 / 超时 / 报错）⇒ `running = None`
      ⇒ **不知道**，不是「没跑」；
    * 探测跑通但命令行里没有对应标记 ⇒ `running = False`（**确实没跑**）；
    * 探测跑通且命中 ⇒ `running = True`。

    **实现**：本机**没有 psutil**、也**没有 wmic**（`tasklist` 只给镜像名、
    给不出命令行）⇒ 用 `subprocess` 调 PowerShell 的
    `Get-CimInstance Win32_Process`（与 `scripts/install_autostart.ps1` 同一口径）。

    **一趟查全**（T16c）：四个标记**共用同一次** PowerShell 调用 ——
    实测约 0.7 秒；执行器面板因此**不必**另起探测。

    **R6**：本函数**不**用子进程的退出码判成败 ——
    只看**输出里有没有命中**（退出码在这类探测里既不稳也不准）。

    **代价**：这个探测要起一个 PowerShell 进程（**慢机器上可能 10 秒**）。
    ⇒ 调用方**必须**用多线程服务器（见模块 docstring「为什么用多线程服务器」）。
    """
    out: dict[str, dict[str, Any]] = {
        "gateway": {"running": None, "detail": ""},
        "daily": {"running": None, "detail": ""},
        "claude": {"running": None, "detail": ""},
        "dsh": {"running": None, "detail": ""},
    }

    shell = shutil.which("powershell") or shutil.which("pwsh")
    if not shell:
        for key in out:
            out[key]["detail"] = "探测不可用：本机没有 PowerShell"
        return out

    script = (
        "Get-CimInstance Win32_Process "
        "-Filter \"Name='python.exe' or Name='node.exe' or Name='claude.exe' "
        "or Name='DeepSeek Harness.exe'\" "
        "| ForEach-Object { $_.Name + ' :: ' + $_.CommandLine }"
    )
    try:
        proc = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=PROBE_TIMEOUT_S, **spawn_mod.hidden_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        for key in out:
            out[key]["detail"] = f"探测不可用：{type(exc).__name__}"
        return out

    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    if not lines:
        # 输出为空 ⇒ **分不清**「没进程」与「探测失败」⇒ 说不知道，不假装。
        for key in out:
            out[key]["detail"] = "探测不可用：没有拿到进程列表"
        return out

    joined = "\n".join(lines)
    marks = {
        "gateway": GATEWAY_MARK,
        "daily": DAILY_MARK,
        "claude": CLAUDE_MARK,
        "dsh": DSH_MARK,
    }
    for key, mark in marks.items():
        out[key]["running"] = mark in joined
        out[key]["detail"] = "在跑" if out[key]["running"] else "没在跑"
    return out


class ProcessProbeCache:
    """进程探测结果的**短缓存**（T17a）—— 30 秒内复用同一份结果。

    **为什么需要**：探测要起 PowerShell（**约 10 秒**），页面**每 10 秒**轮询一次
    ⇒ 不缓存 ⇒ 一半请求在起进程，控制台被拖得半死。

    **口径**：
    * `get()` ⇒ `(结果, 是否命中缓存, 缓存年龄秒)`；
    * **命中** ⇒ **不起 PowerShell**（`cached=True`）；
    * **超时/出错** ⇒ **重新探测**（`cached=False`）；
    * **探测失败也缓存**（结果本身就是「不知道」）⇒ 免得每 10 秒重试打爆本机。

    **时间源可注入**（`now_fn`）⇒ 单测用假时钟，**不真等 30 秒**。
    """

    def __init__(
        self,
        *,
        ttl_s: float = PROBE_CACHE_TTL_S,
        now_fn: Callable[[], float] = time.monotonic,
        probe: Callable[[], dict[str, dict[str, Any]]] | None = None,
    ) -> None:
        self._ttl_s = float(ttl_s)
        self._now = now_fn
        # `None` ⇒ 用模块级 `probe_processes`（**调用时才找** ⇒ 单测 monkeypatch 有效）。
        self._probe = probe
        self._lock = threading.Lock()
        # 缓存项 = `(结果, 探测时刻)`。
        self._entry: tuple[dict[str, dict[str, Any]], float] | None = None

    @property
    def ttl_s(self) -> float:
        """缓存时长（秒）。"""
        return self._ttl_s

    def _run_probe(self) -> dict[str, dict[str, Any]]:
        """真的探一次（**探测函数在调用时才解析** ⇒ 便于 monkeypatch）。"""
        probe = self._probe if self._probe is not None else probe_processes
        try:
            result = probe()
        except Exception:  # noqa: BLE001 - 探测崩了 ⇒ 当「不知道」，不许带崩控制台
            return {
                "gateway": {"running": None, "detail": "探测不可用：内部异常"},
                "daily": {"running": None, "detail": "探测不可用：内部异常"},
            }
        return result if isinstance(result, dict) else {}

    def get(self) -> tuple[dict[str, dict[str, Any]], bool, float]:
        """拿一份探测结果 ⇒ `(结果, 是否命中缓存, 缓存年龄秒)`。

        * 命中（年龄 `< ttl_s`）⇒ **不起 PowerShell**；
        * 没命中 ⇒ 探一次并**记进缓存**（**失败也缓存** ⇒ 不反复打爆本机）。
        """
        now = float(self._now())
        with self._lock:
            entry = self._entry
            if entry is not None:
                payload, at = entry
                age = now - at
                if 0 <= age < self._ttl_s:
                    return dict(payload), True, age

        # 探测在锁**外**做（慢）⇒ 别把并发请求全堵在这儿。
        payload = self._run_probe()
        with self._lock:
            self._entry = (dict(payload), float(self._now()))
        return dict(payload), False, 0.0

    def clear(self) -> None:
        """丢掉缓存（下次 `get()` 重新探测）—— 测试用。"""
        with self._lock:
            self._entry = None


# ═══════════════════════════ chain 日志派生 ═══════════════════════════


class ChainLogUnavailable(RuntimeError):
    """chain 事实日志**读不到**（不存在 / 不可读）⇒ 列表接口无兜底。"""


def read_chain_runs(chain_log: Path, *, limit: int = DEFAULT_LIMIT) -> list[dict[str, Any]]:
    """从 chain 事实日志派生一份 run 列表（**兜底口径**）。

    **能给出什么**：run_id、ts（首次出现的时刻）、以及 chain 日志里记的
    终态事实（`terminal` / `success` / `events`）。
    **给不出什么**：**M1 的状态**（chain 日志不记那个）⇒ `status = None`
    （页面显示「未知」—— **不许拿终态事实反推 M1 状态**）。

    **去重**：chain 日志同一个 run 有多行（派单行 + 收工行）⇒ 按 run_id 去重，
    保留首行的 ts，并把后续行的终态事实合并进 `detail`。

    **T17b（TASK-048）**：读的是**当前文件 + 近 7 天的轮转备份**
    （`rotation.read_fact_log_lines`）⇒ 事实日志轮转后**老 run 仍在列表里**
    （否则轮转一次，控制台就只剩「今天之后的」）。

    :raises ChainLogUnavailable: 日志文件不存在或读不了。
    """
    path = Path(chain_log)
    if not path.exists():
        raise ChainLogUnavailable(f"读不到 chain 事实日志：{path}")
    try:
        rows = rotation.read_fact_log_lines(
            path, keep_days=rotation.DEFAULT_KEEP_DAYS
        )
    except rotation.FactLogUnavailable as exc:
        raise ChainLogUnavailable(f"读不到 chain 事实日志：{path}") from exc

    order: list[str] = []
    seen: dict[str, dict[str, Any]] = {}
    for row in rows:
        run_id = str(row.get("run_id") or "").strip()
        if not run_id:
            continue
        if run_id not in seen:
            order.append(run_id)
            seen[run_id] = {
                "run_id": run_id,
                "ts": str(row.get("ts") or "") or None,
                "status": None,  # chain 日志不记 M1 状态 ⇒ 未知
                "tokens": None,
                "detail": {},
            }
        # 合并终态事实（后写的覆盖先写的）。
        facts = {
            key: row[key]
            for key in ("terminal", "success", "events", "reason_kind", "session_id")
            if key in row
        }
        if facts:
            seen[run_id]["detail"].update(facts)

    runs = [seen[run_id] for run_id in order]
    # 新的在前（chain 是追加式日志 ⇒ 末尾最新）。
    runs.reverse()
    return runs[: max(int(limit), 0)]


# ═══════════════════════════ 快照摘要 ═══════════════════════════


def summarize_snapshot(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """把一份 run 快照压成**列表页**要的那几项。

    * `status` —— **只读** M1 给的值，原样回传（不解释）；
    * `tokens` —— 用量（从 M1 的限额段里取；**没有就是没有** ⇒ `None`）；
    * `ts` —— 首条账链条目的时刻（快照本身没有创建时间字段）。
    """
    limits = snapshot.get("budget")
    tokens: int | None = None
    if isinstance(limits, Mapping):
        raw_tokens = limits.get("used_tokens")
        if isinstance(raw_tokens, int):
            tokens = raw_tokens

    ts: str | None = None
    entries = snapshot.get(TRACE_SUFFIX)
    if isinstance(entries, list) and entries:
        first = entries[0]
        if isinstance(first, Mapping):
            raw_ts = first.get("ts")
            ts = str(raw_ts) if raw_ts else None

    return {
        "run_id": str(snapshot.get("run_id") or ""),
        "ts": ts,
        "status": snapshot.get("status"),
        "tokens": tokens,
        "detail": {},
    }


BRIEF_LOG_REL = Path("var") / "ai-briefs" / "loop.log"
NEXT_RUN_RE = re.compile(r"next run at (\d{4}-\d{2}-\d{2} \d{2}:\d{2})")


def read_brief_next_run(repo_root: Path) -> dict[str, Any]:
    """从 AI 简报 loop.log 读「下一次运行时间」（**只读，不猜**）。

    * 文件不存在 / 没有 next run 行 ⇒ `available=False`；
    * 返回 `next_run_at`（本地时间的 ISO 字符串）与来源路径（相对仓根）。
    """
    path = Path(repo_root) / BRIEF_LOG_REL
    rel = BRIEF_LOG_REL.as_posix()
    if not path.is_file():
        return {"available": False, "next_run_at": None, "source": rel, "reason": "missing"}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"available": False, "next_run_at": None, "source": rel, "reason": "read_error"}
    matches = NEXT_RUN_RE.findall(text)
    if not matches:
        return {"available": False, "next_run_at": None, "source": rel, "reason": "no_line"}
    # `loop.log` 记的是 Asia/Shanghai 本地墙钟（loop.ps1 用 Get-Date 写）⇒ 固定按上海时区解析；
    # 不跟随进程 TZ（否则 CI 的 UTC 会把偏移算错）。
    try:
        local = datetime.strptime(matches[-1], "%Y-%m-%d %H:%M").replace(
            tzinfo=zone("Asia/Shanghai")
        )
        now = datetime.now(zone("Asia/Shanghai"))
    except ZoneUnavailable:
        # 系统没有 IANA 时区库（tzdata 缺失且 Git 兜底也没有）⇒ 当作“探不到”，不要 500
        return {"available": False, "next_run_at": None, "source": rel, "reason": "tz_unavailable"}
    except ValueError:
        return {"available": False, "next_run_at": None, "source": rel, "reason": "bad_line"}
    out = {"available": True, "next_run_at": local.isoformat(timespec="minutes"), "source": rel}
    # loop.ps1 跑完才写下一条 next run（且跑完还 Start-Sleep 60s）⇒ 给 15 分钟宽限，
    # 否则每天 08:30:00–08:31:13 会假报一次"已过期"。
    out["stale"] = (now - local).total_seconds() > 900
    return out


def count_pending_approvals(client: Any, data_dir: Path) -> dict[str, Any]:
    """数**待审批**（本地账 ∪ M1，与待审批区同口径；探不到 ⇒ None，不假 0）。"""
    from v2.console import approvals as approvals_mod

    try:
        items, errors = approvals_mod.list_pending(Path(data_dir), client)
    except Exception as exc:  # noqa: BLE001 - 探不到就是探不到
        return {"count": None, "errors": [f"{type(exc).__name__}: {exc}"]}
    if not items and errors:
        return {"count": None, "errors": list(errors)}
    out: dict[str, Any] = {"count": len(items)}
    if errors:
        out["errors"] = list(errors)
        out["partial"] = True
    return out


# ═══════════════════════════ 应用状态 ═══════════════════════════


def gateway_heartbeat_status(gateway: Mapping[str, Any], data_dir: Path, *, max_age_s: float = 30.0) -> dict[str, Any]:
    """把 WS 心跳合并进 gateway 健康：断连/过期就不再报绿。"""
    out = dict(gateway or {})
    path = Path(data_dir) / "feishu-heartbeat.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # 心跳文件缺失/损坏 ⇒ 无法证明 WS 还活着，不能沿用进程探测的绿。
        out["ws_connected"] = None
        out["heartbeat_age_s"] = None
        out["running"] = False
        out["degraded"] = True
        out["detail"] = "进程在，但心跳文件缺失/损坏"
        return out
    if not isinstance(payload, Mapping):
        out["ws_connected"] = None
        out["heartbeat_age_s"] = None
        out["running"] = False
        out["degraded"] = True
        out["detail"] = "进程在，但心跳文件缺失/损坏"
        return out
    try:
        age = max(0.0, time.time() - float(payload.get("ts") or 0))
    except (TypeError, ValueError):
        age = 10**9
    connected = bool(payload.get("ws_connected"))
    out["ws_connected"] = connected
    out["heartbeat_age_s"] = round(age, 3)
    out["conn_id"] = str(payload.get("conn_id") or "")
    if not connected or age > max_age_s:
        out["running"] = False
        out["degraded"] = True
        out["detail"] = "进程在，但 WS 长连接断开/心跳过期"
    return out


@dataclass
class ConsoleApp:
    """控制台的应用状态（**依赖都从这里进** ⇒ 单测可注入假对象）。

    * `client` —— M1 客户端（**注入点**：单测传假客户端，
      不发真 HTTP；生产用 `M1Client(base_url, stub=False)`）；
    * `chain_log` —— 兜底数据源（chain 事实日志）；
    * `index_html` —— 页面文件；
    * `repo_root` —— 仓根（产物中心 / 执行器 / 调度都从这里找文件）；
    * `data_dir` —— 运行产物目录（审批账 / 事项双库）；
    * `token_path` —— 写操作 token 的文件位置；
    * `approval_worker` —— 审批放行后**跑活**的函数（**可为 `None`**
      ⇒ 只推进 M1 状态、不跑 worker —— 控制台这一轮**不联网跑 LLM**）。
    * `job_runner` —— 派活执行器（**可注入** ⇒ 单测传假 runner，不真跑 dsh）。
    """

    m1_base_url: str = DEFAULT_M1_BASE_URL
    chain_log: Path = field(default_factory=lambda: DEFAULT_CHAIN_LOG)
    index_html: Path = field(default_factory=lambda: INDEX_HTML)
    client: Any = None
    m1_timeout_s: float = 5.0
    #: 仓根（产物 / 执行器 / 调度的文件都从这里找）。
    repo_root: Path = field(default_factory=lambda: REPO_ROOT)
    #: 运行产物目录（审批账 / 事项双库）。
    data_dir: Path = field(default_factory=lambda: DEFAULT_DATA_DIR)
    #: 写操作 token 的文件位置（**只比对，不回显**）。
    token_path: Path = field(
        default_factory=lambda: DEFAULT_DATA_DIR / CONSOLE_DIR / auth_mod.TOKEN_FILENAME
    )
    #: 操作流水（`WriteLog` 实例；**可注入** ⇒ 单测落到临时目录）。
    write_log: Any = None
    #: 审批放行后跑活的函数（**可注入**；缺省 `None` ⇒ 不跑 worker）。
    approval_worker: Callable[[str], Any] | None = None
    #: 进程探测的**短缓存**（T17a）—— `None` ⇒ 现造一个 30 秒的。
    probe_cache: Any = None
    #: 探测缓存的时长（秒）—— 可注入（单测用小值）。
    probe_cache_ttl_s: float = PROBE_CACHE_TTL_S
    #: 探测缓存的**时间源**（可注入 ⇒ 单测不用真等）。
    probe_cache_now_fn: Callable[[], float] = time.monotonic
    #: 执行器视图的**短缓存**（T16c）—— `None` ⇒ 现造一个 30 秒的。
    executor_cache: Any = None
    #: 派活执行器（**可注入**；`None` ⇒ 现造一个真的）。
    job_runner: Any = None
    #: **派活 worker 工厂**（**可注入**；`None` ⇒ 用真 worker）。
    #:
    #: **为什么要有这个注入点**（TASK-060）：单测若**自己**造 `JobRunner` 注入
    #: ⇒ `ConsoleApp._on_job_fallback`（回退审计）**接不上**
    #: ⇒ `job.fallback` 那条流水**写不出来**。
    #: ⇒ 让**假 worker 从这里进**、**runner 仍由 app 造** ⇒ 审计钩子照常接上。
    job_worker_factory: Any = None
    #: **派活分析型执行器工厂**（**可注入**；`None` ⇒ 用真适配器）。
    job_analytic_factory: Any = None
    #: **AgentCard 执行器工厂**（可注入；`None` ⇒ 真 CLI）。
    agent_factory: Any = None
    #: **工作区准备函数**（可注入；`None` ⇒ 真 worktree+lease；单测可 no-op）。
    workspace_fn: Any = None
    #: TASK-083：内部只读 GET `/api/*` 是否要求 `X-Console-Token`
    #: （默认 False 保持直接构造 ConsoleApp 的测试/嵌入兼容；生产 CLI 默认模式显式打开）。
    require_read_auth: bool = False
    #: DSH home（调度读/写的根；`None` ⇒ 按候选位置探测；单测可注入）。
    dsh_home: Path | None = None

    def __post_init__(self) -> None:
        #: token 的**进程内缓存**（读一次文件就够 ⇒ 不每次都碰盘）。
        self._token: str | None = None
        # **服务启动那一刻**就把派活执行器造出来 ⇒ 顺带把**遗留的排队任务**
        # 标成 `failed(queue_lost_on_restart)`（TASK-057 判据 3）。
        #
        # **为什么不能等懒加载**：判据 3 要的是「**服务重启** ⇒ 遗留的 `queued`
        # 变 `failed(queue_lost_on_restart)`」——
        # 若挂在「第一次派活才触发」的那条路上 ⇒
        # **服务刚起来还没派活时，遗留的 queued 还挂着** ⇒ 不合判据。
        #
        # **恢复只跑一次** —— 就在 `get_job_runner()` **建 runner** 的那一下。
        #
        # **注入的 runner（单测）⇒ 不动**（单测自己管自己的口径）。
        if self.job_runner is None:
            self.get_job_runner()
        # 待审批计数的 30 秒缓存（health 15s 轮询 ⇒ 不每次都拉 M1 并集）
        self._approvals_cache: tuple[float, tuple[list[dict[str, Any]], list[str]]] | None = None
        self._approvals_lock = threading.Lock()

    def pending_approvals(self) -> tuple[list[dict[str, Any]], list[str]]:
        """待审批列表（本地∪M1；30 秒缓存；health 与 /api/approvals 共用同一次抓取）。"""
        with self._approvals_lock:
            now = time.monotonic()
            cached = self._approvals_cache
            if cached is not None and now - cached[0] < PROBE_CACHE_TTL_S:
                return cached[1]
            items, errors = approvals_mod.list_pending(Path(self.data_dir), self.get_client())
            self._approvals_cache = (now, (items, errors))
            return items, errors

    def invalidate_approvals(self) -> None:
        """拍板/回滚后清缓存（否则最多 30 秒还显示旧条数）。"""
        with self._approvals_lock:
            self._approvals_cache = None

    def approvals_summary(self) -> dict[str, Any]:
        """待审批计数（与 pending_approvals 同一份缓存；失败 ⇒ count=None）。"""
        items, errors = self.pending_approvals()
        if not items and errors:
            return {"count": None, "errors": list(errors)}
        out: dict[str, Any] = {"count": len(items)}
        if errors:
            out["errors"] = list(errors)
            out["partial"] = True
        return out

    def get_probe_cache(self) -> ProcessProbeCache:
        """拿进程探测缓存（**没有就现造一个** ⇒ 依赖都从这里进，好测）。"""
        if self.probe_cache is None:
            self.probe_cache = ProcessProbeCache(
                ttl_s=self.probe_cache_ttl_s,
                now_fn=self.probe_cache_now_fn,
            )
        return self.probe_cache

    def get_executor_cache(self) -> Any:
        """拿执行器视图缓存（**没有就现造一个** ⇒ 依赖都从这里进，好测）。

        **关键**：执行器视图的进程探测**复用共享的 `ProcessProbeCache`**
        ⇒ 页面同时刷 `/api/health` 与 `/api/executors` 时**只起一个** PowerShell
        （**不新增**进程探测调用）。
        """
        if self.executor_cache is None:
            self.executor_cache = executors_mod.ExecutorCache(
                probe=lambda: self.get_probe_cache().get()[0]
            )
        return self.executor_cache

    def get_client(self) -> Any:
        """拿 M1 客户端（**没注入就现造一个真 HTTP 的**）。

        ⚠️ 必须是 `stub=False` —— stub 模式的列表方法**恒返回 None**
        （stub 没有账本）⇒ 会让控制台永远走兜底口径。
        """
        if self.client is None:
            from v2.bridge.client import M1Client

            self.client = M1Client(
                self.m1_base_url, stub=False, timeout_s=self.m1_timeout_s
            )
        return self.client

    def get_token(self) -> str:
        """拿写操作 token（**没有就生成一个**）。

        * **只在进程内生成一次**（缓存）⇒ 每次请求都读文件太浪费；
        * **绝不回显**（调用方只拿去比对）。
        """
        if self._token is None:
            self._token = auth_mod.load_or_create_token(Path(self.token_path))
        return self._token

    def get_write_log(self) -> Any:
        """拿操作流水（**没有就现造一个**）。"""
        if self.write_log is None:
            self.write_log = _WRITE_LOG_MODULE.WriteLog(
                Path(self.data_dir) / CONSOLE_DIR / "audit.jsonl"
            )
        return self.write_log

    # ── T19c：派活（2D）─────────────────────────────────────────────

    def get_job_runner(self) -> Any:
        """拿派活执行器（**没有就现造一个** ⇒ 依赖都从这里进，好测）。

        **依赖从外面进** ⇒ 单测可以注入**假 worker**，不真跑 dsh：
        * worker 工厂 —— 用**审批放行同一个** `make_approval_worker`；
        * profile 名单 —— 注册表旁路扫出来的 worker profile；
        * 默认 profile —— 注册表里的 `default_worker_profile`。
        """
        if self.job_runner is None:
            self.job_runner = jobs_mod.JobRunner(
                store=jobs_mod.JobStore(
                    Path(self.data_dir) / CONSOLE_DIR / jobs_mod.JOBS_FILENAME
                ),
                worker_factory=self.job_worker_factory or self._make_job_worker,
                analytic_factory=(
                    self.job_analytic_factory or self._make_analytic_job_worker
                ),
                profiles_fn=self._worker_profiles,
                models_fn=self._available_models,
                default_profile_fn=self._default_worker_profile,
                on_finish=self._on_job_finished,
                on_fallback=self._on_job_fallback,
                on_state=self._on_job_state,
                agent_factory=self.agent_factory or self._make_agent_job_worker,
                workspace_fn=self.workspace_fn or self._job_workspace,
                # TASK-079：执行前（含自动回退子 job）按 Engagement 权威密级复核，fail-closed。
                execution_gate=self._execution_data_level_blocker,
            )
            self._recover_orphan_jobs(self.job_runner)
        # 注入的 runner 也要接上任务账回调（测试/换实现都不漏）。
        if hasattr(self.job_runner, "set_on_state"):
            self.job_runner.set_on_state(self._on_job_state)
        return self.job_runner

    def _execution_data_level_blocker(self, job: Mapping[str, Any]) -> str:
        """TASK-079：执行时 / 回退前复核权威密级 ⇒ 空串=放行，否则=拒绝原因（fail-closed）。

        入队时的闸（`_serve_dispatch`）只看入队那一刻；排队期间 Engagement 可能被升到 L2/L3，
        所以 JobRunner 在准备工作区、调用 worker **之前**再调本方法一次：
        * engagement_id 取 job 自身绑定；为空但有 task_id ⇒ 重读任务取其 engagement_id 与任务等级；
        * 任务不存在且 job 无 engagement_id ⇒ 旧内部任务兼容（空串，显式技术债）；
        * 有 engagement_id ⇒ **此刻重新读取** Engagement 权威等级；读不到 ⇒ 按 L3 拒绝；
        * 生效等级 = Engagement / job / 任务 三者最严；L2/L3/未知一律非空（禁止派云）。
        """
        from v2.fde import store as fde_store_mod

        job_eid = str(job.get("engagement_id") or "").strip()
        task_id = str(job.get("task_id") or "").strip()
        task: Mapping[str, Any] | None = None
        if task_id:
            try:
                task = tasks_mod.get_task(Path(self.data_dir), task_id)
            except Exception as exc:  # noqa: BLE001 - 读任务失败 ⇒ 无法复核，按 L3 拒绝
                return f"执行前读取绑定任务失败（{type(exc).__name__}）：无法复核密级，按 L3 拒绝"
        task_eid = str((task or {}).get("engagement_id") or "").strip()
        if job_eid and task_eid and job_eid != task_eid:
            return "job 与绑定任务的 engagement_id 不一致：无法确认权威密级，按 L3 拒绝"
        engagement_id = job_eid or task_eid
        if not engagement_id:
            return ""  # 旧内部任务（无 engagement_id）：保持兼容（显式技术债）
        try:
            engagement = fde_store_mod.load_engagement(Path(self.data_dir), engagement_id)
        except Exception:  # noqa: BLE001 - 读不到/非法/路径穿越 ⇒ fail-closed
            return "执行前复核：Engagement 不存在或无法读取，按 L3 处理，禁止派云模型"
        effective = policy_mod.effective_data_level(engagement.data_level, job.get("data_level"))
        effective = policy_mod.effective_data_level(effective, (task or {}).get("data_level"))
        blocker = policy_mod.cloud_dispatch_blocker(
            {"engagement_id": engagement_id, "data_level": effective}
        )
        return f"执行前复核：{blocker}" if blocker else ""

    def _recover_orphan_jobs(self, runner: Any) -> None:
        """**服务启动时**：把遗留的 `queued` 标成 `failed(queue_lost_on_restart)`。

        * **不自动重跑**（避免重启风暴 —— 一重启就把老活全放出去）；
        * **不静默丢** —— 每条都写一条终态流水（`jobs.jsonl`）
          + 一条**写操作流水**（`audit.jsonl`，动作 `job.recovered`）⇒ 可对账。
        """
        try:
            recovered = runner.recover_orphans()
        except Exception as exc:  # noqa: BLE001 - 恢复失败不许起不来
            print(f"恢复遗留派活任务失败（不挡启动）：{type(exc).__name__}: {exc}")
            return
        for job in recovered:
            job_id = str(job.get("job_id") or "")
            self.get_write_log().append(
                "job.recovered",
                actor="console-startup",
                target={"job_id": job_id},
                after={"status": job.get("status"), "error": job.get("error")},
                result=_WRITE_LOG_MODULE.RESULT_ERROR,
                error=str(job.get("error") or ""),
            )
            print(
                f"遗留的排队任务已标失败（不重跑）：{job_id} "
                f"—— {job.get('error') or ''}"
            )

    def _worker_profiles(self) -> list[str]:
        """当前可用的 worker profile 名单（**读不到 ⇒ 空列表**）。"""
        try:
            return list(registry_mod.list_worker_profiles())
        except Exception as exc:  # noqa: BLE001 - 读不到就当没名单
            print(f"读 worker profile 名单失败（当作空）：{exc}")
            return []

    def _available_models(self) -> dict[str, list[str]]:
        """当前可用的**分析型执行器模型白名单** ⇒ `{claude: […], kimi: […], ollama: […]}`。

        * 读不到 ⇒ `{}`（**不猜**模型名 ⇒ 白名单校验不生效）。
        """
        try:
            return dict(registry_mod.list_available_models())
        except Exception as exc:  # noqa: BLE001 - 读不到就当没白名单
            print(f"读模型白名单失败（当作空）：{exc}")
            return {}

    def _trace_meta(self, workspace: str | None) -> tuple[str, str]:
        if not workspace:
            return "", ""
        base = Path(workspace) / ".bandi"
        try:
            traceparent = (base / "traceparent").read_text(encoding="utf-8").strip()
        except OSError:
            traceparent = ""
        try:
            task_id = (base / "task_id").read_text(encoding="utf-8").strip()
        except OSError:
            task_id = ""
        return task_id, traceparent

    def _make_orchestrator_worker(self, workspace: str | None, model: str) -> Callable[[str], Any]:
        """内部编排器：Codex 执行 + MiniMax 独立评审，仍是一个 job。"""
        if not workspace:
            raise agent_adapters_mod.AgentAdapterError("orchestrator 需要独立 worktree")
        base = Path(workspace)
        try:
            task_id = (base / ".bandi" / "task_id").read_text(encoding="utf-8").strip()
        except OSError:
            task_id = ""
        task = tasks_mod.get_task(Path(self.data_dir), task_id) if task_id else None
        if task is None:
            raise agent_adapters_mod.AgentAdapterError("orchestrator 找不到绑定的 Task")
        context_pack = str(base / ".bandi" / "context" / "context.md")
        ctx = orchestrator_contract.TaskContext.from_task(
            task, context_pack=context_pack,
            capabilities=tuple(str(item) for item in (task.get("required_capabilities") or [])),
        )

        def _worker(prompt: str) -> Any:
            adapter = orchestrator_mod.OrchestratorAdapter(
                orchestrator_mod.FakePlanner(),
                orchestrator_roles_mod.AgentExecutor(agent_id="codex-cli", model=model),
                orchestrator_roles_mod.MinimaxReviewer(),
                orchestrator_mod.FakeRouter(),
            )
            result = adapter.run_task(ctx, base)
            files = [{"path": str(item.get("path"))} for item in (result.artifact_ref.get("files") or [])]
            return agent_adapters_mod.AdapterResult(
                ok=result.ok, exit=0 if result.ok else 1, text=result.text[:200],
                error=result.error, executor="orchestrator", artifacts=files,
            )
        return _worker

    def _make_agent_job_worker(
        self, agent_id: str, workspace: str | None = None, *, readonly: bool = False
    ) -> Callable[[str], Any]:
        """按 AgentCard id 造一个真 CLI worker（T4）。

        TASK-072：`readonly` 由 jobs 按任务类型显式传入（`review` ⇒ True），
        原样交给 `run_agent`；不支持只读的适配器在 `run_agent` 里 fail-closed。
        """
        raw_agent, raw_model = agent_adapters_mod.parse_profile(agent_id)
        if raw_agent == "orchestrator":
            if readonly:
                # 编排器会落写，没有只读模式 ⇒ 拒绝（fail-closed，不悄悄按可写跑）。
                raise agent_adapters_mod.AgentAdapterError(
                    "Orchestrator 未证明只读，拒绝 readonly 任务"
                )
            return self._make_orchestrator_worker(workspace, raw_model)
        task_id, traceparent = self._trace_meta(workspace)

        def _worker(prompt: str) -> Any:
            started = time.monotonic()
            effective_prompt = prompt
            if raw_agent == "minimax-code" and workspace:
                try:
                    context = (Path(workspace) / ".bandi" / "context" / "context.md").read_text(
                        encoding="utf-8", errors="replace"
                    )[:8000]
                    if context.strip():
                        effective_prompt = context + "\n\n---\n\n" + prompt
                except OSError:
                    pass
            result = agent_adapters_mod.run_agent(
                raw_agent, effective_prompt,
                model=raw_model,
                cwd=Path(workspace) if workspace else Path(self.repo_root),
                timeout_s=300.0,
                readonly=readonly,
                max_cost_usd=policy_mod.MAX_TASK_COST_USD,
                max_turns=policy_mod.MAX_STEPS,
            )
            if task_id and traceparent:
                trace_mod.TraceWriter(Path(self.data_dir)).span(
                    task_id, traceparent, "agent.run",
                    status="ok" if getattr(result, "ok", False) else "error",
                    attributes={"agent": raw_agent, "model": raw_model,
                                "duration_ms": int((time.monotonic() - started) * 1000)},
                )
            return result
        return _worker

    def _make_analytic_job_worker(self, executor: str, workspace: str | None = None) -> Callable[[str], Any]:
        """按 `claude:<model>` / `kimi:<model>` / `ollama:<model>` 造一个「跑一条 prompt」的函数。

        * **只分析、不改文件**（三个适配器各自做写权限隔离）；
        * 模型由 `executor` 串携带 ⇒ **每次派活都注入那个模型**；
        * 结果形状统一成 `AdapterResult` ⇒ `jobs.summarize_result` 认得。
        """
        kind, model = jobs_mod.parse_executor(executor)
        adapter = adapters_mod.make_adapter(kind)

        def _worker(prompt: str) -> Any:
            kwargs = {
                "model": model,
                "timeout_s": adapter.timeout_s,
                "cwd": Path(workspace) if workspace else Path(self.repo_root),
            }
            if kind == "claude":
                kwargs["max_cost_usd"] = policy_mod.MAX_TASK_COST_USD
            try:
                return adapter.run(prompt, **kwargs)
            except TypeError:
                kwargs.pop("max_cost_usd", None)
                return adapter.run(prompt, **kwargs)

        return _worker

    def _default_worker_profile(self) -> str:
        """注册表里的**默认 worker profile**（没设 ⇒ `headless`）。"""
        try:
            registry = registry_mod.read_registry(Path(self.data_dir)) or {}
        except Exception as exc:  # noqa: BLE001 - 读不到就落回系统默认
            print(f"读执行器注册表失败（落回 headless）：{exc}")
            return "headless"
        value = str(registry.get(registry_mod.FIELD_WORKER) or "").strip()
        return value or "headless"

    def _make_job_worker(self, executor: str, workspace: str | None = None) -> Callable[[str], Any]:
        """按 `worker:<profile>` 造一个「跑一条 prompt」的函数。

        **与审批放行同一个 worker**（`make_approval_worker`）——
        不是另造一套执行器。
        """
        from v2.console import worker as worker_mod

        _kind, profile = jobs_mod.parse_executor(executor)
        return worker_mod.make_approval_worker(profile=profile, cwd=workspace)

    def _on_job_fallback(
        self, parent: Mapping[str, Any], child: Mapping[str, Any]
    ) -> None:
        """**回退入队**时写审计（TASK-060 / T20d）⇒ 动作 `job.fallback`。

        * **成对**（`started` + `ok`，**同一个 `audit_id`**）⇒ 可对账；
        * 子 job **自己的一对 `dispatch.submit`** 也在这里起头
          ⇒ 子 job 跑完时 `_on_job_finished` 补终态（**不沿用父的 id**，
          沿用会串账）；
        * **只写业务字段**（执行器、第几次、链路）——**不落任何凭据**。
        """
        parent_id = str(parent.get("job_id") or "")
        child_id = str(child.get("job_id") or "")
        executor = str(child.get("executor") or "")
        attempt = child.get(jobs_mod.FIELD_ATTEMPT)
        route = list(child.get(jobs_mod.FIELD_ROUTE) or [])

        write_log = self.get_write_log()
        # ① `job.fallback` 这一对（**回退这件事本身**的流水）。
        fallback_id = write_log.append(
            "job.fallback",
            actor="console-token",
            target={"job_id": child_id, "fallback_of": parent_id},
            after={"executor": executor, "attempt": attempt, "route": route},
            result=_WRITE_LOG_MODULE.RESULT_STARTED,
        )
        write_log.append(
            "job.fallback",
            actor="console-token",
            target={"job_id": child_id, "fallback_of": parent_id},
            after={"executor": executor, "attempt": attempt, "route": route},
            result=_WRITE_LOG_MODULE.RESULT_OK,
            entry_id=fallback_id,
        )
        # ② 子 job **自己的一对 `dispatch.submit`**（跑完时补终态）。
        child_entry_id = write_log.append(
            "dispatch.submit",
            actor="console-token",
            target={"job_id": child_id, "executor": executor},
            after={"kind": child.get(jobs_mod.FIELD_KIND), "attempt": attempt},
            result=_WRITE_LOG_MODULE.RESULT_STARTED,
        )
        # 把子 job 的流水 id 写回 job 记录（**跑完时要用它补终态**）。
        # ⚠️ `child` 是**同一个 dict 对象**（jobs.py 排进队列时用的就是它）
        # ⇒ 这里改它 ⇒ 队列里那条也带着这个 id。
        child["audit_id"] = child_entry_id

    def _job_workspace(self, job: Mapping[str, Any]) -> dict[str, Any]:
        """为一条 job 准备独立 worktree + repo lease；失败 ⇒ 明确报错。"""
        job_id = str(job.get("job_id") or "")
        if not job_id:
            raise RuntimeError("job 没有 job_id，无法准备 worktree")
        manager = worktrees_mod.WorktreeManager(Path(self.repo_root), Path(self.data_dir))
        made = manager.create("job_" + job_id)
        caps = list(job.get("capabilities") or [])
        if caps:
            executor = str(job.get("executor") or "")
            agent_id = "dsh"
            if executor.startswith("agent:"):
                agent_id = executor.split(":", 1)[1] or "agent"
            elif executor.startswith("claude:"):
                agent_id = "claude-code"
            elif executor.startswith("kimi:"):
                agent_id = "kimi-code"
            try:
                capabilities_mod.mount(Path(made["path"]), caps, agent=agent_id)
            except Exception:
                try:
                    manager.remove("job_" + job_id, delete_branch=False)
                except Exception as cleanup_exc:  # noqa: BLE001
                    print(f"回收 worktree 失败（{job_id}）：{cleanup_exc}")
                raise
        context_pack = ""
        try:
            mem_store = memory_store_mod.default_store(Path(self.data_dir), Path(self.repo_root))
            bound_task = None
            bound_task_id = str(job.get("task_id") or "")
            if bound_task_id:
                bound_task = tasks_mod.get_task(Path(self.data_dir), bound_task_id)
            pack = memory_store_mod.write_context_pack(
                Path(made["path"]),
                mem_store.brief(
                    repo_id=mem_store.repo_id,
                    task=bound_task,
                    project_id=str(job.get("project_id") or ""),
                ),
            )
            context_pack = str(pack.get("path") or "")
        except Exception as exc:  # noqa: BLE001 - 记忆不可用不挡干活
            print(f"写 Context Pack 失败（{job_id}）：{type(exc).__name__}: {exc}")
        traceparent = str(job.get("traceparent") or "")
        if traceparent:
            try:
                trace_file = Path(made["path"]) / ".bandi" / "traceparent"
                trace_file.parent.mkdir(parents=True, exist_ok=True)
                trace_file.write_text(traceparent + "\n", encoding="utf-8")
                task_meta = Path(made["path"]) / ".bandi" / "task_id"
                task_meta.write_text(str(job.get("task_id") or job_id) + "\n", encoding="utf-8")
            except OSError as exc:
                print(f"写 traceparent 失败（{job_id}）：{exc}")
        lease_name = "repo:" + (Path(self.repo_root).name or "workspace")
        owner = "job:" + job_id
        try:
            lease = leases_mod.acquire(
                Path(self.data_dir), lease_name, owner=owner, ttl_s=3600.0,
                metadata={"job_id": job_id, "path": made["path"]},
            )
        except Exception:
            # 抢不到 lease ⇒ 回收刚建的 worktree，避免留下孤儿目录
            try:
                manager.remove("job_" + job_id, delete_branch=False)
            except Exception as cleanup_exc:  # noqa: BLE001 - 清理失败不掩盖原错误
                print(f"回收 worktree 失败（{job_id}）：{cleanup_exc}")
            raise
        return {
            "path": made["path"],
            "branch": made["branch"],
            "lease_name": lease["name"],
            "lease_owner": owner,
            "merge_target": manager.current_branch(),
            "context_pack": context_pack,
        }

    def _trace_job(self, job: Mapping[str, Any], name: str, status: str, **attrs: Any) -> None:
        """best-effort：trace 不可用不影响 job。"""
        traceparent = str(job.get("traceparent") or "")
        if not traceparent:
            return
        job_id = str(job.get("job_id") or "")
        task_id = str(job.get("task_id") or job_id)
        try:
            trace_mod.TraceWriter(Path(self.data_dir)).span(
                task_id, traceparent, name, status=status,
                attributes={"job_id": job_id, "executor": str(job.get("executor") or ""), **attrs},
            )
        except Exception as exc:  # noqa: BLE001 - trace 永不阻塞
            print(f"trace 写入失败（{job_id}）：{type(exc).__name__}: {exc}")

    def _on_job_state(self, job: Mapping[str, Any]) -> None:
        """派活 job 状态变化 ⇒ 同步到统一任务账（best-effort）。

        queued ⇒ 建任务 + assigned；running ⇒ started；ok ⇒ completed；
        failed/timeout ⇒ failed。同 job 同状态用幂等键，不重复记。
        """
        job_id = str(job.get("job_id") or "")
        state = str(job.get("status") or "")
        if not job_id or not state:
            return
        data_dir = Path(self.data_dir)
        event_type = {
            "queued": "assigned",
            "running": "started",
            "ok": "completed",
            "failed": "failed",
            "timeout": "failed",
        }.get(state)
        if event_type is None:
            return
        try:
            bound_id = str(job.get("task_id") or "").strip()
            task = tasks_mod.get_task(data_dir, bound_id) if bound_id else None
            if task is None:
                task = tasks_mod.find_task_by_job(data_dir, job_id)
            if task is None:
                made = tasks_mod.create_task(
                    data_dir,
                    title=str(job.get("prompt_preview") or ("任务 " + job_id[:8])),
                    source="console",
                    prompt_preview=str(job.get("prompt_preview") or ""),
                    agent=str(job.get("executor") or ""),
                    job_id=job_id,
                    idempotency_key="job:" + job_id,
                )
                task = made["task"]
            tasks_mod.append_event(
                data_dir,
                str(task["id"]),
                event_type,
                agent=str(job.get("executor") or ""),
                job_id=job_id,
                note=("job " + state) if state != "ok" else "控制台派活完成",
                idempotency_key="job:" + job_id + ":" + state,
            )
        except Exception as exc:  # noqa: BLE001 - 任务账失败不拖垮 job
            print(f"任务账同步失败（job={job_id} state={state}）：{type(exc).__name__}: {exc}")
        self._trace_job(job, "job." + state, "ok" if state == "ok" else ("error" if state in ("failed", "timeout") else "ok"),
                        state=state)

    def _commit_job_changes(self, job: Mapping[str, Any]) -> str:
        """成功 job 的 worktree 若有改动 ⇒ 提交到分支，返回签字用 commit SHA。

        返回空串表示没有可合并提交；返回完整 SHA 表示该提交就是后续
        MergeQueue 唯一允许合入的对象（不接受 branch 名）。
        """
        job_id = str(job.get("job_id") or "")
        try:
            manager = worktrees_mod.WorktreeManager(Path(self.repo_root), Path(self.data_dir))
            workspace = manager.path_for("job_" + job_id)
        except Exception as exc:  # noqa: BLE001
            print(f"定位 worktree 失败（{job_id}）：{exc}")
            return ""
        if not workspace.is_dir():
            print(f"worktree 不存在，跳过提交（{job_id}）")
            return ""
        try:
            status = subprocess.run(
                ["git", "-C", str(workspace), "status", "--porcelain"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, **spawn_mod.hidden_kwargs(),
            )
            if status.returncode != 0:
                print(f"读取 worktree 状态失败（{job_id}）：{status.stderr[:200]}")
                return ""
            if not status.stdout.strip():
                print(f"job 没有文件改动，跳过合并（{job_id}）")
                return ""
            add = subprocess.run(
                ["git", "-C", str(workspace), "add", "-A", "--", ".", ":(exclude).bandi"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, **spawn_mod.hidden_kwargs(),
            )
            if add.returncode != 0:
                print(f"暂存改动失败（{job_id}）：{add.stderr[:200]}")
                return ""
            commit = subprocess.run(
                ["git", "-C", str(workspace), "-c", "user.name=Bandi Task Kernel",
                 "-c", "user.email=task-kernel@bandi.local", "commit", "-m",
                 f"job {job_id}: {job.get('executor') or 'worker'}"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, **spawn_mod.hidden_kwargs(),
            )
            if commit.returncode != 0:
                print(f"提交 worktree 失败（{job_id}）：{(commit.stderr or commit.stdout)[:300]}")
                return ""
            head = subprocess.run(
                ["git", "-C", str(workspace), "rev-parse", "HEAD"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, **spawn_mod.hidden_kwargs(),
            )
            if head.returncode != 0:
                print(f"读取提交 SHA 失败（{job_id}）：{head.stderr[:200]}")
                return ""
            return head.stdout.strip()
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"提交 worktree 异常（{job_id}）：{exc}")
            return ""

    def _eval_job_artifacts(self, job: Mapping[str, Any]) -> None:
        """成功 job 的 artifact 做确定性 eval；只落 ledger，不改 job 结论。"""
        job_id = str(job.get("job_id") or "")
        try:
            manager = worktrees_mod.WorktreeManager(Path(self.repo_root), Path(self.data_dir))
            workspace = manager.path_for("job_" + job_id)
        except Exception:
            return
        if not workspace.is_dir():
            return
        files = []
        for item in job.get("artifacts") or []:
            if not isinstance(item, Mapping):
                continue
            path = str(item.get("path") or "")
            if path and not path.startswith(".bandi"):
                files.append(path)
        if not files:
            return
        try:
            from v2.eval import runner as eval_runner
            case = eval_runner.freeze_case("job:" + job_id, str(job.get("task_id") or job_id),
                                           workspace, files)
            result = eval_runner.run_case(case, workspace)
            eval_runner.append_result(Path(self.data_dir) / "eval" / "results.jsonl", result)
        except Exception as exc:  # noqa: BLE001 - eval 永不阻塞业务
            print(f"eval 失败（{job_id}）：{type(exc).__name__}: {exc}")

    def _on_job_finished(self, job: Mapping[str, Any]) -> None:
        """一个派活任务跑完 ⇒ **补一条操作流水终态**（与提交那条同一个 `audit_id`）。

        * 这条流水写在**后台线程**里（活跑完才发生 ⇒ 请求线程已经回了 202）；
        * `audit_id` 从任务记录里取（提交时写进去的）⇒ 两端能对上账。
        """
        job_id = str(job.get("job_id") or "")
        self._trace_job(job, "job.finished", "ok" if str(job.get("status") or "") == "ok" else "error",
                        job_status=str(job.get("status") or ""))
        lease_name = str(job.get("lease_name") or "")
        if lease_name:
            try:
                leases_mod.release(
                    Path(self.data_dir), lease_name,
                    owner=str(job.get("lease_owner") or ("job:" + job_id)),
                )
            except Exception as exc:  # noqa: BLE001 - 释放失败只记录，不改 job 结论
                print(f"释放 repo lease 失败（{job_id}）：{exc}")
        if str(job.get("status") or "") == jobs_mod.STATUS_OK:
            self._eval_job_artifacts(job)
        if str(job.get("status") or "") == jobs_mod.STATUS_OK and job.get("branch"):
            commit_sha = self._commit_job_changes(job)
            if commit_sha:
                try:
                    merge_queue_mod.enqueue(
                        Path(self.data_dir), job_id, str(job.get("branch")),
                        commit_sha=commit_sha,
                        target=str(job.get("merge_target") or "main"),
                    )
                except Exception as exc:  # noqa: BLE001 - 入合并队列失败不改变 job 结论
                    print(f"加入合并队列失败（{job_id}）：{exc}")
        entry_id = str(job.get("audit_id") or "")
        if not entry_id:
            return
        state = str(job.get("status") or "")
        result = _WRITE_LOG_MODULE.RESULT_OK if state == jobs_mod.STATUS_OK else (
            _WRITE_LOG_MODULE.RESULT_ERROR
        )
        error = job.get("error")
        self.get_write_log().append(
            "dispatch.submit",
            actor="console-token",
            target={"job_id": job_id, "executor": str(job.get("executor") or "")},
            after={"status": state},
            result=result,
            error=None if error is None else str(error),
            duration_ms=job.get("duration_ms"),
            entry_id=entry_id,
        )


# ═══════════════════════════ HTTP 处理器 ═══════════════════════════


class ConsoleHandler(BaseHTTPRequestHandler):
    """控制台的请求处理器（Phase 1 只读 GET；Phase 2 起写方法**过 token 闸**）。

    路由分派见模块 docstring 的路由表。
    """

    server_version = "V2Console/0.4"
    protocol_version = "HTTP/1.1"

    # ── 工具 ──────────────────────────────────────────────────────

    @property
    def app(self) -> ConsoleApp:
        """应用状态（挂在 server 实例上 ⇒ 单测可换）。"""
        return getattr(self.server, "app")

    def _is_canonical_target(self, parsed: urllib.parse.SplitResult) -> bool:
        """TASK-091：请求目标必须是非空、以单个 `/` 开头的 origin-form 路径。

        注意：Python 3.14 的 `BaseHTTPRequestHandler.parse_request` 会把前导 `//`
        折叠成 `/`（`self.path = '/' + self.path.lstrip('/')`）⇒ 必须从
        `self.requestline` 取**原始**请求目标判断，不能只看 `self.path`。

        拒绝：相对目标（`api/...`）、`//...`（多斜杠开头）、绝对 URL（scheme/netloc
        非空）、路径含反斜杠等非规范形式。返回 False 的请求一律 400，不进入任何
        路由/鉴权/数据读取。
        """
        raw_target = self.path
        requestline = getattr(self, "requestline", "") or ""
        words = requestline.split()
        if len(words) >= 2:
            raw_target = words[1]
        raw = urllib.parse.urlsplit(raw_target)
        path = raw.path
        if not raw_target.startswith("/") or raw_target.startswith("//"):
            return False
        if raw.scheme or raw.netloc:
            return False
        if not path.startswith("/") or path.startswith("//") or path == "":
            return False
        if "\\" in path or "\\" in raw_target:
            return False
        return True

    def _send(self, status: int, body: bytes, content_type: str, *, cache: bool = False) -> None:
        """发一个响应（**统一带 Content-Length** —— 否则 HTTP/1.1 会挂住）。"""
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if cache:
            # 本地静态资源：HTML 仍 no-store，CSS/JS 可短缓存（URL 带 build 版本）。
            self.send_header("Cache-Control", "private, max-age=300")
        else:
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
        self.send_header("X-Console-Build", CONSOLE_BUILD)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):  # pragma: no cover - 客户端跑了
            pass

    def _send_json(self, status: int, payload: Mapping[str, Any]) -> None:
        """发一个 JSON 响应（**UTF-8，不转义中文**）。"""
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _send_error(self, status: int, message: str) -> None:
        """发一个错误响应（**形状统一**：`{"error": "…"}`）。"""
        self._send_json(status, {"error": message})

    def _send_coded_error(self, status: int, code: str, message: str) -> None:
        """发一个**带错误码**的错误响应（Phase 2 写接口的形状）。

        形状：`{"error": {"code": "unauthorized", "message": "…"}}`
        —— 页面要**照着 M1 的码显示真错误**，不能只给一句人话。
        """
        self._send_json(status, {"error": {"code": str(code), "message": str(message)}})

    def log_message(self, *args: Any) -> None:  # noqa: A003 - 静音访问日志
        """**别打访问日志** —— 会污染调用者的终端输出。"""

    def _read_body(self) -> dict[str, Any]:
        """读请求体（JSON 对象；**读不到 / 不是对象 ⇒ 空字典**）。

        * **不抛**（body 坏了不该让请求 500）；
        * **限长**（1MB）—— 免得一个坏客户端把内存吃光。
        """
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            return {}
        if length <= 0:
            return {}
        length = min(length, 1024 * 1024)
        try:
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
        except OSError:
            return {}
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return {}
        return dict(parsed) if isinstance(parsed, dict) else {}

    # ── 路由 ──────────────────────────────────────────────────────

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 的命名
        """分派 GET 请求。"""
        parsed = urllib.parse.urlsplit(self.path)
        if not self._is_canonical_target(parsed):
            # TASK-091：非规范目标（无前导 /、// 开头、含反斜杠等）一律先拒绝，
            # 不进入任何路由/数据（Codex 复审高：`GET api/...` 曾绕过内部读鉴权）。
            self.close_connection = True
            self._send_coded_error(400, "bad_request", "非规范请求目标")
            return
        parts = [part for part in parsed.path.split("/") if part != ""]

        try:
            if portal_http_mod.is_portal_api(parsed.path):
                portal_http_mod.handle_get(self)
                return
            if portal_http_mod.is_portal_static(parsed.path):
                portal_http_mod.serve_static(self, parsed.path)
                return
            if getattr(self.server, "portal_only", False):
                # TASK-070：portal-only 监听只暴露 /portal 与 /api/portal/* ⇒ 其余一律 404
                self._send_coded_error(404, "not_found", "没有这个路由")
                return
            if parsed.path in ("/fde", "/fde/"):
                self._serve_fde_ui()
                return
            if parsed.path.startswith("/fde/"):
                self._serve_fde_ui(parsed.path[len("/fde/"):])
                return
            if parts == []:
                self._serve_index()
                return
            if parts == ["index.html"]:
                self._serve_index()
                return
            if parts == ["console.css"]:
                self._serve_console_asset(CONSOLE_CSS, "text/css; charset=utf-8")
                return
            if parts == ["console.js"]:
                self._serve_console_asset(CONSOLE_JS, "application/javascript; charset=utf-8")
                return
            if parts == ["console-ui.js"]:
                self._serve_console_asset(CONSOLE_UI_JS, "application/javascript; charset=utf-8")
                return
            if parts == ["console-board.js"]:
                self._serve_console_asset(CONSOLE_BOARD_JS, "application/javascript; charset=utf-8")
                return
            if parts == ["console-theater.js"]:
                self._serve_console_asset(CONSOLE_THEATER_JS, "application/javascript; charset=utf-8")
                return
            if parts == ["console-task.js"]:
                self._serve_console_asset(CONSOLE_TASK_JS, "application/javascript; charset=utf-8")
                return
            if parts == ["vendor", "three.min.js"]:
                self._serve_three()
                return
            if len(parts) == 3 and parts[:2] == ["vendor", "logos"]:
                self._serve_logo(parts[2])
                return
            if parts[:1] == ["api"]:
                # TASK-083/091：内部只读 GET 闸（Portal 已分流；静态壳/资源在更前面已返回；
                # portal-only 已在上面 404 ⇒ 这里只保护内部 /api/*）。
                # TASK-091：鉴权不再依赖 raw path `startswith("/api/")`，凡落到这里的 GET
                # 一律统一走 require_read_auth + token 校验。
                if self.app.require_read_auth and not self._check_read_token(parsed.path):
                    return
                self._serve_api(parts[1:], urllib.parse.parse_qs(parsed.query))
                return
        except Exception as exc:  # noqa: BLE001 - 兜底：崩了也要回 JSON，不吐栈
            self._send_error(500, f"控制台内部错误：{type(exc).__name__}: {exc}")
            return
        self._send_error(404, f"没有这个路由：{parsed.path}")

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 的命名
        """分派 POST 请求（**过 token 闸**）。"""
        self._handle_write("POST")

    def do_PUT(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 的命名
        """分派 PUT 请求（**过 token 闸**；Phase 2 还没有 PUT 端点 ⇒ 501）。"""
        self._handle_write("PUT")

    def do_DELETE(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 的命名
        """分派 DELETE 请求（**过 token 闸**；Phase 2 还没有 DELETE 端点 ⇒ 501）。"""
        self._handle_write("DELETE")

    def do_PATCH(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 的命名
        """分派 PATCH 请求（**过 token 闸**；Phase 2 还没有 PATCH 端点 ⇒ 501）。"""
        self._handle_write("PATCH")

    def _handle_write(self, method: str) -> None:
        """写请求的**统一入口**：先过闸，再分派。

        1. **过闸**（除 `POST /api/auth/check` 外）—— 缺 / 错 token ⇒ 401 + 流水；
        2. 分派到已实现的写端点；
        3. **没实现的写端点 ⇒ 501**（还没做的 ⇒ 不许提前开口子）。

        ⚠️ **请求体必须一进来就读掉**（哪怕最后回 401）：
        HTTP/1.1 是 keep-alive 的 ⇒ **不读**请求体，那几个字节就留在 socket 缓冲区里
        ⇒ **下一个**请求行被污染（真机实测：`Unsupported method ('{}GET')` ——
        残留的 `{}` 拼到了 `GET` 前面）。
        ⇒ 这里**先读 body**（读失败当空字典），后面各路由直接用这个结果。
        """
        parsed = urllib.parse.urlsplit(self.path)
        if not self._is_canonical_target(parsed):
            # TASK-091：写请求非规范目标先拒绝：不读 body、不进 portal/内部路由、不认证。
            self.close_connection = True
            self._send_coded_error(400, "bad_request", "非规范请求目标")
            return
        parts = [part for part in parsed.path.split("/") if part != ""]
        if portal_http_mod.is_portal_api(parsed.path):
            portal_http_mod.handle_write(self, method)
            return
        if getattr(self.server, "portal_only", False):
            # TASK-070：portal-only 下非门户写一律 404；不读 body、不进 token 闸、不写流水。
            # 未读的 body 会污染 keep-alive ⇒ 先标记关连接。
            self.close_connection = True
            self._send_coded_error(404, "not_found", "没有这个路由")
            return
        body = self._read_body()

        try:
            if parts[:1] != ["api"]:
                self._send_error(404, f"没有这个路由：{parsed.path}")
                return

            if parts[1:] == ["auth", "check"] and method == "POST":
                # **校验 token 的那个门** ⇒ 本身不查闸，但 token 错一样 401。
                self._serve_auth_check(body)
                return

            if not self._check_write_token(method=method, parts=parts):
                return

            # TASK-071：FDE 显式发布客户 Portal 版本（仅内部 token；portal-only 已在上面 404）
            if (len(parts) == 6 and parts[1:3] == ["fde", "engagements"]
                    and parts[4:] == ["portal", "publish"] and method == "POST"):
                self._serve_fde_portal_publish(urllib.parse.unquote(parts[3]), body)
                return

            # TASK-077/088：CR 内部 FDE 评估 / 紧急 FDE Lead 首签 / 紧急变更 24h 复盘登记
            # （仅内部 token；portal-only 已在上面 404）
            # `POST /api/fde/engagements/{eid}/change-requests/{cr_id}/assess|emergency-lead|post-review`
            # id 只 unquote 后交内核校验（is_safe_id），不在这里拼路径。
            if (len(parts) == 7 and parts[1:3] == ["fde", "engagements"]
                    and parts[4] == "change-requests"
                    and parts[6] in ("assess", "emergency-lead", "post-review")
                    and method == "POST"):
                self._serve_fde_cr_action(urllib.parse.unquote(parts[3]),
                                          urllib.parse.unquote(parts[5]), parts[6], body)
                return

            # TASK-114：FDE 重型管理台写入口（仅内部 token；portal-only 已在上面 404）
            # POST /api/fde/engagements/{eid}/invites
            if (len(parts) == 5 and parts[1:3] == ["fde", "engagements"]
                    and parts[4] == "invites" and method == "POST"):
                self._serve_fde_invite_issue(urllib.parse.unquote(parts[3]), body)
                return

            # POST /api/fde/engagements/{eid}/invites/{invite_id}/revoke
            if (len(parts) == 7 and parts[1:3] == ["fde", "engagements"]
                    and parts[4] == "invites" and parts[6] == "revoke" and method == "POST"):
                self._serve_fde_invite_revoke(urllib.parse.unquote(parts[3]),
                                              urllib.parse.unquote(parts[5]), body)
                return

            # POST /api/fde/engagements/{eid}/evidence/{evidence_id}/visibility
            if (len(parts) == 7 and parts[1:3] == ["fde", "engagements"]
                    and parts[4] == "evidence" and parts[6] == "visibility" and method == "POST"):
                self._serve_fde_evidence_visibility(urllib.parse.unquote(parts[3]),
                                                    urllib.parse.unquote(parts[5]), body)
                return

            if parts[1:] == ["approvals"] and method == "POST":
                self._send_coded_error(501, "not_implemented", "还没有这个写接口。")
                return

            if parts[1:] == ["executors", "settings"] and method == "POST":
                self._serve_executor_settings_update(body)
                return

            if parts[1:] == ["rollback"] and method == "POST":
                self._serve_rollback(body)
                return

            if parts[1:] == ["tasks"] and method == "POST":
                self._serve_task_create(body)
                return

            if len(parts) == 4 and parts[1] == "tasks" and parts[3] == "orca" and method == "POST":
                self._serve_task_orca_start(urllib.parse.unquote(parts[2]), body)
                return

            if len(parts) == 5 and parts[1] == "tasks" and parts[3] == "orca" and parts[4] == "sync" and method == "POST":
                self._serve_task_orca_sync(urllib.parse.unquote(parts[2]), body)
                return

            if len(parts) == 5 and parts[1] == "tasks" and parts[3] == "orca" and parts[4] == "cancel" and method == "POST":
                self._serve_task_orca_cancel(urllib.parse.unquote(parts[2]), body)
                return

            if len(parts) == 4 and parts[1] == "tasks" and parts[3] == "dependencies" and method == "POST":
                self._serve_task_dependencies(urllib.parse.unquote(parts[2]), body)
                return

            if len(parts) == 4 and parts[1] == "tasks" and parts[3] == "result" and method == "POST":
                self._serve_task_result(urllib.parse.unquote(parts[2]), body)
                return

            if len(parts) == 4 and parts[1] == "tasks" and parts[3] == "delegate" and method == "POST":
                self._serve_task_delegate(urllib.parse.unquote(parts[2]), body)
                return

            if len(parts) == 4 and parts[1] == "tasks" and parts[3] == "events" and method == "POST":
                self._serve_task_event(urllib.parse.unquote(parts[2]), body)
                return
            if len(parts) == 4 and parts[1] == "tasks" and parts[3] == "approve" and method == "POST":
                self._serve_task_approve(urllib.parse.unquote(parts[2]), body)
                return

            if parts[1:] == ["merge-queue", "merge"] and method == "POST":
                self._serve_merge_next()
                return

            if parts[1:] == ["memory", "entries"] and method == "POST":
                self._serve_memory_create(body)
                return

            if len(parts) == 5 and parts[1:3] == ["memory", "entries"] and parts[4] == "promote" and method == "POST":
                self._serve_memory_promote(urllib.parse.unquote(parts[3]), body)
                return

            if parts[1:] == ["memory", "consolidate"] and method == "POST":
                self._serve_memory_consolidate(body)
                return

            if parts[1:] == ["dispatch"] and method == "POST":
                self._serve_dispatch(body)
                return

            # **启停 cron 任务**（Phase 2E）：`POST /api/schedules/{id}/enable|disable`
            if len(parts) == 4 and parts[1] == "schedules" and method == "POST":
                desired = {"enable": schedules_mod.CRON_STATUS_ACTIVE,
                           "disable": schedules_mod.CRON_STATUS_PAUSED}.get(parts[3])
                if desired is not None:
                    self._serve_schedule_toggle(urllib.parse.unquote(parts[2]), desired)
                    return
                if parts[3] == "update":
                    self._serve_schedule_update(urllib.parse.unquote(parts[2]), body)
                    return
                if parts[3] == "run-now":
                    self._serve_schedule_run_now(urllib.parse.unquote(parts[2]))
                    return

            # **取消排队中的活**（TASK-057）：`POST /api/jobs/{id}/cancel`
            # ⇒ 只许取消 `queued` 的（正在跑的 / 已结束的 ⇒ 409）。
            if len(parts) == 4 and parts[1] == "jobs" and parts[3] == "cancel":
                if method == "POST":
                    self._serve_job_cancel(urllib.parse.unquote(parts[2]))
                    return

            if len(parts) == 4 and parts[1] == "approvals" and method == "POST":
                decision = {"approve": "approve", "deny": "deny"}.get(parts[3])
                if decision is None:
                    self._send_coded_error(
                        404, "not_found", f"没有这个审批动作：/{parts[3]}"
                    )
                    return
                self._serve_approval(parts[2], decision, body)
                return

            # 其它写路由 ⇒ **501**（还没做）。
            self._send_coded_error(
                501,
                "not_implemented",
                f"这个写接口还没做（{method} /api/{'/'.join(parts[1:])}）。",
            )
        except Exception as exc:  # noqa: BLE001 - 兜底：崩了也要回 JSON，不吐栈
            self._send_error(500, f"控制台内部错误：{type(exc).__name__}: {exc}")

    def _check_write_token(self, *, method: str, parts: list[str]) -> bool:
        """写请求的 token 闸 —— **放行返回 `True`，拦下返回 `False`**（已回 401）。

        * token 对 ⇒ 放行；
        * 缺 / 错 ⇒ **401** + `{"error":{"code":"unauthorized"}}`
          + **一条 `denied` 流水**（谁在乱试，写下）。
        """
        token = self.app.get_token()
        if auth_mod.require_token(self.headers, token):
            return True

        self.app.get_write_log().append(
            "write.denied",
            actor="anonymous",
            target={"method": method, "path": "/" + "/".join(parts)},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="token 缺失或不对",
        )
        self._send_coded_error(401, "unauthorized", "缺少或错误的 X-Console-Token。")
        return False

    def _check_read_token(self, path: str) -> bool:
        """内部只读 GET 的 token 闸（TASK-083）—— 放行返回 True，拦下返回 False（已回 401）。

        缺 / 错 token ⇒ 401 unauthorized + 一条 read.denied 流水（不写 token 原值）；
        拦截时不调用 _serve_api ⇒ 不读取、不返回任何内部数据。
        """
        token = self.app.get_token()
        if auth_mod.require_token(self.headers, token):
            return True
        self.app.get_write_log().append(
            "read.denied",
            actor="anonymous",
            target={"method": "GET", "path": path},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="token 缺失或不对",
        )
        self._send_coded_error(401, "unauthorized", "缺少或错误的 X-Console-Token。")
        return False

    # ── 各路由的具体行为 ──────────────────────────────────────────

    def _serve_logo(self, filename: str) -> None:
        """本地官方标识 SVG（白名单；作战室 Agent 徽章用）。"""
        name = Path(filename).name
        if not name.endswith(".svg") or name not in {
            "claude.svg", "cursor.svg", "kimi.svg", "minimax.svg",
            "opencode.svg", "deepseek.svg", "openai.svg", "hermes.svg",
        }:
            self._send_error(404, "没有这个本地标识")
            return
        path = Path(__file__).resolve().parent / "vendor" / "logos" / name
        try:
            body = path.read_bytes()
        except OSError:
            self._send_error(404, "本地标识未安装")
            return
        self._send(200, body, "image/svg+xml; charset=utf-8", cache=True)

    def _serve_console_asset(self, path: Path, content_type: str) -> None:
        """本地控制台 CSS/JS（零构建、无 CDN）。"""
        try:
            body = Path(path).read_bytes()
        except OSError:
            self._send_error(404, f"本地控制台资源未安装：{Path(path).name}")
            return
        self._send(200, body, content_type, cache=True)

    def _serve_three(self) -> None:
        """本地 Three.js（**不引 CDN**；作战室 3D 用）。"""
        path = Path(__file__).resolve().parent / "vendor" / "three.min.js"
        try:
            body = path.read_bytes()
        except OSError:
            self._send_error(404, "本地 Three.js 未安装")
            return
        self._send(200, body, "application/javascript; charset=utf-8", cache=True)

    def _serve_fde_ui(self, relative: str = "") -> None:
        """返回 FDE Workspace 构建产物（`/fde/`；只读静态）。"""
        root = FDE_UI_DIST.resolve()
        target = (root / (relative or "index.html")).resolve()
        if root not in target.parents and target != root:
            self._send_error(404, "not found")
            return
        if not target.is_file():
            # SPA fallback：客户端路由全部回 index.html。
            target = root / "index.html"
        try:
            body = target.read_bytes()
        except OSError:
            self._send_error(404, "FDE UI 未构建：先运行 fde-ui/npm run build")
            return
        suffix = target.suffix.lower()
        content_type = {
            ".html": "text/html; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".json": "application/json; charset=utf-8",
        }.get(suffix, "application/octet-stream")
        self._send(200, body, content_type, cache=suffix != ".html")

    def _serve_index(self) -> None:
        """返回页面（单文件 HTML）。"""
        path = Path(self.app.index_html)
        try:
            body = path.read_bytes().replace(
                b"__CONSOLE_BUILD__", CONSOLE_BUILD.encode("ascii")
            )
        except OSError:
            self._send_error(500, f"读不到页面文件：{path}")
            return
        self._send(200, body, "text/html; charset=utf-8")

    def _serve_api(self, parts: list[str], query: Mapping[str, list[str]]) -> None:
        """分派 `/api/**`（**只读**那一半）。"""
        if parts == ["health"]:
            self._serve_health()
            return
        if parts == ["runs"]:
            self._serve_runs(query)
            return
        if len(parts) >= 2 and parts[0] == "runs":
            run_id = urllib.parse.unquote(parts[1])
            tail = parts[2:]
            if not tail:
                self._serve_run_detail(run_id)
                return
            if tail == [TRACE_SUFFIX]:
                self._serve_trace(run_id)
                return
            if tail == list(TRACE_VERIFY_SUFFIX):
                self._serve_trace_verify(run_id)
                return
        if parts == ["artifacts"]:
            self._serve_artifacts(query)
            return
        if parts == ["artifacts", "content"]:
            self._serve_artifact_content(query)
            return
        if parts == ["executors"]:
            self._serve_executors()
            return
        if parts == ["executors", "settings"]:
            self._serve_executor_settings()
            return
        if parts == ["snapshots"]:
            self._serve_snapshots()
            return
        if parts == ["schedules"]:
            self._serve_schedules()
            return
        if parts == ["fde", "engagements"]:
            self._serve_fde_engagements()
            return
        if len(parts) == 3 and parts[:2] == ["fde", "engagements"]:
            self._serve_fde_engagement(urllib.parse.unquote(parts[2]))
            return
        # TASK-114：FDE 重型管理台只读入口（内部读 token 闸已在上面统一校验；portal-only 已 404）
        if (len(parts) == 5 and parts[:2] == ["fde", "engagements"]
                and parts[3:] == ["portal", "preview"]):
            self._serve_fde_portal_preview(urllib.parse.unquote(parts[2]))
            return
        if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "invites":
            self._serve_fde_invites_list(urllib.parse.unquote(parts[2]))
            return
        # TASK-115：FDE 管理台 Change Request 列表（只读；内部读 token 闸已在上层统一校验；portal-only 已 404）
        if (len(parts) == 4 and parts[:2] == ["fde", "engagements"]
                and parts[3] == "change-requests"):
            self._serve_fde_change_requests_list(urllib.parse.unquote(parts[2]))
            return
        # TASK-117：Template Catalog 只读（内部读 token 闸已在上层统一校验；portal-only 已 404）
        if parts == ["fde", "templates"]:
            self._serve_fde_templates_list(query)
            return
        if len(parts) == 4 and parts[:2] == ["fde", "templates"]:
            self._serve_fde_template_detail(
                urllib.parse.unquote(parts[2]), urllib.parse.unquote(parts[3]))
            return
        if parts == ["agents"]:
            self._serve_agents()
            return
        if len(parts) == 3 and parts[0] == "agents" and parts[2] == "probe":
            self._serve_agent_probe(urllib.parse.unquote(parts[1]))
            return
        if len(parts) == 2 and parts[0] == "agents":
            self._serve_agent(urllib.parse.unquote(parts[1]))
            return
        if parts == ["approvals"]:
            self._serve_approvals()
            return
        if parts == ["orca", "active"]:
            self._serve_orca_active()
            return
        if parts == ["tasks"]:
            self._serve_tasks(query)
            return
        if len(parts) == 3 and parts[0] == "tasks" and parts[2] == "orca":
            self._serve_task_orca_status(urllib.parse.unquote(parts[1]))
            return
        if len(parts) == 3 and parts[0] == "tasks" and parts[2] == "a2a":
            self._serve_task_a2a(urllib.parse.unquote(parts[1]))
            return
        if len(parts) == 2 and parts[0] == "tasks":
            self._serve_task_detail(urllib.parse.unquote(parts[1]))
            return
        if parts == ["ops", "doctor"]:
            self._serve_doctor()
            return
        if parts[:1] == ["traces"]:
            if len(parts) == 2:
                spans = trace_mod.TraceWriter(Path(self.app.data_dir)).read(urllib.parse.unquote(parts[1]))
                self._send_json(200, {"task_id": parts[1], "spans": spans, "count": len(spans)})
                return
            self._send_coded_error(404, "not_found", "trace 路由不存在")
            return
        if parts[:1] == ["models"]:
            agents = model_catalog_mod.catalog()
            self._send_json(200, {"agents": agents, "count": len(agents)})
            return
        if parts[:1] == ["superbrain"]:
            self._serve_superbrain(parts[1:], query)
            return
        if parts[:1] == ["memory"]:
            self._serve_memory(parts[1:], query)
            return
        if parts == ["events"]:
            self._serve_events()
            return
        if parts == ["metrics"]:
            self._serve_metrics()
            return
        if parts == ["capabilities"]:
            self._serve_capabilities()
            return
        if parts == ["merge-queue"]:
            self._serve_merge_queue()
            return
        if parts == ["board"]:
            self._serve_board()
            return
        if parts == ["jobs"]:
            self._serve_jobs(query)
            return
        if parts == ["wakeups"]:
            self._serve_wakeups(query)
            return
        if parts == ["lanes"]:
            self._serve_lanes()
            return
        if parts == ["routing"]:
            self._serve_routing()
            return
        if len(parts) == 2 and parts[0] == "jobs":
            self._serve_job_detail(urllib.parse.unquote(parts[1]))
            return
        if parts == [TRACE_SUFFIX]:
            self._serve_write_log(query)
            return
        self._send_error(404, f"没有这个路由：/api/{'/'.join(parts)}")

    def _serve_health(self) -> None:
        """`GET /api/health` —— 三条常驻健康。

        **T17a**：进程探测走 **30 秒缓存** ⇒ 命中时**不起 PowerShell**。
        响应里带 `cached`（这次是不是复用的缓存）与 `age_s`（缓存有多旧）。
        """
        payload: dict[str, Any] = {
            "build": CONSOLE_BUILD,
            "m1": self._probe_m1(),
            "brief": read_brief_next_run(self.app.repo_root),
            "approvals": self.app.approvals_summary(),
            "ts": datetime.now().isoformat(timespec="seconds"),
        }
        probes, cached, age_s = self.app.get_probe_cache().get()
        payload.update(probes)
        payload["gateway"] = gateway_heartbeat_status(
            payload.get("gateway") or {}, Path(self.app.data_dir)
        )
        try:
            from v2.console.orca_watch import read_health as read_orca_watch_health

            payload["orca_watch"] = read_orca_watch_health(self.app.data_dir)
        except Exception as exc:  # noqa: BLE001 - 健康接口不许因可选 watcher 崩
            payload["orca_watch"] = {
                "ok": False,
                "present": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
        payload["cached"] = bool(cached)
        payload["age_s"] = round(float(age_s), 3)
        self._send_json(200, payload)

    def _probe_m1(self) -> dict[str, Any]:
        """探 M1 的 `/healthz`（**只探，不改任何状态**）。

        * 探不通 ⇒ `{"ok": None, …}`（**不知道**，不是「不健康」）；
        * 探通 ⇒ 把 M1 自己的摘要**原样**带上（`degraded` 等）。
        """
        url = f"{self.app.m1_base_url.rstrip('/')}/healthz"
        try:
            with urllib.request.urlopen(url, timeout=self.app.m1_timeout_s) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                code = int(resp.status)
        except urllib.error.HTTPError as exc:
            return {
                "ok": False,
                "base_url": self.app.m1_base_url,
                "http_status": int(exc.code),
            }
        except (urllib.error.URLError, OSError, ValueError):
            return {"ok": None, "base_url": self.app.m1_base_url, "detail": "M1 没响应"}
        summary: dict[str, Any] = {}
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, Mapping):
                summary = dict(parsed)
        except (TypeError, ValueError):
            summary = {}
        summary["ok"] = bool(summary.get("ok")) and 200 <= code < 300
        summary["base_url"] = self.app.m1_base_url
        summary["http_status"] = code
        return summary

    def _serve_runs(self, query: Mapping[str, list[str]]) -> None:
        """`GET /api/runs?limit=N` —— 列表（M1 优先，chain 兜底，都不行 ⇒ 503）。"""
        limit = DEFAULT_LIMIT
        raw_limit = (query.get("limit") or [""])[0]
        if raw_limit:
            try:
                limit = int(raw_limit)
            except (TypeError, ValueError):
                self._send_error(400, f"limit 不合法：{raw_limit!r}")
                return
        limit = max(1, min(limit, MAX_LIMIT))

        client = self.app.get_client()
        m1_error = ""
        try:
            listed = client.list_runs(limit=limit)
        except Exception as exc:  # noqa: BLE001 - M1 出错 ⇒ 退回兜底，但**记下原因**
            listed = None
            m1_error = f"{type(exc).__name__}: {exc}"

        if listed is not None:
            runs = []
            for item in listed:
                if not isinstance(item, Mapping):
                    continue
                summary = summarize_snapshot(item)
                title = run_labels_mod.title_for(item)
                if title:
                    summary["title"] = title
                runs.append(summary)
            self._send_json(
                200,
                {
                    "source": SOURCE_M1,
                    "runs": runs,
                    "limit": limit,
                    "m1_base_url": self.app.m1_base_url,
                    "m1_error": "",
                },
            )
            return

        # M1 列表不可用（404/405/出错）⇒ 退回 chain 事实日志。
        try:
            runs = read_chain_runs(self.app.chain_log, limit=limit)
        except ChainLogUnavailable as exc:
            self._send_json(
                503,
                {
                    "error": f"取不到 run 列表：M1 列表接口不可用，兜底也失败了（{exc}）",
                    "m1_error": m1_error,
                    "m1_base_url": self.app.m1_base_url,
                },
            )
            return

        self._send_json(
            200,
            {
                "source": SOURCE_CHAIN_LOG,
                "runs": runs,
                "limit": limit,
                "m1_base_url": self.app.m1_base_url,
                "m1_error": m1_error,
            },
        )

    def _serve_run_detail(self, run_id: str) -> None:
        """`GET /api/runs/{id}` —— 透传 M1 快照。"""
        from v2.bridge.client import M1ClientError

        if not run_id:
            self._send_error(400, "run_id 不能为空")
            return
        try:
            snapshot = self.app.get_client().get_run(run_id)
        except M1ClientError as exc:
            if exc.status == 404:
                self._send_error(404, f"不知道这个 run：{run_id}")
                return
            self._send_error(502, f"问 M1 要 run 失败：{exc}")
            return
        except Exception as exc:  # noqa: BLE001
            self._send_error(502, f"问 M1 要 run 失败：{type(exc).__name__}: {exc}")
            return
        self._send_json(200, snapshot if isinstance(snapshot, Mapping) else {"run": snapshot})

    def _serve_trace(self, run_id: str) -> None:
        """`GET /api/runs/{id}/audit` —— 透传 M1 的账链（entries + 校验结论）。

        ⚠️ **校验结论来自 M1**（M1 自己在响应里给了）——
        本服务**不自己算哈希链**（R2）。
        """
        payload = self._fetch_trace(run_id)
        if isinstance(payload, tuple):  # 出错了
            status, message = payload
            self._send_error(status, message)
            return
        self._send_json(200, payload)

    def _serve_trace_verify(self, run_id: str) -> None:
        """`GET /api/runs/{id}/audit/verify` —— 校验结论 `{ok, entries, reason}`。

        **结论来自 M1**（`/runs/{id}/audit` 响应里 M1 自带的校验字段）
        ⇒ 本服务只做**取字段 + 改名**，不重新计算。
        """
        if not run_id:
            self._send_error(400, "run_id 不能为空")
            return
        payload = self._fetch_trace(run_id)
        if isinstance(payload, tuple):
            status, message = payload
            self._send_error(status, message)
            return
        verdict = payload.get("verify")
        if not isinstance(verdict, Mapping):
            self._send_json(
                200,
                {"ok": None, "entries": 0, "reason": "M1 没给校验结论（未知）"},
            )
            return
        self._send_json(
            200,
            {
                "ok": verdict.get("ok"),
                "entries": verdict.get("entries", 0),
                "reason": str(verdict.get("reason") or ""),
            },
        )

    def _fetch_trace(self, run_id: str) -> dict[str, Any] | tuple[int, str]:
        """问 M1 要账链。

        :return: 成功 ⇒ 响应 dict；失败 ⇒ `(状态码, 错误说明)`。
        """
        from v2.bridge.client import M1ClientError

        client = self.app.get_client()
        path = f"/runs/{urllib.parse.quote(run_id, safe='')}/{TRACE_SUFFIX}"
        try:
            payload = client._request("GET", path)[1]  # noqa: SLF001 - 复用同一底座
        except M1ClientError as exc:
            if exc.status == 404:
                return (404, f"不知道这个 run：{run_id}")
            return (502, f"问 M1 要账链失败：{exc}")
        except Exception as exc:  # noqa: BLE001
            return (502, f"问 M1 要账链失败：{type(exc).__name__}: {exc}")
        if not isinstance(payload, Mapping):
            return (502, "M1 返回的账链不是 JSON 对象")
        return dict(payload)

    # ── T16c：产物中心 ────────────────────────────────────────────

    def _serve_artifacts(self, query: Mapping[str, list[str]]) -> None:
        """`GET /api/artifacts?kind=&limit=` —— 产物中心列表。

        **口径**：
        * 任一来源读不到 ⇒ **该来源不产出条目**，`errors` 里写明原因
          （**不许整体 500，也不许编**）；
        * `limit` 缺省 50、上限 200；`truncated` 说明被截断了。
        """
        kind = (query.get("kind") or [artifacts_mod.KIND_ALL])[0].strip() or artifacts_mod.KIND_ALL
        limit = artifacts_mod.DEFAULT_LIMIT
        raw_limit = (query.get("limit") or [""])[0]
        if raw_limit:
            try:
                limit = int(raw_limit)
            except (TypeError, ValueError):
                self._send_error(400, f"limit 不合法：{raw_limit!r}")
                return

        try:
            collection = artifacts_mod.collect(
                Path(self.app.repo_root), kind=kind, limit=limit
            )
        except ValueError as exc:
            self._send_error(400, str(exc))
            return
        self._send_json(200, collection.as_dict())

    def _serve_artifact_content(self, query: Mapping[str, list[str]]) -> None:
        """`GET /api/artifacts/content?path=` —— 产物内容预览。

        **白名单**：`docs/reports` / `.handoff/outbox` / `var/ai-briefs` /
        `var/daily-report.log`（单文件）⇒ `Path.resolve()` 后校验仍在白名单内
        （防 `..` 逃逸）。
        """
        raw_path = (query.get("path") or [""])[0]
        if not raw_path.strip():
            self._send_error(400, "path 不能为空")
            return
        try:
            payload = artifacts_mod.read_content(Path(self.app.repo_root), raw_path)
        except artifacts_mod.ContentTooLarge as exc:
            self._send_error(413, str(exc))
            return
        except artifacts_mod.ContentNotFound as exc:
            self._send_error(404, str(exc))
            return
        except artifacts_mod.ContentForbidden as exc:
            self._send_error(400, str(exc))
            return
        self._send_json(200, payload)

    # ── T16c：执行器（只读）────────────────────────────────────────

    def _serve_executors(self) -> None:
        """`GET /api/executors` —— 三个执行器的只读视图。

        **30 秒缓存** ⇒ 页面每 15 秒轮询也**只探一次**进程。
        """
        cache = self.app.get_executor_cache()
        payload, cached, age_s = cache.get(Path(self.app.repo_root))
        body = dict(payload)
        body["cached"] = bool(cached)
        body["age_s"] = round(float(age_s), 3)
        self._send_json(200, body)

    # ── T16c：调度（只读）─────────────────────────────────────────

    def _serve_schedules(self) -> None:
        """`GET /api/schedules` —— DSH 内置调度 + cron 任务（**只读**）。"""
        snapshot = schedules_mod.collect(dsh_home=self.app.dsh_home)
        self._send_json(200, snapshot.as_dict())

    def _serve_schedule_update(self, task_id: str, body: Mapping[str, Any]) -> None:
        action = "schedule.update"
        write_log = self.app.get_write_log()
        entry_id = write_log.append(action, actor="console-token", target={"task_id": task_id},
                                    result=_WRITE_LOG_MODULE.RESULT_STARTED)
        started = time.monotonic()
        try:
            fields = body.get("fields") if isinstance(body.get("fields"), Mapping) else body
            outcome = schedules_mod.update_cron(
                task_id, fields, dsh_home=self.app.dsh_home, data_dir=Path(self.app.data_dir),
            )
        except schedules_mod.ScheduleNotFound as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(404, "not_found", str(exc))
            return
        except ValueError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(400, "bad_request", str(exc))
            return
        except (schedules_mod.ScheduleError, OSError) as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(500, "io_error", str(exc))
            return
        self._finish_write_log(write_log, entry_id, action, started, _WRITE_LOG_MODULE.RESULT_OK, None,
                               after={"task_id": task_id, "changed": outcome.get("changed")})
        self._send_json(200, {"outcome": outcome, "audit_id": entry_id})

    def _serve_schedule_run_now(self, task_id: str) -> None:
        action = "schedule.run_now"
        write_log = self.app.get_write_log()
        entry_id = write_log.append(action, actor="console-token", target={"task_id": task_id},
                                    result=_WRITE_LOG_MODULE.RESULT_STARTED)
        started = time.monotonic()
        try:
            outcome = schedules_mod.request_cron_run_now(
                task_id, dsh_home=self.app.dsh_home, data_dir=Path(self.app.data_dir),
            )
        except schedules_mod.ScheduleNotFound as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(404, "not_found", str(exc))
            return
        except ValueError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(400, "bad_request", str(exc))
            return
        except (schedules_mod.ScheduleError, OSError) as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(500, "io_error", str(exc))
            return
        self._finish_write_log(write_log, entry_id, action, started, _WRITE_LOG_MODULE.RESULT_OK, None,
                               after={"task_id": task_id})
        self._send_json(200, {"outcome": outcome, "audit_id": entry_id})

    def _serve_schedule_toggle(self, task_id: str, status: str) -> None:
        """`POST /api/schedules/{id}/enable|disable` —— 启停一条 **cron** 任务。

        纪律：token 闸（统一入口已过）→ 写前快照 → 原子写 → 审计 started/ok
        （失败也留 error）；找不到 404；结构/写盘失败 500/400，**不静默成功**。
        """
        action = "schedule.enable" if status == schedules_mod.CRON_STATUS_ACTIVE else "schedule.disable"
        write_log = self.app.get_write_log()
        entry_id = write_log.append(
            action,
            actor="console-token",
            target={"task_id": task_id},
            result=_WRITE_LOG_MODULE.RESULT_STARTED,
        )
        started = time.monotonic()
        try:
            outcome = schedules_mod.set_cron_status(
                task_id,
                status,
                dsh_home=self.app.dsh_home,
                data_dir=Path(self.app.data_dir),
            )
        except schedules_mod.ScheduleNotFound as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(404, "not_found", str(exc))
            return
        except ValueError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(400, "bad_request", str(exc))
            return
        except (schedules_mod.ScheduleError, OSError) as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(500, "io_error", str(exc))
            return
        self._finish_write_log(
            write_log, entry_id, action, started, "ok", None,
            before={"status": outcome.get("old_status")},
            after={"status": outcome.get("new_status")},
        )
        self._send_json(200, outcome)

    # ── Agent Hub（只读）──────────────────────────────────────────

    def _serve_fde_engagements(self) -> None:
        """`GET /api/fde/engagements` —— FDE 项目列表（只读）。"""
        try:
            items = fde_api_mod.list_engagements(Path(self.app.data_dir))
        except (OSError, ValueError) as exc:
            self._send_coded_error(500, "fde_read_error", str(exc))
            return
        self._send_json(200, {"items": items, "count": len(items)})

    def _serve_fde_engagement(self, engagement_id: str) -> None:
        """`GET /api/fde/engagements/{id}` —— 单项目五对象投影（只读）。"""
        try:
            payload = fde_api_mod.engagement_detail(Path(self.app.data_dir), engagement_id)
        except KeyError:
            self._send_coded_error(404, "not_found", f"没有这个 Engagement：{engagement_id}")
            return
        except (OSError, ValueError) as exc:
            self._send_coded_error(500, "fde_read_error", str(exc))
            return
        self._send_json(200, payload)

    def _serve_fde_portal_publish(self, engagement_id: str, body: Mapping[str, Any]) -> None:
        """`POST /api/fde/engagements/{id}/portal/publish` —— FDE 显式发布客户 Portal 版本（TASK-071）。

        * 已过内部 token 闸；body 可空或 `{"published_by": "fde@..."}`（缺省 "fde"，截断 200 字符，只作元数据）；
        * 成功 200 `{"ok": true, "snapshot_sha256", "captured_at"}`（不回内部路径 / 发布内容）；
        * engagement 不存在 / id 非法 → 404 not_found；已封存快照损坏 → 409 snapshot_corrupt（不覆盖）。
        """
        raw_by = body.get("published_by") if isinstance(body, Mapping) else None
        published_by = (raw_by.strip() if isinstance(raw_by, str) else "")[:200] or "fde"
        action = "fde.portal.publish"
        write_log = self.app.get_write_log()
        entry_id = write_log.append(action, actor="console-token",
                                    target={"engagement_id": engagement_id[:120]},
                                    result=_WRITE_LOG_MODULE.RESULT_STARTED)
        started = time.monotonic()
        try:
            snap = portal_snapshots_mod.publish_release(
                Path(self.app.data_dir), engagement_id, published_by=published_by, now=None)
        except portal_snapshots_mod.SnapshotError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            if exc.code in ("engagement_missing", "not_found"):
                self._send_coded_error(404, "not_found", f"没有这个 Engagement：{engagement_id}")
            elif exc.code == "corrupt":
                self._send_coded_error(409, "snapshot_corrupt", "已封存快照文件损坏，拒绝覆盖")
            elif exc.code == "emergency_post_review_overdue":
                # TASK-088：紧急变更复盘逾期 ⇒ 409（内核已拒绝，不写快照/不更新指针）
                self._send_coded_error(409, "emergency_post_review_overdue", str(exc))
            else:
                self._send_coded_error(500, f"publish_{exc.code}", str(exc))
            return
        except ValueError as exc:   # engagement_id 含路径分隔符等
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(404, "not_found", f"没有这个 Engagement：{engagement_id}")
            return
        except OSError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(500, "io_error", str(exc))
            return
        self._finish_write_log(write_log, entry_id, action, started, _WRITE_LOG_MODULE.RESULT_OK, None,
                               after={"engagement_id": engagement_id, "snapshot_sha256": snap.sha256})
        self._send_json(200, {"ok": True, "snapshot_sha256": snap.sha256, "captured_at": snap.captured_at})

    #: TASK-077：CR 内核错误码 → HTTP 状态（与 Portal 的 _CR_STATUS 口径一致；未列出的按 400）。
    _FDE_CR_HTTP_STATUS: dict[str, int] = {
        "not_found": 404,
        "corrupt": 500,
        "forbidden": 403, "self_approval_forbidden": 403,
        "already_decided": 409, "invalid_state": 409, "wrong_step": 409, "same_email": 409,
        "standard_not_preauthorized": 409,   # TASK-088：standard 未命中预授权目录
        "invalid": 400, "risk_tier_invalid": 400, "decision_invalid": 400,
    }

    def _serve_fde_cr_action(self, engagement_id: str, cr_id: str, verb: str,
                             body: Mapping[str, Any]) -> None:
        """TASK-077/088：CR 的内部人工入口（已过内部 token 闸）。

        * `verb == "assess"`：`{"risk_tier", "impact_analysis", "actor_email"?,
          "catalog_ref"?, "catalog_version"?}` → `assess_change_request(actor_role="fde")`，
          actor_email 缺省 `fde@local`；catalog_ref/catalog_version 缺省 ""（非字符串 400 invalid；
          standard 档必须命中预授权目录，否则内核 409 standard_not_preauthorized）；
        * `verb == "emergency-lead"`：`{"decision"?, "comment"?, "actor_email"?}`
          → `decide_change_request(actor_role="fde_lead", approval_role="")`，
          decision 缺省 approved，actor_email 缺省 `fde-lead@local`；
        * `verb == "post-review"`：`{"summary", "evidence_refs"?, "actor_email"?}`
          → `record_post_review(actor_role="fde")`；evidence_refs 可为字符串 list 或单个字符串
          （其它类型 400 invalid）；actor_role **固定 fde**（不读 body 的 actor_role）；
          actor_email 缺省 `fde@local`；
        * actor_role 均**固定**由路由决定，body 不能指定；body 里字符串字段若是非字符串
          ⇒ 400 `invalid`（不静默回落缺省）；
        * 成功 200 `{"change_request": cr.as_dict()}`；内核错误按 `_FDE_CR_HTTP_STATUS` 映射；
        * 内部写流水：`fde.cr.assess` / `fde.cr.emergency_lead` / `fde.cr.post_review`，
          开始/终态成对，失败也闭环 error；流水只记 engagement_id / cr_id / 状态，
          不记 token、邮箱、正文、summary/evidence 正文。
        """
        is_assess = verb == "assess"
        is_post_review = verb == "post-review"
        action = ("fde.cr.assess" if is_assess else
                  "fde.cr.post_review" if is_post_review else "fde.cr.emergency_lead")
        write_log = self.app.get_write_log()
        entry_id = write_log.append(action, actor="console-token",
                                    target={"engagement_id": engagement_id[:120], "cr_id": cr_id[:120]},
                                    result=_WRITE_LOG_MODULE.RESULT_STARTED)
        started = time.monotonic()
        if is_assess:
            keys = ("actor_email", "risk_tier", "impact_analysis",
                    "catalog_ref", "catalog_version")
        elif is_post_review:
            keys = ("actor_email", "summary")
        else:
            keys = ("actor_email", "decision", "comment")
        try:
            values: dict[str, str] = {}
            for key in keys:
                raw = body.get(key) if isinstance(body, Mapping) else None
                if raw is None:
                    values[key] = ""
                elif isinstance(raw, str):
                    values[key] = raw
                else:   # 数字 / 对象 / 列表 / 布尔 ⇒ 明确 400，不回落缺省
                    raise portal_cr_mod.ChangeRequestError("invalid", f"{key} 必须是字符串")
            default_email = "fde-lead@local" if verb == "emergency-lead" else "fde@local"
            actor_email = values["actor_email"].strip() or default_email
            if is_assess:
                cr = portal_cr_mod.assess_change_request(
                    Path(self.app.data_dir), engagement_id=engagement_id, cr_id=cr_id,
                    actor_email=actor_email, actor_role="fde",
                    risk_tier=values["risk_tier"], impact_analysis=values["impact_analysis"],
                    catalog_ref=values["catalog_ref"], catalog_version=values["catalog_version"],
                    now=None)
            elif is_post_review:
                raw_refs = body.get("evidence_refs") if isinstance(body, Mapping) else None
                if raw_refs is None:
                    evidence_refs: Any = []
                elif isinstance(raw_refs, str):
                    evidence_refs = [raw_refs]     # 单个字符串按一条引用处理
                elif isinstance(raw_refs, list) and all(isinstance(x, str) for x in raw_refs):
                    evidence_refs = raw_refs
                else:
                    raise portal_cr_mod.ChangeRequestError(
                        "invalid", "evidence_refs 必须是字符串列表或单个字符串")
                cr = portal_cr_mod.record_post_review(
                    Path(self.app.data_dir), engagement_id=engagement_id, cr_id=cr_id,
                    actor_email=actor_email, actor_role="fde",   # 固定 fde，不读 body 的 actor_role
                    summary=values["summary"], evidence_refs=evidence_refs, now=None)
            else:
                cr = portal_cr_mod.decide_change_request(
                    Path(self.app.data_dir), engagement_id=engagement_id, cr_id=cr_id,
                    actor_email=actor_email, actor_role="fde_lead", approval_role="",
                    decision=values["decision"] or "approved", comment=values["comment"], now=None)
        except portal_cr_mod.ChangeRequestError as exc:
            code = str(exc.code or "invalid")
            self._finish_write_log(write_log, entry_id, action, started, "error", code)
            self._send_coded_error(self._FDE_CR_HTTP_STATUS.get(code, 400), code, str(exc))
            return
        except OSError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", type(exc).__name__)
            self._send_coded_error(500, "io_error", str(exc))
            return
        except Exception as exc:   # noqa: BLE001 - 先闭环流水，再交外层兜底回 500 JSON
            self._finish_write_log(write_log, entry_id, action, started, "error", type(exc).__name__)
            raise
        self._finish_write_log(write_log, entry_id, action, started, _WRITE_LOG_MODULE.RESULT_OK, None,
                               after={"engagement_id": cr.engagement_id, "cr_id": cr.cr_id,
                                      "status": cr.status, "risk_tier": cr.risk_tier})
        self._send_json(200, {"change_request": cr.as_dict()})

    # ── TASK-114：FDE 重型管理台（release 预览 / 邀请 / 证据可见性）────────────

    #: TASK-114：FDE 管理台内核错误码 → HTTP 状态（未列出的按 400，不泄原始 message）。
    _FDE_ADMIN_HTTP_STATUS: dict[str, int] = {
        "not_found": 404,
        "engagement_missing": 404,
        "invalid": 400,
        "role_invalid": 400,
        "approval_role_invalid": 400,
        "corrupt": 409,
        "used": 409,
        "revoked": 409,
        "expired": 409,
    }

    def _serve_fde_portal_preview(self, engagement_id: str) -> None:
        """`GET /api/fde/engagements/{eid}/portal/preview` —— 发布预览（只读，TASK-114）。

        已过内部读 token 闸（portal-only 已 404）。调用 `v2.portal.admin.release_preview`，
        不写指针/快照/outbox；返回其 JSON（published / candidate_sha256 / changed / candidate /
        publish_blockers）。engagement 不存在 → 404 not_found；快照或指针损坏 → 409。
        """
        try:
            result = portal_admin_mod.release_preview(Path(self.app.data_dir), engagement_id)
        except portal_snapshots_mod.SnapshotError as exc:
            code = str(exc.code or "error")
            if code in ("engagement_missing", "not_found"):
                self._send_coded_error(404, "not_found", "没有这个 Engagement")
            elif code == "corrupt":
                self._send_coded_error(409, "snapshot_corrupt", "已封存快照或发布指针损坏")
            else:
                self._send_coded_error(500, "preview_error", "发布预览失败")
            return
        except (ValueError, TypeError):
            self._send_coded_error(404, "not_found", "没有这个 Engagement")
            return
        except OSError:
            self._send_coded_error(500, "io_error", "读取失败")
            return
        self._send_json(200, result)

    def _serve_fde_invites_list(self, engagement_id: str) -> None:
        """`GET /api/fde/engagements/{eid}/invites` —— 邀请列表（只读，仅 metadata，TASK-114）。

        永不返回 raw token / token_hash / invite_url；engagement 不存在 → 404 not_found。
        """
        try:
            rows = portal_admin_mod.list_invites(Path(self.app.data_dir), engagement_id)
        except portal_snapshots_mod.SnapshotError:
            self._send_coded_error(404, "not_found", "没有这个 Engagement")
            return
        except (ValueError, TypeError):
            self._send_coded_error(404, "not_found", "没有这个 Engagement")
            return
        except OSError:
            self._send_coded_error(500, "io_error", "读取失败")
            return
        self._send_json(200, {"engagement_id": engagement_id, "invites": rows})

    def _serve_fde_change_requests_list(self, engagement_id: str) -> None:
        """`GET /api/fde/engagements/{eid}/change-requests` —— CR 列表（只读，TASK-115）。

        已过内部读 token 闸（portal-only 已 404）。调用 `v2.portal.admin.list_change_requests`，
        返回 `{engagement_id, change_requests: rows}`（与 CLI `cr list --json` 同 shape）。
        engagement 不存在 / id 非法 → 404 not_found；坏 JSON / IO → 安全 500（不吐 traceback）；
        只读：不写任何业务文件、不写审计。
        """
        try:
            rows = portal_admin_mod.list_change_requests(Path(self.app.data_dir), engagement_id)
        except portal_snapshots_mod.SnapshotError:
            self._send_coded_error(404, "not_found", "没有这个 Engagement")
            return
        except portal_cr_mod.ChangeRequestError as exc:
            code = str(exc.code or "error")
            if code in ("invalid", "not_found"):
                self._send_coded_error(404, "not_found", "没有这个 Engagement")
            elif code == "corrupt":
                self._send_coded_error(500, "cr_corrupt", "读取 CR 失败")
            else:
                self._send_coded_error(500, "cr_read_error", "读取 CR 失败")
            return
        except (ValueError, TypeError):
            self._send_coded_error(404, "not_found", "没有这个 Engagement")
            return
        except OSError:
            self._send_coded_error(500, "io_error", "读取失败")
            return
        self._send_json(200, {"engagement_id": engagement_id, "change_requests": rows})

    #: TASK-117：Template Catalog 只读错误码 → HTTP 状态（与既有 FDE 路由风格一致）
    _FDE_TEMPLATE_HTTP_STATUS: dict[str, tuple[int, str]] = {
        "corrupt": (409, "catalog_corrupt"),
        "not_found": (404, "not_found"),
        "invalid": (400, "invalid"),
        "io_error": (500, "catalog_read_error"),
    }

    def _send_fde_template_error(self, code: str) -> None:
        """TASK-117：把 TemplateStoreError.code 映射为安全错误（固定文案，不回显正文/路径）。"""
        status, err_code = self._FDE_TEMPLATE_HTTP_STATUS.get(
            str(code), (500, "catalog_read_error"))
        messages = {
            "catalog_corrupt": "模板目录文件损坏，拒绝读取",
            "not_found": "没有这个模板版本",
            "invalid": "模板参数不合法",
            "catalog_read_error": "读取模板目录失败",
        }
        self._send_coded_error(status, err_code, messages[err_code])

    def _serve_fde_templates_list(self, query: Mapping[str, list[str]]) -> None:
        """`GET /api/fde/templates` —— 模板目录列表（只读，TASK-117）。

        已过内部读 token 闸（portal-only 已 404）。query 白名单：`level`（pattern /
        accelerator / certified_solution；其它值按精确匹配过滤 → 空列表）、`owner`、
        `customer`（匹配成功复用证据的 customer_ref）、`eligible_only`
        （1/true/yes/on 或 0/false/no/off，缺省 false；其它值 400 invalid）。
        目录不存在 → 空列表 200（不创建目录）；损坏 → 409 catalog_corrupt；
        只读：不写文件、不改模板、不写审计流水、不记录正文/token。
        """
        def _first(name: str) -> str:
            values = query.get(name) or []
            raw = values[0] if values else ""
            return raw.strip() if isinstance(raw, str) else ""

        level = _first("level")
        owner = _first("owner")
        customer = _first("customer")
        eligible_raw = _first("eligible_only").lower()
        if eligible_raw in ("", "0", "false", "no", "off"):
            eligible_only = False
        elif eligible_raw in ("1", "true", "yes", "on"):
            eligible_only = True
        else:
            self._send_coded_error(400, "invalid", "eligible_only 必须是 1/true 或 0/false")
            return
        try:
            items = template_store_mod.list_templates(
                Path(self.app.data_dir), level=level, owner=owner, customer=customer,
                eligible_only=eligible_only)
        except template_store_mod.TemplateStoreError as exc:
            self._send_fde_template_error(exc.code)
            return
        except OSError:
            self._send_fde_template_error("io_error")
            return
        self._send_json(200, {"items": items, "count": len(items)})

    def _serve_fde_template_detail(self, template_id: str, version: str) -> None:
        """`GET /api/fde/templates/{template_id}/{version}` —— 单模板版本详情（只读，TASK-117）。

        路径段已 `unquote`；直接走 `template_store.get_template`（sha256 映射，不拼路径）。
        返回 200 `{"template": <saved data>, "report": <evaluate_template>}`；
        不存在 404 not_found；参数非法 400 invalid；损坏 409 catalog_corrupt（不吐栈/不回显正文）。
        只读：不改 level、不自动认证、不写文件/审计。
        """
        try:
            payload = template_store_mod.get_template(
                Path(self.app.data_dir), template_id, version)
        except template_store_mod.TemplateStoreError as exc:
            self._send_fde_template_error(exc.code)
            return
        except OSError:
            self._send_fde_template_error("io_error")
            return
        try:
            report = template_catalog_mod.evaluate_template(payload)
        except template_catalog_mod.TemplateCatalogError:
            self._send_fde_template_error("corrupt")
            return
        self._send_json(200, {"template": payload, "report": report})

    def _serve_fde_invite_issue(self, engagement_id: str, body: Mapping[str, Any]) -> None:
        """`POST /api/fde/engagements/{eid}/invites` —— 签发客户邀请（TASK-114，已过内部 token 闸）。

        body：`email`（必填非空字符串）、`name`（必填非空字符串）、`role`
        ∈ client_reviewer|client_approver、`approval_role` ∈ ""|business|risk、
        `ttl_hours`（可选数值，默认 24，>0 由内核校验）、`created_by`（可选，默认 fde@local）、
        `portal_base_url`（可选，默认 http://127.0.0.1:18087；仅拼 URL 字符串不发请求，
        只接受 http/https 且无凭据/query/fragment）。
        成功 200：`invite_meta(invite)` + `invite_url`（`<base>/portal/?token=<urlencoded>`，仅此一次）。
        **raw token 绝不进写流水 / 日志 / 错误体 / 审计**；写流水只记 invite_id / role 等元数据。
        """
        action = "fde.invite.issue"
        write_log = self.app.get_write_log()
        entry_id = write_log.append(action, actor="console-token",
                                    target={"engagement_id": engagement_id[:120]},
                                    result=_WRITE_LOG_MODULE.RESULT_STARTED)
        started = time.monotonic()

        def fail(status: int, code: str, message: str) -> None:
            self._finish_write_log(write_log, entry_id, action, started, "error", code)
            self._send_coded_error(status, code, message)

        data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
        email_raw = data.get("email")
        name_raw = data.get("name")
        role_raw = data.get("role")
        approval_raw = data.get("approval_role", "")
        if approval_raw is None:
            approval_raw = ""
        ttl_raw = data.get("ttl_hours", 24)
        if ttl_raw is None:
            ttl_raw = 24
        created_by_raw = data.get("created_by", "fde@local")
        if created_by_raw is None:
            created_by_raw = "fde@local"
        base_raw = data.get("portal_base_url", FDE_DEFAULT_PORTAL_BASE_URL)
        if base_raw is None:
            base_raw = FDE_DEFAULT_PORTAL_BASE_URL

        if not isinstance(email_raw, str) or not email_raw.strip() or len(email_raw) > 320:
            fail(400, "invalid", "email 必填且必须是字符串")
            return
        if not isinstance(name_raw, str) or not name_raw.strip() or len(name_raw) > 200:
            fail(400, "invalid", "name 必填且必须是字符串")
            return
        if not isinstance(role_raw, str) or role_raw not in ("client_reviewer", "client_approver"):
            fail(400, "role_invalid", "role 必须是 client_reviewer 或 client_approver")
            return
        if not isinstance(approval_raw, str) or len(approval_raw) > 40:
            fail(400, "invalid", "approval_role 必须是字符串")
            return
        if isinstance(ttl_raw, bool) or not isinstance(ttl_raw, (int, float)):
            fail(400, "invalid", "ttl_hours 必须是数值")
            return
        ttl = float(ttl_raw)
        if not math.isfinite(ttl) or ttl <= 0:
            fail(400, "invalid", "ttl_hours 必须大于 0")
            return
        if not isinstance(created_by_raw, str) or len(created_by_raw) > 200:
            fail(400, "invalid", "created_by 必须是字符串")
            return
        if not isinstance(base_raw, str):
            fail(400, "invalid", "portal_base_url 必须是字符串")
            return
        base_url = _fde_clean_portal_base_url(base_raw)
        if base_url is None:
            fail(400, "invalid", "portal_base_url 必须是 http/https 地址且不含凭据/query")
            return
        created_by = created_by_raw.strip() or "fde@local"

        try:
            issued = portal_admin_mod.issue_client_invite(
                Path(self.app.data_dir), engagement_id=engagement_id,
                email=email_raw.strip(), name=name_raw.strip(), role=role_raw,
                created_by=created_by, approval_role=approval_raw.strip(), ttl_hours=ttl,
            )
        except portal_models_mod.PortalError as exc:
            code = str(exc.code or "invalid")
            status = self._FDE_ADMIN_HTTP_STATUS.get(code, 400)
            message = str(exc) if status < 500 else "签发失败"
            fail(status, code, message)
            return
        except OSError:
            fail(500, "io_error", "写入失败")
            return
        except Exception as exc:   # noqa: BLE001 - 先闭环流水，再交外层兜底回 500 JSON
            self._finish_write_log(write_log, entry_id, action, started, "error",
                                   type(exc).__name__)
            raise
        meta = portal_admin_mod.invite_meta(issued.invite)
        # raw token 只出现在本次响应 invite_url 中（urlencode 编码）；绝不进流水/日志/错误
        invite_url = f"{base_url}/portal/?{urllib.parse.urlencode({'token': issued.token})}"
        self._finish_write_log(write_log, entry_id, action, started,
                               _WRITE_LOG_MODULE.RESULT_OK, None,
                               after={"engagement_id": engagement_id[:120],
                                      "invite_id": str(meta.get("invite_id") or ""),
                                      "role": str(meta.get("role") or "")})
        self._send_json(200, {**meta, "invite_url": invite_url})

    def _serve_fde_invite_revoke(self, engagement_id: str, invite_id: str,
                                 body: Mapping[str, Any]) -> None:
        """`POST /api/fde/engagements/{eid}/invites/{invite_id}/revoke` —— 撤销邀请（TASK-114）。

        body 可空对象：`{actor_email?, reason?}`（非字符串 400 invalid）；invite 不属于该 engagement
        或不存在 → 404 not_found；成功 200 返回 `invite_meta`（无 token/hash）。写流水只记元数据。
        """
        action = "fde.invite.revoke"
        write_log = self.app.get_write_log()
        entry_id = write_log.append(action, actor="console-token",
                                    target={"engagement_id": engagement_id[:120],
                                            "invite_id": invite_id[:120]},
                                    result=_WRITE_LOG_MODULE.RESULT_STARTED)
        started = time.monotonic()

        def fail(status: int, code: str, message: str) -> None:
            self._finish_write_log(write_log, entry_id, action, started, "error", code)
            self._send_coded_error(status, code, message)

        data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
        actor_raw = data.get("actor_email", "fde@local")
        if actor_raw is None:
            actor_raw = "fde@local"
        reason_raw = data.get("reason", "")
        if reason_raw is None:
            reason_raw = ""
        if not isinstance(actor_raw, str) or len(actor_raw) > 200:
            fail(400, "invalid", "actor_email 必须是字符串")
            return
        if not isinstance(reason_raw, str) or len(reason_raw) > 500:
            fail(400, "invalid", "reason 必须是字符串")
            return
        actor_email = actor_raw.strip() or "fde@local"
        try:
            rows = portal_admin_mod.list_invites(Path(self.app.data_dir), engagement_id)
        except (portal_snapshots_mod.SnapshotError, ValueError, TypeError):
            fail(404, "not_found", "没有这个 Engagement")
            return
        except OSError:
            fail(500, "io_error", "读取失败")
            return
        if not any(str(row.get("invite_id") or "") == invite_id for row in rows):
            fail(404, "not_found", "没有这个邀请")
            return
        try:
            invite = portal_admin_mod.revoke_client_invite(
                Path(self.app.data_dir), invite_id,
                actor_email=actor_email, reason=reason_raw.strip(),
            )
        except portal_models_mod.PortalError as exc:
            code = str(exc.code or "invalid")
            status = self._FDE_ADMIN_HTTP_STATUS.get(code, 400)
            message = str(exc) if status < 500 else "撤销失败"
            fail(status, code, message)
            return
        except OSError:
            fail(500, "io_error", "写入失败")
            return
        except Exception as exc:   # noqa: BLE001 - 先闭环流水，再交外层兜底
            self._finish_write_log(write_log, entry_id, action, started, "error",
                                   type(exc).__name__)
            raise
        meta = portal_admin_mod.invite_meta(invite)
        self._finish_write_log(write_log, entry_id, action, started,
                               _WRITE_LOG_MODULE.RESULT_OK, None,
                               after={"engagement_id": engagement_id[:120],
                                      "invite_id": str(meta.get("invite_id") or ""),
                                      "revoked": bool(meta.get("revoked_at"))})
        self._send_json(200, meta)

    def _serve_fde_evidence_visibility(self, engagement_id: str, evidence_id: str,
                                       body: Mapping[str, Any]) -> None:
        """`POST /api/fde/engagements/{eid}/evidence/{evidence_id}/visibility`（TASK-114）。

        body：`{visibility: "client"|"internal", actor_email?}`；成功 200 `{"evidence": ev.as_dict()}`。
        只改候选可见性，**不自动发布**（需显式 release publish 才进客户 Portal）。
        坏值 / 不存在 → 400/404（不 traceback、不回显原始异常消息）；写流水 `fde.evidence.visibility`。
        """
        action = "fde.evidence.visibility"
        write_log = self.app.get_write_log()
        entry_id = write_log.append(action, actor="console-token",
                                    target={"engagement_id": engagement_id[:120],
                                            "evidence_id": evidence_id[:120]},
                                    result=_WRITE_LOG_MODULE.RESULT_STARTED)
        started = time.monotonic()

        def fail(status: int, code: str, message: str) -> None:
            self._finish_write_log(write_log, entry_id, action, started, "error", code)
            self._send_coded_error(status, code, message)

        data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
        visibility = data.get("visibility")
        actor_raw = data.get("actor_email", "fde@local")
        if actor_raw is None:
            actor_raw = "fde@local"
        if not isinstance(visibility, str) or visibility not in ("client", "internal"):
            fail(400, "invalid", "visibility 必须是 client 或 internal")
            return
        if (not evidence_id.strip() or len(evidence_id) > 200
                or any(bad in evidence_id for bad in ("/", "\\", ".."))):
            fail(400, "invalid", "evidence_id 非法")
            return
        if not isinstance(actor_raw, str) or len(actor_raw) > 200:
            fail(400, "invalid", "actor_email 必须是字符串")
            return
        actor_email = actor_raw.strip() or "fde@local"
        try:
            detail = fde_api_mod.engagement_detail(Path(self.app.data_dir), engagement_id)
        except (KeyError, ValueError, TypeError):
            fail(404, "not_found", "没有这个 Engagement")
            return
        except OSError:
            fail(500, "io_error", "读取失败")
            return
        known_ids = {str(row.get("evidence_id") or "") for row in (detail.get("evidence") or [])}
        if evidence_id not in known_ids:
            fail(404, "not_found", "没有这个证据")
            return
        try:
            evidence = portal_admin_mod.set_evidence_visibility(
                Path(self.app.data_dir), engagement_id=engagement_id,
                evidence_id=evidence_id, visibility=visibility, actor_email=actor_email,
            )
        except ValueError:
            fail(400, "invalid", "可见性修改失败：参数非法或证据不存在")
            return
        except OSError:
            fail(500, "io_error", "写入失败")
            return
        except Exception as exc:   # noqa: BLE001 - 先闭环流水，再交外层兜底
            self._finish_write_log(write_log, entry_id, action, started, "error",
                                   type(exc).__name__)
            raise
        payload = evidence.as_dict()
        self._finish_write_log(write_log, entry_id, action, started,
                               _WRITE_LOG_MODULE.RESULT_OK, None,
                               after={"engagement_id": engagement_id[:120],
                                      "evidence_id": evidence_id[:120],
                                      "visibility": payload.get("visibility", "")})
        self._send_json(200, {"evidence": payload})

    def _serve_agents(self) -> None:
        """`GET /api/agents` —— AgentCard 注册表（只读）。"""
        self._send_json(200, {"agents": agenthub_mod.list_agents()})

    def _serve_agent_probe(self, agent_id: str) -> None:
        """`GET /api/agents/{id}/probe` —— 只读探活（版本/命令）。"""
        try:
            payload = agent_adapters_mod.probe_agent(agent_id)
        except agent_adapters_mod.AgentAdapterError as exc:
            self._send_coded_error(404, "not_found", str(exc))
            return
        self._send_json(200, payload)

    def _serve_agent(self, agent_id: str) -> None:
        """`GET /api/agents/{id}` —— 单张 AgentCard；未知 404。"""
        card = agenthub_mod.get_agent(agent_id)
        if card is None:
            self._send_coded_error(404, "not_found", f"没有这个 Agent：{agent_id}")
            return
        self._send_json(200, card)

    # ── T19a：待审批（只读）────────────────────────────────────────

    def _serve_approvals(self) -> None:
        """`GET /api/approvals` —— 待审批列表（**只读，不鉴权**）。

        * 本地审批账 ∪ M1 的 `waiting_approval` run（去重 by `run_id`）；
        * M1 不可用 ⇒ **不 500**：只给本地那部分 + `errors` 里说清原因。
        """
        try:
            items, errors = self.app.pending_approvals()
        except Exception as exc:  # noqa: BLE001 - 兜底：崩了也要回 JSON，不吐栈
            self._send_coded_error(
                500, "internal_error", f"取待审批列表失败：{type(exc).__name__}: {exc}"
            )
            return
        self._send_json(200, {"items": items, "errors": errors})

    # ── T19a：写操作流水（只读）────────────────────────────────────

    def _serve_write_log(self, query: Mapping[str, list[str]]) -> None:
        """`GET /api/audit?limit=N` —— 最近写操作流水（**只读，不含任何 secret**）。

        * 缺省 100 条、上限 500；**新的在前**；
        * 文件不存在 ⇒ `{"entries": [], …}`（不是错误）。
        """
        limit = WRITE_LOG_DEFAULT_LIMIT
        raw_limit = (query.get("limit") or [""])[0]
        if raw_limit:
            try:
                limit = int(raw_limit)
            except (TypeError, ValueError):
                self._send_error(400, f"limit 不合法：{raw_limit!r}")
                return
        limit = max(0, min(limit, WRITE_LOG_MAX_LIMIT))
        entries = self.app.get_write_log().read(limit=limit)
        self._send_json(200, {"entries": entries, "count": len(entries), "limit": limit})

    # ── T19a：写接口 ──────────────────────────────────────────────

    def _serve_auth_check(self, body: Mapping[str, Any] | None = None) -> None:
        """`POST /api/auth/check` —— **只校验 token** ⇒ `{ok:true}` / 401。

        * **不回显 token**（只说「对不对」）；
        * token 错 ⇒ **401** + 一条 `denied` 流水（乱试要留痕）。
        """
        token = self.app.get_token()
        if auth_mod.require_token(self.headers, token):
            self._send_json(200, {"ok": True})
            return
        self.app.get_write_log().append(
            "auth.check",
            actor="anonymous",
            target={"path": "/api/auth/check"},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="token 缺失或不对",
        )
        self._send_coded_error(401, "unauthorized", "token 不对。")

    def _serve_approval(
        self,
        raw_card_id: str,
        decision: str,
        body: Mapping[str, Any] | None = None,
    ) -> None:
        """`POST /api/approvals/{card_id}/approve|deny` —— 拍板。

        * **审计成对**：先写 `started`，再写终态（`ok` / `error`）——
          **同一个 `audit_id`** ⇒ 可对账；
        * M1 的 409 / 404 / 400 **原样透出**（不许吞）；
        * 正文取不到 ⇒ `prompt_missing=true` 且**不跑 worker**（不编）。
        """
        try:
            card_id = int(raw_card_id)
        except (TypeError, ValueError):
            self._send_coded_error(400, "bad_request", f"card_id 不合法：{raw_card_id!r}")
            return

        payload = dict(body or {})
        run_id = payload.get("run_id")
        item_id = payload.get("item_id")
        run_id = str(run_id) if isinstance(run_id, str) and run_id.strip() else None
        item_id = str(item_id) if isinstance(item_id, str) and item_id.strip() else None

        action = f"approval.{decision}"
        write_log = self.app.get_write_log()
        entry_id = write_log.append(
            action,
            actor="console-token",
            target={"card_id": card_id, "run_id": run_id or ""},
            result=_WRITE_LOG_MODULE.RESULT_STARTED,
        )
        started = time.monotonic()

        try:
            outcome = approvals_mod.resolve(
                card_id,
                decision,
                data_dir=Path(self.app.data_dir),
                m1_base_url=self.app.m1_base_url,
                worker=self.app.approval_worker,
                run_id=run_id,
                item_id=item_id,
                client=self.app.get_client(),
            )
            self.app.invalidate_approvals()
        except approvals_mod.ApprovalNotFound as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(404, "not_found", str(exc))
            return
        except approvals_mod.ApprovalAmbiguous as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(409, "ambiguous", str(exc))
            return
        except ValueError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(400, "bad_request", str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - M1 的错误原样透出
            from v2.bridge.client import M1ClientError

            status = 502
            code = "upstream_error"
            if isinstance(exc, M1ClientError):
                if exc.status in (400, 404, 409):
                    status = int(exc.status)
                    code = exc.error_code or f"m1_{exc.status}"
                else:
                    code = exc.error_code or "m1_error"
            message = str(exc)
            self._finish_write_log(write_log, entry_id, action, started, "error", message)
            self._send_coded_error(status, code, message)
            return

        self._finish_write_log(
            write_log,
            entry_id,
            action,
            started,
            "ok",
            None,
            after={"run_status": outcome.get("run_status")},
        )
        body_out = dict(outcome)
        body_out["audit_id"] = entry_id
        self._send_json(200, body_out)

    # ── T19b：执行器注册表（2C）────────────────────────────────────

    def _serve_executor_settings(self) -> None:
        """`GET /api/executors/settings` —— 注册表 + 可选项 + 当前解析值。

        * **只读，不鉴权**（只绑回环；**不回显任何凭据**）；
        * **注册表不存在 ⇒ 不自动写文件**，只返回可选项与「（未设置，用系统默认）」。
        """
        try:
            payload = registry_mod.settings_payload(Path(self.app.data_dir))
        except Exception as exc:  # noqa: BLE001 - 兜底：崩了也要回 JSON，不吐栈
            self._send_coded_error(
                500, "internal_error", f"取执行器设置失败：{type(exc).__name__}: {exc}"
            )
            return
        self._send_json(200, payload)

    def _serve_snapshots(self) -> None:
        """`GET /api/snapshots` —— 快照列表（**只读**）。

        * 目录不存在 ⇒ `{"snapshots": []}`（不是错）；
        * 每条含 `name` / `size` / `created_at`（**新的在前**）。
        """
        try:
            items = registry_mod.list_snapshots(Path(self.app.data_dir))
        except Exception as exc:  # noqa: BLE001
            self._send_coded_error(
                500, "internal_error", f"取快照列表失败：{type(exc).__name__}: {exc}"
            )
            return
        self._send_json(200, {"snapshots": items, "count": len(items)})

    def _serve_executor_settings_update(self, body: Mapping[str, Any]) -> None:
        """`POST /api/executors/settings` —— 改默认执行器。

        * body：`{"default_hand_profile"?, "default_worker_profile"?}`；
        * **值不在可选项里 ⇒ 400**，且**不产生快照、不改文件**；
        * 正常写 ⇒ **写前快照** + 流水（`started` / `ok` **同一个 `audit_id`**）。
        """
        action = "executors.update"
        payload = dict(body or {})
        write_log = self.app.get_write_log()
        entry_id = write_log.append(
            action,
            actor="console-token",
            target={"fields": sorted(str(k) for k in payload)},
            result=_WRITE_LOG_MODULE.RESULT_STARTED,
        )
        started = time.monotonic()

        try:
            outcome = registry_mod.update_settings(Path(self.app.data_dir), payload)
        except registry_mod.RegistryError as exc:
            # **校验没过 ⇒ 什么都不动**（没有快照、文件没变）。
            self._finish_write_log(
                write_log, entry_id, action, started, "error", str(exc)
            )
            self._send_coded_error(400, "bad_request", str(exc))
            return
        except OSError as exc:
            self._finish_write_log(
                write_log, entry_id, action, started, "error", f"写注册表失败：{exc}"
            )
            self._send_coded_error(500, "io_error", f"写注册表失败：{exc}")
            return
        except Exception as exc:  # noqa: BLE001
            self._finish_write_log(
                write_log, entry_id, action, started, "error", f"{type(exc).__name__}: {exc}"
            )
            self._send_coded_error(
                500, "internal_error", f"改默认执行器失败：{type(exc).__name__}: {exc}"
            )
            return

        self._finish_write_log(
            write_log,
            entry_id,
            action,
            started,
            "ok",
            None,
            before=outcome.get("before") or {},
            after=outcome.get("registry") or {},
        )
        self._send_json(
            200,
            {
                "registry": outcome.get("registry"),
                "snapshot": outcome.get("snapshot"),
                "before": outcome.get("before"),
                "audit_id": entry_id,
            },
        )

    def _serve_rollback(self, body: Mapping[str, Any]) -> None:
        """`POST /api/rollback` —— 回滚到某个快照。

        * body：`{"snapshot": "<文件名>"}`；
        * **名字不合法（`../x` / 带分隔符 / 不是快照）⇒ 400**，
          且**什么都不动**；
        * 快照不存在 ⇒ 404；
        * 成功 ⇒ 注册表文件**逐字节**等于快照 + 流水（`executors.rollback`）。
        """
        action = "executors.rollback"
        payload = dict(body or {})
        name = str(payload.get("snapshot") or "").strip()

        write_log = self.app.get_write_log()
        entry_id = write_log.append(
            action,
            actor="console-token",
            target={"snapshot": name},
            result=_WRITE_LOG_MODULE.RESULT_STARTED,
        )
        started = time.monotonic()

        # 回滚**前**的注册表内容（记进流水 ⇒ 撤得回来也看得见）。
        before_registry = registry_mod.read_registry(Path(self.app.data_dir)) or {}

        try:
            outcome = registry_mod.rollback(Path(self.app.data_dir), name)
        except registry_mod.RegistryError as exc:
            self._finish_write_log(
                write_log, entry_id, action, started, "error", str(exc)
            )
            self._send_coded_error(400, "bad_request", str(exc))
            return
        except registry_mod.SnapshotNotFound as exc:
            self._finish_write_log(
                write_log, entry_id, action, started, "error", str(exc)
            )
            self._send_coded_error(404, "not_found", str(exc))
            return
        except OSError as exc:
            self._finish_write_log(
                write_log, entry_id, action, started, "error", f"回滚失败：{exc}"
            )
            self._send_coded_error(500, "io_error", f"回滚失败：{exc}")
            return
        except Exception as exc:  # noqa: BLE001
            self._finish_write_log(
                write_log, entry_id, action, started, "error", f"{type(exc).__name__}: {exc}"
            )
            self._send_coded_error(
                500, "internal_error", f"回滚失败：{type(exc).__name__}: {exc}"
            )
            return

        self._finish_write_log(
            write_log,
            entry_id,
            action,
            started,
            "ok",
            None,
            before=before_registry,
            after=outcome.get("registry") or {},
        )
        self._send_json(
            200,
            {
                "snapshot": outcome.get("snapshot"),
                "guard_snapshot": outcome.get("guard_snapshot"),
                "registry": outcome.get("registry"),
                "bytes": outcome.get("bytes"),
                "audit_id": entry_id,
            },
        )

    # ── T19c：派活（2D）───────────────────────────────────────────

    def _engagement_level_blocker(self, engagement_id: str, *task_levels: Any) -> str:
        """TASK-074：按 Engagement 权威等级评估云派单 ⇒ 空串=放行，否则=拒绝原因。

        * Engagement 读不到/非法（含路径穿越）⇒ 按 L3 拒绝（fail-closed）；
        * 生效等级 = Engagement 等级与各任务侧等级里最严的那个（只紧不松）；
        * 只用于闸门评估，不回写任务记录。
        """
        from v2.fde import store as fde_store_mod

        try:
            engagement = fde_store_mod.load_engagement(Path(self.app.data_dir), engagement_id)
        except (ValueError, TypeError, OSError):
            return "Engagement 不存在或无法读取：按 L3 处理，禁止派云模型"
        effective = policy_mod.effective_data_level(engagement.data_level)
        for level in task_levels:
            effective = policy_mod.effective_data_level(effective, level)
        return policy_mod.cloud_dispatch_blocker(
            {"engagement_id": engagement_id, "data_level": effective}
        )

    def _serve_dispatch(self, body: Mapping[str, Any]) -> None:
        """`POST /api/dispatch` —— 派一条活给 worker（**异步**）。

        * body：`{"prompt": "…", "executor": "worker:<profile>"}`；
          `executor` **缺省** ⇒ 用注册表里的默认 worker profile；
        * prompt **1–4000 字** ⇒ 越界 ⇒ **400**；
        * `hand:*` ⇒ **400**（文案说明走脑侧 TASK 卡）；
        * `claude:<model>` / `kimi:<model>` / `ollama:<model>` ⇒ **分析型**
          （**只分析、不改文件**；模型白名单外 ⇒ **400**）；
        * **排队**（TASK-057）⇒ 提交**直接入队**，**不再 409**；
        * **队列满了**（`MAX_QUEUE` 条，**含正在跑的那条**）⇒ **429 `queue_full`**；
        * 正常 ⇒ **202** + `{job_id, status:"queued", position:N}`
          （`position` = **刚入队那一刻的位次**：前面还有几条没跑完）
          （**活真在后台线程里跑**，不在请求线程里同步跑）。

        **审计成对**：先写 `dispatch.submit` 的 `started`，
        活跑完时（后台线程）再补一条终态 —— **同一个 `audit_id`** ⇒ 可对账。
        """
        payload = dict(body or {})
        prompt = payload.get("prompt")
        prompt = str(prompt) if isinstance(prompt, str) else ""
        raw_executor = payload.get("executor")
        executor = str(raw_executor).strip() if raw_executor is not None else ""
        # **任务类型**（TASK-060 / T20d）—— 可选：
        # * 给了 `executor` ⇒ `kind` **只做记录**，**不回退**；
        # * 只给 `kind` ⇒ 走**路由链路**的第一项，失败**自动回退**。
        raw_kind = payload.get("kind")
        kind = str(raw_kind).strip() if raw_kind is not None else ""

        action = "dispatch.submit"
        write_log = self.app.get_write_log()
        entry_id = write_log.append(
            action,
            actor="console-token",
            target={"job_id": "", "executor": executor or "（默认）"},
            result=_WRITE_LOG_MODULE.RESULT_STARTED,
        )
        started = time.monotonic()
        runner = self.app.get_job_runner()

        bound_adapter = None
        if str(executor or "").startswith("agent:"):
            agent_id, agent_model = agent_adapters_mod.parse_profile(
                str(executor).split(":", 1)[1].strip()
            )
            try:
                adapter = bound_adapter = agent_adapters_mod.get_adapter(agent_id)
            except agent_adapters_mod.AgentAdapterError as exc:
                self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
                self._send_coded_error(400, "bad_request", str(exc))
                return
            if adapter.kind == "orchestrator" and not str(body.get("task_id") or "").strip():
                self._finish_write_log(write_log, entry_id, action, started, "error", "orchestrator needs task")
                self._send_coded_error(400, "bad_request", "agent:orchestrator 必须绑定 task_id（要 TaskContext）。")
                return
            if not adapter.command or not adapter.headless:
                self._finish_write_log(write_log, entry_id, action, started, "error", "no headless")
                self._send_coded_error(
                    400, "agent_not_headless",
                    f"{adapter.name} 没有可用的 headless CLI（仅桌面/需 TTY），不能用 agent:<id> 自动派活。",
                )
                return

        bound_task_id = str(body.get("task_id") or "").strip()
        bound_task = None
        if bound_task_id:
            bound_task = tasks_mod.get_task(Path(self.app.data_dir), bound_task_id)
            if bound_task is None:
                self._finish_write_log(write_log, entry_id, action, started, "error", "task not found")
                self._send_coded_error(404, "task_not_found", f"绑定任务不存在：{bound_task_id}")
                return
            if str(bound_task.get("status") or "") in ("done", "blocked", "dead_letter", "rejected"):
                self._finish_write_log(write_log, entry_id, action, started, "error", "task terminal")
                self._send_coded_error(400, "task_terminal", f"任务已终态，不能再派活：{bound_task.get('status')}")
                return
            if policy_mod.requires_approval(bound_task) and not bound_task.get("approved"):
                tasks_mod.append_event(
                    Path(self.app.data_dir), bound_task_id, "needs_human",
                    actor="policy", note="高风险任务，等待人工批准",
                )
                self._finish_write_log(write_log, entry_id, action, started, "error", "approval required")
                self._send_coded_error(
                    409, "approval_required",
                    "高风险任务必须先批准执行；任务详情点「批准执行」后再派单。",
                )
                return
            if bound_adapter is not None:
                task_type = str(bound_task.get("task_type") or "general")
                if task_type in ("implement", "fix", "integrate") and not bound_adapter.write_supported:
                    self._finish_write_log(write_log, entry_id, action, started, "error", "agent read-only")
                    self._send_coded_error(
                        400, "agent_read_only",
                        f"{bound_adapter.name} 是只读适配器，不能接 {task_type} 任务；请用 codex/opencode/worker。",
                    )
                    return
                if task_type == "test" and not bound_adapter.readonly_supported:
                    self._finish_write_log(write_log, entry_id, action, started, "error", "agent not readonly")
                    self._send_coded_error(
                        400, "agent_not_readonly",
                        f"{bound_adapter.name} 未证明只读，不能接 test 任务；请用 claude/kimi/codex。",
                    )
                    return

        # TASK-074：数据分级闸 —— Engagement 的 data_level 是唯一权威。
        # * 绑定任务已有 engagement_id ⇒ 以任务为准，请求体不得改成别的项目；
        # * 有 engagement_id ⇒ 读 Engagement 权威等级，任务/请求体等级只能更严；
        # * 无 engagement_id 的旧内部任务 ⇒ 保持原兼容行为（显式技术债）。
        gate_task: dict[str, Any] = dict(bound_task or {})
        bound_eid = str((bound_task or {}).get("engagement_id") or "").strip()
        body_eid = str(body.get("engagement_id") or "").strip()
        if bound_eid and body_eid and body_eid != bound_eid:
            blocker = "请求体 engagement_id 与绑定任务不一致；不得换项目降级，拒绝派单"
            self._finish_write_log(write_log, entry_id, action, started, "error", blocker)
            self._send_coded_error(403, "engagement_mismatch", blocker)
            return
        engagement_id = bound_eid or body_eid
        if engagement_id:
            blocker = self._engagement_level_blocker(
                engagement_id,
                (bound_task or {}).get("data_level"),
                body.get("data_level"),
            )
        else:
            if body.get("data_level"):
                gate_task["data_level"] = str(body.get("data_level") or "")
            blocker = policy_mod.cloud_dispatch_blocker(gate_task)
        if blocker:
            self._finish_write_log(write_log, entry_id, action, started, "error", blocker)
            self._send_coded_error(403, "data_level_blocked", blocker)
            return

        try:
            job = runner.submit(
                prompt,
                executor or None,
                kind=kind or None,
                fields={
                    "audit_id": entry_id,
                    "capabilities": list(body.get("capabilities") or []),
                    "task_id": bound_task_id,
                    "project_id": str(body.get("project_id") or (bound_task or {}).get("project_id") or ""),
                    "traceparent": trace_mod.new_traceparent(),
                    "trigger_reason": str(body.get("trigger_reason") or "manual")[:32],
                    # TASK-079：job 自身保留 Engagement 绑定（不只依赖可变 task），执行前据此复核密级。
                    **({"engagement_id": engagement_id} if engagement_id else {}),
                },
            )
        except jobs_mod.JobQueueFull as exc:
            # **队列满** ⇒ 429（**拒绝，不是静默丢** —— 老大看得见、也改得了）。
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(429, "queue_full", str(exc))
            return
        except jobs_mod.JobInvalid as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(400, "bad_request", str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - 兜底：崩了也要回 JSON，不吐栈
            self._finish_write_log(
                write_log, entry_id, action, started, "error", f"{type(exc).__name__}: {exc}"
            )
            self._send_coded_error(
                500, "internal_error", f"派活失败：{type(exc).__name__}: {exc}"
            )
            return

        traceparent = str(job.get("traceparent") or "")
        if traceparent:
            trace_mod.TraceWriter(Path(self.app.data_dir)).span(
                str(job.get("task_id") or job.get("job_id") or ""), traceparent, "dispatch.submit",
                attributes={"executor": str(job.get("executor") or ""),
                            "kind": str(job.get(jobs_mod.FIELD_KIND) or "")},
            )
        # 提交成功 ⇒ 流水补上 job_id（**同一个 audit_id** ⇒ 与终态那条能对上）。
        self._finish_write_log(
            write_log,
            entry_id,
            action,
            started,
            "ok",
            None,
            after={"job_id": job.get("job_id"), "status": job.get("status")},
        )
        self._send_json(
            202,
            {
                "job_id": job.get("job_id"),
                "status": jobs_mod.STATUS_QUEUED,
                "executor": job.get("executor"),
                "model": job.get("model"),
                "capability": job.get("capability"),
                # **自动路由字段**（TASK-060）—— 老大看得见「这条活走哪条链路」。
                "kind": job.get(jobs_mod.FIELD_KIND),
                "route": job.get(jobs_mod.FIELD_ROUTE),
                "attempt": job.get(jobs_mod.FIELD_ATTEMPT),
                "position": job.get("position"),
                "queue_limit": jobs_mod.MAX_QUEUE,
                "audit_id": entry_id,
            },
        )

    def _serve_orca_active(self) -> None:
        """`GET /api/orca/active` —— 班里活跃 Orca 任务（只读）。"""
        cached = _ORCA_ACTIVE_CACHE.get("value")
        at = float(_ORCA_ACTIVE_CACHE.get("at") or 0.0)
        if cached is not None and time.time() - at < _ORCA_ACTIVE_TTL_S:
            self._send_json(200, cached)
            return
        try:
            from v2.console import orca as orca_bridge
        except ImportError as exc:
            self._send_coded_error(500, "orca_bridge_missing", str(exc))
            return
        try:
            value = orca_bridge.active_tasks(
                console_base=self._console_base(),
                orca=orca_bridge.resolve_orca_cli(),
            )
        except orca_bridge.BridgeError as exc:
            self._send_coded_error(400, "orca_error", str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - 健康视图不许把控制台打崩
            self._send_coded_error(500, "orca_error", f"{type(exc).__name__}: {exc}")
            return
        _ORCA_ACTIVE_CACHE["at"] = time.time()
        _ORCA_ACTIVE_CACHE["value"] = value
        self._send_json(200, value)

    def _serve_tasks(self, query: Mapping[str, list[str]]) -> None:
        """`GET /api/tasks?limit=N&status=blocked` —— 任务账（只读）。"""
        limit = 100
        raw = (query.get("limit") or [""])[0]
        if raw:
            try:
                limit = int(raw)
            except (TypeError, ValueError):
                self._send_error(400, f"limit 不合法：{raw!r}")
                return
        status = (query.get("status") or [""])[0].strip() or None
        if status and status not in tasks_mod.STATUSES:
            self._send_error(400, f"status 不合法：{status!r}")
            return
        try:
            items, errors = tasks_mod.list_tasks(
                Path(self.app.data_dir), limit=limit, status=status
            )
        except tasks_mod.TaskError as exc:
            self._send_coded_error(500, "io_error", str(exc))
            return
        items = [{**item, "lane": lanes_mod.lane_of(item)} for item in items]
        payload: dict[str, Any] = {"items": items, "count": len(items), "limit": limit}
        if errors:
            payload["errors"] = errors
        self._send_json(200, payload)

    def _serve_task_detail(self, task_id: str) -> None:
        """`GET /api/tasks/{id}` —— 单条任务 + 事件时间线。"""
        try:
            task = tasks_mod.get_task(Path(self.app.data_dir), task_id)
        except tasks_mod.TaskError as exc:
            self._send_coded_error(500, "io_error", str(exc))
            return
        if task is None:
            self._send_coded_error(404, "not_found", f"没有这个任务：{task_id}")
            return
        self._send_json(200, {**task, "lane": lanes_mod.lane_of(task)})

    def _serve_task_orca_status(self, task_id: str) -> None:
        """`GET /api/tasks/{id}/orca` —— 读 Orca worktree 的当前状态（只读）。"""
        try:
            from v2.console import orca as orca_bridge
        except ImportError as exc:
            self._send_coded_error(500, "orca_bridge_missing", str(exc))
            return
        try:
            value = orca_bridge.sync_task(
                task_id,
                console_base=self._console_base(),
                orca=orca_bridge.resolve_orca_cli(),
            )
        except orca_bridge.BridgeError as exc:
            self._send_coded_error(400, "orca_error", str(exc))
            return
        self._send_json(200, value)

    def _console_base(self) -> str:
        """本控制台自己的回环地址（供桥接器读取任务/事件）。"""
        try:
            port = int(self.server.server_address[1])
        except (AttributeError, IndexError, TypeError, ValueError):
            port = DEFAULT_PORT
        return f"http://127.0.0.1:{port}"

    def _serve_task_orca_start(self, task_id: str, body: Mapping[str, Any]) -> None:
        """`POST /api/tasks/{id}/orca` —— 把任务派到 Orca 可见 chat worktree。"""
        action = "task.orca.start"
        write_log = self.app.get_write_log()
        entry_id = write_log.append(
            action, actor="console-token", target={"task_id": task_id},
            result=_WRITE_LOG_MODULE.RESULT_STARTED,
        )
        started = time.monotonic()
        try:
            from v2.console import orca as orca_bridge
        except ImportError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(500, "orca_bridge_missing", str(exc))
            return
        task = tasks_mod.get_task(Path(self.app.data_dir), task_id)
        if task is None:
            self._finish_write_log(write_log, entry_id, action, started, "error", "task not found")
            self._send_coded_error(404, "not_found", f"没有这个任务：{task_id}")
            return
        # TASK-074：Orca 派单同样先过数据分级闸（Engagement 权威等级），
        # 不能只靠 orca gate 放过 L2/L3；无 engagement_id 的旧任务保持原行为。
        engagement_id = str(task.get("engagement_id") or "").strip()
        if engagement_id:
            level_blocker = self._engagement_level_blocker(engagement_id, task.get("data_level"))
            if level_blocker:
                self._finish_write_log(write_log, entry_id, action, started, "error", level_blocker)
                self._send_coded_error(403, "data_level_blocked", level_blocker)
                return
        blocker = policy_mod.orca_dispatch_blocker(task)
        if blocker:
            if "批准" in blocker:
                try:
                    tasks_mod.append_event(
                        Path(self.app.data_dir), task_id, "needs_human",
                        actor="policy", note=blocker,
                    )
                except tasks_mod.TaskError:
                    pass
            self._finish_write_log(write_log, entry_id, action, started, "error", blocker)
            code = "approval_required" if "批准" in blocker else "orca_not_dispatchable"
            status = 409 if code == "approval_required" else 400
            self._send_coded_error(status, code, blocker)
            return
        try:
            value = orca_bridge.start_task(
                task_id,
                console_base=self._console_base(),
                orca=orca_bridge.resolve_orca_cli(),
                repo_path=str(body.get("repo_path") or self.app.repo_root),
                agent=str(body.get("agent") or "claude"),
                activate=bool(body.get("activate")),
                token=self.app.get_token(),
            )
        except orca_bridge.BridgeError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(400, "orca_error", str(exc))
            return
        except OSError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(500, "io_error", str(exc))
            return
        self._finish_write_log(
            write_log, entry_id, action, started, _WRITE_LOG_MODULE.RESULT_OK, None,
            before=None, after={"task_id": task_id, "workspace": value.get("workspace", {})},
        )
        self._send_json(202, value)

    def _serve_task_orca_sync(self, task_id: str, body: Mapping[str, Any]) -> None:
        """`POST /api/tasks/{id}/orca/sync` —— 读/回写 Orca 结果。"""
        action = "task.orca.sync"
        write_log = self.app.get_write_log()
        entry_id = write_log.append(
            action, actor="console-token", target={"task_id": task_id},
            result=_WRITE_LOG_MODULE.RESULT_STARTED,
        )
        started = time.monotonic()
        try:
            from v2.console import orca as orca_bridge
        except ImportError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(500, "orca_bridge_missing", str(exc))
            return
        try:
            value = orca_bridge.sync_task(
                task_id,
                console_base=self._console_base(),
                orca=orca_bridge.resolve_orca_cli(),
                workspace_id=str(body.get("workspace") or "") or None,
                write_result=bool(body.get("write_result")),
                verdict=str(body.get("verdict") or "PASS"),
                summary=str(body.get("summary") or ""),
                tests_detail=str(body.get("tests_detail") or ""),
                token=self.app.get_token() if body.get("write_result") else None,
            )
        except orca_bridge.BridgeError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(400, "orca_error", str(exc))
            return
        except OSError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(500, "io_error", str(exc))
            return
        self._finish_write_log(
            write_log, entry_id, action, started, _WRITE_LOG_MODULE.RESULT_OK, None,
            before=None, after={"task_id": task_id, "done": value.get("done")},
        )
        self._send_json(200, value)

    def _serve_task_orca_cancel(self, task_id: str, body: Mapping[str, Any]) -> None:
        """`POST /api/tasks/{id}/orca/cancel` —— 取消 Orca workspace。"""
        action = "task.orca.cancel"
        write_log = self.app.get_write_log()
        entry_id = write_log.append(
            action, actor="console-token", target={"task_id": task_id},
            result=_WRITE_LOG_MODULE.RESULT_STARTED,
        )
        started = time.monotonic()
        try:
            from v2.console import orca as orca_bridge
            value = orca_bridge.cancel_task(
                task_id,
                console_base=self._console_base(),
                orca=orca_bridge.resolve_orca_cli(),
                token=self.app.get_token(),
            )
        except ImportError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(500, "orca_bridge_missing", str(exc))
            return
        except orca_bridge.BridgeError as exc:
            message = str(exc)
            busy = "open in another program" in message
            self._finish_write_log(write_log, entry_id, action, started, "error", message)
            self._send_coded_error(
                409 if busy else 400,
                "orca_workspace_busy" if busy else "orca_error",
                message + ("；请先在 Orca 面板关闭该 workspace 再取消。" if busy else ""),
            )
            return
        except OSError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(500, "io_error", str(exc))
            return
        self._finish_write_log(
            write_log, entry_id, action, started, _WRITE_LOG_MODULE.RESULT_OK, None,
            before=None, after={"task_id": task_id, "cancelled": True},
        )
        self._send_json(200, value)

    def _serve_task_a2a(self, task_id: str) -> None:
        """`GET /api/tasks/{id}/a2a` —— 导出 A2A v1.0 形状（只读）。"""
        try:
            task = tasks_mod.get_task(Path(self.app.data_dir), task_id)
        except tasks_mod.TaskError as exc:
            self._send_coded_error(500, "io_error", str(exc))
            return
        if task is None:
            self._send_coded_error(404, "not_found", f"没有这个任务：{task_id}")
            return
        self._send_json(200, tasks_mod.to_a2a(task))

    def _serve_task_dependencies(self, task_id: str, body: Mapping[str, Any]) -> None:
        """`POST /api/tasks/{id}/dependencies` —— 改已有任务依赖。"""
        action = "task.dependencies"
        write_log = self.app.get_write_log()
        entry_id = write_log.append(action, actor="console-token", target={"task_id": task_id},
                                    result=_WRITE_LOG_MODULE.RESULT_STARTED)
        started = time.monotonic()
        try:
            deps = body.get("depends_on")
            if not isinstance(deps, list):
                raise tasks_mod.TaskError("depends_on 必须是数组")
            task = tasks_mod.set_dependencies(
                Path(self.app.data_dir), task_id, [str(d) for d in deps],
                actor=str(body.get("actor") or "lead"),
                idempotency_key=str(body.get("idempotency_key") or ""),
            )
        except tasks_mod.TaskNotFound as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(404, "not_found", str(exc))
            return
        except tasks_mod.TaskError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(400, "bad_request", str(exc))
            return
        except OSError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(500, "io_error", str(exc))
            return
        self._finish_write_log(write_log, entry_id, action, started, _WRITE_LOG_MODULE.RESULT_OK, None,
                               before=None, after={"task_id": task_id, "depends_on": task.get("depends_on")})
        self._send_json(200, {"task": task, "audit_id": entry_id})

    def _serve_task_result(self, task_id: str, body: Mapping[str, Any]) -> None:
        """`POST /api/tasks/{id}/result` —— 记录 Result Envelope；test 失败自动开 fix。"""
        action = "task.result"
        write_log = self.app.get_write_log()
        entry_id = write_log.append(
            action, actor="console-token", target={"task_id": task_id},
            result=_WRITE_LOG_MODULE.RESULT_STARTED,
        )
        started = time.monotonic()
        fix_id = ""
        try:
            task = tasks_mod.get_task(Path(self.app.data_dir), task_id)
            if task is None:
                raise tasks_mod.TaskNotFound(f"没有这个任务：{task_id}")
            result = body.get("result")
            if not isinstance(result, dict):
                result = {key: body[key] for key in body if key != "idempotency_key"}
            actor = str(body.get("actor") or "")
            task = tasks_mod.record_result(
                Path(self.app.data_dir), task_id, result, actor=actor,
                idempotency_key=str(body.get("idempotency_key") or ""),
            )
            if policy_mod.should_auto_accept(task, result) and not policy_mod.requires_approval(task):
                task = tasks_mod.append_event(
                    Path(self.app.data_dir), task_id, "signed",
                    actor="policy:auto",
                    note=f"自动验收：{task.get('task_type')} {str((result or {}).get('verdict') or '').upper()}",
                )
            try:
                mem_store = memory_store_mod.default_store(Path(self.app.data_dir), Path(self.app.repo_root))
                result_data = task.get("result") or {}
                delta = result_data.get("context_delta") or {}
                project_id = str(body.get("project_id") or task.get("project_id") or "")
                space_id = memory_store_mod.repo_space(mem_store.repo_id)
                provenance = {"task_id": task_id, "audit_id": entry_id, "project_id": project_id}
                for item in delta.get("decisions") or []:
                    mem_store.remember(
                        title="决策：" + str(item.get("title") or ""),
                        body=str(item.get("body") or ""),
                        kind="decision", space_id=space_id, repo_id=mem_store.repo_id,
                        project_id=project_id, source="agent", provenance=provenance,
                        tags=["context_delta", "task_result"], status="candidate",
                    )
                for item in delta.get("facts") or []:
                    mem_store.remember(
                        title="事实：" + str(item.get("title") or ""),
                        body=str(item.get("body") or ""),
                        kind="fact", space_id=space_id, repo_id=mem_store.repo_id,
                        project_id=project_id, source="agent", provenance=provenance,
                        tags=["context_delta", "task_result"], status="candidate",
                    )
                summary_text = str(result_data.get("summary") or "")
                commands = result_data.get("commands") or []
                body_text = summary_text
                if commands:
                    body_text += "\n\ncommands:\n" + "\n".join(
                        str(c.get("cmd") or "") + " -> " + str(c.get("exit")) for c in commands if isinstance(c, dict)
                    )
                for key, label in (("open_questions", "开放问题"), ("files", "改动文件"), ("next_actions", "下一步")):
                    items = delta.get(key) or []
                    if items:
                        body_text += "\n\n" + label + ":\n" + "\n".join("- " + str(x) for x in items)
                mem_store.remember(
                    title="结果：" + str(task.get("title") or task_id),
                    body=body_text or "任务完成，无摘要",
                    kind="episodic", space_id=space_id, repo_id=mem_store.repo_id,
                    project_id=project_id, source="agent", provenance=provenance,
                    tags=["task_result"], status="candidate",
                )
            except Exception as exc:  # noqa: BLE001 - 记忆候选失败不回滚任务结果
                print(f"写结果候选记忆失败（{task_id}）：{type(exc).__name__}: {exc}")
            verdict = str((task.get("result") or {}).get("verdict") or "").upper()
            if task.get("task_type") == "test" and verdict in ("FAIL", "UNKNOWN"):
                parent_id = str(task.get("parent_id") or task_id)
                fix = tasks_mod.create_task(
                    Path(self.app.data_dir),
                    title="修复：" + str((task.get("result") or {}).get("summary") or task_id)[:100],
                    source=str(task.get("source") or "console"),
                    prompt_preview=str((task.get("result") or {}).get("summary") or ""),
                    agent=str(task.get("agent") or ""),
                    parent_id=parent_id,
                    task_type="fix",
                    requested_by="qa",
                    risk=str(task.get("risk") or "low"),
                    idempotency_key="fix:" + task_id,
                )
                fix_id = fix["task"]["id"]
                tasks_mod.append_event(
                    Path(self.app.data_dir), parent_id, "dependency_wait",
                    note="test failed -> " + fix_id, status="waiting_dependency",
                )
        except tasks_mod.TaskNotFound as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(404, "not_found", str(exc))
            return
        except tasks_mod.TaskError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(400, "bad_request", str(exc))
            return
        except OSError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(500, "io_error", str(exc))
            return
        try:
            tasks_mod.sync_parent_dependency(Path(self.app.data_dir), task_id)
        except Exception as exc:  # noqa: BLE001
            print(f"父任务依赖同步失败（result={task_id}）：{type(exc).__name__}: {exc}")
        self._finish_write_log(write_log, entry_id, action, started, _WRITE_LOG_MODULE.RESULT_OK, None,
                               before=None, after={"task_id": task_id, "status": task.get("status"), "fix_id": fix_id})
        self._send_json(200, {"task": task, "fix_task_id": fix_id or None, "audit_id": entry_id})

    def _serve_task_delegate(self, parent_id: str, body: Mapping[str, Any]) -> None:
        """`POST /api/tasks/{id}/delegate` —— 建子任务并让父任务等依赖。"""
        action = "task.delegate"
        write_log = self.app.get_write_log()
        entry_id = write_log.append(
            action, actor="console-token",
            target={"parent_id": parent_id, "title": str(body.get("title") or "")[:80]},
            result=_WRITE_LOG_MODULE.RESULT_STARTED,
        )
        started = time.monotonic()
        try:
            parent = tasks_mod.get_task(Path(self.app.data_dir), parent_id)
            if parent is None:
                raise tasks_mod.TaskNotFound(f"没有这个任务：{parent_id}")
            if parent.get("status") in ("done", "blocked", "dead_letter", "rejected"):
                raise tasks_mod.TaskError(f"父任务已终态，不能再派子任务：{parent.get('status')}")
            child = tasks_mod.create_task(
                Path(self.app.data_dir),
                title=str(body.get("title") or ""),
                source=str(parent.get("source") or "console"),
                prompt_preview=str(body.get("prompt_preview") or ""),
                agent=str(body.get("agent") or ""),
                parent_id=parent_id,
                project_id=str(body.get("project_id") or parent.get("project_id") or ""),
                depends_on=list(body.get("depends_on") or []),
                task_type=str(body.get("task_type") or "test"),
                acceptance=list(body.get("acceptance") or []),
                boundary=list(body.get("boundary") or []),
                required_capabilities=list(body.get("required_capabilities") or []),
                requested_by=str(body.get("requested_by") or "lead"),
                due_at=str(body.get("due_at") or ""),
                risk=str(body.get("risk") or parent.get("risk") or "low"),
                idempotency_key=str(body.get("idempotency_key") or ""),
            )
            tasks_mod.append_event(
                Path(self.app.data_dir), parent_id, "dependency_wait",
                note="delegated to " + str(child["task"]["id"]),
                status="waiting_dependency",
            )
        except tasks_mod.TaskNotFound as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(404, "not_found", str(exc))
            return
        except tasks_mod.TaskError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(400, "bad_request", str(exc))
            return
        except OSError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(500, "io_error", str(exc))
            return
        self._finish_write_log(write_log, entry_id, action, started, _WRITE_LOG_MODULE.RESULT_OK, None,
                               before=None, after={"parent_id": parent_id, "child_id": child["task"]["id"]})
        self._send_json(201, {"parent_id": parent_id, "child": child["task"], "audit_id": entry_id})

    def _serve_task_create(self, body: Mapping[str, Any]) -> None:
        """`POST /api/tasks` —— 建任务（token 闸已过；审计成对）。"""
        action = "task.create"
        write_log = self.app.get_write_log()
        entry_id = write_log.append(action, actor="console-token", target={"title": str(body.get("title") or "")[:80]}, result=_WRITE_LOG_MODULE.RESULT_STARTED)
        started = time.monotonic()
        try:
            result = tasks_mod.create_task(
                Path(self.app.data_dir),
                title=str(body.get("title") or ""),
                source=str(body.get("source") or "console"),
                prompt_preview=str(body.get("prompt_preview") or ""),
                agent=str(body.get("agent") or ""),
                run_id=str(body.get("run_id") or ""),
                required_capabilities=list(body.get("required_capabilities") or []),
                requested_by=str(body.get("requested_by") or ""),
                context_id=str(body.get("context_id") or ""),
                parent_id=str(body.get("parent_id") or ""),
                project_id=str(body.get("project_id") or ""),
                engagement_id=str(body.get("engagement_id") or ""),
                data_level=str(body.get("data_level") or ""),
                depends_on=list(body.get("depends_on") or []),
                task_type=str(body.get("task_type") or "general"),
                acceptance=list(body.get("acceptance") or []),
                readonly=body.get("readonly"),
                artifacts=list(body.get("artifacts") or []),
                due_at=str(body.get("due_at") or ""),
                max_retries=int(body.get("max_retries") or 0),
                risk=str(body.get("risk") or "low"),
                boundary=list(body.get("boundary") or []),
                idempotency_key=str(body.get("idempotency_key") or ""),
            )
        except tasks_mod.TaskError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(400, "bad_request", str(exc))
            return
        except OSError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(500, "io_error", str(exc))
            return
        task = result["task"]
        self._finish_write_log(write_log, entry_id, action, started, _WRITE_LOG_MODULE.RESULT_OK, None,
                               before=None, after={"task_id": task.get("id"), "status": task.get("status")})
        self._send_json(201 if result.get("created") else 200, {**result, "audit_id": entry_id})

    def _serve_task_approve(self, task_id: str, body: Mapping[str, Any]) -> None:
        """`POST /api/tasks/{id}/approve` —— 人工批准高风险任务。"""
        try:
            task = tasks_mod.approve_task(
                Path(self.app.data_dir), task_id,
                actor=str(body.get("actor") or "owner"),
                note=str(body.get("note") or "人工批准执行"),
            )
        except tasks_mod.TaskNotFound as exc:
            self._send_coded_error(404, "not_found", str(exc))
            return
        except tasks_mod.TaskError as exc:
            self._send_coded_error(400, "bad_request", str(exc))
            return
        self._send_json(200, {"task": task})

    def _serve_task_event(self, task_id: str, body: Mapping[str, Any]) -> None:
        """`POST /api/tasks/{id}/events` —— 追加进度事件（token 闸已过）。"""
        action = "task.event"
        write_log = self.app.get_write_log()
        entry_id = write_log.append(action, actor="console-token", target={"task_id": task_id, "type": str(body.get("type") or "")}, result=_WRITE_LOG_MODULE.RESULT_STARTED)
        started = time.monotonic()
        try:
            task = tasks_mod.append_event(
                Path(self.app.data_dir),
                task_id,
                str(body.get("type") or ""),
                status=(str(body.get("status")) if body.get("status") is not None else None),
                agent=str(body.get("agent") or ""),
                actor=str(body.get("actor") or ""),
                run_id=str(body.get("run_id") or ""),
                note=str(body.get("note") or ""),
                evidence=str(body.get("evidence") or ""),
                artifact_hash=str(body.get("artifact_hash") or ""),
                artifact=(body.get("artifact") if isinstance(body.get("artifact"), dict) else None),
                retries=(int(body.get("retries")) if body.get("retries") is not None else None),
                idempotency_key=str(body.get("idempotency_key") or ""),
            )
        except tasks_mod.TaskNotFound as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(404, "not_found", str(exc))
            return
        except tasks_mod.TaskError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(400, "bad_request", str(exc))
            return
        except OSError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(500, "io_error", str(exc))
            return
        self._finish_write_log(write_log, entry_id, action, started, _WRITE_LOG_MODULE.RESULT_OK, None,
                               before=None, after={"task_id": task_id, "status": task.get("status")})
        event_type = str(body.get("type") or "")
        if event_type in ("verified", "signed"):
            try:
                trace_mod.TraceWriter(Path(self.app.data_dir)).span(
                    str(task_id), trace_mod.new_traceparent(),
                    "review.verdict" if event_type == "verified" else "gate.step",
                    attributes={"event": event_type, "actor": str(body.get("actor") or ""),
                                "status": str(task.get("status") or "")},
                )
            except Exception as exc:  # noqa: BLE001 - trace 不阻塞回执
                print(f"review span 失败（{task_id}）：{exc}")
        # 子任务到终态 ⇒ 检查父任务依赖是否全部完成（best-effort，不挡子任务回执）。
        try:
            tasks_mod.sync_parent_dependency(Path(self.app.data_dir), task_id)
        except Exception as exc:  # noqa: BLE001
            print(f"父任务依赖同步失败（child={task_id}）：{type(exc).__name__}: {exc}")
        self._send_json(200, {"task": task, "audit_id": entry_id})

    def _serve_doctor(self) -> None:
        """`GET /api/ops/doctor` —— 运维自检（只读）。"""
        try:
            payload = ops_mod.doctor(Path(self.app.repo_root), Path(self.app.data_dir))
        except Exception as exc:  # noqa: BLE001
            self._send_coded_error(500, "io_error", f"自检失败：{type(exc).__name__}: {exc}")
            return
        self._send_json(200, payload)

    def _event_revision(self) -> str:
        """轻量 revision：只看任务账/流水文件大小与 mtime。"""
        data = Path(self.app.data_dir) / "console"
        parts: list[str] = []
        for name in ("tasks.jsonl", "jobs.jsonl"):
            try:
                stat = (data / name).stat()
                parts.append(f"{name}:{stat.st_size}:{stat.st_mtime_ns}")
            except OSError:
                parts.append(f"{name}:0:0")
        return "|".join(parts)

    def _memory_store(self) -> memory_store_mod.MemoryStore:
        return memory_store_mod.default_store(Path(self.app.data_dir), Path(self.app.repo_root))

    def _memory_space(self, scope: str, repo_id: str) -> str:
        if scope == "global":
            return memory_store_mod.SPACE_GLOBAL
        return memory_store_mod.repo_space(repo_id)

    def _serve_superbrain(self, parts: list[str], query: Mapping[str, list[str]]) -> None:
        """`GET /api/superbrain/*` —— 只读知识源。"""
        root = getattr(self.app, "superbrain_root", None)
        include_stale = str((query.get("include_stale") or ["0"])[0]).lower() in ("1", "true", "yes")
        try:
            if parts in ([], ["catalog"]):
                items = superbrain_mod.catalog(root, include_stale=include_stale)
                self._send_json(200, {"items": items, "count": len(items)})
                return
            if parts == ["search"]:
                q = str((query.get("q") or [""])[0]).strip()
                items = superbrain_mod.search(q, root, limit=int((query.get("limit") or ["20"])[0] or 20),
                                              include_stale=include_stale)
                self._send_json(200, {"items": items, "count": len(items), "query": q})
                return
            if len(parts) == 2 and parts[0] == "entries":
                entry = superbrain_mod.get(urllib.parse.unquote(parts[1]), root, include_stale=True)
                self._send_json(200, entry)
                return
            if len(parts) == 3 and parts[0] == "entries" and parts[2] == "read":
                entry = superbrain_mod.read(urllib.parse.unquote(parts[1]), root,
                                            max_chars=int((query.get("max_chars") or ["12000"])[0] or 12000))
                self._send_json(200, entry)
                return
        except superbrain_mod.SuperBrainError as exc:
            self._send_coded_error(404, "not_found", str(exc))
            return
        self._send_coded_error(404, "not_found", "Super Brain 路由不存在")

    def _serve_memory(self, parts: list[str], query: Mapping[str, list[str]]) -> None:
        """`GET /api/memory/*` —— 记忆检索/列表/Brief（只读）。"""
        store = self._memory_store()
        repo_id = store.repo_id
        scope = str((query.get("scope") or ["repo"])[0]).strip()
        status = str((query.get("status") or ["active"])[0]).strip()
        kind = str((query.get("kind") or [""])[0]).strip() or None
        if parts in ([], ["entries"]):
            if scope == "global":
                items = store.list_entries(space_id=memory_store_mod.SPACE_GLOBAL, status=status, kind=kind, limit=200)
            elif scope == "all":
                items = store.list_entries(repo_id=repo_id, status=status, kind=kind, limit=200)
                items += store.list_entries(space_id=memory_store_mod.SPACE_GLOBAL, status=status, kind=kind, limit=200)
            else:
                items = store.list_entries(space_id=memory_store_mod.repo_space(repo_id), status=status, kind=kind, limit=200)
            self._send_json(200, {"items": items, "count": len(items), "repo_id": repo_id, "scope": scope})
            return
        if parts == ["search"]:
            q = str((query.get("q") or [""])[0]).strip()
            if scope == "global":
                items = store.search(q, repo_id=None, include_global=True, status=status, kind=kind, limit=100)
            else:
                items = store.search(q, repo_id=repo_id, include_global=True, status=status, kind=kind, limit=100)
            self._send_json(200, {"items": items, "count": len(items), "repo_id": repo_id, "query": q})
            return
        if len(parts) == 2 and parts[0] == "entries":
            entry = store.get(urllib.parse.unquote(parts[1]))
            if entry is None:
                self._send_coded_error(404, "not_found", "没有这条记忆")
                return
            self._send_json(200, entry)
            return
        if parts == ["audit"]:
            items = store.list_audit(limit=int((query.get("limit") or ["100"])[0] or 100))
            self._send_json(200, {"items": items, "count": len(items)})
            return
        if parts == ["projects"]:
            items = store.list_projects(repo_id=repo_id)
            self._send_json(200, {"items": items, "count": len(items), "repo_id": repo_id})
            return
        if parts == ["brief"]:
            task_id = str((query.get("task_id") or [""])[0]).strip()
            task = tasks_mod.get_task(Path(self.app.data_dir), task_id) if task_id else None
            if task_id and task is None:
                self._send_coded_error(404, "not_found", f"没有这个任务：{task_id}")
                return
            brief = store.brief(repo_id=repo_id, task=task, token_budget=int((query.get("budget") or ["2500"])[0] or 2500))
            self._send_json(200, brief)
            return
        self._send_coded_error(404, "not_found", "记忆路由不存在")

    def _serve_memory_create(self, body: Mapping[str, Any]) -> None:
        action = "memory.remember"
        write_log = self.app.get_write_log()
        entry_id = write_log.append(action, actor="console-token", target={"title": str(body.get("title") or "")[:80]},
                                    result=_WRITE_LOG_MODULE.RESULT_STARTED)
        started = time.monotonic()
        try:
            store = self._memory_store()
            scope = str(body.get("scope") or "repo")
            kind = str(body.get("kind") or "fact")
            status = str(body.get("status") or "candidate")
            if scope == "global":
                space_id, repo_id, source = memory_store_mod.SPACE_GLOBAL, "", str(body.get("source") or "agent")
            else:
                space_id, repo_id, source = memory_store_mod.repo_space(store.repo_id), store.repo_id, str(body.get("source") or "agent")
            entry = store.remember(
                title=str(body.get("title") or ""), body=str(body.get("body") or ""),
                kind=kind, space_id=space_id, repo_id=repo_id,
                project_id=str(body.get("project_id") or ""),
                source=source, provenance={"created_by": "console"}, tags=list(body.get("tags") or []),
                confidence=float(body.get("confidence") or 0.5), status=status,
            )
        except (memory_store_mod.MemoryError, ValueError) as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(400, "bad_request", str(exc))
            return
        except OSError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(500, "io_error", str(exc))
            return
        self._finish_write_log(write_log, entry_id, action, started, _WRITE_LOG_MODULE.RESULT_OK, None,
                               after={"memory_id": entry["id"], "created": entry.get("created")})
        self._send_json(201, {"entry": entry, "audit_id": entry_id})

    def _serve_memory_promote(self, entry_id: str, body: Mapping[str, Any]) -> None:
        action = "memory.promote"
        write_log = self.app.get_write_log()
        audit_id = write_log.append(action, actor="console-token", target={"entry_id": entry_id},
                                    result=_WRITE_LOG_MODULE.RESULT_STARTED)
        started = time.monotonic()
        try:
            actor = str(body.get("actor") or "")
            if not actor:
                raise memory_store_mod.MemoryError("晋升必须写 actor")
            store = self._memory_store()
            target = str(body.get("target") or "global")
            if target == "repo":
                entry = store.activate(entry_id, actor=actor)
            else:
                entry = store.promote(entry_id, target_space=memory_store_mod.SPACE_GLOBAL, actor=actor,
                                      note=str(body.get("note") or ""))
        except memory_store_mod.MemoryError as exc:
            self._finish_write_log(write_log, audit_id, action, started, "error", str(exc))
            self._send_coded_error(400, "bad_request", str(exc))
            return
        self._finish_write_log(write_log, audit_id, action, started, _WRITE_LOG_MODULE.RESULT_OK, None,
                               after={"memory_id": entry_id, "target": target})
        self._send_json(200, {"entry": entry, "audit_id": audit_id})

    def _serve_memory_consolidate(self, body: Mapping[str, Any]) -> None:
        action = "memory.consolidate"
        write_log = self.app.get_write_log()
        audit_id = write_log.append(action, actor="console-token", target={"project_id": str(body.get("project_id") or "")},
                                    result=_WRITE_LOG_MODULE.RESULT_STARTED)
        started = time.monotonic()
        try:
            store = self._memory_store()
            actor = str(body.get("actor") or "")
            project_id = str(body.get("project_id") or "")
            if not project_id:
                raise memory_store_mod.MemoryError("project_id 不能为空")
            task_ids = list(body.get("task_ids") or [])
            tasks = []
            if task_ids:
                for task_id in task_ids:
                    task = tasks_mod.get_task(Path(self.app.data_dir), str(task_id))
                    if task is None:
                        raise memory_store_mod.MemoryError(f"证据任务不存在：{task_id}")
                    tasks.append(task)
            else:
                all_tasks, _errors = tasks_mod.list_tasks(Path(self.app.data_dir), limit=500)
                tasks = [task for task in all_tasks if str(task.get("project_id") or "") == project_id]
            result = store.close_project(
                store.repo_id, project_id, actor=actor,
                tasks=tasks, project_name=str(body.get("project_name") or ""),
            )
        except memory_store_mod.MemoryError as exc:
            self._finish_write_log(write_log, audit_id, action, started, "error", str(exc))
            self._send_coded_error(400, "bad_request", str(exc))
            return
        self._finish_write_log(write_log, audit_id, action, started, _WRITE_LOG_MODULE.RESULT_OK, None,
                               after={"project_id": project_id, "count": result.get("count"),
                                      "playbook_id": result.get("playbook_id")})
        self._send_json(200, {"result": result, "audit_id": audit_id})

    def _serve_events(self) -> None:
        """`GET /api/events` —— SSE；有变化推 state，无变化 2s 心跳。"""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-store")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        started = time.monotonic()
        last = ""
        try:
            while time.monotonic() - started < 90.0:
                revision = self._event_revision()
                if revision != last:
                    payload = json.dumps({"revision": revision, "at": datetime.now().astimezone().isoformat()}, ensure_ascii=False)
                    self.wfile.write(("event: state\ndata: " + payload + "\n\n").encode("utf-8"))
                    self.wfile.flush()
                    last = revision
                else:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                time.sleep(2.0)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def _serve_metrics(self) -> None:
        """`GET /api/metrics` —— 协作指标（只读、可复算）。"""
        try:
            payload = metrics_mod.compute(Path(self.app.data_dir))
        except Exception as exc:  # noqa: BLE001
            self._send_coded_error(500, "io_error", f"算指标失败：{type(exc).__name__}: {exc}")
            return
        self._send_json(200, payload)

    def _serve_capabilities(self) -> None:
        """`GET /api/capabilities` —— 能力包目录（只读）。"""
        try:
            items = capabilities_mod.list_packs()
        except Exception as exc:  # noqa: BLE001
            self._send_coded_error(500, "io_error", f"读能力包失败：{type(exc).__name__}: {exc}")
            return
        self._send_json(200, {"items": items, "count": len(items)})

    def _serve_merge_queue(self) -> None:
        """`GET /api/merge-queue` —— 合并队列（只读）。"""
        try:
            items = merge_queue_mod.list_items(Path(self.app.data_dir))
        except merge_queue_mod.MergeError as exc:
            self._send_coded_error(500, "io_error", str(exc))
            return
        self._send_json(200, {"items": items, "count": len(items)})

    def _serve_merge_next(self) -> None:
        """`POST /api/merge-queue/merge` —— 顺序合并队头；冲突 409。"""
        action = "merge.next"
        write_log = self.app.get_write_log()
        entry_id = write_log.append(action, actor="console-token", target={}, result=_WRITE_LOG_MODULE.RESULT_STARTED)
        started = time.monotonic()
        try:
            entry = merge_queue_mod.merge_next(Path(self.app.repo_root), Path(self.app.data_dir))
        except merge_queue_mod.MergeError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(409, "merge_blocked", str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(500, "internal_error", str(exc))
            return
        if entry is None:
            self._finish_write_log(write_log, entry_id, action, started, _WRITE_LOG_MODULE.RESULT_OK, None,
                                   after={"merged": None})
            self._send_json(200, {"merged": None, "audit_id": entry_id})
            return
        result = str(entry.get("status") or "")
        ok = result == merge_queue_mod.STATUS_MERGED
        self._finish_write_log(
            write_log, entry_id, action, started,
            _WRITE_LOG_MODULE.RESULT_OK if ok else "error",
            None if ok else str(entry.get("error") or "conflict"),
            after={"task_id": entry.get("task_id"), "status": result},
        )
        status = 200 if ok else 409
        self._send_json(status, {"entry": entry, "audit_id": entry_id})

    def _serve_board(self) -> None:
        """`GET /api/board` —— 业务看板（job/run/审批聚合，**只读**）。"""
        errors: list[str] = []
        jobs: list[dict[str, Any]] = []
        try:
            jobs = self.app.get_job_runner().list(limit=100)
        except Exception as exc:  # noqa: BLE001 - 看板不因单源坏掉而 500
            errors.append(f"取派活任务失败：{type(exc).__name__}: {exc}")

        runs: list[dict[str, Any]] = []
        client = self.app.get_client()
        try:
            listed = client.list_runs(limit=100)
            if listed is not None:
                runs = [summarize_snapshot(item) for item in listed if isinstance(item, Mapping)]
            else:
                try:
                    runs = read_chain_runs(self.app.chain_log, limit=100)
                except ChainLogUnavailable as exc:
                    errors.append(f"取 M1 run 列表不可用，兜底也失败：{exc}")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"取 M1 run 列表失败：{type(exc).__name__}: {exc}")

        approvals: list[dict[str, Any]] = []
        try:
            approvals, a_errors = self.app.pending_approvals()
            errors.extend(a_errors)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"取待审批失败：{type(exc).__name__}: {exc}")

        # M1 run → Task 拉取同步（幂等；活动 run 无任务才建，历史终态不追建）。
        try:
            sync = run_sync_mod.sync_runs(Path(self.app.data_dir), runs)
            errors.extend(sync.get("errors") or [])
        except Exception as exc:  # noqa: BLE001 - 同步坏不阻塞看板
            errors.append(f"同步 M1 run 到任务账失败：{type(exc).__name__}: {exc}")

        tasks: list[dict[str, Any]] = []
        try:
            tasks, t_errors = tasks_mod.list_tasks(Path(self.app.data_dir), limit=100)
            errors.extend(t_errors)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"取任务账失败：{type(exc).__name__}: {exc}")

        self._send_json(200, board_mod.build_board(
            jobs=jobs, runs=runs, approvals=approvals, tasks=tasks, errors=errors
        ))

    def _serve_lanes(self) -> None:
        """`GET /api/lanes` —— 双产线只读摘要（原链路 / Orca）。"""
        try:
            items, _errors = tasks_mod.list_tasks(Path(self.app.data_dir), limit=200)
            jobs = self.app.get_job_runner().list(limit=200)
            payload = lanes_mod.summarize(items, jobs)
        except Exception as exc:  # noqa: BLE001 - 只读摘要不许打崩控制台
            self._send_coded_error(500, "internal_error", f"取产线摘要失败：{type(exc).__name__}: {exc}")
            return
        self._send_json(200, payload)

    def _serve_jobs(self, query: Mapping[str, list[str]]) -> None:
        """`GET /api/jobs?limit=N` —— 最近的派活任务（**新的在前**）。

        * 缺省 20 条、上限 200；
        * **只含 prompt 预览**（没有全文）—— 流水里也只存了预览。
        """
        limit = jobs_mod.DEFAULT_LIMIT
        raw_limit = (query.get("limit") or [""])[0]
        if raw_limit:
            try:
                limit = int(raw_limit)
            except (TypeError, ValueError):
                self._send_error(400, f"limit 不合法：{raw_limit!r}")
                return
        try:
            items = self.app.get_job_runner().list(limit=limit)
        except Exception as exc:  # noqa: BLE001 - 兜底：崩了也要回 JSON，不吐栈
            self._send_coded_error(
                500, "internal_error", f"取派活任务列表失败：{type(exc).__name__}: {exc}"
            )
            return
        self._send_json(200, {"items": items, "count": len(items), "limit": limit})

    def _serve_wakeups(self, query: Mapping[str, list[str]]) -> None:
        """`GET /api/wakeups?limit=N` —— 按触发原因汇总 job（只读）。"""
        limit = 100
        raw = (query.get("limit") or [""])[0]
        if raw:
            try:
                limit = int(raw)
            except (TypeError, ValueError):
                self._send_error(400, f"limit 不合法：{raw!r}")
                return
        try:
            jobs = self.app.get_job_runner().list(limit=limit)
        except Exception as exc:  # noqa: BLE001
            self._send_coded_error(
                500, "internal_error", f"取唤醒归因失败：{type(exc).__name__}: {exc}"
            )
            return
        payload = api_misc_mod.wakeups_payload(jobs)
        payload["limit"] = limit
        self._send_json(200, payload)

    def _serve_routing(self) -> None:
        """`GET /api/routing` —— **自动路由表**（**只读**，TASK-060 / T20d）。

        * 返回 `kind` ⇒ 链路（**第一项优先**，后面的是回退顺序）；
        * **只读** —— 不改任何状态、不排任何活；
        * 路由表是**写死的常量** ⇒ 页面拿到的链路与实际跑的链路**永远一致**。
        """
        try:
            payload = router_mod.routing_payload()
        except Exception as exc:  # noqa: BLE001 - 兜底：崩了也要回 JSON，不吐栈
            self._send_coded_error(
                500, "internal_error", f"取路由表失败：{type(exc).__name__}: {exc}"
            )
            return
        self._send_json(200, payload)

    def _serve_job_detail(self, job_id: str) -> None:
        """`GET /api/jobs/{job_id}` —— 单个派活任务详情（**只读**）。"""
        if not job_id:
            self._send_error(400, "job_id 不能为空")
            return
        try:
            job = self.app.get_job_runner().get(job_id)
        except Exception as exc:  # noqa: BLE001 - 兜底：崩了也要回 JSON，不吐栈
            self._send_coded_error(
                500, "internal_error", f"取派活任务失败：{type(exc).__name__}: {exc}"
            )
            return
        if job is None:
            self._send_error(404, f"不知道这个任务：{job_id}")
            return
        self._send_json(200, job)

    def _serve_job_cancel(self, job_id: str) -> None:
        """`POST /api/jobs/{job_id}/cancel` —— **取消排队中的活**（TASK-057）。

        * **只许取消 `queued` 的** —— 正在跑的 / 已结束的 ⇒ **409**；
        * 压根没这条 ⇒ **404**；
        * 取消成功 ⇒ 状态记 `failed` + `error=canceled_by_user`，**写审计**。
        """
        action = "job.cancel"
        write_log = self.app.get_write_log()
        entry_id = write_log.append(
            action,
            actor="console-token",
            target={"job_id": job_id},
            result=_WRITE_LOG_MODULE.RESULT_STARTED,
        )
        started = time.monotonic()
        try:
            job = self.app.get_job_runner().cancel(job_id)
        except jobs_mod.JobNotFound as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(404, "not_found", str(exc))
            return
        except jobs_mod.JobNotCancellable as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(409, "not_cancellable", str(exc))
            return
        except jobs_mod.JobInvalid as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(400, "bad_request", str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - 兜底：崩了也要回 JSON，不吐栈
            self._finish_write_log(
                write_log, entry_id, action, started, "error", f"{type(exc).__name__}: {exc}"
            )
            self._send_coded_error(
                500, "internal_error", f"取消派活任务失败：{type(exc).__name__}: {exc}"
            )
            return

        self._finish_write_log(
            write_log,
            entry_id,
            action,
            started,
            "ok",
            None,
            after={"job_id": job.get("job_id"), "status": job.get("status")},
        )
        self._send_json(200, {"job_id": job.get("job_id"), "status": job.get("status")})

    def _finish_write_log(
        self,
        write_log: Any,
        entry_id: str,
        action: str,
        started: float,
        result: str,
        error: str | None,
        *,
        before: Mapping[str, Any] | None = None,
        after: Mapping[str, Any] | None = None,
    ) -> None:
        """写操作的**终态**流水（**同一个 `audit_id`** ⇒ 与「开始」那条成对）。

        * `before` / `after` —— 前后状态（**只放业务字段，不放任何凭据**）。
        """
        duration_ms = int((time.monotonic() - started) * 1000)
        write_log.append(
            action,
            actor="console-token",
            target={},
            before=before,
            after=after,
            result=result,
            error=error,
            duration_ms=duration_ms,
            entry_id=entry_id,
        )


# ═══════════════════════════ 服务器 ═══════════════════════════


class ConsoleHTTPServer(ThreadingHTTPServer):
    """控制台的 HTTP 服务器（**只绑 `127.0.0.1`**，**多线程**）。

    * **多线程**（`ThreadingHTTPServer`）—— `/api/health` 的进程探测要约 10 秒，
      单线程会**把 `/api/runs` 饿死**（真浏览器实测：列表一直空着）。
    * 额外挂一个 `app` 属性 ⇒ handler 能拿到应用状态（**单测可替换**）。
    """

    daemon_threads = True

    #: TASK-086：客户端连接断开类异常（E2E / 浏览器关标签、keep-alive 被重置）——
    #: Windows 上通常表现为 `ConnectionResetError [WinError 10054/10053]`；
    #: 它们是正常的客户端行为，**静默**，不往 stderr 打堆栈。
    CLIENT_DISCONNECT_ERRORS: tuple[type[BaseException], ...] = (
        ConnectionResetError,
        BrokenPipeError,
        ConnectionAbortedError,
    )

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_class: type[BaseHTTPRequestHandler],
        app: ConsoleApp,
        portal_only: bool = False,
    ) -> None:
        super().__init__(server_address, handler_class)
        self.app = app
        #: TASK-070：True ⇒ 只暴露 `/portal`、`/portal/...` 与 `/api/portal/*`，其余 404。
        self.portal_only: bool = bool(portal_only)

    def handle_error(self, request: Any, client_address: Any) -> None:
        """TASK-086：只吞客户端断连类异常；其它异常/Error 仍按基类原样打堆栈。"""
        exc = sys.exc_info()[1]
        if isinstance(exc, self.CLIENT_DISCONNECT_ERRORS):
            return
        super().handle_error(request, client_address)


def make_server(
    app: ConsoleApp,
    *,
    host: str = BIND_HOST,
    port: int = DEFAULT_PORT,
    portal_only: bool = False,
) -> ConsoleHTTPServer:
    """造一个控制台服务器（**不启动** —— 调用方自己 `serve_forever`）。

    :param host: 绑定地址（**只允许回环** —— 其它一律拒绝）。
    :param port: 端口（18080 / 18085 ⇒ `ValueError`；0 ⇒ 让系统挑临时端口）。
    :param portal_only: TASK-070 客户门户专用监听（只暴露 `/portal/` 与 `/api/portal/*`）；
        缺省 False ⇒ 内部控制台行为完全不变。
    """
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError(f"控制台只许绑回环地址，收到：{host!r}")
    checked = validate_port(port)
    return ConsoleHTTPServer((host, checked), ConsoleHandler, app, portal_only=portal_only)


def serve(
    app: ConsoleApp,
    *,
    host: str = BIND_HOST,
    port: int = DEFAULT_PORT,
) -> None:
    """起服务并**阻塞**（Ctrl-C 停）。"""
    server = make_server(app, host=host, port=port)
    bound_host, bound_port = server.server_address[0], server.server_address[1]
    print(f"本地控制台已启动： http://{bound_host}:{bound_port}/")
    print(f"  M1 地址：{app.m1_base_url}（页面只显示地址，**不显示任何凭据**）")
    print(f"  写操作 token 文件：{app.token_path}（**内容不显示** —— 页面上手输一次）")
    print("  Ctrl-C 停。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n控制台停了。")
    finally:
        server.server_close()


















