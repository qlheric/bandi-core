"""Layer 2 EngineSession 薄契约、事件模型、硬熔断常量与 R4/R6 终态规范。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping

HARNESS_TOOL_PRIMITIVES: tuple[str, ...] = (
    "read_file", "edit_file", "write_file", "search_workspace", "sandbox_shell", "bandi_sense",
)
ARTIFACT_TRACKS: tuple[str, ...] = ("code_patch", "noncode_eval")
PROVIDER_KINDS: tuple[str, ...] = ("openai_compat", "anthropic")
TURN_END_REASONS: tuple[str, ...] = (
    "completed", "awaiting_permission", "max_steps_reached", "token_limit_exceeded",
    "wall_time_exceeded", "repeat_tool_call_stop", "cancelled", "provider_error",
    "egress_blocked", "outcome_unknown",
)
EVENT_KINDS: tuple[str, ...] = (
    "thought_chunk", "tool_call", "tool_result", "artifact_delta", "compaction_event",
    "permission_request", "permission_resolved", "token_warning", "verification_summary", "turn_end",
)


class HarnessError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class HarnessLimits:
    """空白机与生产级单 AC 会话默认硬熔断阈值（经 Q5 锁定）。"""

    max_steps: int = 24
    max_session_tokens: int = 120_000
    warn_token_ratio: float = 0.75
    max_wall_seconds: float = 600.0
    repeat_tool_call_stop: int = 2
    compaction_char_threshold: int = 48_000

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any] | None) -> "HarnessLimits":
        if not isinstance(raw, Mapping):
            return cls()
        return cls(
            max_steps=max(1, min(64, int(raw.get("max_steps", cls.max_steps)))),
            max_session_tokens=max(256, min(1_000_000, int(raw.get("max_session_tokens", cls.max_session_tokens)))),
            warn_token_ratio=min(0.95, max(0.5, float(raw.get("warn_token_ratio", cls.warn_token_ratio)))),
            max_wall_seconds=max(5.0, min(3600.0, float(raw.get("max_wall_seconds", cls.max_wall_seconds)))),
            repeat_tool_call_stop=max(2, min(10, int(raw.get("repeat_tool_call_stop", cls.repeat_tool_call_stop)))),
            compaction_char_threshold=max(2000, min(250_000, int(raw.get("compaction_char_threshold", cls.compaction_char_threshold)))),
        )


DEFAULT_LIMITS = HarnessLimits()


@dataclass(frozen=True)
class TurnEndReason:
    """R6 唯一成败信封；R4 下 outcome_unknown 严禁自动重试。"""

    kind: str
    detail: str = ""
    retryable: bool = False

    def __post_init__(self) -> None:
        if self.kind not in TURN_END_REASONS:
            raise HarnessError("invalid", f"非法 turn_end.reason.kind：{self.kind}")
        if self.kind == "outcome_unknown" and self.retryable:
            raise HarnessError("r4_violation", "R4 红线：outcome_unknown 严禁自动重试")

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "detail": self.detail, "retryable": bool(self.retryable)}


@dataclass(frozen=True)
class HarnessEvent:
    seq: int
    ts: str
    kind: str
    turn_id: str
    data: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"seq": int(self.seq), "ts": str(self.ts), "kind": str(self.kind), "turn_id": str(self.turn_id), "data": dict(self.data)}


@dataclass
class EngineSession:
    """紧凑会话头（严格 < 4 KiB，严禁存入 API Key、大段 transcript 或完整 diff）。"""

    session_id: str
    engagement_id: str
    ac_id: str
    goal: str
    actor: str
    artifact_track: str = "code_patch"
    provider_kind: str = "openai_compat"
    model: str = ""
    phase: str = "ready"
    workspace_mode: str = "sanitized_clone"
    sandbox_dir: str = ""
    source_workspace: str = ""
    parent_session_id: str = ""
    parent_checkpoint_seq: int = 0
    step_count: int = 0
    total_tokens: int = 0
    token_warned: bool = False
    cancel_requested: bool = False
    event_count: int = 0
    limits: dict[str, Any] = field(default_factory=lambda: DEFAULT_LIMITS.as_dict())
    pending_permission: dict[str, Any] | None = None
    turn_end_reason: dict[str, Any] | None = None
    verification_summary: dict[str, Any] | None = None
    promotion: dict[str, Any] | None = None
    blob_key: str = ""
    blob_sha256: str = ""
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)

    @classmethod
    def from_header(cls, h: Mapping[str, Any], **overrides: Any) -> "EngineSession":
        data: dict[str, Any] = {
            "session_id": str(h["session_id"]), "engagement_id": str(h["engagement_id"]),
            "ac_id": str(h["ac_id"]), "goal": str(h["goal"]), "actor": str(h.get("actor") or "fde@local"),
            "artifact_track": str(h.get("artifact_track") or "code_patch"),
            "provider_kind": str(h.get("provider_kind") or "openai_compat"),
            "model": str(h.get("model") or ""), "phase": str(h.get("phase") or "ready"),
            "workspace_mode": str(h.get("workspace_mode") or "sanitized_clone"),
            "sandbox_dir": str(h.get("sandbox_dir") or ""), "source_workspace": str(h.get("source_workspace") or ""),
            "parent_session_id": str(h.get("parent_session_id") or ""),
            "parent_checkpoint_seq": int(h.get("parent_checkpoint_seq") or 0),
            "step_count": int(h.get("step_count") or 0), "total_tokens": int(h.get("total_tokens") or 0),
            "token_warned": bool(h.get("token_warned")), "cancel_requested": bool(h.get("cancel_requested")),
            "event_count": int(h.get("event_count") or 0),
            "limits": dict(h.get("limits") or DEFAULT_LIMITS.as_dict()),
            "pending_permission": dict(h["pending_permission"]) if isinstance(h.get("pending_permission"), Mapping) else None,
            "turn_end_reason": dict(h["turn_end_reason"]) if isinstance(h.get("turn_end_reason"), Mapping) else None,
            "verification_summary": dict(h["verification_summary"]) if isinstance(h.get("verification_summary"), Mapping) else None,
            "promotion": dict(h["promotion"]) if isinstance(h.get("promotion"), Mapping) else None,
            "blob_key": str(h.get("blob_key") or ""), "blob_sha256": str(h.get("blob_sha256") or ""),
            "created_at": str(h.get("created_at") or utc_now_iso()),
            "updated_at": str(h.get("updated_at") or utc_now_iso()),
        }
        data.update(overrides)
        return cls(**data)

    def to_header_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "bandi-harness-session/1.0", "session_id": self.session_id,
            "engagement_id": self.engagement_id, "ac_id": self.ac_id, "goal": self.goal[:400],
            "actor": self.actor, "artifact_track": self.artifact_track, "provider_kind": self.provider_kind,
            "model": self.model[:120], "phase": self.phase, "workspace_mode": self.workspace_mode,
            "sandbox_dir": self.sandbox_dir[:260], "source_workspace": self.source_workspace[:260],
            "parent_session_id": self.parent_session_id, "parent_checkpoint_seq": int(self.parent_checkpoint_seq),
            "step_count": int(self.step_count), "total_tokens": int(self.total_tokens),
            "token_warned": bool(self.token_warned), "cancel_requested": bool(self.cancel_requested),
            "event_count": int(self.event_count), "limits": dict(self.limits),
            "pending_permission": dict(self.pending_permission) if isinstance(self.pending_permission, dict) else None,
            "turn_end_reason": dict(self.turn_end_reason) if isinstance(self.turn_end_reason, dict) else None,
            "verification_summary": dict(self.verification_summary) if isinstance(self.verification_summary, dict) else None,
            "promotion": dict(self.promotion) if isinstance(self.promotion, dict) else None,
            "blob_key": self.blob_key, "blob_sha256": self.blob_sha256,
            "created_at": self.created_at, "updated_at": self.updated_at,
        }
