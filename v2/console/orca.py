"""Orca 接入班底的 A 方案桥（半自动）。

职责边界：

* 班底任务账仍是唯一任务真源；本桥只做「派到 Orca / 读回 Orca 状态 / 回写结果」。
* Orca 只负责执行与可见性：每个班底任务对应一个 ``bandi-<task_id>-chat`` worktree。
* **安全硬约束**：Claude 必须用 ``--surface chat`` 启动；Orca 对 terminal Claude 会
  硬编码 ``--dangerously-skip-permissions``，本桥拒绝接受 terminal 启动结果。
* token 只从本地文件/环境读取，不打印、不写进 prompt、不进日志。

CLI 示例::

    python scripts/orca_bridge.py start --task-id task_xxx
    python scripts/orca_bridge.py sync --task-id task_xxx
    python scripts/orca_bridge.py sync --task-id task_xxx --write-result \
        --verdict PASS --summary "只读报告已完成"

``start`` 会写班底事件 ``assigned`` / ``started``；``sync --write-result`` 才写结果，
默认只读，避免桥自己替人做验收决定。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

#: 仓根（本文件在 ``<仓根>/scripts/`` 下）。
REPO_ROOT = Path(__file__).resolve().parents[2]

#: 班底控制台缺省地址（只绑回环）。
DEFAULT_CONSOLE_BASE = "http://127.0.0.1:18086"

#: 控制台写操作 token 的缺省位置。
DEFAULT_TOKEN_PATH = REPO_ROOT / "var" / "console" / "token"

#: 不允许由本桥启动的任务状态（已经结束/已有人接）。
_TERMINAL_STATUSES = frozenset(
    {"done", "verified", "rejected", "superseded", "dead_letter", "cancelled"}
)

#: 任务 id 的安全字符集（防止 URL/参数注入）。
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")

Runner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


class BridgeError(RuntimeError):
    """桥的可读失败（CLI 以非 0 退出并打印一行原因）。"""


def _run(cmd: Sequence[str], *, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    """跑一个子进程；显式 UTF-8，避免 Windows 中文输出乱码。"""

    try:
        return subprocess.run(
            list(cmd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise BridgeError(f"命令不存在：{cmd[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise BridgeError(f"命令超时：{' '.join(cmd[:3])}") from exc


def _json_from_output(text: str, *, what: str) -> dict[str, Any]:
    """从 CLI 输出里取一个 JSON 对象；失败给可读错误。"""

    raw = (text or "").strip()
    if not raw:
        raise BridgeError(f"{what} 没有输出")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        # 有些 CLI 会在 JSON 前打印提示行；尝试最后一个 { 开头。
        start = raw.find("{")
        if start < 0:
            raise BridgeError(f"{what} 输出不是 JSON")
        try:
            value = json.loads(raw[start:])
        except json.JSONDecodeError as exc:
            raise BridgeError(f"{what} 输出不是 JSON：{exc}") from exc
    if not isinstance(value, dict):
        raise BridgeError(f"{what} 输出不是 JSON 对象")
    return value


def resolve_orca_cli(explicit: str | None = None) -> str:
    """定位 Orca CLI，按 env → PATH → Windows 安装路径。"""

    if explicit:
        return explicit
    env_value = os.environ.get("ORCA_CLI_COMMAND")
    if env_value:
        return env_value
    found = shutil.which("orca")
    if found:
        return found
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA", "")
        if local:
            candidate = Path(local) / "Programs" / "Orca" / "resources" / "bin" / "orca.exe"
            if candidate.is_file():
                return str(candidate)
    raise BridgeError("找不到 Orca CLI；请设置 ORCA_CLI_COMMAND")


def resolve_console_base(explicit: str | None = None) -> str:
    return (
        explicit
        or os.environ.get("BANDI_CONSOLE_BASE")
        or DEFAULT_CONSOLE_BASE
    ).rstrip("/")


def resolve_token(explicit: str | None = None, *, token_path: Path | None = None) -> str:
    """取写操作 token；只返回给请求头，不打印。"""

    if explicit:
        return explicit.strip()
    env_value = os.environ.get("BANDI_CONSOLE_TOKEN")
    if env_value:
        return env_value.strip()
    path = token_path or DEFAULT_TOKEN_PATH
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise BridgeError(f"读不到控制台 token：{path}") from exc
    if not value:
        raise BridgeError(f"控制台 token 为空：{path}")
    return value


def _http_json(
    method: str,
    url: str,
    *,
    token: str = "",
    body: Mapping[str, Any] | None = None,
    timeout: int = 30,
) -> Any:
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"accept": "application/json"}
    if data is not None:
        headers["content-type"] = "application/json"
    if token:
        headers["X-Console-Token"] = token
    request = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
    except HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(raw)
            message = detail.get("error", {}).get("message") or raw
        except json.JSONDecodeError:
            message = raw
        raise BridgeError(f"{method} {url} 失败（{exc.code}）：{message}") from exc
    except URLError as exc:
        raise BridgeError(f"连不上班底控制台：{url}（{exc.reason}）") from exc
    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise BridgeError(f"{method} {url} 返回不是 JSON") from exc


def get_task(task_id: str, *, console_base: str) -> dict[str, Any]:
    if not _TASK_ID_RE.match(task_id):
        raise BridgeError(f"非法 task id：{task_id!r}")
    value = _http_json(
        "GET", f"{console_base}/api/tasks/{quote(task_id, safe='')}"
    )
    if not isinstance(value, dict) or not value.get("id"):
        raise BridgeError(f"控制台没有返回任务 {task_id}")
    return value


def append_event(
    task_id: str,
    event_type: str,
    *,
    console_base: str,
    token: str,
    agent: str = "",
    run_id: str = "",
    message: str = "",
    idempotency_key: str = "",
) -> dict[str, Any]:
    body = {
        "type": event_type,
        "agent": agent,
        "run_id": run_id,
        "note": message,
        "idempotency_key": idempotency_key,
    }
    value = _http_json(
        "POST",
        f"{console_base}/api/tasks/{quote(task_id, safe='')}/events",
        token=token,
        body=body,
    )
    if not isinstance(value, dict):
        raise BridgeError(f"追加事件 {event_type} 失败")
    return value


def record_result(
    task_id: str,
    *,
    console_base: str,
    token: str,
    verdict: str,
    summary: str,
    tests_detail: str = "",
    actor: str = "orca:bridge",
) -> dict[str, Any]:
    verdict = verdict.upper()
    if verdict not in ("PASS", "FAIL", "UNKNOWN"):
        raise BridgeError("verdict 只能是 PASS/FAIL/UNKNOWN")
    body = {
        "actor": actor,
        "result": {
            "verdict": verdict,
            "summary": summary,
            "tests": {
                "status": verdict,
                "detail": tests_detail or "由 Orca 桥回写，未附独立测试详情",
            },
        },
    }
    value = _http_json(
        "POST",
        f"{console_base}/api/tasks/{quote(task_id, safe='')}/result",
        token=token,
        body=body,
    )
    if not isinstance(value, dict):
        raise BridgeError("回写结果失败")
    return value


def build_prompt(task: Mapping[str, Any]) -> str:
    """把班底任务压成 Orca worker 可独立执行的自包含 prompt。"""

    task_id = str(task.get("id") or "")
    title = str(task.get("title") or "").strip()
    preview = str(task.get("prompt_preview") or "").strip()
    task_type = str(task.get("task_type") or "general").strip() or "general"
    acceptance = task.get("acceptance") or []
    acceptance_lines = []
    if isinstance(acceptance, list):
        acceptance_lines = [f"- {str(item).strip()}" for item in acceptance if str(item).strip()]
    if task_type == "report":
        constraint = (
            "这是 report 任务，只读：不要修改仓库文件，不要运行写操作命令。"
        )
    else:
        constraint = (
            "只修改与本任务直接相关的文件；不要动无关文件，不要绕过审批/权限。"
        )
    parts = [
        f"你在 Orca 的独立 worktree 中执行班底任务 {task_id}。",
        f"任务标题：{title or '（未命名）'}",
        f"任务类型：{task_type}",
        f"任务说明：{preview or '（无额外说明）'}",
        f"约束：{constraint}",
    ]
    if acceptance_lines:
        parts.append("验收：")
        parts.extend(acceptance_lines)
    parts.append(
        "完成后请报告：改了哪些文件、跑了哪些命令/测试、结果是否 PASS、"
        "还有哪些未验证项。"
    )
    return "\n".join(parts)


def validate_task_id(task_id: str) -> str:
    value = (task_id or "").strip()
    if not _TASK_ID_RE.match(value):
        raise BridgeError(f"非法 task id：{task_id!r}")
    return value


def worktree_name(task_id: str) -> str:
    return f"bandi-{validate_task_id(task_id)}-chat"


def build_worktree_command(
    *,
    orca: str,
    repo_id: str,
    name: str,
    prompt: str,
    agent: str = "claude",
    activate: bool = False,
) -> list[str]:
    """构造 worktree 命令；这里固定 chat surface，禁止 terminal bypass。"""

    if not repo_id:
        raise BridgeError("repo_id 不能为空")
    if not name:
        raise BridgeError("worktree name 不能为空")
    cmd = [
        orca,
        "worktree",
        "create",
        "--repo",
        f"id:{repo_id}",
        "--name",
        name,
        "--no-parent",
        "--agent",
        agent or "claude",
        "--surface",
        "chat",
        "--prompt",
        prompt,
        "--json",
    ]
    if activate:
        cmd.append("--activate")
    return cmd


def parse_worktree_launch(payload: Mapping[str, Any]) -> dict[str, Any]:
    """从 Orca ``worktree create --json`` 中取出 worktree 与 launch。"""

    result = payload.get("result")
    if not isinstance(result, Mapping):
        raise BridgeError("Orca 返回缺少 result")
    worktree = result.get("worktree")
    launch = result.get("launch")
    if not isinstance(worktree, Mapping) or not isinstance(launch, Mapping):
        raise BridgeError("Orca 返回缺少 worktree/launch")
    outcome = launch.get("outcome")
    if not isinstance(outcome, Mapping):
        raise BridgeError("Orca 返回缺少 launch.outcome")
    kind = str(outcome.get("kind") or "")
    if kind != "structured":
        # 绝不能接受 terminal：Orca 对 Claude terminal 会加 bypass 权限。
        raise BridgeError(
            f"Orca 没有开 chat（outcome={kind or 'unknown'}）；"
            "拒绝 terminal/Bypass 启动，请检查 --surface chat 与 Orca 版本"
        )
    worktree_id = str(worktree.get("id") or "")
    if not worktree_id:
        raise BridgeError("Orca 没有返回 worktree id")
    prompt_info = launch.get("prompt")
    prompt_outcome = (
        str(prompt_info.get("outcome") or "")
        if isinstance(prompt_info, Mapping)
        else ""
    )
    return {
        "worktree_id": worktree_id,
        "display_name": str(worktree.get("displayName") or ""),
        "path": str(worktree.get("path") or ""),
        "branch": str(worktree.get("branch") or ""),
        "launch_kind": kind,
        "handle": str(outcome.get("handle") or ""),
        "prompt_outcome": prompt_outcome,
        "operation_id": str(launch.get("operationId") or ""),
    }


def _repo_list(orca: str, *, runner: Runner = _run) -> list[dict[str, Any]]:
    proc = runner([orca, "repo", "list", "--json"])
    if proc.returncode != 0:
        raise BridgeError(f"orca repo list 失败：{(proc.stderr or proc.stdout).strip()[:300]}")
    payload = _json_from_output(proc.stdout, what="orca repo list")
    repos = (payload.get("result") or {}).get("repos") or []
    return [item for item in repos if isinstance(item, dict)]


def resolve_repo_id(
    orca: str,
    *,
    repo_path: Path | str,
    runner: Runner = _run,
) -> str:
    """按路径找 Orca repo；不在就注册。"""

    target = str(Path(repo_path).resolve())
    normalized = os.path.normcase(target)
    for repo in _repo_list(orca, runner=runner):
        path = str(repo.get("path") or "")
        if path and os.path.normcase(str(Path(path).resolve())) == normalized:
            repo_id = str(repo.get("id") or "")
            if repo_id:
                return repo_id
    proc = runner([orca, "repo", "add", "--path", target, "--json"])
    if proc.returncode != 0:
        raise BridgeError(f"orca repo add 失败：{(proc.stderr or proc.stdout).strip()[:300]}")
    payload = _json_from_output(proc.stdout, what="orca repo add")
    repo_id = str(((payload.get("result") or {}).get("repo") or {}).get("id") or "")
    if not repo_id:
        raise BridgeError("orca repo add 没有返回 repo id")
    return repo_id


def _max_active_orca() -> int:
    """Orca 并发上限（环境变量可调，缺省 2）。"""

    raw = os.environ.get("BANDI_ORCA_MAX_ACTIVE", "2")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 2
    return max(1, value)


def start_task(
    task_id: str,
    *,
    console_base: str,
    orca: str,
    repo_path: Path | str,
    agent: str = "claude",
    activate: bool = False,
    token: str | None = None,
    runner: Runner = _run,
) -> dict[str, Any]:
    """把一条班底任务派到 Orca chat，并写 assigned/started 事件。"""

    task_id = validate_task_id(task_id)
    task = get_task(task_id, console_base=console_base)
    from v2.console import policy as policy_mod

    blocker = policy_mod.orca_dispatch_blocker(task)
    if blocker:
        raise BridgeError(blocker)
    status = str(task.get("status") or "")
    if status in _TERMINAL_STATUSES:
        raise BridgeError(f"任务 {task_id} 已是 {status}，不能重复派发")
    if str(task.get("run_id") or ""):
        raise BridgeError(f"任务 {task_id} 已有 run_id，不能重复派发")

    active = [
        item for item in list_tasks(console_base=console_base)
        if str(item.get("agent") or "").startswith("orca:")
        and str(item.get("status") or "") == "doing"
    ]
    if len(active) >= _max_active_orca():
        raise BridgeError(
            f"Orca 并发已满（{len(active)}/{_max_active_orca()}）；"
            "等现有 worker 完成后再派，或调 BANDI_ORCA_MAX_ACTIVE"
        )

    write_token = resolve_token(token)
    repo_id = resolve_repo_id(orca, repo_path=repo_path, runner=runner)
    name = worktree_name(task_id)
    prompt = build_prompt(task)
    cmd = build_worktree_command(
        orca=orca,
        repo_id=repo_id,
        name=name,
        prompt=prompt,
        agent=agent,
        activate=activate,
    )
    proc = runner(cmd)
    if proc.returncode != 0:
        raise BridgeError(
            f"orca worktree create 失败：{(proc.stderr or proc.stdout).strip()[:400]}"
        )
    payload = _json_from_output(proc.stdout, what="orca worktree create")
    launch = parse_worktree_launch(payload)
    run_id = launch["worktree_id"]

    try:
        append_event(
            task_id,
            "assigned",
            console_base=console_base,
            token=write_token,
            agent=f"orca:{agent}",
            run_id=run_id,
            message=f"已派给 Orca {agent} chat worker",
        )
        append_event(
            task_id,
            "started",
            console_base=console_base,
            token=write_token,
            agent=f"orca:{agent}",
            run_id=run_id,
            message="Orca worktree 已启动，worker 处理中",
        )
    except Exception:  # noqa: BLE001 - 事件写失败不能留孤儿 workspace
        try:
            runner([orca, "worktree", "rm", "--worktree", run_id, "--force", "--json"])
        except Exception:  # noqa: BLE001 - 回滚失败也别掩盖原始错误
            pass
        raise
    return {
        "task_id": task_id,
        "repo_id": repo_id,
        "agent": agent,
        "workspace": launch,
        "task_status": "doing",
    }


def check_workspace_evidence(
    *,
    workspace_path: Path | str,
    task_type: str,
    runner: Runner = _run,
) -> dict[str, Any]:
    """机器可核的 worktree 证据：report/test 必须干净，implement/fix 必须有改动。"""

    raw_path = str(workspace_path or "").strip()
    if not raw_path:
        raise BridgeError("PASS 证据不成立：Orca 没有返回 workspace path")
    path = Path(raw_path)
    if not path.exists():
        raise BridgeError(f"Orca workspace 不存在：{path}")
    proc = runner(["git", "-C", str(path), "status", "--porcelain"])
    if proc.returncode != 0:
        raise BridgeError(f"git status 失败：{(proc.stderr or proc.stdout).strip()[:200]}")
    lines = [line for line in str(proc.stdout or "").splitlines() if line.strip()]
    dirty = bool(lines)
    kind = str(task_type or "general").lower()
    if kind in {"report", "test"} and dirty:
        raise BridgeError("PASS 证据不成立：report/test 任务必须保持 worktree 干净")
    if kind in {"implement", "fix", "integrate"} and not dirty:
        raise BridgeError("PASS 证据不成立：implement/fix 任务没有任何文件改动")
    return {"clean": not dirty, "changed_files": len(lines), "task_type": kind}


def set_workspace_status(
    orca: str,
    *,
    workspace_id: str,
    status: str = "in-review",
    runner: Runner = _run,
) -> bool:
    """把 Orca 的 workspace 状态标记为 in-review；失败不掩盖已回写的结果。"""

    proc = runner(
        [
            orca,
            "worktree",
            "set",
            "--worktree",
            workspace_id,
            "--workspace-status",
            status,
            "--json",
        ]
    )
    return proc.returncode == 0


def _find_worktree(
    orca: str,
    *,
    workspace_id: str,
    runner: Runner = _run,
) -> dict[str, Any] | None:
    proc = runner([orca, "worktree", "ps", "--json"])
    if proc.returncode != 0:
        raise BridgeError(f"orca worktree ps 失败：{(proc.stderr or proc.stdout).strip()[:300]}")
    payload = _json_from_output(proc.stdout, what="orca worktree ps")
    rows = (payload.get("result") or {}).get("worktrees") or []
    for row in rows:
        if isinstance(row, dict) and str(row.get("worktreeId") or "") == workspace_id:
            return row
    return None


def sync_task(
    task_id: str,
    *,
    console_base: str,
    orca: str,
    workspace_id: str | None = None,
    write_result: bool = False,
    verdict: str = "PASS",
    summary: str = "",
    tests_detail: str = "",
    token: str | None = None,
    runner: Runner = _run,
) -> dict[str, Any]:
    """读 Orca 当前状态；只有显式 --write-result 才回写班底。"""

    task_id = validate_task_id(task_id)
    task = get_task(task_id, console_base=console_base)
    if write_result and str(task.get("status") or "") in _TERMINAL_STATUSES:
        raise BridgeError(f"任务 {task_id} 已是 {task.get('status')}，不要重复回写")
    run_id = (workspace_id or str(task.get("run_id") or "")).strip()
    if not run_id:
        raise BridgeError(f"任务 {task_id} 没有 run_id；先执行 start")
    row = _find_worktree(orca, workspace_id=run_id, runner=runner)
    if row is None:
        raise BridgeError(f"Orca 找不到 workspace：{run_id}")
    agents = row.get("agents") or []
    agent = agents[0] if agents and isinstance(agents[0], dict) else {}
    state = str(row.get("status") or "")
    agent_state = str(agent.get("state") or "")
    message = str(agent.get("lastAssistantMessage") or "")
    result: dict[str, Any] = {
        "task_id": task_id,
        "workspace_id": run_id,
        "orca_status": state,
        "agent_state": agent_state,
        "done": agent_state in {"done", "completed", "failed"},
        "last_message": message,
    }
    if write_result:
        if agent_state not in {"done", "completed", "failed"}:
            raise BridgeError(f"worker 还没有结束（agent_state={agent_state or 'unknown'}）")
        if str(verdict).upper() == "PASS":
            if not str(tests_detail or "").strip():
                raise BridgeError(
                    "PASS 必须提供 --tests-detail（明确测试命令/结果或只读证据）"
                )
            evidence = check_workspace_evidence(
                workspace_path=str(row.get("path") or ""),
                task_type=str(task.get("task_type") or "general"),
                runner=runner,
            )
            result["evidence"] = evidence
        write_token = resolve_token(token)
        response = record_result(
            task_id,
            console_base=console_base,
            token=write_token,
            verdict=verdict,
            summary=summary or message or "Orca worker 已完成",
            tests_detail=tests_detail,
            actor=f"orca:{str(agent.get('agentType') or 'worker')}",
        )
        result["bandi_result"] = response.get("task", {}).get("status") if isinstance(response, dict) else None
        result["orca_workspace_status"] = (
            "in-review"
            if set_workspace_status(orca, workspace_id=run_id, runner=runner)
            else "unchanged"
        )
    return result


def cancel_task(
    task_id: str,
    *,
    console_base: str,
    orca: str,
    token: str | None = None,
    runner: Runner = _run,
) -> dict[str, Any]:
    """取消 Orca workspace，并把任务退回 human 待重新派发。"""

    task_id = validate_task_id(task_id)
    task = get_task(task_id, console_base=console_base)
    if str(task.get("status") or "") in _TERMINAL_STATUSES:
        raise BridgeError(f"任务 {task_id} 已是 {task.get('status')}，不能取消")
    run_id = str(task.get("run_id") or "").strip()
    if not run_id:
        raise BridgeError(f"任务 {task_id} 没有 run_id")
    proc = runner(
        [orca, "worktree", "rm", "--worktree", run_id, "--force", "--json"]
    )
    if proc.returncode != 0:
        raise BridgeError(
            f"Orca 取消失败：{(proc.stderr or proc.stdout).strip()[:300]}"
        )
    append_event(
        task_id,
        "needs_human",
        console_base=console_base,
        token=resolve_token(token),
        agent=str(task.get("agent") or "orca"),
        run_id=run_id,
        message="Orca worker 已取消，等待重新派发",
        idempotency_key=f"orca-cancel:{task_id}:{run_id}",
    )
    return {"task_id": task_id, "workspace_id": run_id, "cancelled": True}


def list_tasks(*, console_base: str, limit: int = 100) -> list[dict[str, Any]]:
    value = _http_json("GET", f"{console_base}/api/tasks?limit={int(limit)}")
    items = value.get("items") if isinstance(value, dict) else None
    return [item for item in (items or []) if isinstance(item, dict)]


def active_tasks(
    *,
    console_base: str,
    orca: str,
    now: float | None = None,
    runner: Runner = _run,
) -> dict[str, Any]:
    """列出班里归 Orca 管、尚未终态的任务及其实时状态（只读）。"""

    rows: list[dict[str, Any]] = []
    for task in list_tasks(console_base=console_base):
        agent = str(task.get("agent") or "")
        status = str(task.get("status") or "")
        if not agent.startswith("orca:") or status not in {"doing", "review"}:
            continue
        run_id = str(task.get("run_id") or "")
        row: dict[str, Any] = {
            "task_id": str(task.get("id") or ""),
            "title": str(task.get("title") or ""),
            "status": status,
            "agent": agent,
            "workspace_id": run_id,
            "age_min": round(_task_age_minutes(task, now=now), 1),
        }
        if run_id:
            try:
                state = sync_task(
                    str(task.get("id") or ""),
                    console_base=console_base,
                    orca=orca,
                    runner=runner,
                )
                row.update(
                    orca_status=state.get("orca_status"),
                    agent_state=state.get("agent_state"),
                    done=state.get("done"),
                    last_message=str(state.get("last_message") or "")[:160],
                )
            except BridgeError as exc:
                row.update(orca_status="unavailable", agent_state="", done=False, error=str(exc))
        rows.append(row)
    return {"items": rows, "count": len(rows)}


def _env_minutes(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else 0.0


def _task_age_minutes(task: Mapping[str, Any], *, now: float | None = None) -> float:
    from datetime import datetime, timezone

    raw = str(task.get("created_at") or "").strip()
    if not raw:
        return 0.0
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    current = datetime.now(timezone.utc) if now is None else datetime.fromtimestamp(now, timezone.utc)
    return max(0.0, (current - moment.astimezone(timezone.utc)).total_seconds() / 60.0)


def watch_once(
    *,
    console_base: str,
    orca: str,
    token: str | None = None,
    runner: Runner = _run,
    now: float | None = None,
    timeout_min: float | None = None,
    start_grace_min: float | None = None,
) -> dict[str, Any]:
    """同步一轮 Orca 任务：完成/失败/超时都收敛，不替人做验收。

    只有 ``agent=orca:*``、``status=doing`` 且带 ``run_id`` 的任务归 Orca 管；
    - 正常完成 ⇒ ``submitted``（review，不自动 done）
    - worker 失败 ⇒ ``failed``（blocked）
    - workspace 丢失超过 grace ⇒ ``failed``
    - 运行超过 timeout ⇒ ``needs_human``（不假装完成）
    所有状态事件带幂等键，重复轮询不会重复落账。
    """

    write_token = resolve_token(token)
    timeout = _env_minutes("BANDI_ORCA_TASK_TIMEOUT_MIN", 1440.0) if timeout_min is None else timeout_min
    grace = _env_minutes("BANDI_ORCA_START_GRACE_MIN", 5.0) if start_grace_min is None else start_grace_min
    changed: list[dict[str, Any]] = []
    for task in list_tasks(console_base=console_base):
        task_id = str(task.get("id") or "")
        agent = str(task.get("agent") or "")
        run_id = str(task.get("run_id") or "").strip()
        if (
            not task_id
            or not agent.startswith("orca:")
            or str(task.get("status") or "") != "doing"
            or not run_id
        ):
            continue
        age = _task_age_minutes(task, now=now)
        try:
            state = sync_task(
                task_id,
                console_base=console_base,
                orca=orca,
                runner=runner,
            )
        except Exception as exc:  # noqa: BLE001 - 单任务坏不许停整轮 watcher
            if "找不到 workspace" in str(exc) and age >= grace:
                append_event(
                    task_id,
                    "failed",
                    console_base=console_base,
                    token=write_token,
                    agent=agent,
                    run_id=run_id,
                    message=f"Orca workspace 丢失（{age:.0f} 分钟）：{exc}"[:500],
                    idempotency_key=f"orca-lost:{task_id}:{run_id}",
                )
                changed.append({"task_id": task_id, "ok": True, "event": "failed"})
            else:
                changed.append({
                    "task_id": task_id,
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}"[:300],
                })
            continue
        if not state.get("done"):
            if timeout and age >= timeout:
                append_event(
                    task_id,
                    "needs_human",
                    console_base=console_base,
                    token=write_token,
                    agent=agent,
                    run_id=run_id,
                    message=f"Orca worker 已运行 {age:.0f} 分钟，超过 {timeout:.0f} 分钟阈值，等待人工处理",
                    idempotency_key=f"orca-timeout:{task_id}:{run_id}:{timeout}",
                )
                changed.append({"task_id": task_id, "ok": True, "event": "needs_human"})
            continue
        event_type = "failed" if str(state.get("agent_state") or "") == "failed" else "submitted"
        append_event(
            task_id,
            event_type,
            console_base=console_base,
            token=write_token,
            agent=agent,
            run_id=str(state.get("workspace_id") or run_id),
            message=str(state.get("last_message") or "Orca worker 已结束")[:500],
            idempotency_key=f"orca-watch:{task_id}:{state.get('workspace_id')}",
        )
        changed.append({"task_id": task_id, "ok": True, "event": event_type})
    return {"changed": changed, "count": len(changed)}


def watch_loop(
    *,
    console_base: str,
    orca: str,
    interval: float = 15.0,
    once: bool = False,
    token: str | None = None,
    runner: Runner = _run,
) -> dict[str, Any]:
    """持续同步；``once`` 只跑一轮（测试/手工巡检）。"""

    if once:
        return watch_once(
            console_base=console_base, orca=orca, token=token, runner=runner
        )
    import time

    while True:
        try:
            result = watch_once(
                console_base=console_base, orca=orca, token=token, runner=runner
            )
            if result.get("changed"):
                print(json.dumps(result, ensure_ascii=False), flush=True)
        except Exception as exc:  # noqa: BLE001 - CLI watch 常驻，单轮炸了下一轮继续
            print(
                json.dumps(
                    {"changed": [], "count": 0, "error": f"{type(exc).__name__}: {exc}"},
                    ensure_ascii=False,
                ),
                flush=True,
            )
        time.sleep(max(5.0, float(interval)))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Orca ↔ 班底 A 方案桥")
    parser.add_argument("--console", default=None, help="班底控制台地址")
    parser.add_argument("--orca", default=None, help="Orca CLI 路径")
    sub = parser.add_subparsers(dest="command", required=True)

    start = sub.add_parser("start", help="把班底任务派到 Orca chat worktree")
    start.add_argument("--task-id", required=True)
    start.add_argument("--agent", default="claude")
    start.add_argument("--repo-path", default=str(REPO_ROOT))
    start.add_argument("--activate", action="store_true", help="切到 Orca 新 workspace")

    sync = sub.add_parser("sync", help="读 Orca 状态；可选回写班底结果")
    sync.add_argument("--task-id", required=True)
    sync.add_argument("--workspace", default=None)
    sync.add_argument("--write-result", action="store_true")
    sync.add_argument("--verdict", default="PASS", choices=("PASS", "FAIL", "UNKNOWN"))
    sync.add_argument("--summary", default="")
    sync.add_argument("--tests-detail", default="")

    watch = sub.add_parser("watch", help="轮询 Orca 并把完成态写回班底（进 review）")
    watch.add_argument("--interval", type=float, default=15.0)
    watch.add_argument("--once", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        console_base = resolve_console_base(args.console)
        orca = resolve_orca_cli(args.orca)
        if args.command == "start":
            value = start_task(
                args.task_id,
                console_base=console_base,
                orca=orca,
                repo_path=args.repo_path,
                agent=args.agent,
                activate=args.activate,
            )
        elif args.command == "watch":
            value = watch_loop(
                console_base=console_base,
                orca=orca,
                interval=args.interval,
                once=args.once,
            )
        else:
            value = sync_task(
                args.task_id,
                console_base=console_base,
                orca=orca,
                workspace_id=args.workspace,
                write_result=args.write_result,
                verdict=args.verdict,
                summary=args.summary,
                tests_detail=args.tests_detail,
            )
    except BridgeError as exc:
        print(f"orca_bridge: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(value, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

