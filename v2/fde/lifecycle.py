"""生命周期口径投影（TASK-089 / D-043）：客户四步 + 内部五段。

本模块是唯一映射源，**纯函数、不读写盘、不依赖 Portal**：
- 存储中旧 ``Engagement.stage`` 值（七段：draft/discovery/design/build/prove/go_live/operate）
  与校验保持不动（``v2/fde/models.py``），仅做兼容投影；
- 投影 ``source`` 固定为 ``"legacy_stage_mapping"``，**不声称阶段已由签认事件推导**
  （事件账推导是 D-002/D-039 的后续技术债）；
- 未知 / None stage 不抛错：两个 current 为 ``None``、index 为 ``-1``、source 为 ``"unknown"``。

使用说明：
    from v2.fde.lifecycle import lifecycle_for
    proj = lifecycle_for(engagement.get("stage"))
    # proj["internal_phase"] / proj["customer_step"] / proj["internal_phases"] / proj["customer_steps"]

常量本身是 tuple 常量（不可变）；输出里的列表是带 dict 的副本，调用方改返回值不会污染常量。
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "CUSTOMER_STEPS",
    "INTERNAL_PHASES",
    "LEGACY_STAGE_MAP",
    "SOURCE_LEGACY_MAPPING",
    "SOURCE_UNKNOWN",
    "lifecycle_for",
]

#: D-043 客户四步（顺序固定）：key / label / short
CUSTOMER_STEPS: tuple[dict[str, str], ...] = (
    {"key": "requirements", "label": "需求拆解与边界", "short": "S1"},
    {"key": "poc", "label": "2 周真实 POC", "short": "S2"},
    {"key": "privatization", "label": "私有化与灰度", "short": "S3"},
    {"key": "handover", "label": "移交与周会运营", "short": "S4"},
)

#: D-043 内部五段（顺序固定）：key / label / short
INTERNAL_PHASES: tuple[dict[str, str], ...] = (
    {"key": "phase0", "label": "Phase 0 准入清障", "short": "P0"},
    {"key": "phase1", "label": "Phase 1 需求/边界", "short": "P1"},
    {"key": "phase2", "label": "Phase 2 真实 POC", "short": "P2"},
    {"key": "phase3", "label": "Phase 3 私有化+灰度", "short": "P3"},
    {"key": "phase4", "label": "Phase 4 移交+运营", "short": "P4"},
)

#: 旧 stage → (内部段 key, 客户步 key)，确定性映射
LEGACY_STAGE_MAP: dict[str, tuple[str, str]] = {
    "draft": ("phase0", "requirements"),
    "discovery": ("phase1", "requirements"),
    "design": ("phase1", "requirements"),
    "build": ("phase2", "poc"),
    "prove": ("phase2", "poc"),
    "go_live": ("phase3", "privatization"),
    "operate": ("phase4", "handover"),
}

SOURCE_LEGACY_MAPPING = "legacy_stage_mapping"
SOURCE_UNKNOWN = "unknown"

_PHASE_BY_KEY = {item["key"]: item for item in INTERNAL_PHASES}
_STEP_BY_KEY = {item["key"]: item for item in CUSTOMER_STEPS}


def _copy_items(items: tuple[dict[str, str], ...]) -> list[dict[str, str]]:
    """返回常量项的副本列表，防止调用方改返回值污染模块常量。"""
    return [dict(item) for item in items]


def lifecycle_for(stage: str | None) -> dict[str, Any]:
    """把旧 ``stage`` 投影成 D-043 生命周期结构（JSON 可序列化）。

    返回键：
    - legacy_stage: 原样 stage（None → ""）
    - source: 已知 stage 为 ``"legacy_stage_mapping"``，未知/None 为 ``"unknown"``
    - internal_phase / customer_step: 当前项 dict 副本，未知/None 为 None
    - internal_phases / customer_steps: 全量列表副本（5 项 / 4 项）
    - internal_index / customer_index: 当前下标，未知/None 为 -1
    """
    legacy_stage = stage if isinstance(stage, str) else ""
    mapped = LEGACY_STAGE_MAP.get(legacy_stage) if legacy_stage else None
    if mapped is None:
        return {
            "legacy_stage": legacy_stage,
            "source": SOURCE_UNKNOWN,
            "internal_phase": None,
            "customer_step": None,
            "internal_phases": _copy_items(INTERNAL_PHASES),
            "customer_steps": _copy_items(CUSTOMER_STEPS),
            "internal_index": -1,
            "customer_index": -1,
        }
    phase_key, step_key = mapped
    phase = _PHASE_BY_KEY[phase_key]
    step = _STEP_BY_KEY[step_key]
    phase_keys = [item["key"] for item in INTERNAL_PHASES]
    step_keys = [item["key"] for item in CUSTOMER_STEPS]
    return {
        "legacy_stage": legacy_stage,
        "source": SOURCE_LEGACY_MAPPING,
        "internal_phase": dict(phase),
        "customer_step": dict(step),
        "internal_phases": _copy_items(INTERNAL_PHASES),
        "customer_steps": _copy_items(CUSTOMER_STEPS),
        "internal_index": phase_keys.index(phase_key),
        "customer_index": step_keys.index(step_key),
    }
