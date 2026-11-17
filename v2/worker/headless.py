"""`dsh --profile headless` 的 worker 适配层：**真跑**一条 prompt，回收结构化结果。

## 这个模块解决什么

上层（派单链）需要「把一件事交给 agent 做掉，拿回最终答复 + 会话 id + token 账」。
DSH 的 headless profile 正好干这件事，但它的输出是**逐行 JSON 事件流**，
不是一行结果 ⇒ 本模块负责**跑 + 解析 + 归一**成一个 `WorkerResult`。

## R6：成败只由 `turn_end.reason.kind` 决定（本模块的**唯一**判据）

仓根 `README.md` 的 **R6**：「判 Agent 成败只许看 `turn_end.reason.kind`，禁用
『错误输出流非空 = 失败』」。本模块严格照办：

* `success` **只**由 `reason_kind == "completed"` 决定（见 `SUCCESS_REASON_KIND`）；
* 本模块**不捕获、不读取**子进程的错误输出流（它直接继承本进程的错误流），
  也**不**拿进程退出码参与判成败 —— 退出码只是 dsh 的 boot 行为，**不是判据**。

为什么这么严（实测得来的，两条都踩过）：

* **成功跑的时候，错误输出流里也有东西**：DSH 每次启动都会打一条插件版本不兼容告警
  （`dsh-mnemon@0.5.8` 与 `dsh 0.2.1-rc.5` 不匹配）。若拿「错误流非空」判失败，
  **每一次成功都会被误判成失败**。
* **退出码不是「这一轮干完了没有」的答案**：它反映的是 dsh 的 boot 行为，
  与 agent 自己的结论不是一回事。

⇒ 唯一可信的判据是 agent 自己报出来的 `turn_end.reason.kind`。

## 失败分类（本模块的约定）

| 情况 | `success` | `reason_kind` |
|---|---|---|
| 正常完成 | `True` | `"completed"` |
| agent 报错（缺凭据 / 模型报错等） | `False` | 实际 kind（如 `"error"`） |
| **没有 `turn_end` 事件**（进程超时、profile 不存在、boot 失败…） | `False` | `""` |
| 进程超时（已被杀掉） | `False` | `""`（或已收到的那一轮的 kind） |

**非零退出码 + `reason.kind == "completed"` ⇒ 仍然算成功。**
这不是 bug，这正是 R6 的意义：判据是 agent 的自述，不是外壳的退出码。

## 两个实测出来的坑（改之前先读这段）

1. **prompt 必须走 stdin，不能走 argv。**
   `cmd /c` 会把 argv 里的 `%VAR%` 当环境变量展开 —— 实测把
   `"...%PATH%..."` 传进 argv，模型复述出来的是**整条 PATH 展开后的内容**。
   本模块因此用 dsh 的 `-` 形式（CLI 文档：`task` 传 `-` 表示从 stdin 读），
   prompt 原文经管道送进去，**不做任何 shell 转义**。
2. **`.cmd` 必须用 `cmd /c call` 调。**
   实测 `cmd /c "<带空格的路径>.cmd"` 会挂（cmd 自己报「不是内部或外部命令」），
   `cmd /c call "<带空格的路径>.cmd"` 才能正确转发参数。
   `call` 还会正确透传 `exit /b` 的退出码。

## 凭据

本模块**不读**任何凭据文件 —— key 由调用方通过 `env_extra` 塞进子进程环境
（测试里从 `G:\\DSH-Home\\.credentials.yaml` 的 `refs.DEEPSEEK_API_KEY` 读，
**绝不打印、不落盘到仓库**）。
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass, field
from typing import Any, Mapping

#: DSH 的 CLI 入口（Windows 批处理）。可用环境变量 `DSH_CLI` 覆盖（换机器/换安装路径）。
DEFAULT_DSH_CLI = r"G:\DSH-official\resources\runtime\cli\bin\dsh.cmd"

#: 默认 profile（headless = 「回答一件事然后退出」）。
DEFAULT_PROFILE = "headless"

#: **R6 的唯一判据**：agent 自述的「这一轮正常结束」。
SUCCESS_REASON_KIND = "completed"

#: 单次跑的默认超时（秒）。
DEFAULT_TIMEOUT_S = 300.0


@dataclass(frozen=True)
class WorkerResult:
    """一次 headless 跑的结果（**归一**后的形状）。

    :param text: 最终答复文本（`final.text`）；没有则 `""`。
    :param session_id: 会话 id（`session.sessionId`）；没有则 `""`。
    :param usage: token 账（`step_end` 事件里的 `usage` 对象）；
        **原样保留**，缺的键**不补 0**（补 0 会把「没上报」说成「用 0」）。
    :param success: **只**看 `reason_kind == "completed"`（R6）。
    :param reason_kind: `turn_end.reason.kind` 原文；没有 `turn_end` 事件则 `""`。
    :param events: 收到的**可解析 JSON 行**数。
    """

    text: str = ""
    session_id: str = ""
    usage: dict[str, Any] = field(default_factory=dict)
    success: bool = False
    reason_kind: str = ""
    events: int = 0


def _build_argv(cli: str, profile: str) -> list[str]:
    """拼出调用 dsh 的 argv。

    * Windows 上的 `.cmd` ⇒ `cmd /c call <cli> ...`（见模块 docstring 的坑 2）。
    * 其它平台 ⇒ 直接执行 `<cli> ...`。

    **prompt 不在这里** —— 它走 stdin（坑 1）。
    """
    argv = [cli, "--profile", profile, "--json", "-"]
    if cli.lower().endswith((".cmd", ".bat")):
        return ["cmd", "/c", "call", *argv]
    return argv


def _parse_events(raw: str) -> tuple[int, str, str, dict[str, Any], str]:
    """把逐行 JSON 事件流归一成 `(events, text, session_id, usage, reason_kind)`。

    **只认已知的几种事件**（实测 dsh headless 的事件形状）：

    * `{"type": "session", "sessionId": ...}`
    * `{"type": "status", "phase": "step_end", "usage": {...}}`
    * `{"type": "status", "phase": "turn_end", "reason": {"kind": ...}}`
    * `{"type": "final", "text": "..."}`

    解析不了的行**跳过**（不抛）—— 事件流里混入非 JSON 行不该让整次跑失败。
    """
    events = 0
    text = ""
    session_id = ""
    usage: dict[str, Any] = {}
    reason_kind = ""

    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(obj, dict):
            continue

        events += 1
        kind = obj.get("type")

        if kind == "session":
            value = obj.get("sessionId")
            if isinstance(value, str):
                session_id = value
        elif kind == "final":
            value = obj.get("text")
            if isinstance(value, str):
                text = value
        elif kind == "status":
            phase = obj.get("phase")
            if phase == "step_end":
                value = obj.get("usage")
                if isinstance(value, dict):
                    # 原样保留（缺的键不补 0）；多步时以最后一次上报为准。
                    usage = dict(value)
            elif phase == "turn_end":
                reason = obj.get("reason")
                if isinstance(reason, dict):
                    value = reason.get("kind")
                    if isinstance(value, str):
                        reason_kind = value

    return events, text, session_id, usage, reason_kind


def _kill_tree(proc: subprocess.Popen[Any]) -> None:
    """杀掉子进程**及其子孙**（超时兜底）。

    dsh 是 `cmd` → node → 子进程的链 ⇒ 只杀最外层会留下孤儿。
    `taskkill /T` 按进程树杀；不可用时退回直接杀最外层。
    """
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        pass
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass


def run_headless(
    prompt: str,
    *,
    profile: str = DEFAULT_PROFILE,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    env_extra: Mapping[str, str] | None = None,
    cwd: Path | str | None = None,
) -> WorkerResult:
    """把一条 prompt 交给 dsh headless **真跑**一遍，返回归一后的结果。

    :param prompt: 任务文本。**经 stdin 送入**（不经 argv，见模块 docstring 坑 1）。
    :param profile: dsh profile 名；默认 `"headless"`。
    :param timeout_s: 单次跑的超时（秒）；超时 ⇒ 杀掉进程树并返回失败结果。
    :param env_extra: 追加给子进程的环境变量（如 API key）。**调用方自己读凭据**，
        本模块**不读**任何凭据文件、**不打印**任何 key。
    :param cwd: 子进程工作目录（per-task worktree）；缺省 ⇒ 当前目录。
    :returns: `WorkerResult`。**成败只看 `reason_kind == "completed"`**（R6）。
    """
    cli = os.environ.get("DSH_CLI", DEFAULT_DSH_CLI)
    argv = _build_argv(cli, profile)

    env = dict(os.environ)
    if env_extra:
        for key, value in env_extra.items():
            env[str(key)] = str(value)

    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=str(cwd) if cwd is not None else None,
        )
    except OSError:
        # 连 dsh 都起不来（路径错 / 权限）⇒ 失败结果，不抛（调用方只看 success）。
        return WorkerResult(success=False, reason_kind="")

    timed_out = False
    try:
        out = proc.communicate(input=prompt, timeout=timeout_s)[0]
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc)
        try:
            out = proc.communicate(timeout=30)[0]
        except (subprocess.TimeoutExpired, ValueError, OSError):
            out = ""

    events, text, session_id, usage, reason_kind = _parse_events(out or "")

    # R6：成功与否**只**由 agent 自述的 reason.kind 决定。
    # 退出码只作记录（不进判据）—— 成功跑也可能有非零码，非零码也可能是 completed。
    success = reason_kind == SUCCESS_REASON_KIND
    if timed_out:
        # 超时 ⇒ 一轮没跑完 ⇒ 强制失败（哪怕已经收到过 completed 的那一轮）。
        # 必须显式标 timeout：空 reason 会被链判成 tool_error，网关还会自动重试。
        success = False
        reason_kind = "timeout"

    return WorkerResult(
        text=text,
        session_id=session_id,
        usage=usage,
        success=success,
        reason_kind=reason_kind,
        events=events,
    )
