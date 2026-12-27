"""标准受控 MCP Streamable HTTP Server（v3.1.0 · JSON-RPC 2.0 · 纯只读策略钳制）。

协议兼容（MCP 2025-03-26 Streamable HTTP）：
- `POST /mcp`：处理标准 JSON-RPC 2.0 请求：
  - `initialize` → 返回协商协议版本、只读工具能力宣言，并在响应头下发 `Mcp-Session-Id`；
  - `notifications/initialized` → 返回 `202 Accepted`；
  - `ping` → 返回 `{}`；
  - `tools/list` → 返回 6 个只读受控工具的标准 JSON Schema；
  - `tools/call` → 执行只读态势查询或 `mcp_readonly_host` 5 大只读工具（含 Rust WASM 沙箱与 Docling）；
- `DELETE /mcp`：显式销毁当前操作员的 `Mcp-Session-Id`。

四重生产安全硬闸（严守 R3 / 零写越权 / 防 DNS Rebinding）：
1. **`portal_only=True` 严格 404 隔离**（由 ASGI 层拒绝挂载）；
2. **Origin 防 DNS Rebinding**：请求带 `Origin` 头时仅允许 loopback 或 `BANDI_MCP_ALLOWED_ORIGINS` 显式白名单；
3. **身份与项目 Scope 绑定**：强制经 `_resolve_asgi_fde_actor` 鉴权；`Mcp-Session-Id` 与 `operator_id` 强绑定，
   他人冒用 Session ID 返回 403；若操作员带 `engagement_scopes`，越权查他项目直接拒绝；
4. **纯只读与工作区囚禁**：所有文件/数据库/Git/Docling/WASM 调用走 `mcp_readonly_host` 路径囚禁与策略钳制，
   绝不暴露写工具、绝不绕过 PEP。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import threading
import time
from typing import Any, Mapping
import urllib.parse

from . import api as fde_api
from . import governance_tier as fde_tier
from . import mcp_readonly_host as fde_mcp_host
from . import otel_genai_metrics
from . import plugin_mount as fde_plugin_mount
from . import siem_sink as fde_siem
from . import store as fde_store
from .team_auth import ActorContext

MCP_PROTOCOL_VERSION = "2025-03-26"
MCP_SERVER_NAME = "bandi-fde-core"
MCP_SERVER_VERSION = "3.3.0"
MCP_SESSION_HEADER = "Mcp-Session-Id"
MCP_ALLOWED_ORIGINS_ENV = "BANDI_MCP_ALLOWED_ORIGINS"
MCP_RESOURCE_URL_ENV = "BANDI_MCP_RESOURCE_URL"
MCP_SESSION_TTL_SECONDS = 4 * 3600
_MAX_SESSIONS = 512
_MAX_SESSIONS_PER_OPERATOR = 32
_INVOCATION_LOG_LOCK = threading.Lock()

_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})


@dataclass
class _McpSession:
    session_id: str
    operator_id: str
    email: str
    role: str
    expires_at: datetime


class McpSessionRegistry:
    """支持 Active-Active 跨 Pod 共享（PG/sqlite_ha）与按操作员隔离裁剪的 MCP 会话注册表。"""

    def __init__(self, data_dir: Path | None = None) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, _McpSession] = {}
        self._data_dir = Path(data_dir) if data_dir is not None else None

    def _ha_repo(self) -> Any:
        if self._data_dir is None:
            return None
        from . import repository as fde_repo

        return fde_repo.active_ha_repository(self._data_dir)

    def _prune_unlocked(self, now: datetime, *, operator_id: str = "") -> None:
        expired = [sid for sid, item in self._sessions.items() if item.expires_at <= now]
        for sid in expired:
            self._sessions.pop(sid, None)
        if operator_id:
            mine = sorted(
                ((sid, item) for sid, item in self._sessions.items() if item.operator_id == operator_id),
                key=lambda kv: kv[1].expires_at,
            )
            if len(mine) >= _MAX_SESSIONS_PER_OPERATOR:
                for sid, _ in mine[: len(mine) - _MAX_SESSIONS_PER_OPERATOR + 1]:
                    self._sessions.pop(sid, None)
        if len(self._sessions) >= _MAX_SESSIONS:
            oldest = sorted(self._sessions.items(), key=lambda kv: kv[1].expires_at)
            for sid, _ in oldest[: len(self._sessions) - _MAX_SESSIONS + 1]:
                self._sessions.pop(sid, None)

    def create(self, actor: ActorContext) -> str:
        now = datetime.now(timezone.utc)
        expires = now + timedelta(seconds=MCP_SESSION_TTL_SECONDS)
        sid = f"mcp_{secrets.token_urlsafe(24)}"
        repo = self._ha_repo()
        if repo is not None:
            exp_iso = expires.isoformat(timespec="seconds")
            repo.put_document(
                "mcp_session",
                sid,
                "__mcp__",
                {
                    "session_id": sid,
                    "operator_id": actor.operator_id,
                    "email": actor.email,
                    "role": actor.role,
                    "expires_at": exp_iso,
                },
                expires_at=exp_iso,
            )
            try:
                repo.purge_expired_documents("mcp_session", limit=16)
            except Exception:  # noqa: BLE001
                pass
            return sid
        sess = _McpSession(
            session_id=sid,
            operator_id=actor.operator_id,
            email=actor.email,
            role=actor.role,
            expires_at=expires,
        )
        with self._lock:
            self._prune_unlocked(now, operator_id=actor.operator_id)
            self._sessions[sid] = sess
        return sid

    def validate(self, session_id: str, actor: ActorContext) -> tuple[bool, str]:
        sid = str(session_id or "").strip()
        if not sid:
            return False, "missing_session"
        now = datetime.now(timezone.utc)
        repo = self._ha_repo()
        if repo is not None:
            doc = repo.get_document("mcp_session", sid)
            if not isinstance(doc, dict):
                return False, "session_not_found"
            try:
                exp = datetime.fromisoformat(str(doc.get("expires_at") or ""))
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=timezone.utc)
            except ValueError:
                repo.delete_document("mcp_session", sid)
                return False, "session_not_found"
            if exp <= now:
                repo.delete_document("mcp_session", sid)
                return False, "session_not_found"
            if str(doc.get("operator_id") or "") != actor.operator_id:
                return False, "session_actor_mismatch"
            return True, "ok"
        with self._lock:
            self._prune_unlocked(now)
            sess = self._sessions.get(sid)
            if sess is None:
                return False, "session_not_found"
            if sess.operator_id != actor.operator_id:
                return False, "session_actor_mismatch"
            return True, "ok"

    def revoke(self, session_id: str, actor: ActorContext) -> bool:
        sid = str(session_id or "").strip()
        if not sid:
            return False
        repo = self._ha_repo()
        if repo is not None:
            doc = repo.get_document("mcp_session", sid)
            if not isinstance(doc, dict) or str(doc.get("operator_id") or "") != actor.operator_id:
                return False
            return bool(repo.delete_document("mcp_session", sid))
        with self._lock:
            sess = self._sessions.get(sid)
            if sess is None or sess.operator_id != actor.operator_id:
                return False
            self._sessions.pop(sid, None)
            return True


def is_origin_allowed(origin: str, *, env: Mapping[str, str] | None = None) -> bool:
    """严格校验 Origin 请求头，防跨站 DNS Rebinding 调本地/内网 MCP Server。"""
    raw = str(origin or "").strip()
    if not raw:
        return True  # 非浏览器 CLI / 后端 Agent 客户端不带 Origin
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower().strip("[]")
    if host in _LOOPBACK_HOSTS:
        return True
    environ = os.environ if env is None else env
    allow_raw = str(environ.get(MCP_ALLOWED_ORIGINS_ENV, "") or "")
    allowed = {item.strip().rstrip("/").lower() for item in allow_raw.split(",") if item.strip()}
    norm_origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    return norm_origin in allowed


def build_oauth_protected_resource_metadata(
    base_url: str,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """生成符合 RFC 9728 的 OAuth 2.1 Protected Resource Metadata（MCP 2025/2026 企业发现标准）。"""
    environ = os.environ if env is None else env
    clean_base = str(base_url or "http://127.0.0.1:18086").strip().rstrip("/")
    resource = str(environ.get(MCP_RESOURCE_URL_ENV, "") or "").strip() or f"{clean_base}/mcp"
    parsed_res = urllib.parse.urlsplit(resource)
    trusted_origin = (
        f"{parsed_res.scheme}://{parsed_res.netloc}"
        if parsed_res.scheme in ("http", "https") and parsed_res.netloc
        else clean_base
    )
    issuer = str(environ.get("BANDI_SSO_ISSUER", "") or "").strip()
    auth_servers = [issuer] if issuer else []
    return {
        "resource": resource,
        "authorization_servers": auth_servers,
        "bearer_methods_supported": ["header"],
        "scopes_supported": ["bandi:mcp:read"],
        "resource_name": "Bandi FDE Core Read-Only MCP",
        "resource_documentation": f"{trusted_origin}/api/fde/openapi.json",
        "bandi_readonly_only": True,
        "mcp_protocol_version": MCP_PROTOCOL_VERSION,
    }


def _mcp_invocations_path(data_dir: Path) -> Path:
    return Path(data_dir) / "fde" / ".mcp-invocations.jsonl"


def record_mcp_invocation(
    data_dir: Path,
    *,
    actor: ActorContext,
    session_id: str,
    engagement_id: str,
    tool_name: str,
    status: str,
    duration_ms: int,
    error_code: str = "",
) -> dict[str, Any]:
    """记录脱敏上下文级 MCP 只读调用流水（NO_CONTENT：不落参数原文/正文，同步 fail-open 发 SIEM）。"""
    sid_clean = str(session_id or "").strip()
    rec: dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "transport": "mcp_streamable_http",
        "operator_id": str(actor.operator_id or ""),
        "role": str(actor.role or ""),
        "auth_kind": str(actor.auth_kind or ""),
        "session_prefix": sid_clean[:12] if sid_clean else "",
        "engagement_id": str(engagement_id or ""),
        "tool_name": str(tool_name or ""),
        "status": str(status or ""),
        "error_code": str(error_code or ""),
        "duration_ms": max(0, int(duration_ms)),
        "capture_content_policy": otel_genai_metrics.CAPTURE_CONTENT_POLICY,
    }
    try:
        from . import repository as fde_repo

        repo = fde_repo.active_ha_repository(Path(data_dir))
        if repo is not None:
            repo.append_run_event("__mcp__", "invocations", rec)
        else:
            log_path = _mcp_invocations_path(Path(data_dir))
            with _INVOCATION_LOG_LOCK:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
    except Exception:  # noqa: BLE001 - 流水落盘失败不阻断只读调用
        pass
    try:
        fde_siem.emit_siem_event({"action": "mcp.tool.call", **rec})
    except Exception:  # noqa: BLE001 - SIEM fail-open
        pass
    return rec


def list_mcp_invocations(
    data_dir: Path,
    *,
    engagement_id: str = "",
    allowed_engagements: set[str] | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """只读查询最近脱敏 MCP 工具调用流水（最新在前，严格受项目 Scope 过滤）。"""
    cap = max(1, min(500, int(limit)))
    rows: list[dict[str, Any]] = []
    try:
        from . import repository as fde_repo

        repo = fde_repo.active_ha_repository(Path(data_dir))
        if repo is not None:
            fetch_lim = min(2000, cap * 4)
            raw_rows = repo.read_recent_run_events("__mcp__", "invocations", limit=fetch_lim)
            rows = [{k: v for k, v in r.items() if k != "seq"} for r in raw_rows if isinstance(r, dict)]
        else:
            log_path = _mcp_invocations_path(Path(data_dir))
            if log_path.is_file():
                max_tail = 256 * 1024
                raw_bytes = log_path.read_bytes()
                if len(raw_bytes) > max_tail:
                    raw_bytes = raw_bytes[-max_tail:]
                    nl_idx = raw_bytes.find(b"\n")
                    if nl_idx >= 0:
                        raw_bytes = raw_bytes[nl_idx + 1 :]
                for line in reversed(raw_bytes.decode("utf-8", errors="replace").splitlines()):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        parsed = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(parsed, dict):
                        rows.append(parsed)
    except Exception:  # noqa: BLE001
        return []
    filtered: list[dict[str, Any]] = []
    for item in rows:
        item_eid = str(item.get("engagement_id") or "")
        if engagement_id and item_eid != engagement_id:
            continue
        if allowed_engagements is not None and item_eid not in allowed_engagements:
            continue
        filtered.append(item)
        if len(filtered) >= cap:
            break
    return filtered


def _jsonrpc_ok(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": int(code), "message": str(message)}
    if data:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def build_mcp_tool_definitions() -> list[dict[str, Any]]:
    """生成标准 MCP `tools/list` JSON Schema 清单（纯只读工具，零写能力）。"""
    tools: list[dict[str, Any]] = [
        {
            "name": "bandi_engagement_health_summary",
            "description": "只读查询指定班底 FDE 项目的阶段态势、门禁放行状态、治理档位与待处理阻塞项。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "engagement_id": {"type": "string", "description": "目标项目 ID"},
                },
                "required": ["engagement_id"],
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
        }
    ]
    for spec in fde_mcp_host.BUILTIN_TOOL_CATALOG:
        props: dict[str, Any] = {
            "engagement_id": {"type": "string", "description": "目标项目 ID"},
            "workspace_dir": {"type": "string", "description": "允许工作区内的只读路径（默认 .）"},
        }
        req_fields = ["engagement_id"]
        for k, desc in (spec.get("input_schema") or {}).items():
            props[str(k)] = {"description": str(desc)}
        tools.append(
            {
                "name": str(spec["tool_id"]),
                "description": f"{spec['title']}（{spec['description']}）",
                "inputSchema": {
                    "type": "object",
                    "properties": props,
                    "required": req_fields,
                    "additionalProperties": True,
                },
                "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
            }
        )
    return tools


def _resolve_mcp_workspace_root(data_dir: Path, engagement_id: str, raw_ws: str) -> Path:
    """按项目允许工作区白名单严格囚禁 MCP 调用的 workspace_dir。"""
    candidate_raw = str(raw_ws or ".").strip() or "."
    allowed_roots: list[Path] = []
    try:
        eng_dir = fde_store.engagement_dir(data_dir, engagement_id).resolve()
        allowed_roots.append(eng_dir)
    except ValueError as exc:
        raise fde_mcp_host.McpReadonlyError("invalid", str(exc)) from None

    env_ws = str(os.environ.get("BANDI_ALLOWED_WORKSPACES", "") or "").strip()
    if env_ws:
        for item in env_ws.split(os.pathsep):
            clean = item.strip()
            if clean:
                p = Path(clean).expanduser().resolve()
                if p.is_dir():
                    allowed_roots.append(p)

    try:
        mount = fde_plugin_mount.load_active_mount(data_dir, engagement_id)
    except fde_plugin_mount.PluginMountError:
        mount = None
    if isinstance(mount, Mapping):
        snap = mount.get("snapshot") if isinstance(mount.get("snapshot"), Mapping) else {}
        for item in snap.get("allowed_workspaces") or []:
            if isinstance(item, str) and item.strip():
                p = Path(item.strip()).expanduser().resolve()
                if p.is_dir():
                    allowed_roots.append(p)

    if candidate_raw == ".":
        return allowed_roots[-1] if len(allowed_roots) > 1 else allowed_roots[0]

    target = Path(candidate_raw).expanduser().resolve()
    if not target.is_dir():
        raise fde_mcp_host.McpReadonlyError("unsafe_workspace", "workspace_dir 不是存在的目录")
    if not any(target == root or target.is_relative_to(root) for root in allowed_roots):
        raise fde_mcp_host.McpReadonlyError("unsafe_workspace", "workspace_dir 超出项目允许只读工作区白名单")
    return target


def _run_engagement_health_summary(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
    try:
        detail = fde_api.engagement_detail(data_dir, eid)
    except KeyError:
        raise fde_mcp_host.McpReadonlyError("not_found", f"Engagement 不存在：{eid}") from None
    eng = detail.get("engagement") or {}
    tier = fde_tier.get_governance_tier(data_dir, eid)
    dg = detail.get("delivery_gates") or {}
    readiness = detail.get("readiness") or {}
    return {
        "engagement_id": eid,
        "stage": str(eng.get("stage") or ""),
        "data_level": str(eng.get("data_level") or "L3"),
        "governance_tier": str(tier.get("mode") or "enterprise_strict"),
        "release_ready": bool(dg.get("release_ready")),
        "operate_ready": bool(dg.get("operate_ready")),
        "release_blockers": list(dg.get("release_blockers") or []),
        "ac_total": len(detail.get("acceptance") or []),
        "ac_covered": sum(1 for item in (detail.get("acceptance") or []) if item.get("covered")),
        "evidence_count": len(detail.get("evidence") or []),
        "client_readiness": {
            "published": bool(readiness.get("published")),
            "ac_ready": bool(readiness.get("ac_ready")),
            "go_live_state": str(readiness.get("go_live_state") or ""),
            "ready": bool(readiness.get("ready")),
        },
    }


def handle_mcp_jsonrpc(
    data_dir: Path,
    payload: Any,
    *,
    actor: ActorContext,
    session_registry: McpSessionRegistry,
    session_id: str = "",
) -> tuple[int, dict[str, Any] | None, dict[str, str]]:
    """处理单条 MCP Streamable HTTP JSON-RPC 2.0 消息，返回 `(http_status, json_body_or_None, extra_headers)`。"""
    if not isinstance(payload, Mapping) or payload.get("jsonrpc") != "2.0":
        return 400, _jsonrpc_error(None, -32600, "Invalid JSON-RPC 2.0 request"), {}

    method = str(payload.get("method") or "").strip()
    req_id = payload.get("id")
    params = payload.get("params") if isinstance(payload.get("params"), Mapping) else {}
    if not method:
        return 400, _jsonrpc_error(req_id, -32600, "Missing JSON-RPC method"), {}

    if method == "initialize":
        new_sid = session_registry.create(actor)
        result = {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": MCP_SERVER_NAME, "version": MCP_SERVER_VERSION},
            "instructions": (
                "Bandi FDE Core 只读受控 MCP Server：所有工具严格遵循只读与 L2/L3 密级闸门，"
                "绝不执行写操作或绕过 PEP。"
            ),
        }
        return 200, _jsonrpc_ok(req_id, result), {MCP_SESSION_HEADER: new_sid}

    if method == "notifications/initialized":
        if session_id:
            ok, reason = session_registry.validate(session_id, actor)
            if not ok:
                return 403, _jsonrpc_error(req_id, -32001, f"MCP 会话校验失败：{reason}"), {}
        return 202, None, {}

    if session_id:
        ok, reason = session_registry.validate(session_id, actor)
        if not ok:
            status_code = 404 if reason == "session_not_found" else 403
            return status_code, _jsonrpc_error(req_id, -32001, f"MCP 会话无效：{reason}"), {}

    if method == "ping":
        return 200, _jsonrpc_ok(req_id, {}), {}

    if method == "tools/list":
        return 200, _jsonrpc_ok(req_id, {"tools": build_mcp_tool_definitions()}), {}

    if method == "tools/call":
        tool_name = str(params.get("name") or "").strip()
        raw_args = params.get("arguments")
        if not tool_name:
            return 200, _jsonrpc_error(req_id, -32602, "tools/call 缺少 params.name"), {}
        if not isinstance(raw_args, Mapping):
            return 200, _jsonrpc_error(req_id, -32602, "tools/call params.arguments 必须是对象"), {}

        known_names = {t["name"] for t in build_mcp_tool_definitions()}
        if tool_name not in known_names:
            otel_genai_metrics.METRICS.record_mcp_tool(
                tool_name=tool_name, status="blocked", duration_s=0.0, transport="mcp_streamable_http"
            )
            record_mcp_invocation(
                Path(data_dir),
                actor=actor,
                session_id=session_id,
                engagement_id=str(raw_args.get("engagement_id") or ""),
                tool_name="unknown_tool",
                status="blocked",
                duration_ms=0,
                error_code="unknown_tool",
            )
            return 200, _jsonrpc_error(req_id, -32601, f"未知或禁止调用的 MCP 工具：{tool_name}"), {}

        eid = str(raw_args.get("engagement_id") or "").strip()
        if not eid:
            return 200, _jsonrpc_error(req_id, -32602, "arguments 缺少 engagement_id"), {}
        if actor.engagement_scopes and not actor.allows_engagement(eid):
            otel_genai_metrics.METRICS.record_mcp_tool(
                tool_name=tool_name, status="blocked", duration_s=0.0, transport="mcp_streamable_http"
            )
            record_mcp_invocation(
                Path(data_dir),
                actor=actor,
                session_id=session_id,
                engagement_id=eid,
                tool_name=tool_name,
                status="blocked",
                duration_ms=0,
                error_code="engagement_scope_forbidden",
            )
            return 403, _jsonrpc_error(req_id, -32003, "操作员无权访问该 engagement_id"), {}

        started = time.monotonic()
        try:
            if tool_name == "bandi_engagement_health_summary":
                structured = _run_engagement_health_summary(Path(data_dir), eid)
            else:
                ws_root = _resolve_mcp_workspace_root(
                    Path(data_dir), eid, str(raw_args.get("workspace_dir") or ".")
                )
                tool_args = {
                    k: v for k, v in raw_args.items() if k not in ("engagement_id", "workspace_dir")
                }
                structured = fde_mcp_host.run_readonly_tool(
                    Path(data_dir),
                    eid,
                    tool_name,
                    tool_args,
                    workspace_root=ws_root,
                    actor=actor.email or actor.operator_id,
                    record_metric=False,
                )
            elapsed = time.monotonic() - started
            otel_genai_metrics.METRICS.record_mcp_tool(
                tool_name=tool_name, status="ok", duration_s=elapsed, transport="mcp_streamable_http"
            )
            record_mcp_invocation(
                Path(data_dir),
                actor=actor,
                session_id=session_id,
                engagement_id=eid,
                tool_name=tool_name,
                status="ok",
                duration_ms=int(elapsed * 1000),
            )
            text_out = json.dumps(structured, ensure_ascii=False, indent=2)
            return (
                200,
                _jsonrpc_ok(
                    req_id,
                    {
                        "content": [{"type": "text", "text": text_out}],
                        "structuredContent": structured,
                        "isError": False,
                    },
                ),
                {},
            )
        except fde_mcp_host.McpReadonlyError as exc:
            elapsed = time.monotonic() - started
            st = "blocked" if exc.code in (
                "policy_clamped",
                "unsafe_workspace",
                "unsafe_path",
                "sensitive_path_blocked",
                "readonly_sql_violation",
                "data_level_blocked",
                "forbidden_import",
                "fuel_exhausted",
            ) else "error"
            otel_genai_metrics.METRICS.record_mcp_tool(
                tool_name=tool_name, status=st, duration_s=elapsed, transport="mcp_streamable_http"
            )
            record_mcp_invocation(
                Path(data_dir),
                actor=actor,
                session_id=session_id,
                engagement_id=eid,
                tool_name=tool_name,
                status=st,
                duration_ms=int(elapsed * 1000),
                error_code=exc.code,
            )
            return (
                200,
                _jsonrpc_ok(
                    req_id,
                    {
                        "content": [{"type": "text", "text": json.dumps({"code": exc.code, "message": str(exc)}, ensure_ascii=False)}],
                        "structuredContent": {"error": {"code": exc.code, "message": str(exc)}},
                        "isError": True,
                    },
                ),
                {},
            )

    return 200, _jsonrpc_error(req_id, -32601, f"Unsupported MCP method: {method}"), {}


__all__ = [
    "MCP_ALLOWED_ORIGINS_ENV",
    "MCP_PROTOCOL_VERSION",
    "MCP_RESOURCE_URL_ENV",
    "MCP_SERVER_NAME",
    "MCP_SERVER_VERSION",
    "MCP_SESSION_HEADER",
    "McpSessionRegistry",
    "build_mcp_tool_definitions",
    "build_oauth_protected_resource_metadata",
    "handle_mcp_jsonrpc",
    "is_origin_allowed",
    "list_mcp_invocations",
    "record_mcp_invocation",
]
