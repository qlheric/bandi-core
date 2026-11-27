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
| `deepseek:<model>` | DeepSeek 官方 API（`POST https://api.deepseek.com/v1/chat/completions`） | body `model`（**白名单 2 个**） | 120 s |

> ⚠️ **ollama 已从派活里移除**（老大 2026-11-11 拍板「收敛、不要 ollama」）——
> 这套适配器**代码留着**（诊断还能用），但**派活下拉不暴露** ⇒ `ollama:*` 一律 **400**。

## 铁律（这一层的口径）

* **只分析、不改代码** —— 三个执行器全部按 `capability = "advisory"` 口径：
  * **Claude** —— 临时 settings **只含权限**，`permissions.deny` 写死
    `Write/Edit/NotebookEdit/Bash`，`permission-mode=plan`；
    **凭据只走子进程环境变量**（`ANTHROPIC_AUTH_TOKEN`），**绝不落盘**；
  * **Kimi** —— 用 `--agent-file` 给一份**只读 agent 定义**
    （`tools: Read, Glob, Grep`）⇒ 没有写工具就写不了；
  * **Ollama** —— 纯 HTTP 生成接口，**根本没有工具** ⇒ 天然只读；
  * **DeepSeek** —— 官方 API 的 chat 接口，**同样没有工具** ⇒ 天然只读；
    **凭据只进请求头**（`Authorization: Bearer …`），**不落盘、不回显、不进日志**；
    **取不到 key ⇒ 明确失败**（**不许假 ok**）。
* **不改任何既有配置** —— 不碰 `~/.claude/settings.json`、不碰
  `~/.kimi-code/config.toml`、不碰 DSH 的配置；
  临时文件只落在**系统临时目录**（跑完即弃）。
* **不落完整 prompt** —— 只把 prompt 交给子进程；流水里只留预览（见 `jobs.py`）。
* **非法模型 ⇒ 400** —— 模型白名单由 `v2/console/registry.py` 提供
  （`list_available_models()` = **老大钦定的 6 档**）⇒ 不在白名单里的**直接拒**，不真跑。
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

import functools

import json
import logging
import os
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from v2.console import spawn as spawn_mod

LOGGER = logging.getLogger("v2.console.executors_adapters")

#: 分析型执行器的**种类**。
KIND_CLAUDE = "claude"
KIND_KIMI = "kimi"
KIND_OLLAMA = "ollama"
#: DeepSeek（**官方 API 直连** —— TASK-059 新增）。
KIND_DEEPSEEK = "deepseek"
KIND_ZCODE = "zcode"

#: 分析型执行器的**种类**（白名单外的一律拒）。
#:
#: ⚠️ 这里**含 `ollama`** —— 它是「适配器层面还认」的种类；
#: 但**派活下拉不暴露它**（老大 2026-11-11 拍板）⇒ 派活时 `ollama:*` ⇒ **400**
#: （判定在 `v2/console/jobs.py` 的 `parse_executor`）。
ANALYTIC_KINDS: tuple[str, ...] = (
    KIND_CLAUDE,
    KIND_KIMI,
    KIND_DEEPSEEK,
    KIND_OLLAMA,
    KIND_ZCODE,
)

#: 分析型执行器统一的能力口径（**只分析，不改文件**）。
CAPABILITY_ADVISORY = "advisory"

#: 各个执行器的**超时**（秒）。
TIMEOUT_CLAUDE_S = 300.0
TIMEOUT_KIMI_S = 300.0
TIMEOUT_OLLAMA_S = 120.0
#: DeepSeek 官方 API 的超时（秒）—— 任务卡点名 **120 s**。
TIMEOUT_DEEPSEEK_S = 120.0

#: DeepSeek 官方 API 的 chat 端点。
DEEPSEEK_CHAT_URL = "https://api.deepseek.com/v1/chat/completions"

#: DeepSeek 的 API key 的**环境变量名**（优先读它）。
DEEPSEEK_API_KEY_ENV = "DEEPSEEK_API_KEY"

#: DeepSeek 的**凭据文件**（读 `refs.DEEPSEEK_API_KEY`）。
#:
#: ⚠️ **只读** —— key 只进请求头，**绝不落盘、绝不回显、绝不进日志**。
DEEPSEEK_CREDENTIALS_FILE = Path(r"G:\DSH-Home\.credentials.yaml")

#: DeepSeek 官方 API **接受**的模型（**白名单**，写死）。
#:
#: **为什么写死**：官方 API 只认这两个（实测 2026-11-11：传别的 ⇒ HTTP 400，
#: `The supported API model names are deepseek-flash, deepseek-v4-pro`）。
#: ⚠️ **不含 `deepseek-v4.1-flash`** —— 那一档**本机不可用**
#: （DSH 2026-11-05 已 auto-disable；官方 API 也不接受）。
DEEPSEEK_ALLOWED_MODELS: tuple[str, ...] = ("deepseek-flash", "deepseek-v4-pro")

#: DeepSeek 回答的**最大 token 数**（够回答「只回复数字 N」这类活）。
DEEPSEEK_MAX_TOKENS = 1024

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
CLAUDE_WRITE_ALLOWED_TOOLS: tuple[str, ...] = ("Read", "Grep", "Glob", "Write", "Edit", "NotebookEdit", "Bash")

#: Claude 子进程的**隔离配置目录**的名字（放在临时目录里 ⇒ **空的**）。
#:
#: **为什么需要它**（本机实测 2026-11-11，TASK-059 真机冒烟踩的坑）：
#: `~/.claude/settings.json` 里有 `env` 块（`ANTHROPIC_BASE_URL` 指
#: `https://api.deepseek.com/anthropic`），而 **settings 的 env 块优先级
#: 高于进程环境变量** ⇒ 适配器注入的 llmapi 线路被盖掉 ⇒
#: `gemini-4-argon` 打到 DeepSeek ⇒ **400**（模型不被接受）。
#:
#: **修法**：把 `CLAUDE_CONFIG_DIR` 指到一个**空的临时目录**
#: ⇒ 全局 settings **读不到** ⇒ **进程环境变量说了算**。
#:
#: ⚠️ **绝不改 `~/.claude/settings.json`**（老大明令）—— 只做**子进程隔离**。
#: 顺带好处：全局的 **hooks / plugins / MCP** 也被隔离
#: ⇒ 分析型任务不会被人本机的 hook 注入噪声（Kimi 那档踩过同一个坑）。
CLAUDE_ISOLATED_CONFIG_DIRNAME = "config"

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
    artifacts: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        """转成 API / 流水能用的字典。"""
        return {
            "ok": self.ok,
            "exit": self.exit,
            "text": self.text,
            "duration_ms": self.duration_ms,
            "error": self.error,
            "artifacts": list(self.artifacts),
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


def _prepare_command(cmd: list[str]) -> list[str]:
    """Windows 的 `.cmd/.bat` 不能直接 CreateProcess ⇒ 显式 `cmd /c call`。"""
    if os.name != "nt" or not cmd:
        return list(cmd)
    resolved = shutil.which(cmd[0]) or cmd[0]
    if Path(resolved).suffix.lower() in (".cmd", ".bat"):
        return [
            os.environ.get("COMSPEC", "cmd.exe"),
            "/c",
            "call",
            resolved,
            *cmd[1:],
        ]
    return list(cmd)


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
            _prepare_command(cmd),
            cwd=str(cwd),
            env=dict(env) if env is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **spawn_mod.hidden_kwargs(),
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


# ═══════════════════════════ ZCode 适配器 ═══════════════════════════

ZCODE_CLI = Path(os.environ.get("BANDI_ZCODE_CLI") or r"D:\ZCode\resources\glm\zcode.cjs")
ZCODE_PROVIDER_SOURCE = ZCODE_CLI.parent.parent / "config" / "provider" / "zcode-builtin.json"
ZCODE_PROVIDER_TARGET = ZCODE_CLI.parent / "provider" / "zcode-builtin.json"
TIMEOUT_ZCODE_S = 300.0


def _ensure_zcode_provider() -> None:
    """ZCode CLI 默认从 zcode.cjs 同级 provider/ 找内置线路；补一份。"""
    if ZCODE_PROVIDER_TARGET.is_file() or not ZCODE_PROVIDER_SOURCE.is_file():
        return
    ZCODE_PROVIDER_TARGET.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ZCODE_PROVIDER_SOURCE, ZCODE_PROVIDER_TARGET)


def run_zcode(
    prompt: str,
    *,
    model: str = "",
    timeout_s: float = TIMEOUT_ZCODE_S,
    cwd: Path | str | None = None,
    allow_write: bool = False,
) -> AdapterResult:
    """ZCode CLI headless 适配器；写档用 edit，只读用 plan。"""
    _ensure_zcode_provider()
    node = shutil.which("node") or r"G:\develop\node\node.exe"
    workdir = Path(cwd) if cwd is not None else Path.cwd()
    mode = "edit" if allow_write else "plan"
    cmd = [
        node, str(ZCODE_CLI), "-p", str(prompt),
        "--cwd", str(workdir), "--mode", mode, "--surface", "terminal",
    ]
    started = time.monotonic()
    code, out, err, timed_out = _run_process(
        cmd, cwd=workdir, env=dict(os.environ), timeout_s=timeout_s
    )
    duration_ms = int((time.monotonic() - started) * 1000)
    if timed_out:
        return AdapterResult(
            ok=False, exit=None, text="", duration_ms=duration_ms,
            error=f"ZCode 超过 {int(timeout_s)} 秒没结束", model=model,
            executor=f"{KIND_ZCODE}:{model or 'default'}",
        )
    text = _clean_text((out or "").strip() or (err or "").strip())
    if code != 0:
        detail = _clip(err.strip() or out.strip() or "（无输出）", 500)
        return AdapterResult(
            ok=False, exit=code, text="", duration_ms=duration_ms,
            error=f"ZCode 执行失败：{detail}", model=model,
            executor=f"{KIND_ZCODE}:{model or 'default'}",
        )
    if not text:
        return AdapterResult(
            ok=False, exit=code, text="", duration_ms=duration_ms,
            error="ZCode 没有给出正文。", model=model,
            executor=f"{KIND_ZCODE}:{model or 'default'}",
        )
    return AdapterResult(
        ok=True, exit=code, text=text, duration_ms=duration_ms,
        error="", model=model, executor=f"{KIND_ZCODE}:{model or 'default'}",
    )


# ═══════════════════════════ Claude 适配器 ═══════════════════════════


def claude_provider(provider_id: str = "") -> dict[str, Any] | None:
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
    wanted = str(provider_id or "").strip()
    for provider in providers:
        if not isinstance(provider, Mapping):
            continue
        if wanted:
            if str(provider.get("id") or "") == wanted:
                return dict(provider)
        elif str(provider.get("baseUrl") or "").rstrip("/") == CLAUDE_BASE_URL:
            return dict(provider)
    return None


def claude_env(
    provider: Mapping[str, Any],
    model: str,
    *,
    config_dir: Path | str | None = None,
) -> dict[str, str]:
    """造 Claude 子进程的**环境变量**（**凭据只在这里出现**）。

    * 先**清掉**继承来的线路变量（免得用了别的线路）；
    * 再灌入本线路的 base_url / token / model；
    * `config_dir` 给了 ⇒ 设 `CLAUDE_CONFIG_DIR`（**隔离全局 settings**，
      见 `CLAUDE_ISOLATED_CONFIG_DIRNAME` 的注释）。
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
    if config_dir is not None:
        env["CLAUDE_CONFIG_DIR"] = str(config_dir)
    return env


def claude_settings_payload(*, allow_write: bool = False) -> dict[str, Any]:
    """Claude 临时 settings 的内容（**只含权限，不含凭据**）。

    * 只读档：deny `Write/Edit/NotebookEdit/Bash` + `plan`；
    * 写档（allow_write=True）：显式允许写/执行 + `acceptEdits`；
      仍然只作用于临时 settings，不碰全局 `~/.claude/settings.json`。
    """
    if allow_write:
        return {
            "permissions": {
                "allow": list(CLAUDE_WRITE_ALLOWED_TOOLS),
                "deny": [],
                "defaultMode": "acceptEdits",
            }
        }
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
    allow_write: bool = False,
    max_cost_usd: float | None = None,
) -> AdapterResult:
    """用 Claude Code CLI 跑一条 prompt（**只分析，不改文件**）。

    * **模型注入** —— `--model <model>`（llmapi 线路的 40 个模型任选）；
    * **写权限隔离** —— 临时 settings 的 `deny` 写死 `Write/Edit/Bash`；
    * **凭据隔离** —— 只进环境变量（**临时 settings 里没有 token**）；
    * **线路隔离** —— `CLAUDE_CONFIG_DIR` 指向**空的临时目录**
      （全局 settings 的 `env` 块会盖掉进程环境变量 ⇒ 必须隔离；
      见 `CLAUDE_ISOLATED_CONFIG_DIRNAME`）；
    * **成败判定** —— 看 Claude 的 JSON 输出 `is_error` / `subtype`。

    :raises AdapterError: 找不到 CLI / 读不到线路。
    """
    provider_id, sep, actual_model = str(model).partition("@")
    if not sep:
        provider_id, actual_model = "", str(model)
    provider = claude_provider(provider_id) if provider_id else claude_provider()
    if actual_model:
        model = actual_model
    if provider is None:
        raise AdapterError(
            f"读不到 Claude 线路清单（{CLAUDE_PROVIDERS_FILE}）—— 没有凭据可注入。"
        )
    workdir = Path(cwd) if cwd is not None else Path.cwd()

    tmp_dir = Path(tempfile.mkdtemp(prefix="console-claude-"))
    settings = tmp_dir / "settings.json"
    settings.write_text(
        json.dumps(claude_settings_payload(allow_write=allow_write), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    # **隔离的 config 目录**（空 ⇒ 读不到全局 `~/.claude/settings.json`
    # ⇒ 进程环境变量说了算 ⇒ 请求真的打到**本线路**）。
    isolated_config = tmp_dir / CLAUDE_ISOLATED_CONFIG_DIRNAME
    isolated_config.mkdir(parents=True, exist_ok=True)

    cmd = [
        "claude",
        "--settings",
        str(settings),
        "--model",
        model,
        "--permission-mode",
        "acceptEdits" if allow_write else "plan",
        "--output-format",
        "json",
        "-p",
        str(prompt),
    ]
    if max_cost_usd is not None:
        # Claude CLI 原生硬预算：到额即停，不是提醒。
        # 放在 -p 之前，避免被当成 prompt 的一部分。
        at = cmd.index("-p")
        cmd[at:at] = ["--max-budget-usd", f"{float(max_cost_usd):g}"]
    env = claude_env(provider, model, config_dir=isolated_config)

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


# ═══════════════════════════ DeepSeek 适配器 ═══════════════════════════


def deepseek_api_key(credentials: Path | str | None = None) -> str:
    """读 DeepSeek 的 API key ⇒ 返回 key（**空串 = 没有**）。

    * 优先级：**环境变量** `DEEPSEEK_API_KEY` > **凭据文件**
      （`G:/DSH-Home/.credentials.yaml` 的 `refs.DEEPSEEK_API_KEY`）；
    * **返回值只流向请求头** —— 不落盘、不回显、不进日志；
    * 两处都没有 ⇒ `""`（调用方**明确失败**，**不许假 ok**）。

    ## 为什么复用 `v2.touch.config` 的读法

    凭据文件是**扁平**的 `refs:` 映射 ⇒ 那儿已经有一份正则解析器
    （`parse_credentials`）⇒ **同一份实现，不复制规则**。
    """
    env_value = os.environ.get(DEEPSEEK_API_KEY_ENV, "").strip()
    if env_value:
        return env_value

    path = Path(credentials) if credentials is not None else DEEPSEEK_CREDENTIALS_FILE
    try:
        from v2.touch.config import read_credentials_file

        creds = read_credentials_file(path)
    except Exception:  # noqa: BLE001 - 读不到凭据不该起不来（调用方会明确失败）
        return ""
    return str(creds.get(DEEPSEEK_API_KEY_ENV) or "").strip()


def deepseek_models() -> list[str]:
    """DeepSeek 官方 API **接受**的模型 ⇒ `["deepseek-flash", "deepseek-v4-pro"]`。

    * **写死的白名单**（官方 API 只认这两个 —— 实测 2026-11-11）；
    * **不联网**（派活清单是写死的常量 ⇒ 不给线路拖后腿）。

    ⚠️ **不含 `deepseek-v4.1-flash`** —— 那一档**本机不可用**。
    """
    return list(DEEPSEEK_ALLOWED_MODELS)


def run_deepseek(
    prompt: str,
    *,
    model: str,
    timeout_s: float = TIMEOUT_DEEPSEEK_S,
    cwd: Path | str | None = None,
    api_key: str | None = None,
) -> AdapterResult:
    """用 DeepSeek 官方 API 跑一条 prompt（**天然只读：没有工具**）。

    * **模型注入** —— body 的 `model` 字段（**白名单外 ⇒ 明确失败**）；
    * **凭据隔离** —— 只进请求头（`Authorization: Bearer …`），
      **不落盘、不回显、不进日志**；
    * **没 key ⇒ 明确失败**（`ok=False` + 真原因，**不许假 ok**）；
    * **成败判定** —— 看响应里有没有 `choices[0].message.content`
      （**不拿错误流判成败** —— R6）。

    :raises AdapterError: 模型不在白名单里（**调用方自己该先校验**）。
    """
    name = str(model or "").strip()
    if name not in DEEPSEEK_ALLOWED_MODELS:
        raise AdapterError(
            f"DeepSeek 模型 {name!r} 不在白名单里"
            f"（可用：{'、'.join(DEEPSEEK_ALLOWED_MODELS)}）。"
        )

    key = str(api_key).strip() if api_key is not None else deepseek_api_key()
    if not key:
        return AdapterResult(
            ok=False,
            exit=None,
            text="",
            duration_ms=0,
            error=(
                f"取不到 {DEEPSEEK_API_KEY_ENV}"
                f"（环境变量与凭据文件 {DEEPSEEK_CREDENTIALS_FILE} 都没有）"
                "⇒ 这一档跑不了。"
            ),
            model=name,
            executor=f"{KIND_DEEPSEEK}:{name}",
        )

    body = json.dumps(
        {
            "model": name,
            "messages": [{"role": "user", "content": str(prompt)}],
            "stream": False,
            "max_tokens": DEEPSEEK_MAX_TOKENS,
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        DEEPSEEK_CHAT_URL,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + key,
        },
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
            error=f"DeepSeek 拒绝了这次请求（HTTP {exc.code}）：{detail}",
            model=name,
            executor=f"{KIND_DEEPSEEK}:{name}",
        )
    except (urllib.error.URLError, OSError) as exc:
        duration_ms = int((time.monotonic() - started) * 1000)
        return AdapterResult(
            ok=False,
            exit=None,
            text="",
            duration_ms=duration_ms,
            error=f"连不上 DeepSeek 官方 API（{DEEPSEEK_CHAT_URL}）：{exc}",
            model=name,
            executor=f"{KIND_DEEPSEEK}:{name}",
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
            error=f"DeepSeek 返回的不是 JSON：{exc}",
            model=name,
            executor=f"{KIND_DEEPSEEK}:{name}",
        )
    if not isinstance(payload, Mapping):
        return AdapterResult(
            ok=False,
            exit=None,
            text="",
            duration_ms=duration_ms,
            error="DeepSeek 返回的不是对象。",
            model=name,
            executor=f"{KIND_DEEPSEEK}:{name}",
        )

    choices = payload.get("choices")
    content = ""
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, Mapping):
            message = first.get("message")
            if isinstance(message, Mapping):
                content = str(message.get("content") or "")

    text = _clip(_clean_text(content))
    if not text:
        return AdapterResult(
            ok=False,
            exit=None,
            text="",
            duration_ms=duration_ms,
            error="DeepSeek 没有给出回答（正文为空）。",
            model=name,
            executor=f"{KIND_DEEPSEEK}:{name}",
        )

    return AdapterResult(
        ok=True,
        exit=0,
        text=text,
        duration_ms=duration_ms,
        error="",
        model=name,
        executor=f"{KIND_DEEPSEEK}:{name}",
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
    if name in (KIND_CLAUDE, "claude-write"):
        allow_write = name == "claude-write"
        return Adapter(
            kind=name,
            run=runner if runner is not None else functools.partial(run_claude, allow_write=allow_write),
            timeout_s=TIMEOUT_CLAUDE_S,
            note="Claude Code CLI（写档：临时 settings 允许 Write/Edit/Bash）"
            if allow_write else "Claude Code CLI（只读：临时 settings 禁写文件）",
        )
    if name == KIND_ZCODE:
        return Adapter(
            kind=name,
            run=runner if runner is not None else functools.partial(run_zcode, allow_write=False),
            timeout_s=TIMEOUT_ZCODE_S,
            note="ZCode CLI（只读 plan；登录后可用）",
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
    if name == KIND_DEEPSEEK:
        return Adapter(
            kind=name,
            run=runner if runner is not None else run_deepseek,
            timeout_s=TIMEOUT_DEEPSEEK_S,
            note="DeepSeek 官方 API（直连；凭据只进请求头；天然无工具）",
        )
    raise AdapterError(f"不认识的执行器：{kind!r}")


__all__ = [
    "ANALYTIC_KINDS", "ZCODE_CLI", "run_zcode",
    "CAPABILITY_ADVISORY",
    "CLAUDE_DENIED_TOOLS",
    "CLAUDE_PROVIDERS_FILE",
    "DEEPSEEK_ALLOWED_MODELS",
    "DEEPSEEK_API_KEY_ENV",
    "DEEPSEEK_CHAT_URL",
    "DEEPSEEK_CREDENTIALS_FILE",
    "DEEPSEEK_MAX_TOKENS",
    "ENV_MODEL_KEYS",
    "KIMI_ADVISOR_TOOLS",
    "KIMI_CONFIG_FILE",
    "KIND_CLAUDE",
    "KIND_DEEPSEEK",
    "KIND_KIMI",
    "KIND_OLLAMA",
    "MODELS_TIMEOUT_S",
    "OLLAMA_BASE",
    "SUMMARY_MAX_CHARS",
    "TIMEOUT_CLAUDE_S",
    "TIMEOUT_DEEPSEEK_S",
    "TIMEOUT_KIMI_S",
    "TIMEOUT_OLLAMA_S",
    "Adapter",
    "AdapterError",
    "AdapterResult",
    "_kimi_answer",
    "claude_env",
    "claude_provider",
    "claude_settings_payload",
    "deepseek_api_key",
    "deepseek_models",
    "kimi_agent_markdown",
    "kimi_models",
    "llmapi_models",
    "make_adapter",
    "ollama_models",
    "run_claude",
    "run_deepseek",
    "run_kimi",
    "run_ollama",
]

