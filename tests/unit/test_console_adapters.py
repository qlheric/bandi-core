"""控制台的**分析型执行器适配器**（TASK-058 / T20b）的测试。

## 用例清单（判据 §4 逐条对齐）

| # | 用例 | 覆盖判据 |
|---|------|---------|
| 1 | `claude:<model>` 解析 ⇒ `(claude, model)` | 1 |
| 2 | `kimi:<model>` 解析 ⇒ `(kimi, model)` | 2 |
| 3 | `deepseek:<model>` 解析 ⇒ `(deepseek, model)` | 2 |
| 4 | 分析型执行器**不带模型** ⇒ 400 | 3 |
| 5 | `claude:not-a-model`（白名单外）⇒ 400 | 3 |
| 6 | `kimi:xxx`（白名单外）⇒ 400 | 3 |
| 7 | `ollama:xxx`（**已从派活移除**）⇒ 400 | 3 |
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
            else registry_mod.list_available_models()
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


def test_parse_deepseek_executor_returns_kind_and_model() -> None:
    """判据 2：`deepseek:<model>` ⇒ `(deepseek, model)`。"""
    kind, model = jobs_mod.parse_executor("deepseek:deepseek-flash")
    assert kind == "deepseek"
    assert model == "deepseek-flash"


def test_parse_ollama_executor_is_rejected_as_retired() -> None:
    """判据 3（TASK-059）：`ollama:<model>` ⇒ **400**（老大拍板「不要 ollama」）。

    * **文案要说清为什么**（不是「不认识」）；
    * ⚠️ **反向验证**：把 `ollama` 放回 `ANALYTIC_EXECUTORS` ⇒ 这条会红。
    """
    with pytest.raises(jobs_mod.JobInvalid) as excinfo:
        jobs_mod.parse_executor("ollama:qwen3.5:0.8b")
    message = str(excinfo.value)
    assert "ollama" in message
    assert "移除" in message
    assert "ollama" not in jobs_mod.ANALYTIC_EXECUTORS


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


def test_ollama_is_rejected_even_when_whitelisted() -> None:
    """判据 3（TASK-059）：`ollama:xxx` ⇒ **400**，**即使白名单里有 ollama**。

    * **退役的执行器不是「白名单放行」** —— 它整类被拒
      （否则老大手滑加回去就悄悄复活了）。
    """
    with pytest.raises(jobs_mod.JobInvalid) as excinfo:
        jobs_mod.parse_executor(
            "ollama:xxx", allowed_models={"ollama": ["xxx", "qwen3.5:0.8b"]}
        )
    assert "移除" in str(excinfo.value)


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


# ══════════════════════════ 8. DeepSeek 适配器（TASK-059）════════════════════


def _fake_urlopen_payload(payload: dict) -> Any:
    """造一个假的 `urlopen`（回固定 JSON）。"""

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

    return _fake_urlopen


def test_deepseek_models_are_the_two_official_ones() -> None:
    """判据 4（TASK-059）：DeepSeek 白名单 = 官方只认的那两个。

    * ⚠️ **不含 `deepseek-v4.1-flash`**（那一档本机不可用）。
    """
    assert adapters_mod.deepseek_models() == ["deepseek-flash", "deepseek-v4-pro"]


def test_deepseek_model_outside_whitelist_raises(monkeypatch) -> None:
    """判据 4（TASK-059）：白名单外的模型 ⇒ **明确失败**（不真发请求）。"""
    with pytest.raises(adapters_mod.AdapterError) as excinfo:
        adapters_mod.run_deepseek("问题", model="deepseek-v4.1-flash", timeout_s=5)
    assert "deepseek-v4.1-flash" in str(excinfo.value)
    assert "deepseek-flash" in str(excinfo.value)


def test_deepseek_without_key_fails_explicitly(monkeypatch) -> None:
    """判据 2（TASK-059）：**没 key ⇒ 明确失败**（**不许假 ok**）。

    * 环境变量与凭据文件**都当没有**；
    * 结果是 `ok=False` + **真原因**（不是空字符串的假成功）。
    """
    monkeypatch.delenv(adapters_mod.DEEPSEEK_API_KEY_ENV, raising=False)
    monkeypatch.setattr(adapters_mod, "deepseek_api_key", lambda *a, **k: "")
    result = adapters_mod.run_deepseek("问题", model="deepseek-flash", timeout_s=5)
    assert result.ok is False
    assert result.text == ""
    assert adapters_mod.DEEPSEEK_API_KEY_ENV in result.error


def test_deepseek_success_result(monkeypatch) -> None:
    """判据 2（TASK-059）：正常 ⇒ `ok=True` + 正文（取 `choices[0].message.content`）。"""
    payload = {"choices": [{"message": {"role": "assistant", "content": "5"}}]}
    monkeypatch.setattr(
        adapters_mod.urllib.request, "urlopen", _fake_urlopen_payload(payload)
    )
    result = adapters_mod.run_deepseek(
        "只回复数字 5", model="deepseek-flash", timeout_s=5, api_key="test-key"
    )
    assert result.ok is True, result.error
    assert result.text == "5"
    assert result.error == ""
    assert result.executor == "deepseek:deepseek-flash"
    assert result.model == "deepseek-flash"


def test_deepseek_empty_answer_is_failure(monkeypatch) -> None:
    """判据 2（TASK-059）：答了空 ⇒ **失败**（**不假 ok**）。"""
    payload = {"choices": [{"message": {"content": "   "}}]}
    monkeypatch.setattr(
        adapters_mod.urllib.request, "urlopen", _fake_urlopen_payload(payload)
    )
    result = adapters_mod.run_deepseek(
        "问题", model="deepseek-flash", timeout_s=5, api_key="test-key"
    )
    assert result.ok is False
    assert "正文为空" in result.error


def test_deepseek_choices_missing_is_failure(monkeypatch) -> None:
    """判据 2（TASK-059）：响应里**没有 choices** ⇒ **失败**（**不假 ok**）。"""
    monkeypatch.setattr(
        adapters_mod.urllib.request, "urlopen", _fake_urlopen_payload({"id": "x"})
    )
    result = adapters_mod.run_deepseek(
        "问题", model="deepseek-flash", timeout_s=5, api_key="test-key"
    )
    assert result.ok is False
    assert "正文为空" in result.error


def test_deepseek_http_error_is_failure(monkeypatch) -> None:
    """判据 2（TASK-059）：HTTP 4xx ⇒ **失败** + 真错误（**不假 ok**）。"""
    import urllib.error

    def _raise(req: Any, timeout: float = 0) -> Any:
        raise urllib.error.HTTPError(
            "https://api.deepseek.com/v1/chat/completions",
            400,
            "Bad Request",
            {},
            __import__("io").BytesIO(b'{"error":{"message":"bad model"}}'),
        )

    monkeypatch.setattr(adapters_mod.urllib.request, "urlopen", _raise)
    result = adapters_mod.run_deepseek(
        "问题", model="deepseek-flash", timeout_s=5, api_key="test-key"
    )
    assert result.ok is False
    assert "400" in result.error


def test_deepseek_request_carries_key_only_in_header(monkeypatch) -> None:
    """口径（TASK-059）：**凭据只进请求头**（不落盘、不进 URL、不进 body）。

    * **反向验证**：把 key 从 header 挪到 body ⇒ 这条会红。
    """
    seen: dict[str, Any] = {}

    class _FakeResp:
        def read(self) -> bytes:
            return json.dumps({"choices": [{"message": {"content": "5"}}]}).encode("utf-8")

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

    def _capture(req: Any, timeout: float = 0) -> Any:
        seen["url"] = req.full_url
        seen["headers"] = dict(req.header_items())
        seen["body"] = req.data.decode("utf-8")
        return _FakeResp()

    monkeypatch.setattr(adapters_mod.urllib.request, "urlopen", _capture)
    result = adapters_mod.run_deepseek(
        "只回复数字 5", model="deepseek-flash", timeout_s=5, api_key="secret-key-xyz"
    )
    assert result.ok is True, result.error
    # **URL 里没有 key**。
    assert "secret-key-xyz" not in seen["url"], seen["url"]
    # **body 里没有 key**。
    assert "secret-key-xyz" not in seen["body"], seen["body"]
    # **key 在请求头的 Authorization 里**。
    auth = seen["headers"].get("Authorization") or ""
    assert auth == "Bearer secret-key-xyz", seen["headers"]
    # **请求体是任务卡点名的形状**。
    body = json.loads(seen["body"])
    assert body["model"] == "deepseek-flash"
    assert body["stream"] is False
    assert body["messages"] == [{"role": "user", "content": "只回复数字 5"}]


def test_deepseek_api_key_reads_env_first(monkeypatch) -> None:
    """口径（TASK-059）：**环境变量优先**于凭据文件。"""
    monkeypatch.setenv(adapters_mod.DEEPSEEK_API_KEY_ENV, "from-env")
    assert adapters_mod.deepseek_api_key() == "from-env"


def test_deepseek_api_key_falls_back_to_credentials_file(monkeypatch) -> None:
    """口径（TASK-059）：环境变量没有 ⇒ 读**凭据文件**（`refs.DEEPSEEK_API_KEY`）。"""
    monkeypatch.delenv(adapters_mod.DEEPSEEK_API_KEY_ENV, raising=False)
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        creds = Path(folder) / ".credentials.yaml"
        creds.write_text(
            "refs:\n  DEEPSEEK_API_KEY: file-key-456\n", encoding="utf-8"
        )
        assert adapters_mod.deepseek_api_key(creds) == "file-key-456"


def test_deepseek_api_key_missing_returns_empty(monkeypatch) -> None:
    """口径（TASK-059）：两处都没有 ⇒ **空串**（调用方**明确失败**）。"""
    monkeypatch.delenv(adapters_mod.DEEPSEEK_API_KEY_ENV, raising=False)
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        creds = Path(folder) / ".credentials.yaml"
        creds.write_text("refs:\n  OTHER: x\n", encoding="utf-8")
        assert adapters_mod.deepseek_api_key(creds) == ""


def test_make_adapter_returns_deepseek_adapter() -> None:
    """判据 2（TASK-059）：DeepSeek 适配器**统一接口** + **超时 120 s**（任务卡点名）。"""
    adapter = adapters_mod.make_adapter(adapters_mod.KIND_DEEPSEEK)
    assert adapter.kind == "deepseek"
    assert callable(adapter.run)
    assert adapter.timeout_s == 120.0


def test_claude_env_sets_isolated_config_dir() -> None:
    """口径（TASK-059）：子进程**必须带** `CLAUDE_CONFIG_DIR`（线路隔离）。

    * **为什么**：全局 `~/.claude/settings.json` 的 `env` 块
      （`ANTHROPIC_BASE_URL` 指 DeepSeek）**优先级高于进程环境变量**
      ⇒ 不隔离 ⇒ 请求打到别的线路 ⇒ `gemini-4-argon` 报 **400**。
    * **反向验证**：去掉这个参数 ⇒ 这条会红。
    """
    provider = {"baseUrl": "https://llmapi.pro", "token": "t"}
    env = adapters_mod.claude_env(provider, "gemini-4-argon", config_dir="/tmp/x")
    assert env["CLAUDE_CONFIG_DIR"] == "/tmp/x"


def test_claude_env_without_config_dir_leaves_it_unset() -> None:
    """口径（TASK-059）：**没给隔离目录 ⇒ 不设那个变量**（不硬塞）。"""
    provider = {"baseUrl": "https://llmapi.pro", "token": "t"}
    env = adapters_mod.claude_env(provider, "claude-opus-5-5")
    assert "CLAUDE_CONFIG_DIR" not in env


def test_claude_settings_payload_has_no_env_block() -> None:
    """口径（TASK-059）：临时 settings **不含 `env` 块**（凭据与线路都靠环境变量）。

    * **为什么**：settings 里的 `env` 块**优先级高于进程环境变量**
      ⇒ 写了反而会把注入的线路盖掉。
    """
    payload = adapters_mod.claude_settings_payload()
    assert "env" not in payload, payload


def test_claude_run_passes_isolated_config_dir(monkeypatch) -> None:
    """口径（TASK-059）：`run_claude` 真的把**隔离目录**传给了子进程。

    * **用假 `_run_process` 截住**（不真跑 CLI）；
    * 断言环境变量里**有** `CLAUDE_CONFIG_DIR`，且**那个目录是空的**
      （⇒ 读不到全局 settings）。
    """
    captured: dict[str, object] = {}

    def _fake_run(cmd, *, cwd, env, timeout_s):
        captured["env"] = dict(env or {})
        captured["cmd"] = list(cmd)
        return 0, json.dumps({"result": "42"}), "", False

    monkeypatch.setattr(adapters_mod, "_run_process", _fake_run)
    monkeypatch.setattr(
        adapters_mod, "claude_provider", lambda: {"baseUrl": "https://llmapi.pro", "token": "t"}
    )
    result = adapters_mod.run_claude("问题", model="gemini-4-argon", timeout_s=5)
    assert result.ok is True, result.error

    env = captured["env"]
    assert isinstance(env, dict)
    config_dir = str(env.get("CLAUDE_CONFIG_DIR") or "")
    assert config_dir, env
    # **那个目录是空的**（⇒ 没有全局 settings / hooks / plugins）。
    assert list(Path(config_dir).iterdir()) == [], config_dir
    # **线路变量仍按注入的来**（base_url / token / model）。
    assert env["ANTHROPIC_BASE_URL"] == "https://llmapi.pro", env
    assert env["ANTHROPIC_MODEL"] == "gemini-4-argon", env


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


def test_adapter_timeout_is_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """判据 1：超时 ⇒ **失败** + 超时文案（**不假 ok**）。

    * 离线注入假线路 + 跨平台慢 Python 子进程（不依赖本机私盘配置或真实 `claude` CLI）；
    * 真走 `_run_process` 超时强杀路径，确保超时后返回 `ok=False` 与中文超时文案。
    """
    monkeypatch.setattr(
        adapters_mod,
        "claude_provider",
        lambda *_args, **_kwargs: {
            "id": "synthetic-timeout-test",
            "baseUrl": "https://example.invalid",
        },
    )
    monkeypatch.setattr(
        adapters_mod,
        "_prepare_command",
        lambda _cmd: [sys.executable, "-c", "import time; time.sleep(5)"],
    )

    result = adapters_mod.run_claude(
        "慢一点", model="claude-opus-5-5", timeout_s=0.1
    )
    assert result.ok is False
    assert result.exit is None
    assert "秒" in result.error


# ══════════════════════════ 7. 队列兼容 ══════════════════════════


def test_three_executors_queue_in_order(tmp_path: Path) -> None:
    """判据 4：**3 条不同执行器**排队 ⇒ 按序执行、**互不覆盖状态**。

    * 顺序按提交顺序（worker → claude → deepseek）；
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
        runner.submit("第三条", "deepseek:deepseek-flash"),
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
    assert listed[jobs[2]["job_id"]]["executor"] == "deepseek:deepseek-flash"
    assert listed[jobs[2]["job_id"]]["model"] == "deepseek-flash"


def test_registry_lists_available_models_shape() -> None:
    """白名单：`list_available_models()` ⇒ 四个键都在（**读不到就空列表**）。"""
    models = registry_mod.list_available_models()
    for kind in adapters_mod.ANALYTIC_KINDS:
        assert kind in models, models
        assert isinstance(models[kind], list), models


def test_registry_dispatch_models_are_exactly_six() -> None:
    """判据 1（TASK-059）：派活清单**恰好 6 档**，**顺序**与钦定一致。

    * **不多不少**（6 个）；
    * **顺序**照抄（页面照着渲染 ⇒ 老大看到的就是钦定顺序）；
    * **没有 ollama**（已移除）。
    """
    items = registry_mod.list_dispatch_models()
    assert len(items) == 6, items
    assert [item["id"] for item in items] == [
        "claude-opus-5-5",
        "claude-fable-5-2",
        "kimi-k3.1-pro",
        "deepseek-flash",
        "gemini-4-argon",
        "gpt-6-astra",
    ], items
    for item in items:
        assert item["label"], item
        assert item["executor"], item
        assert item["model"], item
        assert item["note"], item
    # **没有 ollama**（老大拍板「不要 ollama」）。
    assert all(item["executor"] != "ollama" for item in items), items


def test_registry_dispatch_models_are_copies() -> None:
    """口径：`list_dispatch_models()` 返回**副本**（改不动常量）。"""
    items = registry_mod.list_dispatch_models()
    items[0]["label"] = "被人改了"
    assert registry_mod.list_dispatch_models()[0]["label"] == "Claude Opus 5.5"


def test_registry_available_models_derive_from_curated() -> None:
    """口径：派活白名单**由精选 6 档派生**（不另搞一套）。"""
    allowed = registry_mod.list_available_models()
    for item in registry_mod.list_dispatch_models():
        assert item["model"] in allowed[item["executor"]], (item, allowed)
    # **ollama 的键保留但永远为空**（整类已移除）。
    assert allowed["ollama"] == [], allowed


def test_registry_unavailable_model_note_for_deepseek_v41_flash() -> None:
    """判据 4（TASK-059）：`deepseek-v4.1-flash` 的说明写清「请用 deepseek-flash」。"""
    note = registry_mod.unavailable_model_note("deepseek:deepseek-v4.1-flash")
    assert "本机不可用" in note, note
    assert "deepseek-flash" in note, note
    # **可用的那档没有说明**（空串）。
    assert registry_mod.unavailable_model_note("deepseek:deepseek-flash") == ""


def test_registry_claude_models_are_subset_of_line() -> None:
    """诊断：Claude 精选清单 ∩ 线路真有的模型（**不写不存在的模型**）。

    * ⚠️ 这条是**诊断**口径（`claude_models()`），**不管派活** ——
      派活认的是**写死的 6 档**（`list_dispatch_models()`）。
    """
    available = set(adapters_mod.llmapi_models())
    if not available:
        pytest.skip("llmapi 线路读不到（离线）")
    listed = registry_mod.claude_models()
    curated = {
        item["model"]
        for item in registry_mod.list_dispatch_models()
        if item["executor"] == "claude"
    }
    assert set(listed) <= available, listed
    assert set(listed) <= curated, listed


def test_claude_write_payload_allows_write() -> None:
    readonly = adapters_mod.claude_settings_payload()
    write = adapters_mod.claude_settings_payload(allow_write=True)
    assert "Write" in readonly["permissions"]["deny"]
    assert write["permissions"]["deny"] == []
    assert "Write" in write["permissions"]["allow"]
    assert write["permissions"]["defaultMode"] == "acceptEdits"


def test_run_claude_write_uses_accept_edits(monkeypatch, tmp_path) -> None:
    captured = {}
    def fake_run(cmd, *, cwd, env, timeout_s):
        captured["cmd"] = list(cmd)
        settings = Path(cmd[cmd.index("--settings") + 1])
        captured["settings"] = settings.read_text(encoding="utf-8")
        return 0, json.dumps({"result": "ok"}), "", False
    monkeypatch.setattr(adapters_mod, "_run_process", fake_run)
    monkeypatch.setattr(adapters_mod, "claude_provider", lambda provider_id="": {"baseUrl": "https://llmapi.pro", "token": "t"})
    result = adapters_mod.run_claude("x", model="llmapi@claude-opus-5-5", allow_write=True, cwd=tmp_path)
    assert result.ok
    assert captured["cmd"][captured["cmd"].index("--permission-mode") + 1] == "acceptEdits"
    assert '"Write"' in captured["settings"] and '"deny": []' in captured["settings"]


def test_claude_passes_max_budget_usd(monkeypatch) -> None:
    """Claude CLI 原生 --max-budget-usd：5 美元是硬上限，不是提醒。"""
    captured: dict[str, object] = {}

    def _fake_run(cmd, *, cwd, env, timeout_s):
        captured["cmd"] = list(cmd)
        return 0, json.dumps({"result": "ok"}), "", False

    monkeypatch.setattr(adapters_mod, "_run_process", _fake_run)
    monkeypatch.setattr(
        adapters_mod, "claude_provider", lambda: {"baseUrl": "https://llmapi.pro", "token": "t"}
    )
    result = adapters_mod.run_claude("问题", model="gemini-4-argon", timeout_s=5, max_cost_usd=5)
    assert result.ok is True, result.error
    cmd = captured["cmd"]
    assert "--max-budget-usd" in cmd
    index = cmd.index("--max-budget-usd")
    assert cmd[index + 1] == "5"


def test_hermes_gets_max_turns(monkeypatch) -> None:
    """Hermes 的 --max-turns 是硬回合上限；适配器必须真的传。"""
    import types
    from v2.console import agent_adapters as agents_mod

    captured: dict[str, object] = {}

    def _fake_run(argv, **kwargs):
        captured["argv"] = list(argv)
        return types.SimpleNamespace(returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(agents_mod.subprocess, "run", _fake_run)
    monkeypatch.setattr(agents_mod, "_command_for", lambda adapter: "hermes")
    adapter = agents_mod.get_adapter("hermes")
    result = agents_mod._run_cli(
        adapter, "hi", model="", cwd=None, timeout_s=1, readonly=False, max_turns=100
    )
    assert result.ok is True
    argv = captured["argv"]
    assert "--max-turns" in argv
    assert argv[argv.index("--max-turns") + 1] == "100"
