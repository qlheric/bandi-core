"""触达层（IM 通道）—— 把「人说的/人点的」翻译成「系统该做的」。

分两层：

* `v2.touch.cards`  —— 飞书卡片 JSON 构造（**纯函数**，零网络）
* `v2.touch.events` —— 飞书事件 → 派单/审批决定的**纯映射**（零网络）

T11b 起还有传输层：

* `v2.touch.feishu_api` —— 发送端（token 内存缓存 + 发消息，传输可注入）
* `v2.touch.gateway`   —— 网关逻辑（鉴权 / 去重 / 派单 / 审批回传，全注入）
* `v2.touch.config`    —— 配置与凭据解析（**不打印 secret**）
* `v2.touch.ws`        —— 长连接（**唯一** import `lark_oapi` 的地方）

红线（详见 `docs/feishu-touch.md`）：
  * **R1** 本层**不存 run 状态** —— 一切状态读 M1 `GET /runs/{id}`；
  * **R2** 幂等/预算/审计仍只在 M1 —— 本层只做「事件去重」
    （同一 `event_id` 不重复建 run，靠 `dedup_key`）；
  * **审批**由卡片点击翻译成决定后交给 `v2.chain.resolve_approval`，
    **本层不自己判**「同意/拒绝该不该生效」；
  * **治理**闸在建 run 前（`governance.can_start_run()`），fail-closed。
"""

from __future__ import annotations

__all__ = ["cards", "config", "events", "feishu_api", "gateway", "ws"]
