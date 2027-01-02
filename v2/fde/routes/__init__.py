"""班底 FDE 原生 FastAPI APIRouter 路由包（v4.0 Wave 2）。

仅在 `portal_only=False` 时挂载至 ASGI 应用，彻底旁路 `_AsgiHandlerBridge` 的
`BaseHTTPRequestHandler` / `email.message.Message` / `BytesIO` 兼容桥接开销，
并自动输出至 `/api/fde/openapi.json` 契约文档。
"""

from .engagements import router as engagements_router
from .harness import router as harness_router
from .ops import router as ops_router

__all__ = [
    "engagements_router",
    "harness_router",
    "ops_router",
]
