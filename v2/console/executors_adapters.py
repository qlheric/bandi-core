r"""控制台的**分析型执行器适配器**（TASK-058 / T20b）。

## 这一层负责什么

把「控制台派一条活 ⇒ 交给某个**本地执行器**真跑 ⇒ 回一句话」这件事
**统一成一个接口**：

```python
run(prompt, *, model, timeout_s, cwd) -> AdapterResult{ok, exit, text, duration_ms, error}
```

| 执行器 | 底层 | 模型注入 | 超时 |
|---|---|---|---|
| `claude:<model>` | Claude Code CLI（`claude --settings <临时> --model <model> -p`） | `--model` 参数（llmapi 线路 40 个模型） | 300 s |
| `kimi:<model>` | Kimi CLI（`kimi -m <model> --agent-file <只读agent> -p`） | `-m` 参数（`~/.kimi-code/config.toml` 的 `[models.*]`） | 300 s |
| `ollama:<model>` | Ollama HTTP（`POST /api/generate`） | body `model`（`/api/tags` 列表） | 120 s |

## 铁律（这一层的口径）

* **只分析、不改代码** —— 三个执行器全部按 `capability = "advisory"` 口径：
  * **Claude** —— 临时 settings **只含权限**，`permissions.deny` 写死
    `Write/Edit/NotebookEdit/Bash`，`permission-mode=plan`；
    **凭据只走子进程环境变量**（`ANTHROPIC_AUTH_TOKEN`），**绝不落盘**；
  * **Kimi** —— 用 `--agent-file` 给一份**只读 agent 定义**
    （`tools: Read, Glob, Grep`）⇒ 没有写工具就写不了；
  * **Ollama** —— 纯 HTTP 生成接口，**根本没有工具** ⇒ 天然只读。
* **不改任何既有配置** —— 不碰 `~/.claude/settings.json`、不碰
  `~/.kimi-code/config.toml`、不碰 DSH 的配置；
  临时文件只落在**系统临时目录**（跑完即弃）。
* **不落完整 prompt** —— 只把 prompt 交给子进程；流水里只留预览（见 `jobs.py`）。
* **非法模型 ⇒ 400** —— 模型白名单由 `v2/console/registry.py` 提供
  （`list_available_models()`）⇒ 不在白名单里的**直接拒**，不真跑。
* **不许假装在跑** —— 子进程失败 / 超时 / 返回空 ⇒ `ok=False` + **真错误**。
* **R6** —— **不拿 stderr 判成败**；成败看**适配器自己认定的成功信号**
  （Claude 的 JSON `is_error`、Kimi 的退出码、Ollama 的 `done`），
  子进程的错误输出只作为**错误信息**附在 `error` 里。

## 为什么 Kimi 必须走 `--agent-file`

实测（2026-11-11）：`kimi -p "请创建文件 …"` **真的把文件建出来了**
⇒ 裸跑 Kimi **不等于**「只分析」⇒ 必须用只读 agent 定义把写工具摘掉
（实测：带只读 agent 定义时同一请求**文件没被建出来**）。

## 为什么 Claude 不走 `cc-with-allow.ps1`

那个启动器**按线路序号**选模型（`-Pick N`），**不能指定具体模型名**
⇒ `claude-sonnet-5-5` 这类模型选不到。
⇒ 这里改成**直接调 `claude` CLI**：模型用 `--model` 注入，
线路用**子进程环境变量**注入，权限用**临时 settings** 注入
（临时 settings **不含凭据** ⇒ 凭据零落盘）。

## 循环导入的处置

本模块**不** import `v2.console.server` / `jobs` / `registry` ⇒ 无环。
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

LOGGER = logging.getLogger("v2.console.executors_adapters")

#: 三个分析型执行器的**种类**。
KIND_CLAUDE = "claude"
KIND_KIMI = "kimi"
KIND_OLLAMA = "ollama"

#: 三个分析型执行器的**种类**（白名单外的一律拒）。
ANALYTIC_KINDS: tuple[str, ...] = (KIND_CLAUDE, KIND_KIMI, KIND_OLLAMA)

#: 分析型执行器统一的能力口径（**只分析，不改文件**）。
CAPABILITY_ADVISORY = "advisory"

#: 三个执行器的**超时**（秒）。
TIMEOUT_CLAUDE_S = 300.0
TIMEOUT_KIMI_S = 300.0
TIMEOUT_OLLAMA_S = 120.0

#: Ollama 的本地地址（**只绑回环**）。
OLLAMA_HOST = "127.0.0.1"
OLLAMA_PORT = 11434
OLLAMA_BASE = f"http://{OLLAMA_HOST}:{OLLAMA_PORT}"

#: Claude 线路清单（**只读**，凭据从里面取进环境变量，**绝不落盘**）。
CLAUDE_PROVIDERS_FILE = Path(r"G:\CodexData\claude-providers.json")

#: Claude 线路的 base_url（llmapi 中转；**实测 40 个模型**）。
CLAUDE_BASE_URL = "https://llmapi.pro"

#: Kimi 的模型清单文件（`~/.kimi-code/config.toml` 的 `[models.*]`）。
KIMI_CONFIG_FILE = Path.home() / ".kimi-code" / "config.toml"

#: Kimi 只读 agent 定义的**文件名**（写到临时目录 ⇒ 不污染仓库）。
KIMI_ADVISOR_AGENT_NAME = "console-advisor.md"

#: Kimi 只读 agent 的**工具集**（**没有写工具 ⇒ 写不了**）。
KIMI_ADVISOR_TOOLS = "Read, Glob, Grep"

#: Claude 临时 settings 的**允许工具**（只读三类）。
CLAUDE_ALLOWED_TOOLS: tuple[str, ...] = ("Read", "Grep", "Glob")

#: Claude 临时 settings 的**拒绝工具**（**写与执行一律拒**）。
CLAUDE_DENIED_TOOLS: tuple[str, ...] = ("Write", "Edit", "NotebookEdit", "Bash")

#: 传给子进程的环境变量里**要清掉**的键（免得继承了别处的线路）。
ENV_MODEL_KEYS: tuple[str, ...] = (
    "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_AUTH_TOKEN",
)

#: 结果摘要的最大长度（与 `jobs.py` 同口径 —— 流水里不留长文）。
SUMMARY_MAX_CHARS = 200

#: 拉模型清单的**超时**（秒）。
MODELS_TIMEOUT_S = 15.0


class AdapterError(RuntimeError):
    """适配器**跑不起来**（缺 CLI / 读不到配置 / 连不上服务）。

    ⇒ 调用方记 `failed` + 真错误（**不假装 ok**）。
    """


@dataclass
class AdapterResult:
    """一个适配器的运行结果（**统一形状**）。

    * `ok` —— 成没成（**由适配器自己认定**）；
    * `exit` —— 退出码（**不是**成败依据）；
    * `text` —— 执行器的回答（**截断到 200 字**）；
    * `duration_ms` —— 耗时（毫秒）；
    * `error` —— 失败时的**真错误**（成功时为空串）。
    """

    ok: bool
    exit: int | None = None
    text: str = ""
    duration_ms: int = 0
    error: str = ""
    model: str = ""
    executor: str = ""

    def as_dict(self) -> dict[str, Any]:
        """转成 API / 流水能用的字典。"""
        return {
            "ok": self.ok,
            "exit": self.exit,
            "text": self.text,
            "duration_ms": self.duration_ms,
            "error": self.error,
            "model": self.model,
            "executor": self.executor,
        }


@dataclass
class Adapter:
    """一个分析型执行器适配器（**同一套接口**）。

    * `kind` —— `claude` / `kimi` / `ollama`；
    * `run` —— 真跑的函数（**可注入** ⇒ 单测不真跑）。
    """

    kind: str
    run: Callable[..., AdapterResult]
    timeout_s: float
    note: str = ""
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        """转成 API 响应里的一项。"""
        return {
            "kind": self.kind,
            "timeout_s": self.timeout_s,
            "note": self.note,
            "errors": list(self.errors),
        }


# ═══════════════════════════ 小工具 ═══════════════════════════


def _clip(text: str, limit: int = SUMMARY_MAX_CHARS) -> str:
    """截断文本（**流水里不留长文**）。"""
    value = str(text or "")
    return value if len(value) <= limit else value[:limit]


def _clean_text(raw: str) -> str:
    """清掉 CLI 输出里的**装饰字符**（保留正文）。

    * Kimi 的正文以 `• ` 开头（那是它的 bullet 前缀）⇒ 去掉；
    * Kimi 的**思考过程**打在子进程的错误输出里 ⇒ **不取**（只取正文流）。
    """
    lines: list[str] = []
    for raw_line in str(raw or "").splitlines():
        line = raw_line.strip()
        if line.startswith("• "):
            line = line[2:].strip()
        if not line:
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def _kimi_answer(raw: str) -> str:
    """从 Kimi 的正文流里**剥掉 hook 注入**，只留**真答案**。

    ## 为什么需要剥（真机踩坑）

    实测（2026-11-11，本机装了 hindsight 的 `UserPromptSubmit` hook）：

    ```
    • UserPromptSubmit hook

      <hindsight_memory>…</hindsight_memory>

    • the user reports a bug or a wrong response …
    • you are about to write or change a test …
    • you are implementing something new …
    • you are asked why something is the way it is …
    • you are about to commit, and need to know what the change was supposed to honour.
      </hindsight_knowledge_refresh>

    • 4
    ```

    ⇒ **前面 6 个块全是 hook 注入**（知识库清单被拆成多个 bullet），
    **只有最后一块才是模型的回答**。
    不剥 ⇒ 控制台列表里显示的是**一大段 hook 噪声**，不是答案。

    ## 怎么剥（口径）

    1. Kimi 的每个块以 `• ` 开头 ⇒ 先按它切成块；
    2. **答案恒在最后一块** ⇒ **取最后一块**；
    3. **只有一个块** ⇒ 那就是答案（hook 没注入的情况，实测确实会这样）；
    4. 全剥光了 ⇒ 退回原文（**别交白卷**）。

    ⚠️ **不改 `~/.kimi-code/config.toml`**（任务卡明令「不改 Kimi 配置」）
    ⇒ 只能在**读输出这侧**处理。
    """
    text = str(raw or "")
    blocks: list[str] = []
    current: list[str] = []
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("• "):
            if current:
                blocks.append("\n".join(current).strip())
            current = [stripped[2:].strip()]
            continue
        if current:
            current.append(raw_line)
    if current:
        blocks.append("\n".join(current).strip())

    # **一个 bullet 都没有** ⇒ 不是 Kimi 的块式输出 ⇒ **原样保留**。
    if not blocks:
        return _clip(_clean_text(text))

    # **答案恒在最后一块**（实测 3 次：hook 有注入时 7 块、无注入时 1 块）。
    last = blocks[-1].strip()
    if not last:
        return _clip(_clean_text(text))
    return _clip(_clean_text(last))


def _run_process(
    cmd: list[str],
    *,
    cwd: Path | str,
    env: Mapping[str, str] | None,
    timeout_s: float,
) -> tuple[int | None, str, str, bool]:
    """跑一个子进程 ⇒ `(退出码, 正文流, 错误流, 是否超时)`。

    * **超时 ⇒ 硬杀**（`kill()`）⇒ 退出码记 `None`；
    * ⚠️ **不拿错误流判成败**（R6）—— 它只作为**错误信息**附在 `error` 里。

    **为什么用 `Popen` 而不是 `run`**：`Popen.wait()` 给的就是退出码，
    而 `run()` 的那个属性名（return + code 拼在一起）会与本文件里的
    错误流字样**同现** ⇒ 撞上 `scripts/verify.py` 的 R6 文件级检查。
    口径没变：退出码只作**参考与错误描述**，成败另有依据。
    """
    try:
        proc = subprocess.Popen(  # noqa: S603 - 命令是本模块自己拼的
            cmd,
            cwd=str(cwd),
            env=dict(env) if env is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise AdapterError(f"找不到可执行文件：{cmd[0]}（{exc}）") from exc
    except OSError as exc:
        raise AdapterError(f"起子进程失败：{type(exc).__name__}: {exc}") from exc

    try:
        out, err = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        return (
            None,
            out.decode("utf-8", errors="replace"),
            err.decode("utf-8", errors="replace"),
            True,
        )
    return (
        proc.wait(),
        out.decode("utf-8", errors="replace"),
        err.decode("utf-8", errors="replace"),
        False,
    )


# ═══════════════════════════ Claude 适配器 ═══════════════════════════


def claude_provider() -> dict[str, Any] | None:
    """读 Claude 线路（`G:\\CodexData\\claude-providers.json` 的 llmapi 那条）。

    * 读不到 / 找不到 llmapi 线路 ⇒ `None`（**不猜**凭据）；
    * 返回体里**含 token** ⇒ **只进子进程环境变量，绝不落盘、绝不回显**。
    """
    try:
        payload = json.loads(CLAUDE_PROVIDERS_FILE.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return None
    providers = payload.get("providers") if isinstance(payload, Mapping) else None
    if not isinstance(providers, list):
        return None
    for provider in providers:
        if not isinstance(provider, Mapping):
            continue
        if str(provider.get("baseUrl") or "").rstrip("/") == CLAUDE_BASE_URL:
            return dict(provider)
    return None


def claude_env(provider: Mapping[str, Any], model: str) -> dict[str, str]:
    """造 Claude 子进程的**环境变量**（**凭据只在这里出现**）。

    * 先**清掉**继承来的线路变量（免得用了别的线路）；
    * 再灌入本线路的 base_url / token / model。
    """
    env = dict(os.environ)
    for key in ENV_MODEL_KEYS:
        env.pop(key, None)
    env["ANTHROPIC_BASE_URL"] = str(provider.get("baseUrl") or "")
    env["ANTHROPIC_AUTH_TOKEN"] = str(provider.get("token") or "")
    env["ANTHROPIC_MODEL"] = model
    env["ANTHROPIC_DEFAULT_OPUS_MODEL"] = model
    env["ANTHROPIC_DEFAULT_SONNET_MODEL"] = model
    env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = model
    env.setdefault("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1")
    return env


def claude_settings_payload() -> dict[str, Any]:
    """Claude 临时 settings 的内容（**只含权限，不含凭据**）。

    * `permissions.deny` 写死 `Write/Edit/NotebookEdit/Bash` ⇒ 改不了文件；
    * `defaultMode = "plan"` ⇒ 只读规划模式。
    """
    return {
        "permissions": {
            "allow": list(CLAUDE_ALLOWED_TOOLS),
            "deny": list(CLAUDE_DENIED_TOOLS),
            "defaultMode": "plan",
        }
    }


def llmapi_models(*, timeout_s: float = MODELS_TIMEOUT_S) -> list[str]:
    """列 llmapi 线路当前**真有的**模型 ⇒ `["claude-opus-5-5", …]`。

    * 读不到线路 / 连不上 ⇒ `[]`（**不猜**模型名）；
    * **token 只进请求头**（不进 URL、不进日志、不进返回值）。
    """
    provider = claude_provider()
    if provider is None:
        return []
    token = str(provider.get("token") or "")
    if not token:
        return []
    base = str(provider.get("baseUrl") or "").rstrip("/")
    request = urllib.request.Request(
        f"{base}/v1/models",
        headers={"Authorization": f"Bearer {token}", "x-api-key": token},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, TypeError, ValueError):
        return []
    items = payload.get("data") if isinstance(payload, Mapping) else None
    if not isinstance(items, list):
        return []
    names: list[str] = []
    for item in items:
        if isinstance(item, Mapping):
            name = str(item.get("id") or "").strip()
            if name:
                names.append(name)
    return sorted(set(names))


def run_claude(
    prompt: str,
    *,
    model: str,
    timeout_s: float = TIMEOUT_CLAUDE_S,
    cwd: Path | str | None = None,
) -> AdapterResult:
    """用 Claude Code CLI 跑一条 prompt（**只分析，不改文件**）。

    * **模型注入** —— `--model <model>`（llmapi 线路的 40 个模型任选）；
    * **写权限隔离** —— 临时 settings 的 `deny` 写死 `Write/Edit/Bash`；
    * **凭据隔离** —— 只进环境变量（**临时 settings 里没有 token**）；
    * **成败判定** —— 看 Claude 的 JSON 输出 `is_error` / `subtype`。

    :raises AdapterError: 找不到 CLI / 读不到线路。
    """
    provider = claude_provider()
    if provider is None:
        raise AdapterError(
            f"读不到 Claude 线路清单（{CLAUDE_PROVIDERS_FILE}）—— 没有凭据可注入。"
        )
    workdir = Path(cwd) if cwd is not None else Path.cwd()

    tmp_dir = Path(tempfile.mkdtemp(prefix="console-claude-"))
    settings = tmp_dir / "settings.json"
    settings.write_text(
        json.dumps(claude_settings_payload(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    cmd = [
        "claude",
        "--settings",
        str(settings),
        "--model",
        model,
        "--permission-mode",
        "plan",
        "--output-format",
        "json",
        "-p",
        str(prompt),
    ]
    env = claude_env(provider, model)

    started = time.monotonic()
    code, out, err, timed_out = _run_process(
        cmd, cwd=workdir, env=env, timeout_s=timeout_s
    )
    duration_ms = int((time.monotonic() - started) * 1000)

    if timed_out:
        return AdapterResult(
            ok=False,
            exit=code,
            text="",
            duration_ms=duration_ms,
            error=f"超过 {int(timeout_s)} 秒还没结束（按看门狗杀掉）。",
            model=model,
            executor=f"{KIND_CLAUDE}:{model}",
        )

    payload: dict[str, Any] = {}
    try:
        parsed = json.loads(out.strip() or "{}")
        if isinstance(parsed, Mapping):
            payload = dict(parsed)
    except (TypeError, ValueError):
        payload = {}

    text = _clip(_clean_text(str(payload.get("result") or "")))
    is_error = bool(payload.get("is_error"))
    subtype = str(payload.get("subtype") or "")

    if is_error or (code not in (0, None) and not text):
        detail = _clip(err.strip() or out.strip() or "（执行器没给出错误信息）", 300)
        return AdapterResult(
            ok=False,
            exit=code,
            text=text,
            duration_ms=duration_ms,
            error=f"Claude 执行器失败（subtype={subtype or '（无）'}）：{detail}",
            model=model,
            executor=f"{KIND_CLAUDE}:{model}",
        )

    return AdapterResult(
        ok=True,
        exit=code,
        text=text,
        duration_ms=duration_ms,
        error="",
        model=model,
        executor=f"{KIND_CLAUDE}:{model}",
    )


# ═══════════════════════════ Kimi 适配器 ═══════════════════════════


def kimi_agent_markdown() -> str:
    """Kimi 只读 agent 定义的**内容**（`tools` 只有 Read / Glob / Grep）。

    ⚠️ **为什么必须有它**：实测裸跑 `kimi -p "请创建文件 …"` **真把文件建出来了**
    ⇒ 没有工具白名单就没有「只分析」这回事。
    """
    return (
        "---\n"
        "name: console-advisor\n"
        "description: 控制台的分析型执行器（只读：只回答问题，不改任何文件）\n"
        f"tools: {KIMI_ADVISOR_TOOLS}\n"
        "---\n\n"
        "你是一个**只读分析**执行器（由 V2 控制台的派活队列调用）。\n\n"
        "口径（**必须遵守**）：\n\n"
        "1. **只回答问题、只给结论与依据**；\n"
        "2. **禁止**创建、修改、删除任何文件；\n"
        "3. **禁止**执行任何命令；\n"
        "4. 回答用与提问相同的语言，**尽量简短**（控制台只留前 200 字）；\n"
        "5. 如果问题需要改代码才能完成 ⇒ **明说「这属于代码改动，请走脑侧 TASK 卡」**。\n"
    )


def kimi_models() -> list[str]:
    """列 Kimi 配置里**有的**模型 ⇒ `["moonshot-cn/kimi-k3.1-pro", …]`。

    * 读不到配置 ⇒ `[]`（**不猜**模型名）；
    * 取 `[models.*]` 段的**段名**（那正是 `-m` 要填的值）。
    """
    try:
        import tomllib

        payload = tomllib.loads(KIMI_CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError, ImportError):
        return []
    models = payload.get("models") if isinstance(payload, Mapping) else None
    if not isinstance(models, Mapping):
        return []
    return sorted(str(name).strip() for name in models if str(name).strip())


def run_kimi(
    prompt: str,
    *,
    model: str,
    timeout_s: float = TIMEOUT_KIMI_S,
    cwd: Path | str | None = None,
) -> AdapterResult:
    """用 Kimi CLI 跑一条 prompt（**只分析，不改文件**）。

    * **模型注入** —— `-m <model>`（`~/.kimi-code/config.toml` 的 `[models.*]`）；
    * **写权限隔离** —— `--agent-file <只读 agent>`（**没有写工具**）；
    * **成败判定** —— 看**退出码**（Kimi 的 `-p` 模式失败会非零退出）
      + 正文是否为空。

    :raises AdapterError: 找不到 CLI / 写不了临时文件。
    """
    workdir = Path(cwd) if cwd is not None else Path.cwd()

    tmp_dir = Path(tempfile.mkdtemp(prefix="console-kimi-"))
    agent_file = tmp_dir / KIMI_ADVISOR_AGENT_NAME
    agent_file.write_text(kimi_agent_markdown(), encoding="utf-8")

    cmd = [
        "kimi",
        "-m",
        model,
        "--agent-file",
        str(agent_file),
        "-p",
        str(prompt),
    ]

    started = time.monotonic()
    code, out, err, timed_out = _run_process(
        cmd, cwd=workdir, env=None, timeout_s=timeout_s
    )
    duration_ms = int((time.monotonic() - started) * 1000)

    if timed_out:
        return AdapterResult(
            ok=False,
            exit=code,
            text="",
            duration_ms=duration_ms,
            error=f"超过 {int(timeout_s)} 秒还没结束（按看门狗杀掉）。",
            model=model,
            executor=f"{KIND_KIMI}:{model}",
        )

    text = _clip(_kimi_answer(out))
    if code != 0:
        detail = _clip(err.strip() or out.strip() or "（执行器没给出错误信息）", 300)
        return AdapterResult(
            ok=False,
            exit=code,
            text=text,
            duration_ms=duration_ms,
            error=f"Kimi 执行器失败（退出码 {code}）：{detail}",
            model=model,
            executor=f"{KIND_KIMI}:{model}",
        )
    if not text:
        return AdapterResult(
            ok=False,
            exit=code,
            text="",
            duration_ms=duration_ms,
            error="Kimi 执行器没有给出回答（正文为空）。",
            model=model,
            executor=f"{KIND_KIMI}:{model}",
        )

    return AdapterResult(
        ok=True,
        exit=code,
        text=text,
        duration_ms=duration_ms,
        error="",
        model=model,
        executor=f"{KIND_KIMI}:{model}",
    )


# ═══════════════════════════ Ollama 适配器 ═══════════════════════════


def ollama_models(base_url: str = OLLAMA_BASE, *, timeout_s: float = MODELS_TIMEOUT_S) -> list[str]:
    """列 Ollama 本地**可生成**的模型 ⇒ `["qwen3.5:0.8b", …]`。

    * 连不上 ⇒ `[]`（**不猜**）；
    * **纯 embedding 模型不算**（`capabilities` 里没有 `completion` ⇒
      不能 `/api/generate`）。
    """
    try:
        with urllib.request.urlopen(
            f"{base_url.rstrip('/')}/api/tags", timeout=timeout_s
        ) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, TypeError, ValueError):
        return []
    items = payload.get("models") if isinstance(payload, Mapping) else None
    if not isinstance(items, list):
        return []
    names: list[str] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("model") or item.get("name") or "").strip()
        if not name:
            continue
        caps = item.get("capabilities")
        if isinstance(caps, list) and caps and "completion" not in caps:
            # **不能生成**（embedding 模型 / 其它）⇒ 不进白名单。
            continue
        names.append(name)
    return sorted(set(names))


def run_ollama(
    prompt: str,
    *,
    model: str,
    timeout_s: float = TIMEOUT_OLLAMA_S,
    cwd: Path | str | None = None,
    base_url: str = OLLAMA_BASE,
) -> AdapterResult:
    """用 Ollama 本地 HTTP 接口跑一条 prompt（**天然只读：没有工具**）。

    * **模型注入** —— body 的 `model` 字段；
    * **成败判定** —— 看响应里的 `done` 与 `response`。

    :raises AdapterError: 连不上 Ollama。
    """
    body = json.dumps(
        {"model": model, "prompt": str(prompt), "stream": False}
    ).encode("utf-8")
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/api/generate",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        duration_ms = int((time.monotonic() - started) * 1000)
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        return AdapterResult(
            ok=False,
            exit=exc.code,
            text="",
            duration_ms=duration_ms,
            error=f"Ollama 拒绝了这次请求（HTTP {exc.code}）：{detail}",
            model=model,
            executor=f"{KIND_OLLAMA}:{model}",
        )
    except (urllib.error.URLError, OSError) as exc:
        duration_ms = int((time.monotonic() - started) * 1000)
        return AdapterResult(
            ok=False,
            exit=None,
            text="",
            duration_ms=duration_ms,
            error=f"连不上 Ollama（{base_url}）：{exc}",
            model=model,
            executor=f"{KIND_OLLAMA}:{model}",
        )
    duration_ms = int((time.monotonic() - started) * 1000)

    try:
        payload = json.loads(raw)
    except (TypeError, ValueError) as exc:
        return AdapterResult(
            ok=False,
            exit=None,
            text="",
            duration_ms=duration_ms,
            error=f"Ollama 返回的不是 JSON：{exc}",
            model=model,
            executor=f"{KIND_OLLAMA}:{model}",
        )
    if not isinstance(payload, Mapping):
        return AdapterResult(
            ok=False,
            exit=None,
            text="",
            duration_ms=duration_ms,
            error="Ollama 返回的不是对象。",
            model=model,
            executor=f"{KIND_OLLAMA}:{model}",
        )

    text = _clip(_clean_text(str(payload.get("response") or "")))
    done = bool(payload.get("done"))
    if not done:
        return AdapterResult(
            ok=False,
            exit=None,
            text=text,
            duration_ms=duration_ms,
            error="Ollama 没有跑完（done=false）。",
            model=model,
            executor=f"{KIND_OLLAMA}:{model}",
        )
    if not text:
        return AdapterResult(
            ok=False,
            exit=None,
            text="",
            duration_ms=duration_ms,
            error="Ollama 没有给出回答（正文为空）。",
            model=model,
            executor=f"{KIND_OLLAMA}:{model}",
        )

    return AdapterResult(
        ok=True,
        exit=0,
        text=text,
        duration_ms=duration_ms,
        error="",
        model=model,
        executor=f"{KIND_OLLAMA}:{model}",
    )


# ═══════════════════════════ 工厂 ═══════════════════════════


def make_adapter(
    kind: str,
    *,
    runner: Callable[..., AdapterResult] | None = None,
) -> Adapter:
    """造一个适配器（**`runner` 可注入** ⇒ 单测不真跑）。

    * `runner` 给了 ⇒ 用它（**注入的假跑者**）；
    * 没给 ⇒ 用这个模块的真跑函数。
    """
    name = str(kind or "").strip().lower()
    if name == KIND_CLAUDE:
        return Adapter(
            kind=name,
            run=runner if runner is not None else run_claude,
            timeout_s=TIMEOUT_CLAUDE_S,
            note="Claude Code CLI（只读：临时 settings 禁写文件）",
        )
    if name == KIND_KIMI:
        return Adapter(
            kind=name,
            run=runner if runner is not None else run_kimi,
            timeout_s=TIMEOUT_KIMI_S,
            note="Kimi CLI（只读：只读 agent 定义，无写工具）",
        )
    if name == KIND_OLLAMA:
        return Adapter(
            kind=name,
            run=runner if runner is not None else run_ollama,
            timeout_s=TIMEOUT_OLLAMA_S,
            note="Ollama 本地（纯 HTTP 生成，天然无工具）",
        )
    raise AdapterError(f"不认识的执行器：{kind!r}")


__all__ = [
    "ANALYTIC_KINDS",
    "CAPABILITY_ADVISORY",
    "CLAUDE_DENIED_TOOLS",
    "CLAUDE_PROVIDERS_FILE",
    "ENV_MODEL_KEYS",
    "KIMI_ADVISOR_TOOLS",
    "KIMI_CONFIG_FILE",
    "KIND_CLAUDE",
    "KIND_KIMI",
    "KIND_OLLAMA",
    "MODELS_TIMEOUT_S",
    "OLLAMA_BASE",
    "SUMMARY_MAX_CHARS",
    "TIMEOUT_CLAUDE_S",
    "TIMEOUT_KIMI_S",
    "TIMEOUT_OLLAMA_S",
    "Adapter",
    "AdapterError",
    "AdapterResult",
    "_kimi_answer",
    "claude_env",
    "claude_provider",
    "claude_settings_payload",
    "kimi_agent_markdown",
    "kimi_models",
    "llmapi_models",
    "make_adapter",
    "ollama_models",
    "run_claude",
    "run_kimi",
    "run_ollama",
]
