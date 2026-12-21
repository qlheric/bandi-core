"""TASK-113：Console SSE fetch 鉴权客户端静态/纯逻辑测试（v2/console/console.js）。

覆盖：
1. source 不含 `new EventSource("/api/events")`；包含 `fetch("/api/events"` / `X-Console-Token` 头 /
   AbortController / signal / cache:"no-store" / Accept: text/event-stream；
2. 解析 `event: state` / `data: {...}` / `: ping` 心跳；兼容 CRLF / LF / 跨 chunk 行拼装 / 同块多事件；
   （用 node 抽取并执行 console.js 里的纯函数 createSseParser；node 不可用时 skip 并说明）
3. 401 只重试一次（liveTokenRetried）/ 共享 requestToken() / 取消回退 15s 轮询（10s 后静默重试）；
4. 不改 15s 轮询兜底（autoTimer / setInterval 15000）/ btn-auto 显示「实时」+「SSE 已连接」/「自动 15s」；
5. token 不放 URL / query / hash / console.log；不进日志；
6. 页面卸载 pagehide / beforeunload ⇒ abort（stopLiveStream）。

运行：
    .venv/Scripts/python.exe -m pytest tests/unit/test_console_sse_client.py -q -p no:cacheprovider
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

CONSOLE_JS = REPO_ROOT / "v2" / "console" / "console.js"


def _js() -> str:
    return CONSOLE_JS.read_text(encoding="utf-8")


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


def _slice_function(code: str, name: str) -> str:
    """按花括号配平抽取 `function <name>(...) { ... }` 完整定义。"""
    m = re.search(rf"function\s+{re.escape(name)}\s*\(", code)
    assert m, f"缺少 function {name}"
    i = code.index("{", m.end())
    depth = 0
    for j in range(i, len(code)):
        if code[j] == "{":
            depth += 1
        elif code[j] == "}":
            depth -= 1
            if depth == 0:
                return code[m.start():j + 1]
    raise AssertionError(f"function {name} 花括号不配平")


# ---------------------------------------------------------------- 1. 静态：不用 EventSource，改用 fetch 流

def test_no_eventsource_uses_fetch_stream() -> None:
    raw = _js()
    code = _strip_comments(raw)
    assert "new EventSource" not in code, "不得再使用 new EventSource"
    assert not re.search(r"EventSource\s*\(", code)
    assert 'fetch("/api/events"' in code
    assert '"Accept": "text/event-stream"' in code
    assert 'headers["X-Console-Token"] = consoleToken' in code
    assert "AbortController" in code
    assert "cache: \"no-store\"" in code
    assert "signal: controller.signal" in code
    assert "controller.abort()" in code


def test_sse_parser_handles_events_ping_crlf_and_chunks() -> None:
    code = _strip_comments(_js())
    parser_src = _slice_function(code, "createSseParser")
    assert 'if (line.charAt(0) === ":") { return; }' in parser_src       # `: ping` 心跳忽略
    assert 'field === "event"' in parser_src and 'field === "data"' in parser_src
    assert 'ch === "\\n" || ch === "\\r"' in parser_src and '? 2 : 1' in parser_src       # CRLF 兼容
    assert "createSseParser(" in code and 'if (name === "state") { onLiveStateEvent(); }' in code


def test_sse_parser_pure_logic_via_node() -> None:
    """把 console.js 的 createSseParser 抽出来在 Node 里真跑（跨 chunk / CRLF / ping / 多事件）。"""
    node = shutil.which("node")
    if not node:
        pytest.skip("本机 PATH 找不到 node，跳过 SSE 解析纯逻辑执行")
    parser_src = _slice_function(_strip_comments(_js()), "createSseParser")
    harness = r"""
const src = %s;
const factory = new Function(src + "; return createSseParser;")();
function collect(chunks) {
  const events = [];
  const p = factory((name, data) => events.push([name, data]));
  for (const c of chunks) p.push(c);
  return events;
}
const out = {};
out.basic = collect(["event: state\ndata: {\"revision\":1}\n\n"]);
out.crlf = collect(["event: state\r\ndata: {\"revision\":2}\r\n\r\n"]);
out.ping = collect([": ping\n\n"]);
out.ping_then_state = collect([": ping\n\n", "event: state\ndata: {\"revision\":3}\n\n"]);
out.cross_chunk = collect(["event: sta", "te\nda", "ta: {\"rev", "ision\":4}\n", "\n"]);
out.cross_crlf = collect(["event: state\r", "\ndata: {\"revision\":5}\r", "\n\r\n"]);
out.multi = collect(["event: state\ndata: {\"revision\":6}\n\nevent: state\ndata: {\"revision\":7}\n\n"]);
out.multi_data = collect(["event: state\ndata: a\ndata: b\n\n"]);
out.no_event = collect(["data: hello\n\n"]);
console.log(JSON.stringify(out));
""" % json.dumps(parser_src)
    proc = subprocess.run([node, "-e", harness], capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0, proc.stderr[-800:]
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["basic"] == [["state", '{"revision":1}']]
    assert out["crlf"] == [["state", '{"revision":2}']]
    assert out["ping"] == []
    assert out["ping_then_state"] == [["state", '{"revision":3}']]
    assert out["cross_chunk"] == [["state", '{"revision":4}']]
    assert out["cross_crlf"] == [["state", '{"revision":5}']]
    assert out["multi"] == [["state", '{"revision":6}'], ["state", '{"revision":7}']]
    assert out["multi_data"] == [["state", "a\nb"]]
    assert out["no_event"] == [["message", "hello"]]


# ---------------------------------------------------------------- 2. 401 限次 / 取消兜底 / 不无限弹框

def test_401_retries_once_and_cancel_falls_back_to_polling() -> None:
    code = _strip_comments(_js())
    conn = _slice_function(code, "connectLiveStream")
    assert "if (resp.status === 401)" in conn
    assert "if (!liveTokenRetried)" in conn
    assert "liveTokenRetried = true" in conn
    assert "await requestToken()" in conn
    assert "if (gave)" in conn
    assert conn.count("connectLiveStream();") == 1                 # 带 token 只重试一次
    assert "scheduleLiveReconnect(10000)" in conn                # 取消 / 失败 ⇒ 10s 后再试（轮询兜底仍在）
    assert "releaseLiveResponse(resp)" in conn
    # 不自己造 token 框：复用共享 requestToken / tokenRetryPromise
    assert "tokenRetryPromise" in code and "function requestToken()" in code
    assert not re.search(r"window\.prompt\(", conn)
    # 401 不把 token 拼进 URL
    assert "?token" not in conn and "token=" not in conn


def test_connected_button_and_15s_polling_fallback_preserved() -> None:
    code = _strip_comments(_js())
    setter = _slice_function(code, "setLiveButton")
    assert '"SSE 已连接"' in setter
    assert '"实时"' in setter and '"自动 15s"' in setter
    # 15s 轮询兜底仍在 setAuto 中
    set_auto = _slice_function(code, "setAuto")
    assert "15000" in set_auto and "autoTimer = setInterval" in set_auto
    assert "if (autoTimer) { clearInterval(autoTimer); autoTimer = null; }" in set_auto
    # state 事件沿用 autoOn / document.hidden / 400ms 节流
    on_state = _slice_function(code, "onLiveStateEvent")
    assert "if (!autoOn || document.hidden) { return; }" in on_state
    assert "now - liveRefreshAt < 400" in on_state
    assert "refreshCurrent()" in on_state


def test_stop_aborts_and_cleans_timers_on_pagehide() -> None:
    code = _strip_comments(_js())
    stop = _slice_function(code, "stopLiveStream")
    assert "liveStopped = true" in stop
    assert "clearTimeout(liveRetryTimer)" in stop
    assert "controller.abort()" in stop
    assert 'window.addEventListener("pagehide", stopLiveStream)' in code
    assert 'window.addEventListener("beforeunload", stopLiveStream)' in code
    sched = _slice_function(code, "scheduleLiveReconnect")
    assert "if (liveStopped || liveRetryTimer) { return; }" in sched
    assert "startLiveStream()" in sched                          # 保留公开函数名


# ---------------------------------------------------------------- 3. token 不进 URL / 日志 / 明文

def test_token_not_in_url_or_console_log() -> None:
    code = _strip_comments(_js())
    assert not re.search(r"console\.(log|info|debug|warn|error)", code)
    # X-Console-Token 仅通过 headers 设置（getJSON / postJSON / connectLiveStream）
    for m in re.finditer(r"X-Console-Token", code):
        ctx = code[max(0, m.start() - 120):m.start() + 80]
        assert "headers" in ctx, ctx
    assert 'fetch("/api/events"' in code
    conn = _slice_function(code, "connectLiveStream")
    assert "/api/events?" not in conn                     # 不把 token 拼进 query
    assert "location." not in conn and "localStorage" not in conn
    # 不把 token 写进日志/告警/prompt
    assert "consoleToken" in conn and 'headers["X-Console-Token"] = consoleToken' in conn
    assert "alert(" not in conn
    # 请求头用独立对象变量，未借助 URL
    assert 'const headers = { "Accept": "text/event-stream" }' in conn
