"""M1 控制面客户端。

T0 阶段是 **stub**：返回形状正确的假 run 快照，**不发 HTTP**。
T3a 起真 HTTP 已落地 —— `M1Client(base_url=..., stub=False)` 走
标准库 `urllib.request` 打 M1 的 `POST /runs` / `GET /runs/{id}`。

红线归属（R2）：**幂等、预算扣减、审计链全部由 M1 负责**。
本文件不许出现这类逻辑，只在注释里说明「这一步该调 M1 的哪个能力」。
本文件是 R2 的**豁免区**（`v2/bridge/` 之内）—— 因为「把幂等键送给 M1」
这件事本身就属于「调 M1 的能力」。

**默认仍是 stub**：`tests/conformance/test_mapping.py::test_stub_run_snapshot_conforms_to_contract`
断言 `M1Client().is_stub` 为真 ⇒ 改默认值会让既有契约用例变红（T3a 明令「默认值也别动」）。
要真 HTTP 必须**显式** `stub=False`。

**异常的分工**（别混）：

* `M1ClientError` —— **与 M1 交互失败**（HTTP 4xx/5xx / 连不上 / 响应不是 JSON）。
  带 `status`（连接失败为 `None`）与 `body`（对端原始响应体，逐字）。
* `ValueError` —— **V2 侧入参不合法**（还没发请求就没了）⇒ 不混进 `M1ClientError`，
  否则调用方会把「自己拼错了」误当成「M1 出事了」。
"""

from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Mapping

#: stub 快照的 id 前缀。真 HTTP 接上后，连同 `_stub_run` 一起删掉。
STUB_PREFIX = "stub-"

#: 暂定假数据里的价格快照 id —— 一眼能看出「这是没接线的数据」，不会被误读成真实成本口径。
STUB_PRICE_SNAPSHOT = "stub/not-connected"

#: M1 HTTP 契约（本文件只发 M1 明确接受的字段）：
#:   POST /runs        {"idempotency_key": "..."} -> 200 {"run_id": "...", "created": true|false}
#:   GET  /runs/{id}   -> 200 契约形状快照（`$defs/run`）
#: 缺 `idempotency_key` ⇒ 400；未知 run ⇒ 404；预算浮点 ⇒ 400（整数 micro-USD）。
RUNS_PATH = "/runs"

#: run 请求里那个键的名字（M1 契约字段；**唯一真源在 `vendor/`**，这里只做存取）。
_KEY_FIELD = "idempotency_key"
#: run 请求里可选的预算段（M1 接受；缺省不传 ⇒ M1 用它自己的缺省值）。
_BUDGET_FIELD = "budget"


class M1ClientError(RuntimeError):
    """M1 调用失败。

    带 `status`（HTTP 状态码；连接失败为 `None`）与 `body`（对端原始响应体，逐字）。
    **重试与否由调用方判定**（R4：`outcome_unknown` 禁自动重试）—— 本类不做重试决策。
    """

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        body: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.body = body


def _key_of(spec: Mapping[str, Any]) -> str:
    """从 run 请求里取出**派生好的幂等键**。

    键的**派生规则**归 `mapping`（唯一真源）；本模块只负责把它**原样送给 M1** ——
    不自己派生、不自己判重（R2）。
    """
    key = spec.get(_KEY_FIELD)
    if not isinstance(key, str) or not key.strip():
        # V2 自己的入参错 ⇒ `ValueError`，不是 `M1ClientError`（那是「与 M1 交互失败」）。
        raise ValueError(
            f"run 请求里没有 {_KEY_FIELD}（应由 mapping.provisional_run_request 产出）"
        )
    return key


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
    """M1 控制面 HTTP 客户端。

    `stub=True`（**默认**）＝ T0 的假快照，行为**一字未变**；
    `stub=False` ＝ 真 HTTP（`urllib.request`，**不引任何新依赖**）。

    **不做**（R2/R1）：状态机推进、幂等判定、预算扣减、审计链写入 ——
    那些是 M1 的职责。本客户端只做三件事：发请求、把响应落成契约快照、
    把失败包装成带 status/body 的 `M1ClientError`。
    """

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:18085",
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

    # ─── 对外的三个动作 ────────────────────────────────────────────────────

    def start_run(
        self,
        spec: Mapping[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """开一个 run。

        * **stub 模式**：返回假快照（行为与 T0 一致）。
        * **真 HTTP**：`POST /runs` ⇒ 返回 `{"run_id": ..., "created": true|false}`。

        **只发 M1 明确接受的字段**：那个幂等键 + 可选预算段。
        V2 的其它元数据（`route_to` / `dedup_key` / `group_key` …）**不塞给 M1**，
        本地留存即可 —— M1 的 `POST /runs` body 是封闭的，多塞字段会被拒。

        **幂等由 M1 按那个键保证**（同键重放 ⇒ 同一 run，`created=false`），
        V2 只负责把同一个键**稳定地**送进去（键的派生见 `mapping.idempotency_key_for`）。

        :param spec: run 请求（`mapping.provisional_run_request` 的返回）。
        :param idempotency_key: 幂等键；不给则从 `spec` 里取那个字段。
            两者都没有 ⇒ `ValueError`（V2 侧入参错，**不是** `M1ClientError`）。
        """
        if self._stub:
            key = idempotency_key if idempotency_key is not None else _key_of(spec)
            digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]
            return _stub_run(f"{STUB_PREFIX}run-{digest}", idempotency_key=key)

        key = idempotency_key if idempotency_key is not None else _key_of(spec)
        if not isinstance(key, str) or not key.strip():
            raise ValueError(f"{_KEY_FIELD} 不能为空（应由 mapping 派生的键）")

        body: dict[str, Any] = {_KEY_FIELD: key}
        budget = spec.get(_BUDGET_FIELD) if isinstance(spec, Mapping) else None
        if isinstance(budget, Mapping):
            body[_BUDGET_FIELD] = dict(budget)

        _, payload = self._request("POST", RUNS_PATH, payload=body)
        run_id = payload.get("run_id")
        if not isinstance(run_id, str) or not run_id:
            raise M1ClientError(
                f"M1 返回的 POST /runs 响应里没有 run_id：{payload!r}",
                body=json.dumps(payload, ensure_ascii=False),
            )
        return {"run_id": run_id, "created": bool(payload.get("created"))}

    def get_run(self, run_id: str) -> dict[str, Any]:
        """读 run 快照。

        * **stub 模式**：返回假快照（行为与 T0 一致）。
        * **真 HTTP**：`GET /runs/{run_id}` ⇒ 返回契约 `$defs/run` 形状的快照 dict。
        """
        if self._stub:
            return _stub_run(run_id)

        _, payload = self._request(
            "GET", f"{RUNS_PATH}/{urllib.parse.quote(str(run_id), safe='')}"
        )
        if not isinstance(payload, dict):
            raise M1ClientError(
                f"GET /runs/{run_id} 的响应不是 JSON 对象：{payload!r}",
                body=json.dumps(payload, ensure_ascii=False),
            )
        return payload

    def resume_run(
        self,
        run_id: str,
        *,
        payload: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """续跑（「崩了能续」）。

        * **stub 模式**：返回假快照（行为与 T0 一致）。
        * **真 HTTP**：M1 **当前没有 resume 端点** ⇒ 显式 `NotImplementedError`，
          **不许假装成功**（T4 再做）。

        **R4**：`outcome_unknown` 不许自动重试 —— 那条判定在调用方，不在这里猜。
        """
        if self._stub:
            _ = payload  # 真实现里是审批结果/续跑入参；stub 不消费
            return _stub_run(run_id)
        raise NotImplementedError("M1 尚无 resume 端点（T4 再做）")

    # ─── HTTP 底座 ────────────────────────────────────────────────────────

    def _request(
        self,
        method: str,
        path: str,
        *,
        payload: Mapping[str, Any] | None = None,
    ) -> tuple[int, Any]:
        """发一个 HTTP 请求 ⇒ `(status, 解析后的 JSON)`。

        失败一律抛 `M1ClientError`：
        * 4xx/5xx ⇒ 带 `status` 与**逐字**的 `body`；
        * 连不上 / 超时 ⇒ `status=None`，`body=None`（**可重试语义留给调用方**）。
        """
        url = f"{self.base_url}{path}"
        data: bytes | None = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"

        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                status = int(response.status)
                raw = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            # HTTPError 是 URLError 的子类 ⇒ 必须先接它。
            raw = exc.read().decode("utf-8", errors="replace")
            raise M1ClientError(
                f"{method} {url} ⇒ HTTP {exc.code}：{raw}",
                status=int(exc.code),
                body=raw,
            ) from exc
        except urllib.error.URLError as exc:
            raise M1ClientError(f"{method} {url} 连不上 M1：{exc.reason}") from exc
        except OSError as exc:  # socket.timeout 等
            raise M1ClientError(f"{method} {url} 调用失败：{exc}") from exc

        if not raw.strip():
            return status, {}
        try:
            return status, json.loads(raw)
        except json.JSONDecodeError as exc:
            raise M1ClientError(
                f"{method} {url} 的响应不是合法 JSON：{raw}",
                status=status,
                body=raw,
            ) from exc
