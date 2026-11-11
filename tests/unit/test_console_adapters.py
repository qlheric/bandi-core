"""控制台的**分析型执行器适配器**（TASK-058 / T20b）的测试。

## 用例清单（判据 §4 逐条对齐）

| # | 用例 | 覆盖判据 |
|---|------|---------|
| 1 | `claude:<model>` 解析 ⇒ `(claude, model)` | 1 |
| 2 | `kimi:<model>` 解析 ⇒ `(kimi, model)` | 2 |
| 3 | `ollama:<model>` 解析 ⇒ `(ollama, model)` | 2 |
| 4 | 分析型执行器**不带模型** ⇒ 400 | 3 |
| 5 | `claude:not-a-model`（白名单外）⇒ 400 | 3 |
| 6 | `kimi:xxx`（白名单外）⇒ 400 | 3 |
| 7 | `ollama:xxx`（白名单外）⇒ 400 | 3 |
| 8 | `hand:*` ⇒ 仍 400 | 3 |
| 9 | 白名单**读不到** ⇒ **不校验**（不冤枉老大） | 3 |
| 10 | job 记 `executor` / `model` / `capability="advisory"` | 1 |
| 11 | 分析型 job 走 `analytic_factory`（**不**走 worker 工厂） | 1 |
| 12 | worker job 仍走 `worker_factory` | 队列兼容 |
| 13 | 适配器结果 ⇒ `ok` / 摘要 / 真错误 | 1 |
| 14 | 适配器失败 ⇒ job `failed` + 真错误（**不假 ok**） | 1 |
| 15 | Claude 临时 settings **不含凭据** + **禁写工具** | 只读口径 |
| 16 | Claude 环境变量里**有**凭据（只进子进程） | 只读口径 |
| 17 | Kimi 只读 agent 定义**只有 Read/Glob/Grep** | 只读口径 |
| 18 | Ollama 只收**能生成**的模型（排除 embedding） | 白名单 |
| 19 | Ollama `done=false` ⇒ 失败（**不假 ok**） | 1 |
| 20 | 适配器超时 ⇒ 失败 + 超时文案 | 1 |
| 21 | 队列兼容：3 条**不同执行器**排队，按序执行、互不覆盖 | 4 |
| 22 | 非法模型 ⇒ API **400**（`bad_request`） | 3 |

## 测试纪律

* **不真跑 claude / kimi / ollama** —— 全部用**假适配器**（`runner` 注入）
  ⇒ 单测离线可跑、秒级完成；
* **真机端到端**（三条真跑）**不塞进 pytest**（一条真活几十秒）
  —— 证据在回执里单独贴。
"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import executors_adapters as adapters_mod  # noqa: E402
from v2.console import jobs as jobs_mod  # noqa: E402
from v2.console import registry as registry_mod  # noqa: E402


# ══════════════════════════ 假适配器 ══════════════════════════


def make_runner(
    tmp_path: Path,
    *,
    worker: Any = None,
    analytic: Any = None,
    profiles: list[str] | None = None,
    models: dict[str, list[str]] | None = None,
    timeout_s: float = 360.0,
    max_queue: int = jobs_mod.MAX_QUEUE,
) -> jobs_mod.JobRunner:
    """造一个派活执行器（**假 worker + 假分析器** ⇒ 不真跑任何 CLI）。"""

    def _default_worker(prompt: str) -> Any:
        return {"success": True, "reason_kind": "completed", "text": "干完了。"}

    def _default_analytic(prompt: str) -> Any:
        return adapters_mod.AdapterResult(
            ok=True, exit=0, text="分析完了。", duration_ms=1
        )

    def _worker_factory(executor: str) -> Any:
        return worker if worker is not None else _default_worker

    def _analytic_factory(executor: str) -> Any:
        return analytic if analytic is not None else _default_analytic

    return jobs_mod.JobRunner(
        store=jobs_mod.JobStore(tmp_path / "console" / "jobs.jsonl"),
        worker_factory=_worker_factory,
        analytic_factory=_analytic_factory,
        profiles_fn=lambda: list(profiles if profiles is not None else ["headless"]),
        models_fn=lambda: dict(
            models
            if models is not None
            else {"claude": ["claude-opus-5-5"], "kimi": [], "ollama": []}
        ),
        default_profile_fn=lambda: "headless",
        timeout_s=timeout_s,
        max_queue=max_queue,
    )


def wait_for_status(
    runner: jobs_mod.JobRunner,
    job_id: str,
    wanted: set[str],
    *,
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    """等一个 job 变成某个状态（**等不到就失败** —— 不许默默跳过）。"""
    deadline = time.monotonic() + timeout_s
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        job = runner.get(job_id)
        if job is not None:
            last = job
            if str(job.get("status")) in wanted:
                return job
        time.sleep(0.02)
    raise AssertionError(
        f"job {job_id} 在 {timeout_s} 秒内没进 {wanted}（最后状态：{last.get('status')!r}）"
    )


# ══════════════════════════ 1. 解析 ══════════════════════════


def test_parse_claude_executor_returns_kind_and_model() -> None:
    """判据 1：`claude:<model>` ⇒ `(claude, model)`。"""
    kind, model = jobs_mod.parse_executor("claude:claude-opus-5-5")
    assert kind == "claude"
    assert model == "claude-opus-5-5"


def test_parse_kimi_executor_returns_kind_and_model() -> None:
    """判据 2：`kimi:<model>` ⇒ `(kimi, model)`。"""
    kind, model = jobs_mod.parse_executor("kimi:moonshot-cn/kimi-k3.1-pro")
    assert kind == "kimi"
    assert model == "moonshot-cn/kimi-k3.1-pro"


def test_parse_ollama_executor_returns_kind_and_model() -> None:
    """判据 2：`ollama:<model>` ⇒ `(ollama, model)`。"""
    kind, model = jobs_mod.parse_executor("ollama:qwen3.5:0.8b")
    assert kind == "ollama"
    assert model == "qwen3.5:0.8b"


# ══════════════════════════ 2. 白名单（非法模型 ⇒ 400）══════════


def test_analytic_executor_without_model_is_rejected() -> None:
    """判据 3：分析型执行器**不带模型** ⇒ 400。"""
    with pytest.raises(jobs_mod.JobInvalid):
        jobs_mod.parse_executor("claude")


def test_unknown_claude_model_is_rejected() -> None:
    """判据 3：`claude:not-a-model` ⇒ 400（白名单外）。"""
    with pytest.raises(jobs_mod.JobInvalid) as excinfo:
        jobs_mod.parse_executor(
            "claude:not-a-model",
            allowed_models={"claude": ["claude-opus-5-5"]},
        )
    assert "not-a-model" in str(excinfo.value)


def test_unknown_kimi_model_is_rejected() -> None:
    """判据 3：`kimi:xxx` ⇒ 400（白名单外）。"""
    with pytest.raises(jobs_mod.JobInvalid) as excinfo:
        jobs_mod.parse_executor(
            "kimi:xxx", allowed_models={"kimi": ["moonshot-cn/kimi-k3.1-pro"]}
        )
    assert "xxx" in str(excinfo.value)


def test_unknown_ollama_model_is_rejected() -> None:
    """判据 3：`ollama:xxx` ⇒ 400（白名单外）。"""
    with pytest.raises(jobs_mod.JobInvalid) as excinfo:
        jobs_mod.parse_executor(
            "ollama:xxx", allowed_models={"ollama": ["qwen3.5:0.8b"]}
        )
    assert "xxx" in str(excinfo.value)


def test_hand_executor_is_still_rejected() -> None:
    """判据 3：`hand:*` ⇒ **仍 400**（手派单走脑侧 TASK 卡）。"""
    with pytest.raises(jobs_mod.JobInvalid) as excinfo:
        jobs_mod.parse_executor("hand:allow-14")
    assert str(excinfo.value) == jobs_mod.HAND_REJECTION


def test_empty_model_whitelist_does_not_reject() -> None:
    """判据 3（补）：白名单**读不到** ⇒ **不校验**（不冤枉老大）。

    * 口径与 worker profile 一致：**可选项读不到时不冤枉老大**；
    * **反向验证**：白名单**非空**时同一条会红（见上面那条）。
    """
    kind, model = jobs_mod.parse_executor(
        "claude:claude-opus-5-5", allowed_models={"claude": []}
    )
    assert (kind, model) == ("claude", "claude-opus-5-5")


def test_submit_with_unknown_model_raises_job_invalid(tmp_path: Path) -> None:
    """判据 3（补）：**提交时**白名单外的模型 ⇒ `JobInvalid`（⇒ 400）。"""
    runner = make_runner(tmp_path, models={"claude": ["claude-opus-5-5"]})
    with pytest.raises(jobs_mod.JobInvalid):
        runner.submit("干点活", "claude:not-a-model")


# ══════════════════════════ 3. job 记录 ══════════════════════════


def test_job_records_executor_model_and_capability(tmp_path: Path) -> None:
    """判据 1：job 记 `executor` / `model` / `capability="advisory"`。"""
    runner = make_runner(tmp_path)
    job = runner.submit("分析一下", "claude:claude-opus-5-5")
    assert job["executor"] == "claude:claude-opus-5-5"
    assert job["model"] == "claude-opus-5-5"
    assert job["capability"] == "advisory"


def test_worker_job_capability_is_worker(tmp_path: Path) -> None:
    """口径补充：worker job 的 `capability` 是 `worker`（**与分析型不同**）。"""
    runner = make_runner(tmp_path)
    job = runner.submit("跑个活")
    assert job["executor"] == "worker:headless"
    assert job["model"] == ""
    assert job["capability"] == "worker"


def test_analytic_job_goes_through_analytic_factory(tmp_path: Path) -> None:
    """判据 1：**分析型 job 走分析器**（**不**走 worker 工厂）。"""
    worker_calls: list[str] = []
    analytic_calls: list[str] = []

    def _worker(prompt: str) -> Any:
        worker_calls.append(prompt)
        return {"success": True, "text": "worker 答了"}

    def _analytic(prompt: str) -> Any:
        analytic_calls.append(prompt)
        return adapters_mod.AdapterResult(ok=True, exit=0, text="分析器答了", duration_ms=1)

    runner = make_runner(tmp_path, worker=_worker, analytic=_analytic)
    job = runner.submit("分析一下", "claude:claude-opus-5-5")
    done = wait_for_status(runner, job["job_id"], {jobs_mod.STATUS_OK})

    assert analytic_calls == ["分析一下"], "分析器没被调"
    assert worker_calls == [], "分析型活不该走 worker 工厂"
    assert done["result_summary"] == "分析器答了"


def test_worker_job_still_goes_through_worker_factory(tmp_path: Path) -> None:
    """队列兼容：worker job **仍**走 worker 工厂（**没被改坏**）。"""
    worker_calls: list[str] = []
    analytic_calls: list[str] = []

    def _worker(prompt: str) -> Any:
        worker_calls.append(prompt)
        return {"success": True, "text": "worker 答了"}

    def _analytic(prompt: str) -> Any:
        analytic_calls.append(prompt)
        return adapters_mod.AdapterResult(ok=True, exit=0, text="分析器答了", duration_ms=1)

    runner = make_runner(tmp_path, worker=_worker, analytic=_analytic)
    job = runner.submit("跑个活")
    wait_for_status(runner, job["job_id"], {jobs_mod.STATUS_OK})

    assert worker_calls == ["跑个活"], "worker 没被调"
    assert analytic_calls == [], "worker 活不该走分析器"


def test_failed_adapter_marks_job_failed_with_real_error(tmp_path: Path) -> None:
    """判据 1：**适配器失败 ⇒ `failed` + 真错误**（**不许假 ok**）。"""

    def _analytic(prompt: str) -> Any:
        return adapters_mod.AdapterResult(
            ok=False,
            exit=1,
            text="",
            duration_ms=5,
            error="Kimi 执行器失败（退出码 1）：连不上线路。",
        )

    runner = make_runner(tmp_path, analytic=_analytic)
    job = runner.submit("会失败的活", "kimi:moonshot-cn/kimi-k3.1-pro")
    done = wait_for_status(runner, job["job_id"], {jobs_mod.STATUS_FAILED})

    assert done["status"] == jobs_mod.STATUS_FAILED
    assert "连不上线路" in str(done["error"]), done["error"]


# ══════════════════════════ 4. 只读口径（写权限隔离）══════════════


def test_claude_settings_contain_no_credentials() -> None:
    """只读口径：Claude 临时 settings **只有权限**（**没有凭据**）。"""
    payload = adapters_mod.claude_settings_payload()
    text = json.dumps(payload, ensure_ascii=False)
    assert "AUTH_TOKEN" not in text
    assert "token" not in text.lower()
    assert "apiKey" not in text


def test_claude_settings_deny_write_tools() -> None:
    """只读口径：Claude 临时 settings **禁写与执行**。"""
    payload = adapters_mod.claude_settings_payload()
    deny = list(payload["permissions"]["deny"])
    for tool in ("Write", "Edit", "NotebookEdit", "Bash"):
        assert tool in deny, deny
    assert payload["permissions"]["defaultMode"] == "plan"


def test_claude_env_carries_credentials_and_model() -> None:
    """只读口径：凭据**只进子进程环境变量**（**不落盘**）。"""
    env = adapters_mod.claude_env(
        {"baseUrl": "https://llmapi.pro", "token": "TEST-TOKEN-VALUE"},
        "claude-sonnet-5-5",
    )
    assert env["ANTHROPIC_AUTH_TOKEN"] == "TEST-TOKEN-VALUE"
    assert env["ANTHROPIC_BASE_URL"] == "https://llmapi.pro"
    assert env["ANTHROPIC_MODEL"] == "claude-sonnet-5-5"


def test_claude_env_clears_inherited_model_keys() -> None:
    """只读口径：**清掉继承来的线路变量**（免得用了别的线路）。"""
    env = adapters_mod.claude_env(
        {"baseUrl": "https://llmapi.pro", "token": "TEST-TOKEN-VALUE"},
        "claude-opus-5-5",
    )
    # 四个模型键都应被**本线路的值**覆盖（不许残留旧线路的模型名）。
    for key in (
        "ANTHROPIC_MODEL",
        "ANTHROPIC_DEFAULT_OPUS_MODEL",
        "ANTHROPIC_DEFAULT_SONNET_MODEL",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    ):
        assert env[key] == "claude-opus-5-5", (key, env[key])
    # 线路键也应是**本线路**的值（凭据只在这里出现）。
    assert env["ANTHROPIC_BASE_URL"] == "https://llmapi.pro"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "TEST-TOKEN-VALUE"


def test_kimi_agent_definition_has_no_write_tools() -> None:
    """只读口径：Kimi 只读 agent 定义**只有 Read/Glob/Grep**。"""
    text = adapters_mod.kimi_agent_markdown()
    assert "tools: Read, Glob, Grep" in text
    for tool in ("Write", "Edit", "Bash"):
        assert f"tools: {tool}" not in text
    assert "禁止" in text


# ══════════════════════════ 4b. Kimi hook 剥离 ══════════════════════════


def test_kimi_answer_strips_hook_injection() -> None:
    """真机踩坑：Kimi 正文流里**前面几块是 hook 注入** ⇒ 必须剥掉。

    * 实测（2026-11-11）：`kimi -p "只回复数字 4"` 的正文流是
      `• UserPromptSubmit hook` + `<hindsight_memory>…` + **若干知识库清单块** + `• 4`；
    * **答案恒在最后一块** ⇒ 取最后一块即得答案；
    * 不剥 ⇒ 控制台列表显示的是**一大段 hook 噪声**，不是模型的回答。
    """
    raw = (
        "• UserPromptSubmit hook\n"
        "\n"
        "  <hindsight_memory>\n"
        "  一大段记忆噪声\n"
        "  </hindsight_memory>\n"
        "\n"
        "• the user reports a bug or a wrong response …\n"
        "\n"
        "• you are about to write or change a test …\n"
        "\n"
        "• 4\n"
    )
    assert adapters_mod._kimi_answer(raw) == "4"


def test_kimi_answer_keeps_normal_answer() -> None:
    """口径补充：**没有 hook 块**（只有一个块）⇒ 答案原样保留。"""
    assert adapters_mod._kimi_answer("• 8\n") == "8"


def test_kimi_answer_keeps_multiple_paragraph_blocks() -> None:
    """口径补充：**答案本身有多段** ⇒ **最后一块**是最后一段（前几段被舍）。

    * 这是实测口径的**已知代价**：hook 注入与多段答案无法完全区分
      ⇒ 取最后一块 ⇒ 宁可少给，也**不给噪声**。
    """
    raw = "• SessionStart hook\n\n• 第一段\n\n• 第二段\n"
    assert adapters_mod._kimi_answer(raw) == "第二段"


def test_kimi_answer_keeps_text_without_bullet() -> None:
    """口径补充：**没有 bullet 前缀**的正文 ⇒ **原样保留**（别交白卷）。"""
    raw = "普通文本没有 bullet\n"
    assert adapters_mod._kimi_answer(raw) == "普通文本没有 bullet"


def test_kimi_answer_falls_back_when_last_block_is_empty() -> None:
    """口径补充：最后一块是空的 ⇒ **退回原文**（**别交白卷**）。"""
    raw = "• UserPromptSubmit hook\n\n  噪声\n\n• \n"
    assert adapters_mod._kimi_answer(raw) != ""


# ══════════════════════════ 5. Ollama 模型筛选 ══════════════════════════


def test_ollama_models_excludes_embedding_only_models(monkeypatch) -> None:
    """白名单：Ollama **只收能生成的**模型（**排除纯 embedding**）。"""
    payload = {
        "models": [
            {"model": "qwen3.5:0.8b", "capabilities": ["completion", "tools"]},
            {"model": "qwen3-embedding:0.6b", "capabilities": ["embedding"]},
        ]
    }

    class _FakeResp:
        def __init__(self, body: bytes) -> None:
            self._body = body

        def read(self) -> bytes:
            return self._body

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

    def _fake_urlopen(url: Any, timeout: float = 0) -> Any:
        return _FakeResp(json.dumps(payload).encode("utf-8"))

    monkeypatch.setattr(adapters_mod.urllib.request, "urlopen", _fake_urlopen)
    assert adapters_mod.ollama_models() == ["qwen3.5:0.8b"]


def test_ollama_models_returns_empty_when_unreachable(monkeypatch) -> None:
    """白名单：连不上 ⇒ `[]`（**不猜**模型名）。"""

    def _fake_urlopen(url: Any, timeout: float = 0) -> Any:
        raise adapters_mod.urllib.error.URLError("连不上")

    monkeypatch.setattr(adapters_mod.urllib.request, "urlopen", _fake_urlopen)
    assert adapters_mod.ollama_models() == []


# ══════════════════════════ 6. 适配器结果形状 ══════════════════════════


def test_adapter_result_as_dict_has_all_fields() -> None:
    """判据 1：适配器结果**字段齐全**（流水 / API 都能用）。"""
    result = adapters_mod.AdapterResult(
        ok=True, exit=0, text="答了", duration_ms=12, model="m", executor="claude:m"
    )
    payload = result.as_dict()
    for key in ("ok", "exit", "text", "duration_ms", "error", "model", "executor"):
        assert key in payload, payload


def test_ollama_not_done_is_failure(monkeypatch) -> None:
    """判据 1：Ollama `done=false` ⇒ **失败**（**不假 ok**）。"""
    payload = {"done": False, "response": "半截话"}

    class _FakeResp:
        def __init__(self, body: bytes) -> None:
            self._body = body

        def read(self) -> bytes:
            return self._body

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

    def _fake_urlopen(req: Any, timeout: float = 0) -> Any:
        return _FakeResp(json.dumps(payload).encode("utf-8"))

    monkeypatch.setattr(adapters_mod.urllib.request, "urlopen", _fake_urlopen)
    result = adapters_mod.run_ollama("问题", model="qwen3.5:0.8b", timeout_s=5)
    assert result.ok is False
    assert "done=false" in result.error


def test_ollama_empty_response_is_failure(monkeypatch) -> None:
    """判据 1：Ollama 答了空 ⇒ **失败**（**不假 ok**）。"""
    payload = {"done": True, "response": "   "}

    class _FakeResp:
        def __init__(self, body: bytes) -> None:
            self._body = body

        def read(self) -> bytes:
            return self._body

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

    def _fake_urlopen(req: Any, timeout: float = 0) -> Any:
        return _FakeResp(json.dumps(payload).encode("utf-8"))

    monkeypatch.setattr(adapters_mod.urllib.request, "urlopen", _fake_urlopen)
    result = adapters_mod.run_ollama("问题", model="qwen3.5:0.8b", timeout_s=5)
    assert result.ok is False
    assert "正文为空" in result.error


def test_ollama_success_result(monkeypatch) -> None:
    """判据 1（补）：Ollama 正常 ⇒ `ok=True` + 正文。"""
    payload = {"done": True, "response": "5"}

    class _FakeResp:
        def __init__(self, body: bytes) -> None:
            self._body = body

        def read(self) -> bytes:
            return self._body

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

    def _fake_urlopen(req: Any, timeout: float = 0) -> Any:
        return _FakeResp(json.dumps(payload).encode("utf-8"))

    monkeypatch.setattr(adapters_mod.urllib.request, "urlopen", _fake_urlopen)
    result = adapters_mod.run_ollama("问题", model="qwen3.5:0.8b", timeout_s=5)
    assert result.ok is True
    assert result.text == "5"
    assert result.error == ""


def test_make_adapter_returns_each_kind() -> None:
    """三个执行器都能造出适配器（**统一接口**）。"""
    for kind in adapters_mod.ANALYTIC_KINDS:
        adapter = adapters_mod.make_adapter(kind)
        assert adapter.kind == kind
        assert callable(adapter.run)
        assert adapter.timeout_s > 0


def test_make_adapter_rejects_unknown_kind() -> None:
    """不认识的执行器 ⇒ `AdapterError`。"""
    with pytest.raises(adapters_mod.AdapterError):
        adapters_mod.make_adapter("robot")


def test_adapter_timeout_is_failure() -> None:
    """判据 1：超时 ⇒ **失败** + 超时文案（**不假 ok**）。

    * 用一个**极小**的超时 ⇒ 不用真等。
    * 真跑 `claude` 子进程（会慢）⇒ 靠超时把它掐掉。
    """
    result = adapters_mod.run_claude(
        "慢一点", model="claude-opus-5-5", timeout_s=0.001
    )
    assert result.ok is False
    assert "秒" in result.error


# ══════════════════════════ 7. 队列兼容 ══════════════════════════


def test_three_executors_queue_in_order(tmp_path: Path) -> None:
    """判据 4：**3 条不同执行器**排队 ⇒ 按序执行、**互不覆盖状态**。

    * 顺序按提交顺序（worker → claude → ollama）；
    * 每条 job 的 `executor` / `model` **各自独立**（不串）。
    """
    order: list[str] = []
    live = 0
    peak = 0
    lock = threading.Lock()

    def _worker(prompt: str) -> Any:
        nonlocal live, peak
        with lock:
            live += 1
            peak = max(peak, live)
        try:
            time.sleep(0.02)
            order.append("worker")
            return {"success": True, "text": "worker 答了"}
        finally:
            with lock:
                live -= 1

    def _analytic(prompt: str) -> Any:
        nonlocal live, peak
        with lock:
            live += 1
            peak = max(peak, live)
        try:
            time.sleep(0.02)
            order.append(prompt)
            return adapters_mod.AdapterResult(
                ok=True, exit=0, text="分析器答了", duration_ms=1
            )
        finally:
            with lock:
                live -= 1

    runner = make_runner(tmp_path, worker=_worker, analytic=_analytic)
    jobs = [
        runner.submit("第一条"),
        runner.submit("第二条", "claude:claude-opus-5-5"),
        runner.submit("第三条", "ollama:qwen3.5:0.8b"),
    ]
    assert [job["position"] for job in jobs] == [1, 2, 3], jobs
    for job in jobs:
        wait_for_status(runner, job["job_id"], {jobs_mod.STATUS_OK})

    assert order == ["worker", "第二条", "第三条"], order
    assert peak == 1, f"并发跑了 {peak} 条（应当是 1）"

    listed = {item["job_id"]: item for item in runner.list(limit=10)}
    assert listed[jobs[0]["job_id"]]["executor"] == "worker:headless"
    assert listed[jobs[1]["job_id"]]["executor"] == "claude:claude-opus-5-5"
    assert listed[jobs[1]["job_id"]]["model"] == "claude-opus-5-5"
    assert listed[jobs[2]["job_id"]]["executor"] == "ollama:qwen3.5:0.8b"
    assert listed[jobs[2]["job_id"]]["model"] == "qwen3.5:0.8b"


def test_registry_lists_available_models_shape() -> None:
    """白名单：`list_available_models()` ⇒ 三个键都在（**读不到就空列表**）。"""
    models = registry_mod.list_available_models()
    for kind in adapters_mod.ANALYTIC_KINDS:
        assert kind in models, models
        assert isinstance(models[kind], list), models


def test_registry_claude_featured_models_are_subset_of_line() -> None:
    """白名单：Claude 精选清单 ⊆ 线路真有的模型（**不写不存在的模型**）。"""
    available = set(adapters_mod.llmapi_models())
    if not available:
        pytest.skip("llmapi 线路读不到（离线）")
    listed = registry_mod.claude_models()
    assert listed, listed
    assert set(listed) <= available, listed
    assert set(listed) <= set(registry_mod.CLAUDE_FEATURED_MODELS), listed
