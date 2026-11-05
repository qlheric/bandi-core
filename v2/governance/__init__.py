"""治理层：总开关 / 墙钟 / 死人开关（T6a）。

红线提醒：
  * **R4** 本层**不碰业务数据** —— 只管「能不能跑」和「跑了多久」。
  * **fail-closed**：状态不明（没心跳 / 状态文件坏）一律判「不许跑」。
"""

from __future__ import annotations

from .state import (
    EVENTS_FILENAME,
    STATE_FILENAME,
    GovernanceStateError,
    Governor,
    Switch,
    WallclockExceeded,
)

__all__ = [
    "Switch",
    "Governor",
    "WallclockExceeded",
    "GovernanceStateError",
    "STATE_FILENAME",
    "EVENTS_FILENAME",
]
