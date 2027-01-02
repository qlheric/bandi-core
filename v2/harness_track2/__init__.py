"""班底 Layer 2 轨道 2 平行隔离适配包（v4.9.0 · Antigravity [stream_cli / acp_stdio] / Claude Code / Codex / DSH）。"""

from __future__ import annotations

from .acp_bridge import (
    close_acp_session,
    close_all_acp_sessions,
    has_active_acp_session,
    has_pending_acp_permission,
    resolve_acp_permission,
    run_acp_followup,
    run_agy_acp_session,
)
from .registry import (
    TRACK2_DEPTH_ENV,
    TRACK2_ENGINES,
    EngineSpec,
    build_engine_command,
    get_engine_spec,
    infer_builder_family,
    probe_track2_engines,
)
from .reviewer import run_track2_blind_review
from .runner import build_track2_env, check_recursion_depth, run_track2_session

__all__ = [
    "TRACK2_DEPTH_ENV",
    "TRACK2_ENGINES",
    "EngineSpec",
    "build_engine_command",
    "build_track2_env",
    "check_recursion_depth",
    "close_acp_session",
    "close_all_acp_sessions",
    "get_engine_spec",
    "has_active_acp_session",
    "has_pending_acp_permission",
    "infer_builder_family",
    "probe_track2_engines",
    "resolve_acp_permission",
    "run_acp_followup",
    "run_agy_acp_session",
    "run_track2_blind_review",
    "run_track2_session",
]
