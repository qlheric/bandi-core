"""班底 Layer 2 轨道 2 平行隔离适配包（v4.7.0 · Antigravity / Claude Code / Codex / DSH）。"""

from __future__ import annotations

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
    "get_engine_spec",
    "infer_builder_family",
    "probe_track2_engines",
    "run_track2_blind_review",
    "run_track2_session",
]
