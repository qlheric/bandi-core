"""`M1Client.list_runs`（TASK-041 §2.1）—— **假传输**（不发真 HTTP）。

**测什么（核心语义只有一条，其余都是它的注脚）**

> **404 ≠ 空列表。**
> 列表接口**不存在** ⇒ 必须返回 `None`（"查不到"）；
> 接口**能用但这个窗口一条都没有** ⇒ 返回 `[]`（"确实没有"）。
> 这两件事**混了** ⇒ 日报会把"压根没查成"读成"昨天没干活" ⇒ **数字骗人**。

**覆盖清单**

1. 正常列表 ⇒ 返回 `list[dict]`；
2. 带 `since_ms` ⇒ 请求 URL 带 `since`（epoch 毫秒）；
3. `limit` 边界（`<=0` ⇒ 不带该参数；正数 ⇒ 带）；
4. **404 ⇒ 返回 `None`**（不是空列表）；
5. **响应形状不符 ⇒ 返回 `None`**（不是列表 / 元素不是对象）；
6. **5xx ⇒ 抛 `M1ClientError`**（不吞、不当空列表）；
7. 连不上 ⇒ 抛 `M1ClientError`（`status is None`）；
8. stub 模式 ⇒ 返回 `None`（stub 没有账本）。

**零网络** —— 全部用假传输（monkeypatch `urlopen`）。
"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request

import pytest

from v2.bridge.client import M1Client, M1ClientError


# ══════════════════════ 假传输 ══════════════════════


class FakeResponse:
    """假的 HTTP 响应（够 `urllib.request.urlopen` 用的那点接口）。"""

    def __init__(self, payload, *, status: int = 200) -> None:
        self.status = status
        self._body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc_info) -> bool:
        return False


def _http_error(code: int, body: str = '{"error":{"code":"not_found"}}') -> urllib.error.HTTPError:
    """造一个 `HTTPError`（`exc.read()` 得能读出 body —— 客户端会读它）。"""
    return urllib.error.HTTPError(
        url="http://127.0.0.1:18085/runs",
        code=code,
        msg="boom",
        hdrs=None,  # type: ignore[arg-type]
        fp=io.BytesIO(body.encode("utf-8")),
    )


@pytest.fixture()
def captured(monkeypatch):
    """装一个假 `urlopen` ⇒ 返回 `(调用的 Request 列表, 装什么回什么)`。"""
    calls: list[urllib.request.Request] = []
    state: dict = {"response": FakeResponse([]), "error": None}

    def _fake_urlopen(request, timeout=None):
        calls.append(request)
        if state["error"] is not None:
            raise state["error"]
        return state["response"]

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    return calls, state


def _client() -> M1Client:
    """真 HTTP 模式的客户端（`stub=False`）。"""
    return M1Client("http://127.0.0.1:18085", stub=False, timeout_s=3.0)


def _run(run_id: str, status: str = "succeeded") -> dict:
    return {"run_id": run_id, "status": status, "budget": {"used_tokens": 5}}


# ══════════════════════ 1. 正常列表 ══════════════════════


def test_list_runs_returns_list_of_dicts(captured) -> None:
    """正常列表 ⇒ 返回 `list[dict]`（**不是 `None`**）。"""
    calls, state = captured
    state["response"] = FakeResponse([_run("run-a"), _run("run-b", "failed")])

    runs = _client().list_runs()

    assert runs is not None, "接口能用 ⇒ 不许返回 None（那是「不可用」的信号）"
    assert isinstance(runs, list)
    assert len(runs) == 2
    assert all(isinstance(item, dict) for item in runs)
    assert runs[0]["run_id"] == "run-a"
    assert calls[0].full_url.startswith("http://127.0.0.1:18085/runs?")


def test_list_runs_empty_list_is_not_none(captured) -> None:
    """**阴性对照**：接口能用但**一条都没有** ⇒ 返回 `[]`（**不是 `None`**）。

    这是「404 ≠ 空列表」的另一半 —— `[]` 是**合法结论**（"昨天没干活"），
    `None` 才是「压根没查成」。
    """
    _calls, state = captured
    state["response"] = FakeResponse([])

    runs = _client().list_runs()

    assert runs == [], f"空窗口该是空列表（不是 None），实际 {runs!r}"


def test_list_runs_sends_get(captured) -> None:
    """用的是 `GET`（不是 POST）。"""
    calls, state = captured
    state["response"] = FakeResponse([])

    _client().list_runs()

    assert calls[0].get_method() == "GET"


# ══════════════════════ 2. since / limit ══════════════════════


def test_list_runs_includes_since_when_given(captured) -> None:
    """给了 `since_ms` ⇒ URL 带 `since`（epoch 毫秒，**原样带**）。"""
    calls, state = captured
    state["response"] = FakeResponse([])

    _client().list_runs(since_ms=1762310400000)

    url = calls[0].full_url
    assert "since=1762310400000" in url, url


def test_list_runs_omits_since_when_none(captured) -> None:
    """**没给** `since_ms` ⇒ **不带** `since` 参数（不多余地问）。"""
    calls, state = captured
    state["response"] = FakeResponse([])

    _client().list_runs()

    assert "since=" not in calls[0].full_url, calls[0].full_url


def test_list_runs_limit_boundary(captured) -> None:
    """`limit` 边界：`>0` ⇒ 带；`<=0` ⇒ **不带**（让 M1 用自己的缺省）。"""
    calls, state = captured
    state["response"] = FakeResponse([])

    client = _client()
    client.list_runs(limit=500)
    assert "limit=500" in calls[0].full_url, calls[0].full_url

    client.list_runs(limit=0)
    assert "limit=" not in calls[1].full_url, calls[1].full_url

    client.list_runs(limit=-5)
    assert "limit=" not in calls[2].full_url, calls[2].full_url


def test_list_runs_default_limit_is_sent(captured) -> None:
    """不给 `limit` ⇒ 用**缺省值**（200）并**带上**（别让 M1 猜）。"""
    from v2.bridge.client import LIST_RUNS_DEFAULT_LIMIT

    calls, state = captured
    state["response"] = FakeResponse([])

    _client().list_runs()

    assert f"limit={LIST_RUNS_DEFAULT_LIMIT}" in calls[0].full_url, calls[0].full_url


# ══════════════════════ 3. 404 ⇒ None（**核心语义**）══════════════════════


def test_list_runs_404_returns_none_not_empty_list(captured) -> None:
    """**判据核心**：404（端点还不存在）⇒ 返回 `None`，**绝不返回 `[]`**。

    当前 M1 侧 `GET /runs` 列表接口**尚未落地** ⇒ 走这条路径。
    返回 `[]` 会被日报误读成「昨天没干活」⇒ **数字骗人**。
    """
    _calls, state = captured
    state["error"] = _http_error(404)

    runs = _client().list_runs()

    assert runs is None, f"404 该返回 None（不可用），实际 {runs!r}"
    assert runs != [], "404 ≠ 空列表（这条是 TASK-041 的核心语义）"


def test_list_runs_404_does_not_raise(captured) -> None:
    """404 ⇒ **不抛异常**（端点没落地是常态，不是「M1 出了事」）。"""
    _calls, state = captured
    state["error"] = _http_error(404)

    _client().list_runs()  # 不抛 ⇒ 测试通过


# ══════════════════════ 4. 形状不符 ⇒ None ══════════════════════


def test_list_runs_405_returns_none(captured) -> None:
    """**405（方法不支持）⇒ 返回 `None`** —— 这是**真 M1 的现状**（2026-11-07 实测）。

    真 M1 的 `GET /runs` 列表端点**还没落地** ⇒ 回
    `405 method_not_allowed`（"GET /runs 不支持；请使用 GET /runs/{run_id}"）。
    只认 404 的话 ⇒ 真机上会**抛错**而不是兜底 ⇒ 日报发不出来。
    """
    _calls, state = captured
    state["error"] = _http_error(405, '{"error":{"code":"method_not_allowed"}}')

    runs = _client().list_runs()

    assert runs is None, f"405 该返回 None（接口不可用），实际 {runs!r}"
    assert runs != [], "405 ≠ 空列表"


def test_list_runs_403_still_raises(captured) -> None:
    """**403（权限不足）⇒ 仍抛**（不是「接口不存在」⇒ 不许被当成兜底理由）。"""
    _calls, state = captured
    state["error"] = _http_error(403, '{"error":{"code":"forbidden"}}')

    with pytest.raises(M1ClientError) as excinfo:
        _client().list_runs()

    assert excinfo.value.status == 403


def test_list_runs_non_list_payload_returns_none(captured) -> None:
    """响应**不是列表**（比如 M1 回了对象）⇒ 返回 `None`。"""
    _calls, state = captured
    state["response"] = FakeResponse({"runs": [_run("run-a")]})

    assert _client().list_runs() is None


def test_list_runs_list_with_non_dict_item_returns_none(captured) -> None:
    """列表里**有元素不是对象** ⇒ 返回 `None`（不许把半截数据当完整列表）。"""
    _calls, state = captured
    state["response"] = FakeResponse([_run("run-a"), "不是对象"])

    assert _client().list_runs() is None


def test_list_runs_empty_body_returns_none(captured) -> None:
    """响应**是空体**（`{}` —— `M1Client._request` 把空体解成 `{}`）⇒ `None`。"""
    _calls, state = captured
    state["response"] = FakeResponse({})

    assert _client().list_runs() is None


# ══════════════════════ 5. 其它错误 ⇒ 抛（不吞）══════════════════════


def test_list_runs_500_raises_client_error(captured) -> None:
    """**5xx ⇒ 抛 `M1ClientError`**（异常透出，不吞、不当空列表）。"""
    _calls, state = captured
    state["error"] = _http_error(500, '{"error":{"code":"internal"}}')

    with pytest.raises(M1ClientError) as excinfo:
        _client().list_runs()

    assert excinfo.value.status == 500


def test_list_runs_403_raises_client_error(captured) -> None:
    """**4xx（非 404）⇒ 也抛**（权限问题不是「接口不存在」）。"""
    _calls, state = captured
    state["error"] = _http_error(403, '{"error":{"code":"forbidden"}}')

    with pytest.raises(M1ClientError) as excinfo:
        _client().list_runs()

    assert excinfo.value.status == 403


def test_list_runs_connection_failure_raises_client_error(captured) -> None:
    """连不上 ⇒ 抛 `M1ClientError`（`status is None` ⇒ 可重试语义留给调用方）。"""
    _calls, state = captured
    state["error"] = urllib.error.URLError("Connection refused")

    with pytest.raises(M1ClientError) as excinfo:
        _client().list_runs()

    assert excinfo.value.status is None


# ══════════════════════ 6. stub 模式 ══════════════════════


def test_list_runs_in_stub_mode_returns_none() -> None:
    """stub 模式 ⇒ 返回 `None`（stub 没有账本 ⇒ 明确「没有列表接口」）。

    **不许**在 stub 里造一批假 run 出来（那会让单测的数字全是假的）。
    """
    assert M1Client().list_runs() is None
