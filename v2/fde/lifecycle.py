"""生命周期口径投影（TASK-089 / D-043）：客户四步 + 内部五段。

本模块是唯一映射源，**纯函数、不读写盘、不依赖 Portal**：
- 存储中旧 ``Engagement.stage`` 值（七段：draft/discovery/design/build/prove/go_live/operate）
  与校验保持不动（``v2/fde/models.py``），仅做兼容投影；
- ``lifecycle_for(stage)`` 的投影 ``source`` 固定为 ``"legacy_stage_mapping"``，**不声称阶段已由签认事件推导**；
- TASK-094：``lifecycle_for_phase(phase_key)`` 把事件账投影出的内部段 key（phase0..phase4）
  转成与 ``lifecycle_for`` **同形状**的 lifecycle（``source`` 默认 ``"event_log"``，``legacy_stage`` 置空）；
- 未知 / None stage 或 phase 不抛错：两个 current 为 ``None``、index 为 ``-1``、source 为 ``"unknown"``。

使用说明：
    from v2.fde.lifecycle import lifecycle_for, lifecycle_for_phase
    proj = lifecycle_for(engagement.get("stage"))
    proj_ev = lifecycle_for_phase("phase2")   # source="event_log", legacy_stage=""
    # proj["internal_phase"] / proj["customer_step"] / proj["internal_phases"] / proj["customer_steps"]

常量本身是 tuple 常量（不可变）；输出里的列表是带 dict 的副本，调用方改返回值不会污染常量。
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "CUSTOMER_STEPS",
    "INTERNAL_PHASES",
    "LEGACY_STAGE_MAP",
    "SOURCE_EVENT_LOG",
    "SOURCE_LEGACY_MAPPING",
    "SOURCE_UNKNOWN",
    "lifecycle_for",
    "lifecycle_for_phase",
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

#: 内部段 key → 客户步 key（D-043 口径，与 events.PHASE_TO_CUSTOMER 一致；TASK-094）
PHASE_TO_CUSTOMER: dict[str, str] = {
    "phase0": "requirements",
    "phase1": "requirements",
    "phase2": "poc",
    "phase3": "privatization",
    "phase4": "handover",
}

SOURCE_LEGACY_MAPPING = "legacy_stage_mapping"
SOURCE_EVENT_LOG = "event_log"
SOURCE_UNKNOWN = "unknown"

_PHASE_BY_KEY = {item["key"]: item for item in INTERNAL_PHASES}
_STEP_BY_KEY = {item["key"]: item for item in CUSTOMER_STEPS}
_PHASE_KEYS = [item["key"] for item in INTERNAL_PHASES]
_STEP_KEYS = [item["key"] for item in CUSTOMER_STEPS]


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
    return _projection(phase_key, step_key, legacy_stage=legacy_stage, source=SOURCE_LEGACY_MAPPING)


def lifecycle_for_phase(phase_key: str | None, *, source: str = SOURCE_EVENT_LOG) -> dict[str, Any]:
    """TASK-094：把事件账投影出的内部段 ``phase_key`` 转成同形状 lifecycle 投影。

    - 已知 phase0..phase4：``legacy_stage`` 置空 ``""``；``source`` 为传入值（默认 ``"event_log"``）；
      current 项 / 全量列表 / index 与 ``lifecycle_for`` 同形状；
      phase→customer step 映射与 TASK-093 一致（phase0/1→requirements、phase2→poc、phase3→privatization、phase4→handover）。
    - 未知 / None phase_key：不抛错，current 为 None、index 为 -1、``source="unknown"``。
    - 返回值全部为副本，不泄漏模块常量引用。
    """
    if not isinstance(phase_key, str) or phase_key not in _PHASE_BY_KEY:
        return {
            "legacy_stage": "",
            "source": SOURCE_UNKNOWN,
            "internal_phase": None,
            "customer_step": None,
            "internal_phases": _copy_items(INTERNAL_PHASES),
            "customer_steps": _copy_items(CUSTOMER_STEPS),
            "internal_index": -1,
            "customer_index": -1,
        }
    step_key = PHASE_TO_CUSTOMER[phase_key]
    return _projection(phase_key, step_key, legacy_stage="", source=source)


def _projection(phase_key: str, step_key: str, *, legacy_stage: str, source: str) -> dict[str, Any]:
    """组装已知 (phase_key, step_key) 的同形状投影；所有 dict/list 均为副本。"""
    return {
        "legacy_stage": legacy_stage,
        "source": source,
        "internal_phase": dict(_PHASE_BY_KEY[phase_key]),
        "customer_step": dict(_STEP_BY_KEY[step_key]),
        "internal_phases": _copy_items(INTERNAL_PHASES),
        "customer_steps": _copy_items(CUSTOMER_STEPS),
        "internal_index": _PHASE_KEYS.index(phase_key),
        "customer_index": _STEP_KEYS.index(step_key),
    }
