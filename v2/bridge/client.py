"""M1 控制面客户端。

T0 阶段是 **stub**：返回形状正确的假 run 快照，**不发 HTTP**。
T2 起换真 HTTP —— 交接件 §五 把 T2 定为**硬门**：stub 不换掉，不许进 T3。

红线归属（R2）：**幂等、预算扣减、审计链全部由 M1 负责**。
本文件不许出现这类逻辑，只在注释里说明「这一步该调 M1 的哪个能力」。
"""

from __future__ import annotations

import hashlib
from typing import Any, Mapping

#: stub 快照的 id 前缀。真 HTTP 接上后，连同 `_stub_run` 一起删掉。
STUB_PREFIX = "stub-"

#: 暂定假数据里的价格快照 id —— 一眼能看出「这是没接线的数据」，不会被误读成真实成本口径。
STUB_PRICE_SNAPSHOT = "stub/not-connected"


class M1ClientError(RuntimeError):
    """M1 调用失败（T2 起按可重试/不可重试细分）。"""


def _stub_run(run_id: str, *, idempotency_key: str = "") -> dict[str, Any]:
    """按 `run_semantics.schema.json` 的 `$defs/run` 造一份**合法**快照。

    字段不是我们发明的：取 `fixtures/valid/run_created.json` 的**最小合法子集**，
    并由 `tests/conformance/test_mapping.py::test_stub_run_snapshot_conforms_to_contract`
    对着契约验 —— 契约改字段时那个测试立刻红，stub 不会悄悄变成第二真源。
    """
    return {
        "run_id": run_id,
        "status": "created",
        "clock": "wall",
        "idempotency_key": idempotency_key or f"{STUB_PREFIX}{run_id}",
        "policy": {
            "capability_tier": "read",
            "max_attempts": 1,
            "retry_profile": {
                "name": "model_only",
                "max_attempts": 1,
                "backoff_ms": 0,
                "retryable_tools": [],
            },
        },
        "budget": {
            "max_steps": 0,
            "max_tool_calls": 0,
            "max_tokens": 0,
            "max_cost_usd": 0,
            "currency": "USD",
            "price_snapshot_id": STUB_PRICE_SNAPSHOT,
        },
        "termination": {"reason": "completed"},
        "error": {"code": "none"},
        "audit": [],
        "tools": [],
    }


class M1Client:
    """M1 控制面 HTTP 客户端（T0 = stub）。

    真实现（T2）只做三件事：发请求、把响应落成契约快照、把失败分类成可重试/不可重试。
    **不做**：状态机推进、幂等判定、预算扣减、审计链写入 —— 那些是 M1 的职责（R2）。
    """

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8080",
        *,
        timeout_s: float = 30.0,
        stub: bool = True,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_s = float(timeout_s)
        self._stub = bool(stub)

    @property
    def is_stub(self) -> bool:
        return self._stub

    def __repr__(self) -> str:  # pragma: no cover - 只为日志可读
        mode = "stub" if self._stub else "http"
        return f"M1Client(base_url={self.base_url!r}, mode={mode})"

    def start_run(self, spec: Mapping[str, Any], *, idempotency_key: str) -> dict[str, Any]:
        """开一个 run。

        真实现（T2）：`POST /runs`；**幂等由 M1 按 `idempotency_key` 保证**（同键重放 ⇒ 同一 run），
        V2 只负责把同一个键稳定地送进去（见 `mapping.idempotency_key_for`）。
        """
        self._require_stub("start_run")
        digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:8]
        return _stub_run(f"{STUB_PREFIX}run-{digest}", idempotency_key=idempotency_key)

    def get_run(self, run_id: str) -> dict[str, Any]:
        """读 run 快照。真实现（T2）：`GET /runs/{run_id}`。"""
        self._require_stub("get_run")
        return _stub_run(run_id)

    def resume_run(self, run_id: str, *, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """续跑（「崩了能续」）。

        真实现（T2）：`POST /runs/{run_id}/resume`。
        **R4：`outcome_unknown` 不许自动重试** —— 这条判定在调用方，不在这里猜。
        """
        self._require_stub("resume_run")
        _ = payload  # 真实现里是审批结果/续跑入参；stub 不消费
        return _stub_run(run_id)

    def _require_stub(self, method: str) -> None:
        if not self._stub:
            raise M1ClientError(
                f"M1Client.{method}: 真 HTTP 客户端在 T2 落地（交接件 §五 硬门）；当前仅 stub 可用"
            )
