"""M1Client 真 HTTP 的集成测试（**真起 M1，不许 mock**）。

覆盖 TASK-003 §3.3 的第 1 条与第 4 条：

1. 真 M1 起来后 `client.get_run(...)` 不报错（且快照符合契约 `$defs/run`）；
2. 坏请求路径 ⇒ 报错（`M1ClientError` 带 status/body）。

其余两条（端到端幂等、不同键不同 run）在 `test_chain_end_to_end.py`。
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

REPO_ROOT = Path(__file__).resolve().parents[2]
M1_SCHEMA_PATH = REPO_ROOT / "vendor" / "m1-contract" / "run_semantics.schema.json"


@lru_cache(maxsize=1)
def run_validator() -> Draft202012Validator:
    """契约 `$defs/run` 的可执行校验器（真快照必须过它）。"""
    schema = json.loads(M1_SCHEMA_PATH.read_text(encoding="utf-8-sig"))
    sub_schema = {
        "$schema": schema["$schema"],
        "$defs": schema["$defs"],
        "$ref": "#/$defs/run",
    }
    Draft202012Validator.check_schema(sub_schema)
    return Draft202012Validator(sub_schema)


def test_healthz_reports_ok(base_url: str) -> None:
    """M1 起来了（`/healthz` ⇒ 200 且 `ok=true`）。

    2026-11-05 修正：M1 在 T7c/T8c/T8d 之后 `/healthz` 会多返回
    `degraded` / `reconciled` / `side_effect_unknowns`；
    原断言「精确等于 `{"ok": true}`」属**跨仓过严耦合**（M1 一加字段 V2 就红）。
    改成：**断言 ok 语义 + 降级字段存在**，不锁全量键集。
    """
    import urllib.request

    with urllib.request.urlopen(f"{base_url}/healthz", timeout=10) as resp:
        assert resp.status == 200
        body = json.loads(resp.read().decode("utf-8"))
        assert body.get("ok") is True, body
        # 降级出口（T7c 起）：字段必须在，值应为 false（干净服务）
        assert body.get("degraded") is False, body


def test_start_run_returns_run_id_and_created(java_client) -> None:
    """`POST /runs` ⇒ `{"run_id", "created"}`，`created` 首次为 True。"""
    result = java_client.start_run({"idempotency_key": "it-http-basic-001"}, idempotency_key="it-http-basic-001")
    assert set(result) == {"run_id", "created"}
    assert isinstance(result["run_id"], str) and result["run_id"]
    assert result["created"] is True


def test_get_run_returns_contract_shaped_snapshot(java_client) -> None:
    """`GET /runs/{id}` ⇒ 契约 `$defs/run` 形状的快照（真 M1 的，不是 stub）。"""
    key = "it-http-snapshot-001"
    created = java_client.start_run({"idempotency_key": key}, idempotency_key=key)
    snapshot = java_client.get_run(created["run_id"])

    errors = list(run_validator().iter_errors(snapshot))
    assert not errors, f"真 M1 快照不符合契约 $defs/run：{errors}"
    assert snapshot["run_id"] == created["run_id"]
    assert snapshot["idempotency_key"] == key


def test_same_key_twice_returns_same_run_id_with_created_false(java_client) -> None:
    """**阴性对照点**：同键 POST 两次 ⇒ 同一个 run_id，第二次 `created=False`。

    这是 M1 的幂等语义 —— V2 只把键稳定地送进去（不自己判重）。
    """
    key = "it-http-idem-001"
    first = java_client.start_run({"idempotency_key": key}, idempotency_key=key)
    second = java_client.start_run({"idempotency_key": key}, idempotency_key=key)

    assert first["run_id"] == second["run_id"]
    assert first["created"] is True
    assert second["created"] is False


def test_different_keys_return_different_run_ids(java_client) -> None:
    """不同键 ⇒ 不同 run（不是同一个 run 被复用）。"""
    first = java_client.start_run({"idempotency_key": "it-http-diff-a"}, idempotency_key="it-http-diff-a")
    second = java_client.start_run({"idempotency_key": "it-http-diff-b"}, idempotency_key="it-http-diff-b")
    assert first["run_id"] != second["run_id"]
    assert first["created"] and second["created"]


def test_get_run_unknown_id_raises_client_error(java_client) -> None:
    """未知 run ⇒ M1 回 404 ⇒ `M1ClientError`（带 status 与 body）。"""
    from v2.bridge.client import M1ClientError

    with pytest.raises(M1ClientError) as excinfo:
        java_client.get_run("run_definitely_not_exist_xyz")
    assert excinfo.value.status == 404
    assert excinfo.value.body  # 带原始响应体，便于定位


def test_float_budget_is_rejected_by_m1(java_client) -> None:
    """浮点预算 ⇒ M1 回 400（整数 micro-USD 纪律）⇒ `M1ClientError`。

    **M1 侧拒的**（不是 V2 拦的）—— V2 只负责把请求原样送过去并如实报错。
    """
    from v2.bridge.client import M1ClientError

    with pytest.raises(M1ClientError) as excinfo:
        java_client.start_run(
            {"budget": {"max_cost_usd": 1.5}},
            idempotency_key="it-http-float-001",
        )
    assert excinfo.value.status == 400
    assert "micro-USD" in (excinfo.value.body or "")


def test_missing_idempotency_key_is_rejected_by_m1(java_client) -> None:
    """缺幂等键 ⇒ **M1 回 400**（幂等键是 M1 的硬要求，不是 V2 的可选参数）。

    注意：V2 侧传空键会在**发请求前**就被 `ValueError` 挡下（那是 V2 自己的入参错）。
    这一条要验的是「请求**真的送到了 M1**、且 M1 拒了它」⇒ 直接打底层 HTTP。
    """
    import urllib.error
    import urllib.request

    from v2.bridge.client import M1ClientError

    request = urllib.request.Request(
        f"{base_url_of(java_client)}/runs",
        data=json.dumps({"budget": {"max_steps": 1}}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        urllib.request.urlopen(request, timeout=10)
    assert excinfo.value.code == 400
    assert b"idempotency_key" in excinfo.value.read()

    # 同一件事走 V2 客户端：也必须是 M1ClientError（而不是别的异常类型）
    with pytest.raises(M1ClientError) as verr:
        java_client._request("POST", "/runs", payload={"budget": {"max_steps": 1}})
    assert verr.value.status == 400


def test_empty_idempotency_key_is_v2_side_value_error(java_client) -> None:
    """空键 ⇒ **V2 侧** `ValueError`（还没发请求）—— 与「M1 出事」区分开。"""
    with pytest.raises(ValueError) as excinfo:
        java_client.start_run({}, idempotency_key="")
    assert "idempotency_key" in str(excinfo.value)


def test_resume_run_is_not_implemented(java_client) -> None:
    """M1 **没有** resume 端点 ⇒ 显式 `NotImplementedError`，不许假装成功。"""
    with pytest.raises(NotImplementedError) as excinfo:
        java_client.resume_run("run_whatever")
    assert "resume" in str(excinfo.value)


def test_connection_failure_raises_client_error() -> None:
    """连不上（端口没人听）⇒ `M1ClientError`，且 `status` 为 None（可重试语义留给调用方）。"""
    from v2.bridge.client import M1Client, M1ClientError

    # 端口 1（privileged）几乎肯定没人听；且连不上与业务错误必须分开。
    client = M1Client("http://127.0.0.1:1", stub=False, timeout_s=3.0)
    with pytest.raises(M1ClientError) as excinfo:
        client.get_run("run_x")
    assert excinfo.value.status is None


def base_url_of(client) -> str:
    """从客户端取 base url（测试里读私有属性无所谓）。"""
    return client.base_url
