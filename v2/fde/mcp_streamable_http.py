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

import base64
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
from . import rate_limit as fde_rate_limit
from . import security_primitives as fde_sec
from . import siem_sink as fde_siem
from . import store as fde_store
from .team_auth import ActorContext

MCP_PROTOCOL_VERSION = "2025-03-26"
MCP_SUPPORTED_PROTOCOL_VERSIONS: tuple[str, ...] = ("2025-03-26", "2026-07-28")
MCP_SERVER_NAME = "bandi-fde-core"
MCP_SERVER_VERSION = "3.5.0"
MCP_SESSION_HEADER = "Mcp-Session-Id"
MCP_METHOD_HEADER = "Mcp-Method"
MCP_NAME_HEADER = "Mcp-Name"
MCP_MODE_HEADER = "X-Bandi-Mcp-Mode"
MCP_ALLOWED_ORIGINS_ENV = "BANDI_MCP_ALLOWED_ORIGINS"
MCP_RESOURCE_URL_ENV = "BANDI_MCP_RESOURCE_URL"
MCP_ALLOW_CONSOLE_AUD_ENV = "BANDI_MCP_ALLOW_CONSOLE_AUD"
MCP_SESSION_TTL_SECONDS = 4 * 3600
_MAX_SESSIONS = 512
_MAX_SESSIONS_PER_OPERATOR = 32
_INVOCATION_LOG_LOCK = threading.Lock()
_PROPOSAL_RATE_LIMITER = fde_rate_limit.SlidingWindowRateLimiter()
_PROPOSAL_RATE_LIMIT_PER_MIN = 20
_PROPOSAL_ALLOWED_ACTIONS: frozenset[str] = frozenset(
    {"request_go_live_review", "request_evidence_review", "request_change_proposal"}
)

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
        "scopes_supported": ["bandi:mcp:read", "bandi:mcp:propose"],
        "resource_name": "Bandi FDE Core Read-Only & PEP-Gated MCP",
        "resource_documentation": f"{trusted_origin}/api/fde/openapi.json",
        "bandi_readonly_only": True,
        "stateless_core": True,
        "elicitation_supported": True,
        "mcp_protocol_version": MCP_PROTOCOL_VERSION,
        "supported_protocol_versions": list(MCP_SUPPORTED_PROTOCOL_VERSIONS),
    }


def verify_mcp_bearer_audience(
    headers: Mapping[str, str],
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[bool, str]:
    """RFC 8707 受众（aud）强校验：仅当配置 BANDI_MCP_RESOURCE_URL 且传入 JWT Bearer 时生效。"""
    environ = os.environ if env is None else env
    expected_resource = str(environ.get(MCP_RESOURCE_URL_ENV, "") or "").strip().rstrip("/")
    if not expected_resource:
        return True, "not_configured"
    auth_raw = ""
    for k, v in headers.items():
        if str(k).lower() == "authorization":
            auth_raw = str(v or "").strip()
            break
    if not auth_raw.lower().startswith("bearer "):
        return True, "non_bearer"
    token = auth_raw[7:].strip()
    parts = token.split(".")
    if len(parts) != 3:
        return True, "opaque_token"
    try:
        padded = parts[1] + ("=" * (-len(parts[1]) % 4))
        claims = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return False, "invalid_jwt_claims"
    if not isinstance(claims, Mapping):
        return False, "invalid_jwt_claims"
    raw_aud = claims.get("aud")
    aud_values: list[str] = []
    if isinstance(raw_aud, str) and raw_aud.strip():
        aud_values.append(raw_aud.strip().rstrip("/"))
    elif isinstance(raw_aud, list):
        for item in raw_aud:
            if isinstance(item, str) and item.strip():
                aud_values.append(item.strip().rstrip("/"))
    accepted = {expected_resource}
    allow_console = str(environ.get(MCP_ALLOW_CONSOLE_AUD_ENV, "") or "").strip().lower() in ("1", "true", "yes", "on")
    if allow_console:
        sso_aud = str(environ.get("BANDI_SSO_AUDIENCE", "") or "").strip().rstrip("/")
        if sso_aud:
            accepted.add(sso_aud)
    if any(val in accepted for val in aud_values):
        return True, "ok"
    return False, "audience_mismatch"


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


def _mcp_proposals_dir(data_dir: Path, engagement_id: str) -> Path:
    return fde_store.engagement_dir(Path(data_dir), engagement_id) / "mcp-proposals"


def record_mcp_proposal(
    data_dir: Path,
    *,
    actor: ActorContext,
    engagement_id: str,
    action_type: str,
    summary: str,
    session_id: str = "",
) -> dict[str, Any]:
    """记录受 R3/PEP 门控的 MCP 人类审批提案（绝不直接修改交付状态，返回 Elicitation 回执）。"""
    eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
    if not fde_store.engagement_exists(Path(data_dir), eid):
        raise fde_mcp_host.McpReadonlyError("not_found", f"Engagement 不存在：{eid}")
    act = str(action_type or "").strip()
    if act not in _PROPOSAL_ALLOWED_ACTIONS:
        raise fde_mcp_host.McpReadonlyError(
            "invalid",
            f"不支持的提案类型：{act}（允许：{', '.join(sorted(_PROPOSAL_ALLOWED_ACTIONS))}）",
        )
    clean_summary = fde_sec.scrub_text_pii_and_secrets(str(summary or "").strip(), max_len=240)
    if not clean_summary:
        raise fde_mcp_host.McpReadonlyError("invalid", "summary 不能为空")

    proposal_id = f"prop_{secrets.token_hex(8)}"
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    ticket = {
        "proposal_id": proposal_id,
        "engagement_id": eid,
        "action_type": act,
        "summary": clean_summary,
        "status": "pending_human_approval",
        "mutated_delivery_state": False,
        "requested_by": str(actor.email or actor.operator_id or "mcp_actor"),
        "operator_id": str(actor.operator_id or ""),
        "role": str(actor.role or ""),
        "session_prefix": str(session_id or "")[:12],
        "created_at": now_iso,
        "review_route": f"/#/{eid}/overview",
    }

    from . import repository as fde_repo

    repo = fde_repo.active_ha_repository(Path(data_dir))
    if repo is not None:
        repo.put_document("mcp_proposal", proposal_id, eid, ticket, expected_version=0)
    else:
        pdir = _mcp_proposals_dir(Path(data_dir), eid)
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / f"{proposal_id}.json").write_text(
            json.dumps(ticket, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
    try:
        fde_siem.emit_siem_event(
            {
                "action": "mcp.proposal.created",
                "engagement_id": eid,
                "proposal_id": proposal_id,
                "action_type": act,
                "operator_id": str(actor.operator_id or ""),
            }
        )
    except Exception:  # noqa: BLE001
        pass

    return {
        "status": "input_required",
        "requires_human_approval": True,
        "mutated_delivery_state": False,
        "proposal_id": proposal_id,
        "engagement_id": eid,
        "action_type": act,
        "summary": clean_summary,
        "created_at": now_iso,
        "review_route": ticket["review_route"],
        "elicitation": {
            "mode": "form",
            "message": (
                "该动作涉及交付门禁/验收决策，受 R3/PEP 规则约束禁止 MCP 直接写入；"
                "已登记待审提案，请授权人员在班底工作台或客户门户确认审批。"
            ),
            "requestedSchema": {
                "type": "object",
                "properties": {
                    "decision": {"type": "string", "enum": ["approve", "reject"]},
                    "reviewer_note": {"type": "string", "maxLength": 240},
                },
                "required": ["decision"],
            },
        },
    }


def list_mcp_proposals(
    data_dir: Path,
    *,
    engagement_id: str = "",
    allowed_engagements: set[str] | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """只读查询最近受 PEP 门控登记的 MCP 待审提案（最新在前，受项目 Scope 过滤）。"""
    cap = max(1, min(200, int(limit)))
    rows: list[dict[str, Any]] = []
    try:
        from . import repository as fde_repo

        repo = fde_repo.active_ha_repository(Path(data_dir))
        if repo is not None:
            docs = repo.list_documents("mcp_proposal", engagement_id=engagement_id or "")
            rows = [dict(doc) for _dk, doc in docs if isinstance(doc, dict)]
        else:
            eng_root = Path(data_dir) / "fde" / "engagements"
            if eng_root.is_dir():
                for p_file in eng_root.glob("*/mcp-proposals/prop_*.json"):
                    try:
                        parsed = json.loads(p_file.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    if isinstance(parsed, dict):
                        rows.append(parsed)
    except Exception:  # noqa: BLE001
        return []
    rows.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    out: list[dict[str, Any]] = []
    for item in rows:
        item_eid = str(item.get("engagement_id") or "")
        if engagement_id and item_eid != engagement_id:
            continue
        if allowed_engagements is not None and item_eid not in allowed_engagements:
            continue
        out.append(item)
        if len(out) >= cap:
            break
    return out


def decide_mcp_proposal(
    data_dir: Path,
    proposal_id: str,
    *,
    actor: ActorContext,
    decision: str,
    note: str = "",
    engagement_id: str = "",
) -> dict[str, Any]:
    """受四眼原则与 CAS 保护的人工审批 MCP 提案闭环（绝不绕过 PEP 直接改写交付状态）。"""
    clean_pid = str(proposal_id or "").strip()
    if not clean_pid or not clean_pid.startswith("prop_") or len(clean_pid) > 64 or any(c in clean_pid for c in "/\\.."):
        raise fde_mcp_host.McpReadonlyError("invalid", f"proposal_id 非法：{clean_pid}")
    clean_dec = str(decision or "").strip().lower()
    if clean_dec not in ("approved", "rejected"):
        raise fde_mcp_host.McpReadonlyError("invalid", "decision 必须是 approved 或 rejected")
    if not actor.can_emergency_lead:
        raise fde_mcp_host.McpReadonlyError("forbidden", "仅 fde_lead / tenant_admin 可审批 MCP 提案")

    clean_note = fde_sec.scrub_text_pii_and_secrets(str(note or "").strip(), max_len=240)
    if not clean_note:
        raise fde_mcp_host.McpReadonlyError("invalid", "审批意见 note 不能为空")
    actor_email = str(actor.email or actor.operator_id or "fde@local").strip()

    from . import events as fde_events
    from . import pg_repository as fde_pg_repo
    from . import repository as fde_repo
    from .fs_lock import atomic_write_json, process_file_lock

    root = Path(data_dir)
    repo = fde_repo.active_ha_repository(root)
    decided_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    if repo is not None:
        try:
            doc, ver = repo.get_document_with_version("mcp_proposal", clean_pid)
            if not isinstance(doc, dict):
                raise fde_mcp_host.McpReadonlyError("not_found", f"MCP 提案不存在：{clean_pid}")
            eid = str(doc.get("engagement_id") or "")
            if engagement_id and eid != engagement_id:
                raise fde_mcp_host.McpReadonlyError("not_found", f"项目 {engagement_id} 下不存在提案 {clean_pid}")
            if actor.engagement_scopes and not actor.allows_engagement(eid):
                raise fde_mcp_host.McpReadonlyError("engagement_scope_forbidden", "无权审批该项目的 MCP 提案")

            def _build_atomic(
                existing_events: list[dict[str, Any]],
                existing_doc: dict[str, Any] | None,
                _existing_ver: int,
                _ns_docs: list[dict[str, Any]],
            ) -> tuple[dict[str, Any], dict[str, Any]]:
                if not isinstance(existing_doc, dict):
                    raise fde_mcp_host.McpReadonlyError("not_found", f"MCP 提案不存在：{clean_pid}")
                if str(existing_doc.get("status") or "") != "pending_human_approval":
                    raise fde_mcp_host.McpReadonlyError("already_decided", f"提案 {clean_pid} 已裁决，禁止重复审批")
                req_by = str(existing_doc.get("requested_by") or "")
                req_op = str(existing_doc.get("operator_id") or "")
                if fde_sec.same_actor_identity(req_by, actor_email) or (
                    req_op and actor.operator_id and fde_sec.same_actor_identity(req_op, actor.operator_id)
                ):
                    raise fde_mcp_host.McpReadonlyError("sod_violation", "四眼原则：提案发起人不得审批自己提交的 MCP 提案")
                ev = fde_events.build_validated_event_record(
                    existing_events,
                    eid,
                    "signoff.recorded",
                    {
                        "scope": "deliverable",
                        "target": f"mcp-proposal:{clean_pid}",
                        "decision": clean_dec,
                        "actor_email": actor_email,
                        "signature_meaning": "approval" if clean_dec == "approved" else "rejection",
                        "comment": f"[{existing_doc.get('action_type', '')}] {clean_note}"[:480],
                    },
                    actor=actor_email,
                )
                next_doc = {
                    **existing_doc,
                    "status": clean_dec,
                    "decided_by": actor_email,
                    "decided_operator_id": str(actor.operator_id or ""),
                    "decided_role": str(actor.role or ""),
                    "decision_note": clean_note,
                    "decided_at": decided_at,
                    "decision_event_id": str(ev.get("event_id") or ""),
                    "mutated_delivery_state": False,
                }
                return ev, next_doc

            _ev, updated = repo.append_validated_event_with_document(
                eid,
                "mcp_proposal",
                clean_pid,
                _build_atomic,
                expected_version=ver,
            )
        except fde_mcp_host.McpReadonlyError:
            raise
        except fde_pg_repo.HaStorageError as exc:
            if exc.code == "version_conflict":
                raise fde_mcp_host.McpReadonlyError("already_decided", "并发审批冲突：提案已被其他审批人处理") from None
            raise fde_mcp_host.McpReadonlyError("corrupt", f"提案原子落库失败：{exc}") from exc
        except (fde_events.EventError, fde_events.EventLogError, ValueError) as exc:
            raise fde_mcp_host.McpReadonlyError("corrupt", f"签认事件校验或写入失败：{exc}") from exc
    else:
        lock_path = root / "fde" / ".fde.lock"
        with process_file_lock(lock_path):
            try:
                target_file: Path | None = None
                if engagement_id:
                    cand_eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
                    cand = _mcp_proposals_dir(root, cand_eid) / f"{clean_pid}.json"
                    if cand.is_file():
                        target_file = cand
                else:
                    eng_root = root / "fde" / "engagements"
                    if eng_root.is_dir():
                        for cand in sorted(eng_root.glob(f"*/mcp-proposals/{clean_pid}.json")):
                            if cand.is_file():
                                target_file = cand
                                break
                if target_file is None:
                    raise fde_mcp_host.McpReadonlyError("not_found", f"MCP 提案不存在：{clean_pid}")
                try:
                    doc = json.loads(target_file.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    raise fde_mcp_host.McpReadonlyError("corrupt", f"提案文件损坏：{clean_pid}") from exc
                if not isinstance(doc, dict):
                    raise fde_mcp_host.McpReadonlyError("corrupt", f"提案格式非法：{clean_pid}")
                eid = str(doc.get("engagement_id") or "")
                if actor.engagement_scopes and not actor.allows_engagement(eid):
                    raise fde_mcp_host.McpReadonlyError("engagement_scope_forbidden", "无权审批该项目的 MCP 提案")
                if str(doc.get("status") or "") != "pending_human_approval":
                    raise fde_mcp_host.McpReadonlyError("already_decided", f"提案 {clean_pid} 已裁决，禁止重复审批")
                req_by = str(doc.get("requested_by") or "")
                req_op = str(doc.get("operator_id") or "")
                if fde_sec.same_actor_identity(req_by, actor_email) or (
                    req_op and actor.operator_id and fde_sec.same_actor_identity(req_op, actor.operator_id)
                ):
                    raise fde_mcp_host.McpReadonlyError("sod_violation", "四眼原则：提案发起人不得审批自己提交的 MCP 提案")
                ev = fde_events.append_event(
                    root,
                    eid,
                    "signoff.recorded",
                    {
                        "scope": "deliverable",
                        "target": f"mcp-proposal:{clean_pid}",
                        "decision": clean_dec,
                        "actor_email": actor_email,
                        "signature_meaning": "approval" if clean_dec == "approved" else "rejection",
                        "comment": f"[{doc.get('action_type', '')}] {clean_note}"[:480],
                    },
                    actor=actor_email,
                )
                updated = {
                    **doc,
                    "status": clean_dec,
                    "decided_by": actor_email,
                    "decided_operator_id": str(actor.operator_id or ""),
                    "decided_role": str(actor.role or ""),
                    "decision_note": clean_note,
                    "decided_at": decided_at,
                    "decision_event_id": str(ev.get("event_id") or ""),
                    "mutated_delivery_state": False,
                }
                atomic_write_json(target_file, updated, ensure_ascii=False, indent=2)
            except fde_mcp_host.McpReadonlyError:
                raise
            except (fde_events.EventError, fde_events.EventLogError, ValueError, OSError) as exc:
                raise fde_mcp_host.McpReadonlyError("corrupt", f"提案审批落盘失败：{exc}") from exc

    try:
        fde_siem.emit_siem_event(
            {
                "action": "mcp.proposal.decided",
                "engagement_id": eid,
                "proposal_id": clean_pid,
                "decision": clean_dec,
                "operator_id": str(actor.operator_id or ""),
                "event_id": str(updated.get("decision_event_id") or ""),
            }
        )
    except Exception:  # noqa: BLE001
        pass
    return updated


_WORKER_TO_A2A_STATE: dict[str, str] = {
    "queued": "submitted",
    "running": "working",
    "awaiting_review": "input-required",
    "completed": "completed",
    "approved": "completed",
    "failed": "failed",
    "rejected": "rejected",
    "cancelled": "canceled",
    "interrupted": "canceled",
}


def build_a2a_agent_card(origin: str) -> dict[str, Any]:
    """生成只读标准 A2A `/.well-known/agent-card.json`（零客户名/零项目 ID/零宿主机路径）。"""
    base = str(origin or "").rstrip("/")
    res_url = str(os.environ.get(MCP_RESOURCE_URL_ENV, "") or "").strip() or (f"{base}/mcp" if base else "/mcp")
    return {
        "schemaVersion": "a2a-agent-card/1.0",
        "protocolVersion": "0.3.0",
        "name": "Bandi FDE Core Delivery OS",
        "description": (
            "受监管私有化 FDE 交付操作系统：提供零越权只读诊断工具（MCP 2026）、"
            "受 PEP 门控的 Elicitation 人工审批提案与不可篡改交付事件链观测。"
        ),
        "url": f"{base}/api/fde" if base else "/api/fde",
        "version": "3.5.0",
        "capabilities": {
            "streaming": True,
            "pushNotifications": False,
            "stateTransitionHistory": True,
            "readOnlyTaskProjection": True,
        },
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json"],
        "securitySchemes": {
            "oauth2_bearer": {
                "type": "oauth2",
                "resourceMetadataUrl": f"{base}/.well-known/oauth-protected-resource" if base else "/.well-known/oauth-protected-resource",
                "resource": res_url,
            },
            "console_token": {
                "type": "apiKey",
                "in": "header",
                "name": "X-Console-Token",
            },
        },
        "mcp": {
            "endpoint": res_url,
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "statelessCore": True,
            "elicitationSupported": True,
        },
        "skills": [
            {
                "id": "fde_health_and_readiness",
                "name": "FDE 交付态势与门禁只读观测",
                "description": "只读查询项目门禁状态、阻塞项、AC 覆盖与客户签收就绪度。",
                "tags": ["readonly", "governance", "fde"],
            },
            {
                "id": "active_harness_next_action",
                "name": "主动式交付状态驱动下一步查询",
                "description": "只读派生当前 10 阶段交付进度、下一步可执行 bandi 命令、产物契约与环境真伪缺口。",
                "tags": ["readonly", "harness", "fidelity"],
            },
            {
                "id": "edge_pii_and_sandbox_inspect",
                "name": "离线 PII/CSV/SQLite/Git/WASM 隔离预检",
                "description": "在严格路径囚禁与策略钳制下运行只读边缘检查与确定性 WASM 沙箱。",
                "tags": ["readonly", "airgap", "rust-edge", "wasm"],
            },
            {
                "id": "pep_delivery_action_proposal",
                "name": "PEP 门控交付动作提案（需人类四眼审批）",
                "description": "提交上线复核、证据复核或变更提案，绝不直接改写交付态。",
                "tags": ["pep", "elicitation", "four-eyes"],
            },
        ],
        "honestBoundaries": {
            "mutatesCoreDeliveryState": False,
            "regulatoryCertification": False,
            "secondStateMachine": False,
        },
    }


def project_worker_job_to_a2a_task(
    data_dir: Path,
    engagement_id: str,
    run_id: str,
) -> dict[str, Any]:
    """将既有 WorkerRuntime 作业纯只读投影为 A2A / MCP Task 标准视图（严守 R1 不造第二状态机）。"""
    from . import repository as fde_repo
    from . import worker_runtime as fde_wr

    try:
        eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
        job_path = fde_wr._job_file(Path(data_dir), eid, run_id)
    except (ValueError, fde_wr.WorkerRuntimeError) as exc:
        raise fde_mcp_host.McpReadonlyError("invalid", str(exc)) from exc

    ha_repo = fde_repo.active_ha_repository(Path(data_dir))
    job_doc: dict[str, Any] | None = None
    if ha_repo is not None:
        raw = ha_repo.get_document("worker_job", f"{eid}:{run_id}")
        if isinstance(raw, dict):
            job_doc = raw
    elif job_path.is_file():
        try:
            raw = json.loads(job_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                job_doc = raw
        except (OSError, ValueError) as exc:
            raise fde_mcp_host.McpReadonlyError("corrupt", f"作业记录损坏：{run_id}") from exc

    if job_doc is None:
        raise fde_mcp_host.McpReadonlyError("not_found", f"未找到作业：{eid}/{run_id}")

    raw_status = str(job_doc.get("status") or "queued").strip().lower()
    a2a_state = _WORKER_TO_A2A_STATE.get(raw_status, "working")
    return {
        "schemaVersion": "bandi-a2a-task-projection/1.0",
        "id": f"{eid}:{run_id}",
        "contextId": eid,
        "runId": str(job_doc.get("run_id") or run_id),
        "acId": str(job_doc.get("ac_id") or ""),
        "status": {
            "state": a2a_state,
            "sourceWorkerStatus": raw_status,
            "timestamp": str(job_doc.get("updated_at") or job_doc.get("created_at") or ""),
            "requiresHumanReview": raw_status == "awaiting_review",
        },
        "artifacts": [
            {
                "name": "execution_record",
                "sha256": str(job_doc.get("execution_sha256") or ""),
                "aiReviewVerdict": str(job_doc.get("ai_review_verdict") or ""),
            }
        ]
        if job_doc.get("execution_sha256")
        else [],
        "readOnlyProjection": True,
    }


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
        },
        {
            "name": "bandi_next_action",
            "description": (
                "主动式 Bandi Harness 纯只读状态机查询：返回当前项目 10 阶段交付位置、"
                "阻塞项、下一步必做动作、所需产物契约、缺失的环境真伪维度与可执行 bandi CLI 命令。"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "engagement_id": {"type": "string", "description": "目标项目 ID"},
                    "workspace": {"type": "string", "description": "可选目标工作区路径（用于生成可执行命令提示）"},
                },
                "required": ["engagement_id"],
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
        },
        {
            "name": "bandi_propose_delivery_action",
            "description": (
                "受 R3/PEP 门控的非写入提案工具：针对交付上线复核、证据复核或变更建议提交待审提案，"
                "绝不直接修改交付状态，强制返回 MCP 2026 Elicitation（input_required）人审表单。"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "engagement_id": {"type": "string", "description": "目标项目 ID"},
                    "action_type": {
                        "type": "string",
                        "enum": sorted(_PROPOSAL_ALLOWED_ACTIONS),
                        "description": "提案类型",
                    },
                    "summary": {"type": "string", "maxLength": 240, "description": "脱敏简述提案缘由"},
                },
                "required": ["engagement_id", "action_type", "summary"],
                "additionalProperties": False,
            },
            "annotations": {
                "readOnlyHint": False,
                "destructiveHint": False,
                "openWorldHint": False,
                "requiresHumanApproval": True,
                "elicitationMode": "form",
            },
        },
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
    header_method: str = "",
    header_name: str = "",
) -> tuple[int, dict[str, Any] | None, dict[str, str]]:
    """处理单条 MCP Streamable HTTP JSON-RPC 2.0 消息（兼容会话模式与 2026 无状态核心）。"""
    if not isinstance(payload, Mapping) or payload.get("jsonrpc") != "2.0":
        return 400, _jsonrpc_error(None, -32600, "Invalid JSON-RPC 2.0 request"), {}

    method = str(payload.get("method") or "").strip()
    req_id = payload.get("id")
    params = payload.get("params") if isinstance(payload.get("params"), Mapping) else {}
    if not method:
        return 400, _jsonrpc_error(req_id, -32600, "Missing JSON-RPC method"), {}

    # 防网关路由头走私：若客户端显式声明了 Mcp-Method / Mcp-Name，必须与 JSON-RPC 载荷严格一致
    clean_hdr_method = str(header_method or "").strip()
    if clean_hdr_method and clean_hdr_method != method:
        return 400, _jsonrpc_error(req_id, -32600, "Mcp-Method 请求头与 JSON-RPC method 不一致"), {}
    clean_hdr_name = str(header_name or "").strip()
    if clean_hdr_name:
        if method != "tools/call":
            return 400, _jsonrpc_error(req_id, -32600, "非 tools/call 请求禁止携带 Mcp-Name 请求头"), {}
        body_tool_name = str(params.get("name") or "").strip()
        if clean_hdr_name != body_tool_name:
            return 400, _jsonrpc_error(req_id, -32600, "Mcp-Name 请求头与 tools/call params.name 不一致"), {}

    mode_lbl = "session" if session_id else "stateless"
    base_hdrs = {MCP_METHOD_HEADER: method, MCP_MODE_HEADER: mode_lbl}

    if method == "initialize":
        new_sid = session_registry.create(actor)
        result = {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "supportedProtocolVersions": list(MCP_SUPPORTED_PROTOCOL_VERSIONS),
            "capabilities": {
                "tools": {"listChanged": False},
                "elicitation": {"modes": ["form"]},
                "tasks": {"readOnlyProjection": True},
                "statelessCore": True,
            },
            "serverInfo": {"name": MCP_SERVER_NAME, "version": MCP_SERVER_VERSION},
            "instructions": (
                "Bandi FDE Core 受控 MCP Server（支持 2026 无状态直调与会话双模）："
                "所有工具严格遵循只读与 L2/L3 密级闸门，提案动作强制走 Elicitation 人工审批，绝不绕过 PEP。"
            ),
        }
        return 200, _jsonrpc_ok(req_id, result), {**base_hdrs, MCP_SESSION_HEADER: new_sid, MCP_MODE_HEADER: "session"}

    if method == "notifications/initialized":
        if session_id:
            ok, reason = session_registry.validate(session_id, actor)
            if not ok:
                return 403, _jsonrpc_error(req_id, -32001, f"MCP 会话校验失败：{reason}"), base_hdrs
        return 202, None, base_hdrs

    if session_id:
        ok, reason = session_registry.validate(session_id, actor)
        if not ok:
            status_code = 404 if reason == "session_not_found" else 403
            return status_code, _jsonrpc_error(req_id, -32001, f"MCP 会话无效：{reason}"), base_hdrs

    if method == "ping":
        return 200, _jsonrpc_ok(req_id, {}), base_hdrs

    if method == "tools/list":
        return 200, _jsonrpc_ok(req_id, {"tools": build_mcp_tool_definitions()}), base_hdrs

    if method == "tasks/get":
        eid = str(params.get("engagement_id") or "").strip()
        rid = str(params.get("run_id") or "").strip()
        if not eid or not rid:
            return 200, _jsonrpc_error(req_id, -32602, "tasks/get 缺少 engagement_id 或 run_id"), base_hdrs
        if actor.engagement_scopes and not actor.allows_engagement(eid):
            return 403, _jsonrpc_error(req_id, -32003, "操作员无权查看该 engagement_id 作业"), base_hdrs
        try:
            task_view = project_worker_job_to_a2a_task(Path(data_dir), eid, rid)
        except fde_mcp_host.McpReadonlyError as exc:
            code_num = -32004 if exc.code == "not_found" else -32602
            return 200, _jsonrpc_error(req_id, code_num, str(exc), {"code": exc.code}), base_hdrs
        return 200, _jsonrpc_ok(req_id, {"task": task_view}), base_hdrs

    if method == "tools/call":
        tool_name = str(params.get("name") or "").strip()
        raw_args = params.get("arguments")
        if not tool_name:
            return 200, _jsonrpc_error(req_id, -32602, "tools/call 缺少 params.name"), base_hdrs
        call_hdrs = {**base_hdrs, MCP_NAME_HEADER: tool_name}
        if not isinstance(raw_args, Mapping):
            return 200, _jsonrpc_error(req_id, -32602, "tools/call params.arguments 必须是对象"), call_hdrs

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
            return 200, _jsonrpc_error(req_id, -32601, f"未知或禁止调用的 MCP 工具：{tool_name}"), call_hdrs

        eid = str(raw_args.get("engagement_id") or "").strip()
        if not eid:
            return 200, _jsonrpc_error(req_id, -32602, "arguments 缺少 engagement_id"), call_hdrs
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
            return 403, _jsonrpc_error(req_id, -32003, "操作员无权访问该 engagement_id"), call_hdrs

        started = time.monotonic()
        try:
            if tool_name == "bandi_engagement_health_summary":
                structured = _run_engagement_health_summary(Path(data_dir), eid)
            elif tool_name == "bandi_next_action":
                from . import harness_driver as fde_harness_mod

                try:
                    structured = fde_harness_mod.derive_next_action(
                        Path(data_dir),
                        eid,
                        workspace=str(raw_args.get("workspace") or "").strip(),
                    )
                except fde_harness_mod.HarnessDriverError as exc:
                    raise fde_mcp_host.McpReadonlyError(exc.code, str(exc)) from None
            elif tool_name == "bandi_propose_delivery_action":
                if not actor.can_write:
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
                        error_code="write_role_required",
                    )
                    return 403, _jsonrpc_error(req_id, -32003, "只读角色无权发起 MCP 审批提案"), call_hdrs
                actor_rl_key = str(actor.operator_id or actor.email or "anon")
                allowed_rl, _retry_after = _PROPOSAL_RATE_LIMITER.check(
                    "mcp_propose",
                    actor_rl_key,
                    data_dir=data_dir,
                    limit=_PROPOSAL_RATE_LIMIT_PER_MIN,
                )
                if not allowed_rl:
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
                        error_code="rate_limited",
                    )
                    return 429, _jsonrpc_error(req_id, -32029, "提案提交过于频繁，请稍后再试"), call_hdrs
                _PROPOSAL_RATE_LIMITER.record_failure("mcp_propose", actor_rl_key, data_dir=data_dir)
                structured = record_mcp_proposal(
                    Path(data_dir),
                    actor=actor,
                    engagement_id=eid,
                    action_type=str(raw_args.get("action_type") or ""),
                    summary=str(raw_args.get("summary") or ""),
                    session_id=session_id,
                )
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
                call_hdrs,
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
                call_hdrs,
            )
        except Exception:  # noqa: BLE001 - 严禁存储/IO 异常冒泡为非 JSON-RPC 500 并漏记调用流水
            elapsed = time.monotonic() - started
            otel_genai_metrics.METRICS.record_mcp_tool(
                tool_name=tool_name, status="error", duration_s=elapsed, transport="mcp_streamable_http"
            )
            record_mcp_invocation(
                Path(data_dir),
                actor=actor,
                session_id=session_id,
                engagement_id=eid,
                tool_name=tool_name,
                status="error",
                duration_ms=int(elapsed * 1000),
                error_code="internal_error",
            )
            return (
                200,
                _jsonrpc_error(req_id, -32603, "Internal MCP execution error"),
                call_hdrs,
            )

    return 200, _jsonrpc_error(req_id, -32601, f"Unsupported MCP method: {method}"), base_hdrs


__all__ = [
    "MCP_ALLOWED_ORIGINS_ENV",
    "MCP_METHOD_HEADER",
    "MCP_MODE_HEADER",
    "MCP_NAME_HEADER",
    "MCP_PROTOCOL_VERSION",
    "MCP_RESOURCE_URL_ENV",
    "MCP_SERVER_NAME",
    "MCP_SERVER_VERSION",
    "MCP_SESSION_HEADER",
    "MCP_SUPPORTED_PROTOCOL_VERSIONS",
    "McpSessionRegistry",
    "build_a2a_agent_card",
    "build_mcp_tool_definitions",
    "build_oauth_protected_resource_metadata",
    "decide_mcp_proposal",
    "handle_mcp_jsonrpc",
    "is_origin_allowed",
    "list_mcp_invocations",
    "list_mcp_proposals",
    "project_worker_job_to_a2a_task",
    "record_mcp_invocation",
    "record_mcp_proposal",
    "verify_mcp_bearer_audience",
]
