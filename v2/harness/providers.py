"""零三方依赖双线协议客户端（OpenAI-Compatible + Anthropic Messages · stdlib HTTP/SSE）。"""

from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
import socket
from typing import Any, Callable, Mapping, Sequence
import urllib.error
import urllib.parse
import urllib.request

from v2.fde import egress_guard

from .abi import PROVIDER_KINDS, HarnessError

MAX_RESPONSE_BYTES = 4 * 1024 * 1024
DEFAULT_TIMEOUT_S = 60.0
ANTHROPIC_VERSION = "2023-06-01"


def is_local_endpoint_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(str(url or "").strip())
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False
    if host in ("localhost", "127.0.0.1", "::1"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return bool(ip.is_loopback or ip.is_private)
    except ValueError:
        return False


def _resolve_api_key(provider_kind: str, *, api_key_env: str = "", env: Mapping[str, str] | None = None) -> str:
    """仅在宿主机传输层按环境变量名读取凭据，绝不把密钥写入持久化配置或子进程。"""
    environ = os.environ if env is None else env
    candidates = [str(api_key_env).strip()] if api_key_env else []
    candidates.extend(
        ["BANDI_HARNESS_API_KEY", "ANTHROPIC_API_KEY"]
        if provider_kind == "anthropic"
        else ["BANDI_HARNESS_API_KEY", "OPENAI_API_KEY", "BANDI_LOCAL_LLM_API_KEY"]
    )
    for k in candidates:
        val = str(environ.get(k) or "").strip() if k else ""
        if val:
            return val
    return ""


def _parse_args_json(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    try:
        parsed = json.loads(str(raw or "{}"))
        return parsed if isinstance(parsed, dict) else {"_raw": str(raw or "")}
    except ValueError:
        return {"_raw": str(raw or "")}


def _normalize_json_response(provider_kind: str, data: Mapping[str, Any]) -> dict[str, Any]:
    if provider_kind == "anthropic":
        texts: list[str] = []
        calls: list[dict[str, Any]] = []
        for idx, block in enumerate(data.get("content") or []):
            if not isinstance(block, Mapping):
                continue
            bt = str(block.get("type") or "")
            if bt == "text":
                texts.append(str(block.get("text") or ""))
            elif bt == "tool_use":
                calls.append({"id": str(block.get("id") or f"call_{idx}"), "name": str(block.get("name") or ""), "arguments": _parse_args_json(block.get("input"))})
        u = data.get("usage") if isinstance(data.get("usage"), Mapping) else {}
        i_t, o_t = int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0)
        return {"text": "\n".join(t for t in texts if t), "tool_calls": calls, "usage": {"input_tokens": i_t, "output_tokens": o_t, "total_tokens": i_t + o_t}}

    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
        raise HarnessError("outcome_unknown", "OpenAI 兼容响应缺少 choices[0]")
    msg = choices[0].get("message") if isinstance(choices[0].get("message"), Mapping) else {}
    calls = []
    for idx, tc in enumerate(msg.get("tool_calls") or []):
        if isinstance(tc, Mapping):
            fn = tc.get("function") if isinstance(tc.get("function"), Mapping) else {}
            calls.append({"id": str(tc.get("id") or f"call_{idx}"), "name": str(fn.get("name") or ""), "arguments": _parse_args_json(fn.get("arguments"))})
    u = data.get("usage") if isinstance(data.get("usage"), Mapping) else {}
    i_t, o_t = int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)
    tot = int(u.get("total_tokens") or (i_t + o_t))
    return {"text": str(msg.get("content") or ""), "tool_calls": calls, "usage": {"input_tokens": i_t, "output_tokens": o_t, "total_tokens": tot}}


def _read_sse_or_json(resp: Any, *, provider_kind: str, on_thought: Callable[[str], None] | None = None) -> dict[str, Any]:
    headers = getattr(resp, "headers", None)
    ctype = str(headers.get("Content-Type") or "").lower() if headers is not None else ""
    if "text/event-stream" not in ctype:
        raw = resp.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise HarnessError("provider_error", "模型响应超过 4 MiB 上限")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise HarnessError("outcome_unknown", f"模型响应 JSON 截断或损坏：{exc}") from exc
        if not isinstance(data, dict):
            raise HarnessError("outcome_unknown", "模型响应顶层非 JSON 对象")
        return _normalize_json_response(provider_kind, data)

    text_parts: list[str] = []
    tool_acc: dict[int, dict[str, Any]] = {}
    usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    total_bytes, saw_done = 0, False
    while True:
        line_bytes = resp.readline(65536)
        if not line_bytes:
            break
        total_bytes += len(line_bytes)
        if total_bytes > MAX_RESPONSE_BYTES:
            raise HarnessError("provider_error", "SSE 流超过 4 MiB 上限")
        line = line_bytes.decode("utf-8", errors="replace").strip()
        if not line.startswith("data:"):
            continue
        payload_str = line[5:].strip()
        if payload_str == "[DONE]":
            saw_done = True
            break
        try:
            ev = json.loads(payload_str) if payload_str else None
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        if provider_kind == "anthropic":
            et = str(ev.get("type") or "")
            if et == "content_block_delta":
                d = ev.get("delta") or {}
                if d.get("type") == "text_delta" and d.get("text"):
                    text_parts.append(str(d["text"]))
                    if on_thought:
                        on_thought(str(d["text"]))
                elif d.get("type") == "input_json_delta" and int(ev.get("index", 0)) in tool_acc:
                    tool_acc[int(ev.get("index", 0))]["args_raw"] += str(d.get("partial_json") or "")
            elif et == "content_block_start" and (ev.get("content_block") or {}).get("type") == "tool_use":
                cb, idx = ev["content_block"], int(ev.get("index", 0))
                tool_acc[idx] = {"id": str(cb.get("id") or f"call_{idx}"), "name": str(cb.get("name") or ""), "args_raw": ""}
            elif et == "message_delta":
                usage["output_tokens"] = int((ev.get("usage") or {}).get("output_tokens") or usage["output_tokens"])
            elif et == "message_start":
                usage["input_tokens"] = int(((ev.get("message") or {}).get("usage") or {}).get("input_tokens") or 0)
            elif et == "message_stop":
                saw_done = True
        else:
            if isinstance(ev.get("usage"), dict):
                u = ev["usage"]
                usage["input_tokens"] = int(u.get("prompt_tokens") or usage["input_tokens"])
                usage["output_tokens"] = int(u.get("completion_tokens") or usage["output_tokens"])
                usage["total_tokens"] = int(u.get("total_tokens") or 0)
            choices = ev.get("choices") or []
            if choices and isinstance(choices[0], dict):
                d = choices[0].get("delta") or {}
                if d.get("content"):
                    text_parts.append(str(d["content"]))
                    if on_thought:
                        on_thought(str(d["content"]))
                for tc in d.get("tool_calls") or []:
                    idx = int(tc.get("index", 0))
                    slot = tool_acc.setdefault(idx, {"id": "", "name": "", "args_raw": ""})
                    if tc.get("id"):
                        slot["id"] = str(tc["id"])
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["name"] = str(fn["name"])
                    if fn.get("arguments"):
                        slot["args_raw"] += str(fn["arguments"])
                if choices[0].get("finish_reason"):
                    saw_done = True

    if not saw_done and not text_parts and not tool_acc:
        raise HarnessError("outcome_unknown", "SSE 流未收到终态信号即意外中断（R4 禁止自动重试）")
    tool_calls = [
        {"id": s["id"] or f"call_{i}", "name": s["name"], "arguments": _parse_args_json(s["args_raw"] or "{}")}
        for i, s in sorted(tool_acc.items())
    ]
    if usage["total_tokens"] <= 0:
        usage["total_tokens"] = usage["input_tokens"] + usage["output_tokens"]
    return {"text": "".join(text_parts), "tool_calls": tool_calls, "usage": usage}


def _to_anthropic_messages(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """将标准 OpenAI tool_calls / role=tool 消息无损转为 Anthropic tool_use / tool_result 块。"""
    out: list[dict[str, Any]] = []
    for m in messages:
        role = str(m.get("role") or "")
        if role == "system":
            continue
        if role == "tool":
            blk = {"type": "tool_result", "tool_use_id": str(m.get("tool_call_id") or "call_0"), "content": str(m.get("content") or "")}
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                out[-1]["content"].append(blk)
            else:
                out.append({"role": "user", "content": [blk]})
            continue
        if role == "assistant" and m.get("tool_calls"):
            blocks: list[dict[str, Any]] = []
            if str(m.get("content") or "").strip():
                blocks.append({"type": "text", "text": str(m["content"])})
            for i, tc in enumerate(m.get("tool_calls") or []):
                fn = tc.get("function") if isinstance(tc.get("function"), Mapping) else {}
                blocks.append({"type": "tool_use", "id": str(tc.get("id") or f"call_{i}"), "name": str(fn.get("name") or tc.get("name") or ""), "input": _parse_args_json(fn.get("arguments", tc.get("arguments")))})
            out.append({"role": "assistant", "content": blocks})
            continue
        out.append({"role": "assistant" if role == "assistant" else "user", "content": str(m.get("content") or "")})
    return out or [{"role": "user", "content": "请开始执行任务。"}]


def invoke_model_turn(
    *,
    data_dir: Path,
    engagement_id: str,
    provider_kind: str,
    base_url: str,
    model: str,
    system_prompt: str,
    pinned_prefix: str,
    messages: Sequence[Mapping[str, Any]],
    tools_openai: Sequence[Mapping[str, Any]],
    tools_anthropic: Sequence[Mapping[str, Any]],
    api_key_env: str = "",
    max_tokens: int = 2048,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    stream: bool = False,
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
    on_thought: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """受出口守卫与零凭据泄露保护的单轮模型调用。"""
    kind = str(provider_kind or "openai_compat").strip().lower()
    if kind not in PROVIDER_KINDS:
        raise HarnessError("invalid", f"不支持的 provider_kind：{kind}")
    clean_base = str(base_url or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(clean_base)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise HarnessError("invalid", "模型 base_url 非法或含明文凭据")

    try:
        egress_guard.enforce_egress(Path(data_dir), engagement_id, channel="external_llm", target_url=clean_base, env=env)
    except egress_guard.EgressGuardError as exc:
        raise HarnessError("egress_blocked", str(exc)) from exc

    api_key = _resolve_api_key(kind, api_key_env=api_key_env, env=env)
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream, application/json", "User-Agent": "bandi-harness/4.6"}
    if kind == "anthropic":
        endpoint = clean_base if clean_base.endswith("/messages") else f"{clean_base}/messages"
        if api_key:
            headers["x-api-key"] = api_key
        headers["anthropic-version"] = ANTHROPIC_VERSION
        body: dict[str, Any] = {
            "model": model, "max_tokens": int(max_tokens), "stream": bool(stream),
            "system": [
                {"type": "text", "text": system_prompt, "cache_control": {"type": "ephemeral"}},
                {"type": "text", "text": pinned_prefix, "cache_control": {"type": "ephemeral"}},
            ],
            "messages": _to_anthropic_messages(messages),
            "tools": list(tools_anthropic),
        }
    else:
        endpoint = clean_base if clean_base.endswith("/chat/completions") else f"{clean_base}/chat/completions"
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        oai_msgs = [{"role": "system", "content": f"{system_prompt}\n\n{pinned_prefix}"}] + [dict(m) for m in messages if m.get("role") != "system"]
        body = {"model": model, "messages": oai_msgs, "tools": list(tools_openai), "temperature": 0.0, "max_tokens": int(max_tokens), "stream": bool(stream)}

    req = urllib.request.Request(endpoint, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), headers=headers, method="POST")
    try:
        with (opener or urllib.request.urlopen)(req, timeout=float(timeout_s)) as resp:
            return _read_sse_or_json(resp, provider_kind=kind, on_thought=on_thought)
    except HarnessError:
        raise
    except (TimeoutError, socket.timeout, urllib.error.URLError, OSError) as exc:
        if isinstance(exc, urllib.error.HTTPError):
            detail = ""
            try:
                raw_e = exc.read(512).decode("utf-8", errors="replace").strip()
                if raw_e and "sk-" not in raw_e.lower():
                    detail = f": {raw_e[:200]}"
            except Exception:
                pass
            raise HarnessError("provider_error", f"模型端点返回 HTTP {exc.code}{detail}") from exc
        raise HarnessError("outcome_unknown", f"模型请求超时或连接中断（R4 零自动重试）：{type(exc).__name__}") from exc
