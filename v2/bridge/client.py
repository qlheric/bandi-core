"""M1 控制面客户端。

T0 阶段是 **stub**：返回形状正确的假 run 快照，**不发 HTTP**。
T3a 起真 HTTP 已落地 —— `M1Client(base_url=..., stub=False)` 走
标准库 `urllib.request` 打 M1 的 `POST /runs` / `GET /runs/{id}`。
T4b-2a 起 `POST /runs/{id}/resume` 也接上了（M1 侧 `fe2fe94` 已有该端点）。
T11e-2 起 `POST /runs/{id}/start` 与 `POST /runs/{id}/finish` 也接上了
（M1 侧 TASK-026 `e01c446` 已有这两个端点）—— 执行链靠它们把 run
从 `created` 推到 `running` 再推到终态（`succeeded` / `failed`）。
TASK-041 起 `GET /runs`（**列表**接口）也接上了 —— M1 侧该端点**尚未落地**，
所以本客户端在端点不存在时**明确返回 `None`**（⇒ 调用方退回旧口径），
而不是返回一个会骗人的空列表。

红线归属（R2）：**幂等、预算扣减、审计链、状态推进全部由 M1 负责**。
本文件不许出现这类逻辑，只在注释里说明「这一步该调 M1 的哪个能力」。
本文件是 R2 的**豁免区**（`v2/bridge/` 之内）—— 因为「把幂等键送给 M1」
这件事本身就属于「调 M1 的能力」。

**默认仍是 stub**：`tests/conformance/test_mapping.py::test_stub_run_snapshot_conforms_to_contract`
断言 `M1Client().is_stub` 为真 ⇒ 改默认值会让既有契约用例变红（T3a 明令「默认值也别动」）。
要真 HTTP 必须**显式** `stub=False`。

**异常的分工**（别混）：

* `M1ClientError` —— **与 M1 交互失败**（HTTP 4xx/5xx / 连不上 / 响应不是 JSON）。
  带 `status`（连接失败为 `None`）与 `body`（对端原始响应体，逐字），
  外加 `error_code`（M1 的业务错误码，如 `illegal_transition` / `already_terminal`；
  能从响应体里解出来才有，解不出就是 `None`）。
* `ValueError` —— **V2 侧入参不合法**（还没发请求就没了）⇒ 不混进 `M1ClientError`，
  否则调用方会把「自己拼错了」误当成「M1 出事了」。
* `NotImplementedError` —— **这条路径没接线**（stub 模式、或没给决策就想续跑）。
  与上面两个都不同：**不许假装成功**。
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
#:   POST /runs              {"idempotency_key": "...", "require_approval": true|false}
#:                           -> 200 {"run_id": "...", "created": true|false}
#:   GET  /runs/{id}         -> 200 契约形状快照（`$defs/run`）
#:   GET  /runs?limit=&since= -> 200 run 快照**列表**（TASK-041；端点未落地时回 404）
#:   POST /runs/{id}/resume  {"decision": "approve"|"deny"} -> 200 最新快照
#:   POST /runs/{id}/start   {} -> 200 最新快照（T11e-2：`created → running`）
#:   POST /runs/{id}/finish  {"status": ..., "reason": ..., "detail": ..., "usage": ...}
#:                           -> 200 最新快照（T11e-2：`running/degraded → 终态`）
#: 缺 `idempotency_key` ⇒ 400；未知 run ⇒ 404；预算浮点 ⇒ 400（整数 micro-USD）。
#: resume：非法状态转移 ⇒ 409；未知 run ⇒ 404；body 非法 ⇒ 400。
#: start：非法转移（含 `waiting_approval`）⇒ 409；已是 `running` ⇒ 幂等 200（不重复审计）。
#: finish：body 非法 / reason 与 status 不匹配 / detail 超 500 字 ⇒ 400；
#:          非法转移 ⇒ 409（`illegal_transition`）；已终态 ⇒ 409（`already_terminal`）。
RUNS_PATH = "/runs"

#: `list_runs` 视作「**接口不可用**」的 HTTP 状态码（TASK-041）。
#:
#: * **404** —— 路径不存在；
#: * **405** —— 路径在、但这个方法不支持（**真 M1 的现状**：`GET /runs` 回
#:   `method_not_allowed`，提示「请使用 GET /runs/{run_id}」）。
#:
#: 两者对调用方的意义**完全一样**：「这个列表接口在这儿用不了」⇒ 退回 chain 日志。
#: **别的 4xx（如 403）仍是错误** ⇒ 照旧抛 `M1ClientError`。
LIST_RUNS_UNAVAILABLE_STATUSES: frozenset[int] = frozenset({404, 405})

#: `list_runs` 的**缺省条数上限**（TASK-041）。
#:
#: 日报要的是「一整天」⇒ 几百条量级 ⇒ 缺省给 200，调用方（日报）自己给 500。
LIST_RUNS_DEFAULT_LIMIT = 200

#: `finish` 允许的**目标终态**（M1 契约 `run.status` 的终态三件套）。
#:
#: **本地先校**（与 `DECISIONS` 同一套路）：拼错了就别去打扰 M1
#: —— 那是 V2 侧的入参错 ⇒ `ValueError`，与「M1 出事」的 `M1ClientError` 分开。
FINISH_STATUSES: frozenset[str] = frozenset({"succeeded", "failed", "cancelled"})

#: `termination.detail` 的最大长度（M1 侧硬上限：超了 ⇒ 400）。
#:
#: **本地先校**：V2 侧自己截断到这个上限（见 `v2.chain` 的 `M1_DETAIL_MAX`）
#: ⇒ 不会白发一个注定被 M1 拒掉的请求。
MAX_DETAIL_CHARS = 500

#: run 请求里那个键的名字（M1 契约字段；**唯一真源在 `vendor/`**，这里只做存取）。
_KEY_FIELD = "idempotency_key"
#: run 请求里可选的预算段（M1 接受；缺省不传 ⇒ M1 用它自己的缺省值）。
_BUDGET_FIELD = "budget"
#: run 请求里可选的「要不要先审批」布尔（M1 接受；`true` ⇒ 初始态 `waiting_approval`）。
#:
#: **为什么 M1 收这个开关**：契约里 `waiting_approval` **没有任何入边**
#: ⇒ 它**只能是初始态** ⇒ 「这条 run 要等人批」必须在建 run 时就说明，
#: 事后补不上（V2 侧也不许自己推进状态 —— 那是 M1 的活，R1/R2）。
_REQUIRE_APPROVAL_FIELD = "require_approval"

#: resume 允许的决策值（M1 契约：`approve` / `deny`）。
#: **本地先校**：拼错了就别去打扰 M1（V2 侧入参错 ⇒ `ValueError`）。
DECISIONS: tuple[str, ...] = ("approve", "deny")


class M1ClientError(RuntimeError):
    """M1 调用失败。

    带 `status`（HTTP 状态码；连接失败为 `None`）与 `body`（对端原始响应体，逐字），
    外加 `error_code`（M1 的业务错误码，如 `illegal_transition` / `already_terminal`）。

    `http_status` 是 `status` 的**别名**（T11e-2 起事实日志里那行叫 `http_status`，
    两处叫法统一，免得读日志的人来回对）。

    **重试与否由调用方判定**（R4：`outcome_unknown` 禁自动重试）—— 本类不做重试决策。
    """

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        body: str | None = None,
        error_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.body = body
        self._error_code = error_code

    @property
    def error_code(self) -> str | None:
        """M1 的**业务错误码**（`illegal_transition` / `already_terminal` / …）。

        没显式给 ⇒ **从响应体里解**（`{"error":{"code":"…"}}`）⇒
        不用每个抛异常的地方都记得填（忘了填 ⇒ 事实日志里就少一个码）。
        解不出来 ⇒ `None`（**不编一个码出来**）。
        """
        if self._error_code:
            return self._error_code
        return _extract_error_code(self.body)

    @property
    def http_status(self) -> int | None:
        """`status` 的别名（T11e-2：事实日志里那行的键名就叫 `http_status`）。"""
        return self.status


def _extract_error_code(body: str | None) -> str | None:
    """从 M1 的错误响应体里取出**业务错误码**（`{"error":{"code":"…"}}`）。

    * 解不出来（不是 JSON / 没这个键 / 不是对象）⇒ `None`
      （**不编一个码出来** —— 事实日志里没有码比编一个假码强）。
    """
    if not body:
        return None
    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    error = payload.get("error")
    if not isinstance(error, dict):
        return None
    code = error.get("code")
    return code if isinstance(code, str) and code else None


def _extract_run_list(payload: Any) -> list[dict[str, Any]] | None:
    """从 `GET /runs` 的响应里取出**run 快照列表**。

    **形状不合 ⇒ 返回 `None`**（⇒ 「这个列表接口不可用」）：

    * 响应不是列表 ⇒ `None`；
    * 列表里**有元素不是 JSON 对象** ⇒ `None`
      （**不许把半截数据当完整列表用** —— 那会让日报少算一半却装作查全了）。

    合规时返回 `[dict, …]`（**可以为空列表** —— 那表示「这个窗口一条都没有」，
    与「接口不可用」是两件事，**不许混**）。
    """
    if not isinstance(payload, list):
        return None
    runs: list[dict[str, Any]] = []
    for item in payload:
        if not isinstance(item, dict):
            return None
        runs.append(item)
    return runs


def _key_of(spec: Mapping[str, Any]) -> str:
    """从 run 请求里取出**派生好的幂等键**。

    键的**派生规则**归 `mapping`（唯一真源）；本模块只把它**原样送给 M1** ——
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

    # ─── 对外的几个动作 ────────────────────────────────────────────────────

    def start_run(
        self,
        spec: Mapping[str, Any],
        *,
        idempotency_key: str | None = None,
        require_approval: bool = False,
    ) -> dict[str, Any]:
        """开一个 run。

        * **stub 模式**：返回假快照（行为与 T0 一致）。
        * **真 HTTP**：`POST /runs` ⇒ 返回 `{"run_id": ..., "created": true|false}`。

        **只发 M1 明确接受的字段**：那个幂等键 + 可选预算段 + 可选的
        `require_approval`。V2 的其它元数据（`route_to` / `dedup_key` /
        `group_key` …）**不塞给 M1**，本地留存即可 —— M1 的 `POST /runs` body
        是封闭的，多塞字段会被拒。

        **幂等由 M1 按那个键保证**（同键重放 ⇒ 同一 run，`created=false`），
        V2 只负责把同一个键**稳定地**送进去（键的派生见 `mapping.idempotency_key_for`）。

        :param spec: run 请求（`mapping.provisional_run_request` 的返回）。
        :param idempotency_key: 幂等键；不给则从 `spec` 里取那个字段。
            两者都没有 ⇒ `ValueError`（V2 侧入参错，**不是** `M1ClientError`）。
        :param require_approval: `True` ⇒ 这条 run **要等人批** ⇒ M1 把它建成
            初始态 `waiting_approval`（M1 侧 `fe2fe94` 的行为）。
            缺省 `False` ⇒ 初始态 `created`（**与 T3a 一字不差**）。
            **只在为真时发这个键** ⇒ 既有请求体一个字节没变。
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
        if require_approval:
            body[_REQUIRE_APPROVAL_FIELD] = True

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

    def list_runs(
        self,
        *,
        since_ms: int | None = None,
        limit: int = LIST_RUNS_DEFAULT_LIMIT,
    ) -> list[dict[str, Any]] | None:
        """列出 run 快照（`GET /runs?limit=…&since=…`）—— **TASK-041**。

        **返回 `None` 与返回空列表，含义完全不同**（这条是核心语义）：

        * `None` ⇒ **这个列表接口不可用**（404 / 405 端点不可用 / 响应形状不对）
          ⇒ 调用方**必须**退回到别的取数口径（日报退 chain 日志）；
        * `[]` ⇒ **接口可用，但这个窗口里一条都没有** ⇒ 「昨天没干活」是合法结论。

        **为什么必须这么分**：空列表会被误读成「昨天没干活」，
        而事实是「压根没查成」⇒ **绝不能用空列表冒充「查到了 0 条」**。

        * **404 / 405 ⇒ 返回 `None`**（接口还没落地 ⇒ 兜底；
          405 = 真 M1 的现状，见 `LIST_RUNS_UNAVAILABLE_STATUSES`）；
        * **响应形状不符 ⇒ 返回 `None`**（不是列表 / 元素不是 JSON 对象）；
        * **其它错误（5xx / 403 / 连不上）⇒ 抛 `M1ClientError`**（异常透出，不吞）；
        * **stub 模式 ⇒ 返回 `None`**（stub 没有真账本 ⇒ 明确「没有列表接口」）。

        :param since_ms: 只取这个时刻（epoch **毫秒**）之后创建的 run；`None` ⇒ 不带该参数。
        :param limit: 最多取几条；`<= 0` ⇒ **不带该参数**（由 M1 自己定缺省）。
        """
        if self._stub:
            # stub 没有账本 ⇒ 明确「列表接口不可用」（不许造一批假 run 出来）。
            return None

        query: list[tuple[str, str]] = []
        if since_ms is not None:
            query.append(("since", str(int(since_ms))))
        if limit is not None and int(limit) > 0:
            query.append(("limit", str(int(limit))))
        path = RUNS_PATH
        if query:
            path = f"{RUNS_PATH}?{urllib.parse.urlencode(query)}"

        try:
            _, payload = self._request("GET", path)
        except M1ClientError as exc:
            if exc.status in LIST_RUNS_UNAVAILABLE_STATUSES:
                # **端点不存在（404）或方法不支持（405）** ⇒ 明确说「不可用」
                # （**不是「一条都没有」**）⇒ 调用方退回 chain 日志。
                return None
            raise

        return _extract_run_list(payload)

    def resume_run(self, run_id: str, decision: str | None = None) -> dict[str, Any]:
        """审批续跑（`POST /runs/{id}/resume`）。

        * **真 HTTP**：200 ⇒ 返回**最新**契约快照 dict（`$defs/run` 形状）。
          409（非法状态转移）/ 404（未知 run）/ 400（body 非法）⇒ `M1ClientError`
          （带 `status` 与逐字 `body`）—— **异常透出，不吞**。
        * **stub 模式** ⇒ `NotImplementedError`（stub 没有 M1 可谈 ⇒ 不许假装成功）。
        * **没给 `decision`** ⇒ `NotImplementedError`（连决策都没有 ⇒ 不许猜一个去续跑）。

        **决策只接受 `"approve"` / `"deny"`**（M1 契约的闭集）⇒ 其它值在**本地**
        就 `ValueError`（V2 侧入参错，不去打扰 M1）。

        **状态推进是 M1 的活**（R1/R2）：本方法只把决策**原样**送过去，
        然后如实收下 M1 回的快照（`status` / `termination.reason` 等）。
        非法转移 M1 会回 409 且**不落任何账** —— 本方法不重试、不改口径（R4）。

        :param run_id: 要续跑的 run。
        :param decision: `"approve"`（放行）/ `"deny"`（拒绝）。
        """
        if self._stub:
            raise NotImplementedError(
                "stub 模式不支持 resume（resume 是 M1 的端点；"
                "要真跑请用 M1Client(base_url, stub=False)）"
            )
        if decision is None:
            raise NotImplementedError(
                "resume 需要 decision（approve / deny）—— 不许猜一个决策去续跑"
            )
        if decision not in DECISIONS:
            raise ValueError(
                f"decision 只能是 {' / '.join(DECISIONS)}，实际 {decision!r}"
            )

        path = (
            f"{RUNS_PATH}/{urllib.parse.quote(str(run_id), safe='')}/resume"
        )
        _, payload = self._request("POST", path, payload={"decision": decision})
        if not isinstance(payload, dict):
            raise M1ClientError(
                f"POST {path} 的响应不是 JSON 对象：{payload!r}",
                body=json.dumps(payload, ensure_ascii=False),
            )
        return payload

    def start_execution(self, run_id: str) -> dict[str, Any]:
        """把 run 从 `created` 推进到 `running`（`POST /runs/{id}/start`）。

        * **真 HTTP**：200 ⇒ 返回**最新**契约快照 dict（`$defs/run` 形状）。
          已是 `running` ⇒ **幂等 200**（M1 侧保证不重复审计）；
          非法转移（`waiting_approval` / 终态 / `paused`…）⇒ 409
          （`error.code=illegal_transition`）；未知 run ⇒ 404
          ⇒ 全部落成 `M1ClientError`（带 `status` / 逐字 `body` / `error_code`）。
        * **stub 模式** ⇒ `NotImplementedError`（stub 没有 M1 可谈 ⇒ 不许假装成功；
          与 `resume_run` 同一口径 —— 这条路径**没接线**，不是「M1 出事」）。

        **状态推进是 M1 的活**（R1/R2）：本方法只发请求，然后如实收下 M1 回的快照。
        本方法**不重试**（R4：重试策略在链/调度层，不在传输层）。

        :param run_id: 要启动的 run。
        """
        if self._stub:
            raise NotImplementedError(
                "stub 模式不支持 start（start 是 M1 的端点；"
                "要真跑请用 M1Client(base_url, stub=False)）"
            )

        path = f"{RUNS_PATH}/{urllib.parse.quote(str(run_id), safe='')}/start"
        _, payload = self._request("POST", path, payload={})
        if not isinstance(payload, dict):
            raise M1ClientError(
                f"POST {path} 的响应不是 JSON 对象：{payload!r}",
                body=json.dumps(payload, ensure_ascii=False),
            )
        return payload

    def finish_execution(
        self,
        run_id: str,
        *,
        status: str,
        reason: str,
        detail: str | None = None,
        usage: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """把 run 结案到终态（`POST /runs/{id}/finish`）。

        * **真 HTTP**：200 ⇒ 返回**最新**契约快照 dict（`$defs/run` 形状）。
          非法转移（如 `created` 直接 finish）⇒ 409（`illegal_transition`）；
          已终态又 finish ⇒ 409（`already_terminal`）；
          reason 与 status 不匹配 / detail 超 500 字 / body 非法 ⇒ 400；
          未知 run ⇒ 404 ⇒ 全部落成 `M1ClientError`（带 `status` / `body` /
          `error_code`）—— **异常透出，不吞**。
        * **stub 模式** ⇒ `NotImplementedError`（与 `resume_run` 同一口径）。

        **只发 M1 明确接受的字段**：`status` / `reason` 必发；
        `detail`（≤ `MAX_DETAIL_CHARS`）与 `usage` **有才发**（没有就不传 ——
        M1 侧缺省是「没上报」，不许拿空对象冒充「上报了 0」）。

        **status 在本地先校**（`FINISH_STATUSES`）：拼错了 ⇒ `ValueError`，
        不去打扰 M1。

        **reason 不在本地校**：它与 status 的匹配关系是 M1 的**语义前置条件**
        （M1 判不匹配 ⇒ 400 `bad_request`）⇒ 本方法只如实送过去、如实报错。

        **不重试**（R4：重试策略在链/调度层，本层只报错）。

        :param run_id: 要结案的 run。
        :param status: 目标终态（`succeeded` / `failed` / `cancelled`）。
        :param reason: 终止原因（契约 `termination.reason` 枚举之一）。
        :param detail: 终止说明（可省；超 `MAX_DETAIL_CHARS` ⇒ `ValueError`）。
        :param usage: 执行方自报的用量（可省；形状见 M1 的 `parseUsage`）。
        """
        if self._stub:
            raise NotImplementedError(
                "stub 模式不支持 finish（finish 是 M1 的端点；"
                "要真跑请用 M1Client(base_url, stub=False)）"
            )
        if status not in FINISH_STATUSES:
            raise ValueError(
                f"status 只能是 {' / '.join(sorted(FINISH_STATUSES))}，实际 {status!r}"
            )
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("finish 需要 reason（契约 termination.reason 枚举之一）")
        if detail is not None:
            if not isinstance(detail, str):
                raise ValueError("detail 必须是字符串")
            if len(detail) > MAX_DETAIL_CHARS:
                raise ValueError(
                    f"detail 超长（上限 {MAX_DETAIL_CHARS} 字），实际 {len(detail)} 字"
                )

        body: dict[str, Any] = {"status": status, "reason": reason}
        if detail is not None:
            body["detail"] = detail
        if usage is not None:
            if not isinstance(usage, Mapping):
                raise ValueError("usage 必须是映射")
            body["usage"] = dict(usage)

        path = f"{RUNS_PATH}/{urllib.parse.quote(str(run_id), safe='')}/finish"
        _, payload = self._request("POST", path, payload=body)
        if not isinstance(payload, dict):
            raise M1ClientError(
                f"POST {path} 的响应不是 JSON 对象：{payload!r}",
                body=json.dumps(payload, ensure_ascii=False),
            )
        return payload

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
        * 4xx/5xx ⇒ 带 `status`、**逐字**的 `body` 与（能解出来的）`error_code`；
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
