"""v2.knowledge —— 只读知识源。"""

from v2.knowledge.superbrain import (  # noqa: F401
    CATEGORIES,
    DEFAULT_ROOT,
    Entry,
    SuperBrainError,
    catalog,
    get,
    mount_pointers,
    read,
    search,
)

__all__ = [
    "CATEGORIES", "DEFAULT_ROOT", "Entry", "SuperBrainError",
    "catalog", "get", "mount_pointers", "read", "search",
]
