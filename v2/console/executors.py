r"""执行器的**只读**视图（TASK-053 / T16c）。

## 这一层负责什么

把「现在谁在接单、用什么模型、线路在哪、最近一次什么时候动过」**只读**地摊开：

| id | 名称 | 模型来源 |
|---|---|---|
| `dsh-session` | DSH 会话（脑） | `~/.dsh/profiles/desktop/cordis.patch.yml` 里 `agent-default-model` 那行 |
| `claude-hand` | Claude Code 手 | `G:/CodexData/claude-profiles/allow-*.json` 的 `env.ANTHROPIC_MODEL` / `env.ANTHROPIC_BASE_URL` |
| `feishu-worker` | 飞书 worker | `~/.dssh/profiles/headless` 的配置 |

## 铁律（这一层的口径）

* **绝不回显凭据** —— 只取 `model` 与 `base_url` 的 **host**；
  `ANTHROPIC_AUTH_TOKEN` / `apiKey` / `secret` 之类**一个字节都不许**进响应；
* **不许猜模型名** —— 解析不到就写「由 harness 默认（patch 未指定）」；
* **不许假装在跑** —— 进程探测失败 ⇒ `status = None`（**不知道**，不是「没跑」）；
* **进程探测复用** `v2.console.server.probe_processes`（**不新增** PowerShell 调用 ——
  默认走 server 那个 30 秒缓存）；
* **30 秒缓存** —— 页面每 15 秒轮询一次 ⇒ 不缓存就等于每 15 秒起一个 PowerShell。

## 循环导入的处置

本模块**要**用 `v2.console.server.probe_processes`，而 server 又**要** import 本模块
⇒ 顶层互相 import 会成环 ⇒ 这里**延迟到调用时**再 import（函数内 import）。
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

#: 三个执行器的固定 id。
ID_DSH_SESSION = "dsh-session"
ID_CLAUDE_HAND = "claude-hand"
ID_FEISHU_WORKER = "feishu-worker"

#: 解析不到模型时的**固定文案**（不许猜具体模型名）。
NOTE_DEFAULT_DSH = "由 harness 默认（patch 未指定）"
NOTE_DEFAULT_FEISHU = "由 headless profile 决定"

#: 缓存时长（秒）—— 与进程探测缓存同口径。
CACHE_TTL_S = 30.0

#: DSH 桌面 profile 的 patch 文件（相对 DSH home）。
DESKTOP_PATCH_REL = "profiles/desktop/cordis.patch.yml"
#: DSH headless profile 目录（相对 DSH home）。
HEADLESS_PROFILE_REL = "profiles/headless"

#: Claude Code 的 profile 目录（**线路与模型的来源**）。
CLAUDE_PROFILES_DIR = Path(r"G:\CodexData\claude-profiles")

#: 「默认模型」在 DSH patch 里的配置行 id。
DSH_DEFAULT_MODEL_ENTRY = "agent-default-model"

#: 从 `key: value` 里抠模型名的正则（YAML 行）。
_YAML_MODEL = re.compile(r"^\s*model\s*:\s*(.+?)\s*$", re.MULTILINE)

#: DSH home 的候选位置（**按顺序**找第一个存在的）。
_DSH_HOME_CANDIDATES = (
    Path.home() / ".dsh",
    Path(r"G:\DSH-Home"),
)


# ═══════════════════════════ 执行器记录 ═══════════════════════════


@dataclass
class Executor:
    """一个执行器的只读视图。"""

    id: str
    name: str
    kind: str
    model: str
    model_source: str
    profile: str | None
    status: str | None
    last_seen: str | None
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        """转成 API 响应里的一项（**字段名与契约一一对应**）。"""
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "model": self.model,
            "model_source": self.model_source,
            "profile": self.profile,
            "status": self.status,
            "last_seen": self.last_seen,
            "note": self.note,
        }


@dataclass
class ExecutorSnapshot:
    """一次采集的结果：执行器列表 + 出错说明。"""

    executors: list[Executor] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        """转成 API 响应体。"""
        return {
            "executors": [item.as_dict() for item in self.executors],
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


def dsh_home() -> Path | None:
    """DSH home 在哪（**公开**入口 —— Phase 2C 的注册表要扫 worker profile）。

    * 找得到 ⇒ 返回那个目录；
    * 找不到 ⇒ `None`（**不猜**）。

    **为什么公开**：原来只有私有的 `_dsh_home()`，
    而 Phase 2C（`v2/console/registry.py`）**要读 worker profile 目录**
    ⇒ 不复制一份探测逻辑（**口径一处**）。
    """
    return _dsh_home()


def session_model() -> tuple[str, str, str]:
    """DSH 会话（脑）的模型 ⇒ `(model, model_source, note)`（**公开**入口）。

    Phase 2C 拿它**只读展示**「当前会话模型」（控制台**不许改**它
    —— 改会话模型属于动 DSH 的运行时）。
    """
    return _dsh_session_model(_dsh_home())


def _host_of(base_url: str) -> str:
    """从 URL 里取**主机名**（**不带凭据、不带路径**）。

    `https://llmapi.pro` ⇒ `llmapi.pro`；`https://u:p@host/x` ⇒ `host`
    （**userinfo 那一段直接扔掉** —— 它可能带凭据）。
    """
    text = str(base_url or "").strip()
    if not text:
        return ""
    text = re.sub(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", "", text)
    # 去掉 userinfo（`user:pass@host`）—— 只留 host。
    text = text.split("@", 1)[-1]
    # 去掉路径 / 查询 / 片段。
    text = text.split("/", 1)[0]
    text = text.split("?", 1)[0]
    text = text.split("#", 1)[0]
    return text.strip()


def _last_timestamp(text: str) -> str | None:
    """从自由文本里取**最近一行**的时间戳（取不到 ⇒ `None`）。

    认得两种形状：
    * `2026-11-09 22:34:38,476`（日志行首）；
    * `2026-11-09T08:59:59+08:00`（ISO）。
    """
    pattern = re.compile(
        r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,6})?)?"
    )
    matches = pattern.findall(text)
    return matches[-1] if matches else None


def _tail(path: Path, *, max_bytes: int = 64 * 1024) -> str | None:
    """读文件**尾部**（避免把大日志整个读进内存）。读不到 ⇒ `None`。"""
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - max_bytes))
            data = handle.read()
    except OSError:
        return None
    return data.decode("utf-8", errors="replace")


def _default_probe() -> dict[str, dict[str, Any]]:
    """默认的进程探测（**延迟 import** ⇒ 不与 server 成环）。"""
    from v2.console import server as console_server

    return console_server.probe_processes()


def _gateway_mark() -> str:
    """网关脚本名标记（**复用 server 的常量** ⇒ 口径一处）。"""
    from v2.console import server as console_server

    return console_server.GATEWAY_MARK


# ═══════════════════════════ 三个执行器各自的解析 ═══════════════════════════


def _dsh_session_model(dsh_home: Path | None) -> tuple[str, str, str | None]:
    """DSH 会话（脑）的模型 ⇒ `(model, model_source, note)`。

    * 解析 desktop profile 的 `cordis.patch.yml` 里 `agent-default-model` 那行的 `model:`；
    * 解析不到 ⇒ `model = "由 harness 默认（patch 未指定）"`（**不猜**）。
    """
    if dsh_home is None:
        return (NOTE_DEFAULT_DSH, "未找到 DSH home", "读不到 DSH home")
    patch = dsh_home / DESKTOP_PATCH_REL
    try:
        text = patch.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return (NOTE_DEFAULT_DSH, str(patch), f"读不到 patch：{exc}")

    # 找到 `- id: agent-default-model` 那一段，再在段内找 `model:`。
    anchor = text.find(f"- id: {DSH_DEFAULT_MODEL_ENTRY}")
    if anchor < 0:
        return (NOTE_DEFAULT_DSH, str(patch), "patch 里没有默认模型配置行")
    chunk = text[anchor : anchor + 4000]
    match = _YAML_MODEL.search(chunk)
    if match is None:
        return (NOTE_DEFAULT_DSH, str(patch), "patch 里没解析到具体模型")
    model = match.group(1).strip().strip("'\"")
    return (model, str(patch), "")


def _claude_hand_model() -> tuple[str, str, str | None, str | None]:
    """Claude Code 手的模型 ⇒ `(model, model_source, profile, note)`。

    * 读 `G:/CodexData/claude-profiles/allow-*.json` 的 `env.ANTHROPIC_MODEL`；
    * **只**取 base_url 的 **host**（**绝不**回显 token / key / secret）；
    * 多个 profile ⇒ 取**字典序第一个**能解析出 env 的 `allow-*.json`。
    """
    folder = CLAUDE_PROFILES_DIR
    try:
        candidates = sorted(folder.glob("allow-*.json"))
    except OSError as exc:
        return ("未知", str(folder), None, f"读不到 profile 目录：{exc}")
    if not candidates:
        return ("未知", str(folder), None, "没有 allow-*.json profile")

    for path in candidates:
        try:
            payload = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, TypeError, ValueError):
            continue
        if not isinstance(payload, Mapping):
            continue
        env = payload.get("env")
        if not isinstance(env, Mapping):
            continue
        model = str(env.get("ANTHROPIC_MODEL") or "").strip()
        base_url = str(env.get("ANTHROPIC_BASE_URL") or "").strip()
        host = _host_of(base_url)
        if not model and not host:
            continue
        source = f"{path}（base_url 主机 {host or '—'}）"
        note = "" if model else "profile 里没写 ANTHROPIC_MODEL（由 harness 默认）"
        return (model or "由 harness 默认（profile 未指定）", source, path.name, note)

    return ("未知", str(folder), None, "allow-*.json 里都没解析到 env")


def _feishu_worker_model(
    dsh_home: Path | None,
) -> tuple[str, str, str | None, str | None]:
    """飞书 worker 的模型 ⇒ `(model, model_source, profile, note)`。

    headless profile 里**没钉死模型** ⇒ `model = "由 headless profile 决定"`。
    """
    if dsh_home is None:
        return (NOTE_DEFAULT_FEISHU, "未找到 DSH home", None, "读不到 DSH home")
    profile_dir = dsh_home / HEADLESS_PROFILE_REL
    patch = profile_dir / "cordis.patch.yml"
    try:
        text = patch.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return (NOTE_DEFAULT_FEISHU, str(patch), None, f"读不到 headless patch：{exc}")

    match = _YAML_MODEL.search(text)
    if match is None:
        return (NOTE_DEFAULT_FEISHU, str(patch), "headless", "headless 没钉死具体模型")
    model = match.group(1).strip().strip("'\"")
    return (model, str(patch), "headless", "")


# ═══════════════════════════ 进程探测与 last_seen ═══════════════════════════


def _detect_running(
    probe: Callable[[], dict[str, dict[str, Any]]],
) -> dict[str, bool | None]:
    """跑一次探测 ⇒ `{执行器 id: 在不在}`。

    **复用**现有 `probe_processes()`（**不新增** PowerShell 调用）：
    那一趟已经查了四个进程 ⇒ 这里直接映射：

    * `feishu-worker` ← `gateway`（网关脚本就是飞书 worker）；
    * `dsh-session` ← `dsh`（DSH 桌面端 Electron 壳）；
    * `claude-hand` ← `claude`（Claude Code 进程）。

    某个键**不在**探测结果里 ⇒ `None`（**不知道**，不是「没跑」）。
    """
    try:
        result = probe()
    except Exception:  # noqa: BLE001 - 探测崩了 ⇒ 当「不知道」
        return {ID_DSH_SESSION: None, ID_CLAUDE_HAND: None, ID_FEISHU_WORKER: None}
    if not isinstance(result, Mapping):
        return {ID_DSH_SESSION: None, ID_CLAUDE_HAND: None, ID_FEISHU_WORKER: None}

    def _flag(key: str) -> bool | None:
        """取探测结果里某个键的 `running`（**不是 bool ⇒ None**）。"""
        item = result.get(key)
        if not isinstance(item, Mapping):
            return None
        running = item.get("running")
        return running if isinstance(running, bool) else None

    return {
        ID_DSH_SESSION: _flag("dsh"),
        ID_CLAUDE_HAND: _flag("claude"),
        ID_FEISHU_WORKER: _flag("gateway"),
    }


def _status_of(value: bool | None) -> str | None:
    """探测值 ⇒ 状态串（`None` ⇒ `None` = **不知道**）。"""
    if value is True:
        return "running"
    if value is False:
        return "stopped"
    return None


def _last_seen(repo_root: Path) -> dict[str, str | None]:
    """各执行器的最近一次活动时间（从对应日志取最近一行时间戳）。"""
    out: dict[str, str | None] = {
        ID_DSH_SESSION: None,
        ID_CLAUDE_HAND: None,
        ID_FEISHU_WORKER: None,
    }

    # 网关（飞书 worker）：`var/feishu-gateway.log`
    tail = _tail(repo_root / "var" / "feishu-gateway.log")
    if tail:
        out[ID_FEISHU_WORKER] = _last_timestamp(tail)

    # DSH 会话（脑）：DSH 的 session 存档（**最新一个文件的 mtime** —— 只读目录）。
    out[ID_DSH_SESSION] = _dsh_session_last_seen() or out[ID_DSH_SESSION]

    # Claude 手：Claude Code 的会话 transcript（最新一个 `.jsonl` 的 mtime）。
    out[ID_CLAUDE_HAND] = _claude_hand_last_seen()

    return out


def _dsh_session_last_seen() -> str | None:
    """DSH 会话最近一次活动（**取 session 存档里最新文件的 mtime** —— 只读目录）。

    找不到目录 ⇒ `None`（**不知道**，不假装）。
    """
    home = _dsh_home()
    if home is None:
        return None
    sessions = home / "sessions"
    best: float | None = None
    try:
        if not sessions.is_dir():
            return None
        for root, _dirs, files in os.walk(sessions):
            for name in files:
                try:
                    mtime = (Path(root) / name).stat().st_mtime
                except OSError:
                    continue
                if best is None or mtime > best:
                    best = mtime
    except OSError:
        return None
    if best is None:
        return None
    return datetime.fromtimestamp(best).isoformat(timespec="seconds")


def _claude_hand_last_seen() -> str | None:
    """Claude Code 手最近一次活动（**取 transcript 的 mtime** —— 只读目录）。

    找不到目录 ⇒ `None`（**不知道**，不假装）。
    """
    projects = Path.home() / ".claude" / "projects"
    best: float | None = None
    try:
        if not projects.is_dir():
            return None
        for child in projects.iterdir():
            try:
                if not child.is_dir():
                    continue
                for item in child.iterdir():
                    if not item.is_file() or item.suffix != ".jsonl":
                        continue
                    try:
                        mtime = item.stat().st_mtime
                    except OSError:
                        continue
                    # ⚠️ 比较必须**在这一层**（每个文件比一次）——
                    # 放在外层就只比「每个项目目录的最后��个文件」⇒ 会漏掉更新的。
                    if best is None or mtime > best:
                        best = mtime
            except OSError:
                continue
    except OSError:
        return None
    if best is None:
        return None
    return datetime.fromtimestamp(best).isoformat(timespec="seconds")


# ═══════════════════════════ 主入口（带缓存）═══════════════════════


class ExecutorCache:
    """执行器视图的**短缓存**（30 秒）—— 页面每 15 秒轮询一次。

    **为什么**：进程探测要起 PowerShell（**约 10 秒**）⇒ 不缓存的话
    页面每 15 秒就起一个 ⇒ 本机被拖死。

    **口径**：命中缓存 ⇒ **不起进程**；探测失败**也缓存**（结果本身是「不知道」）。
    """

    def __init__(
        self,
        *,
        ttl_s: float = CACHE_TTL_S,
        now_fn: Callable[[], float] = time.monotonic,
        probe: Callable[[], dict[str, dict[str, Any]]] | None = None,
    ) -> None:
        self._ttl_s = float(ttl_s)
        self._now = now_fn
        self._probe = probe
        self._entry: tuple[dict[str, Any], float] | None = None

    @property
    def ttl_s(self) -> float:
        """缓存时长（秒）。"""
        return self._ttl_s

    def clear(self) -> None:
        """丢掉缓存（下次重新采集）—— 测试用。"""
        self._entry = None

    def get(
        self,
        repo_root: Path,
        *,
        now_fn: Callable[[], float] | None = None,
    ) -> tuple[dict[str, Any], bool, float]:
        """拿一份执行器视图 ⇒ `(响应体, 是否命中缓存, 缓存年龄秒)`。"""
        clock = now_fn if now_fn is not None else self._now
        now = float(clock())
        entry = self._entry
        if entry is not None:
            payload, at = entry
            age = now - at
            if 0 <= age < self._ttl_s:
                return dict(payload), True, age

        payload = self._collect(repo_root)
        self._entry = (dict(payload), float(clock()))
        return dict(payload), False, 0.0

    def _collect(self, repo_root: Path) -> dict[str, Any]:
        """真采集一次。"""
        probe = self._probe if self._probe is not None else _default_probe
        running = _detect_running(probe)
        last_seen = _last_seen(repo_root)
        dsh_home = _dsh_home()

        errors: list[str] = []

        dsh_model, dsh_source, dsh_note = _dsh_session_model(dsh_home)
        if dsh_note:
            errors.append(f"{ID_DSH_SESSION}: {dsh_note}")

        claude_model, claude_source, claude_profile, claude_note = _claude_hand_model()
        if claude_note:
            errors.append(f"{ID_CLAUDE_HAND}: {claude_note}")

        feishu_model, feishu_source, feishu_profile, feishu_note = _feishu_worker_model(
            dsh_home
        )
        if feishu_note:
            errors.append(f"{ID_FEISHU_WORKER}: {feishu_note}")

        snapshot = ExecutorSnapshot(
            executors=[
                Executor(
                    id=ID_DSH_SESSION,
                    name="DSH 会话（脑）",
                    kind="brain",
                    model=dsh_model,
                    model_source=dsh_source,
                    profile="desktop",
                    status=_status_of(running.get(ID_DSH_SESSION)),
                    last_seen=last_seen.get(ID_DSH_SESSION),
                    note=dsh_note or "桌面端会话（脑）",
                ),
                Executor(
                    id=ID_CLAUDE_HAND,
                    name="Claude Code 手",
                    kind="hand",
                    model=claude_model,
                    model_source=claude_source,
                    profile=claude_profile,
                    status=_status_of(running.get(ID_CLAUDE_HAND)),
                    last_seen=last_seen.get(ID_CLAUDE_HAND),
                    note=claude_note or "只读展示（切换执行器是 Phase 2）",
                ),
                Executor(
                    id=ID_FEISHU_WORKER,
                    name="飞书 worker",
                    kind="worker",
                    model=feishu_model,
                    model_source=feishu_source,
                    profile=feishu_profile,
                    status=_status_of(running.get(ID_FEISHU_WORKER)),
                    last_seen=last_seen.get(ID_FEISHU_WORKER),
                    note=feishu_note or "只读展示（切换执行器是 Phase 2）",
                ),
            ],
            errors=errors,
        )
        return snapshot.as_dict()
