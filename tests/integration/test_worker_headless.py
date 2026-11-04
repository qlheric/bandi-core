"""`v2/worker/headless.py` 的集成测试：**真跑** dsh headless，**不许 mock**。

## 为什么这么贵

T3b 的判据要求「worker 适配层真跑过一次」⇒ 必须有真的 `dsh --profile headless`
跑起来、真的调一次模型。mock 不算（仓规：**真跑才算数**）。

一次真跑约 10–60 秒（要过真实 API）⇒ 本模块的正例**共享一次真实调用**
（`session` 级夹具），失败路径那几条各自跑一次（它们都在 boot/凭据阶段就挂，很便宜）。

## 凭据

key 从 `G:\\DSH-Home\\.credentials.yaml` 的 `refs.DEEPSEEK_API_KEY` 读，
**只放进子进程环境变量**，**绝不打印、绝不写进任何文件**。
取不到 ⇒ **skip 并写明原因**（不许假绿）。
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from v2.worker import headless
from v2.worker.headless import WorkerResult, run_headless

#: DSH 凭据文件（**只读**；key 只在内存里过一道，不落盘、不打印）。
CREDENTIALS = Path(os.environ.get("DSH_CREDENTIALS", r"G:\DSH-Home\.credentials.yaml"))

#: dsh CLI 路径（可覆盖）。
DSH_CLI = Path(os.environ.get("DSH_CLI", headless.DEFAULT_DSH_CLI))

#: 真跑一次给多少秒。
RUN_TIMEOUT_S = 300.0


def _read_api_key() -> str | None:
    """从凭据文件里取 `refs.DEEPSEEK_API_KEY`；取不到返回 `None`。

    **只做最小解析**（不引 PyYAML —— 本仓 `.venv` 里没有）：

    * 找 `DEEPSEEK_API_KEY:` 那一行；
    * 取冒号后的值，去掉引号。

    **返回值只流向子进程的环境变量** —— 本函数不打印、不写盘。
    """
    try:
        text = CREDENTIALS.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = re.search(r"^\s*DEEPSEEK_API_KEY:\s*(.+?)\s*$", text, re.MULTILINE)
    if not match:
        return None
    value = match.group(1).strip()
    # 去掉可能的引号（凭据文件里可能是 '...' 或 "..."）
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value or None


def _require_runtime() -> dict[str, str]:
    """检查运行前提（dsh 在、key 在）；不满足就 **skip 并写明原因**。"""
    if not DSH_CLI.exists():
        pytest.skip(f"dsh CLI 不存在：{DSH_CLI}（可设环境变量 DSH_CLI 覆盖）")
    key = _read_api_key()
    if not key:
        pytest.skip(
            f"取不到 DEEPSEEK_API_KEY（凭据文件 {CREDENTIALS} 的 refs.DEEPSEEK_API_KEY）"
            " ⇒ 无权发真实请求，按纪律 skip（不许假绿）"
        )
    return {"DEEPSEEK_API_KEY": key}


@pytest.fixture(scope="module")
def live_env() -> dict[str, str]:
    """模块级夹具：真实运行环境变量（含 key）。

    **只在内存里**，不落盘、不打印。
    """
    return _require_runtime()


@pytest.fixture(scope="module")
def live_run(live_env: dict[str, str]) -> WorkerResult:
    """模块级夹具：**真跑一次** dsh headless（全场共享，避免重复烧 token）。"""
    return run_headless(
        "只回复两个字符：OK",
        timeout_s=RUN_TIMEOUT_S,
        env_extra=live_env,
    )


# ─── 1. 真跑一次 ──────────────────────────────────────────────────────────


def test_live_run_completes(live_run: WorkerResult) -> None:
    """真跑一次：成功、reason.kind 是 completed、文本**非空**、有 session id、有事件。

    2026-11-05 两次修正，记在这里当教训：
    1. 原断言文本含 `OK`；模型偶尔回 `ok` ⇒ 改大小写不敏感；
    2. 之后模型又偶尔回「好的」（压根不含 ok）⇒ **干脆不断言模型输出的内容**。
    ⇒ 纪律：**模型自然语言输出不可当断言对象**；只断言结构事实（success/reason_kind/session_id/events）与「文本非空」。
    """
    assert live_run.success is True, (
        f"真跑应成功，但 success={live_run.success} reason_kind={live_run.reason_kind!r}"
    )
    assert live_run.reason_kind == "completed"
    assert live_run.text.strip(), "最终文本应非空（内容不固定，不做内容断言）"
    assert live_run.session_id, "session_id 应非空"
    assert live_run.events > 0, "应至少收到一条事件"


def test_live_run_usage_has_token_fields(live_run: WorkerResult) -> None:
    """token 账应从 `step_end` 事件里收上来（缺键**不补 0**，只断言真出现过的键）。"""
    assert live_run.usage, "usage 不应为空"
    for key in ("inputTokens", "outputTokens", "totalTokens"):
        assert key in live_run.usage, f"usage 应含 {key}，实际 {sorted(live_run.usage)}"


# ─── 2. 失败路径（真失败，不 mock） ────────────────────────────────────────


def test_live_failure_path_does_not_raise(live_env: dict[str, str]) -> None:
    """不存在的 profile ⇒ 真失败、**不抛未捕获异常**。

    这一条**不会**调模型（profile 在 boot 阶段就挂了）⇒ 很便宜。
    """
    result = run_headless(
        "hi",
        profile="headless-does-not-exist",
        timeout_s=120.0,
        env_extra=live_env,
    )
    assert isinstance(result, WorkerResult)
    assert result.success is False, "不存在的 profile 不可能成功"
    # 没有 turn_end 事件 ⇒ reason_kind 为空（「没跑完」与「跑完但报错」的分界）
    assert result.reason_kind == "", f"应为空，实际 {result.reason_kind!r}"


def test_live_missing_credential_is_reported_as_error_kind(monkeypatch) -> None:
    """**不给 key** ⇒ agent 自己报 `reason.kind == "error"`（R6 的正例）。

    这是 R6 最关键的真实场景：**进程退出码非零，但成败由 reason.kind 定**。
    它**不会**真的烧 token（被凭据检查挡住）。

    `monkeypatch.delenv` 保证父进程环境里就算有 key 也被摘掉 ⇒ 这一条必失败。
    """
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    result = run_headless("只回复两个字符：OK", timeout_s=120.0, env_extra={})
    assert result.success is False
    assert result.reason_kind == "error", f"应报 error，实际 {result.reason_kind!r}"


# ─── 3. R6 回归：源码里不许用错误输出流判成败 ──────────────────────────────


def test_r6_no_stderr_based_verdict() -> None:
    """**R6 回归**：模块源码里不许出现「拿错误输出流判成败」的逻辑。

    判法：读 `v2/worker/headless.py` 的源码，断言它**不**：
    * 捕获子进程的错误输出流（`stderr=subprocess.PIPE`）；
    * 拿退出码当判据（源码里根本不出现 `returncode`）。

    说明：`headless.py` 的注释里**提到**了「错误输出流」（解释 R6 为什么存在），
    那是**说明文字**，不是判据 —— 本用例按「代码里有没有真的用它」来判。
    """
    source = Path(headless.__file__).read_text(encoding="utf-8")

    # ① 不许捕获错误输出流
    assert "stderr=subprocess.PIPE" not in source, "不许捕获子进程的错误输出流"
    assert "stderr=PIPE" not in source, "不许捕获子进程的错误输出流"

    # ② 退出码不许进判据：本实现压根不读它 ⇒ 源码里不会出现这个名字
    assert "returncode" not in source, "退出码不许参与判成败（R6）"

    # ③ 判据必须是 reason.kind
    assert headless.SUCCESS_REASON_KIND == "completed"
    assert "reason_kind == SUCCESS_REASON_KIND" in source, "成功判据必须是 reason_kind"


def test_r6_result_dataclass_shape() -> None:
    """`WorkerResult` 的形状必须与简报一致（字段名 + 默认值）。"""
    import dataclasses

    fields = {f.name: f for f in dataclasses.fields(WorkerResult)}
    assert set(fields) == {"text", "session_id", "usage", "success", "reason_kind", "events"}
    assert fields["text"].default == ""
    assert fields["session_id"].default == ""
    assert fields["success"].default is False
    assert fields["reason_kind"].default == ""
    assert fields["events"].default == 0
