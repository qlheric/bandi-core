"""飞书消息卡片 JSON 构造 —— **纯函数**，零网络 / 零文件 IO / 零凭据。

做的是「飞书 classic 交互卡」的结构：

```json
{"config": {"wide_screen_mode": true},
 "header": {"title": {"tag": "plain_text", "content": "..."}, "template": "blue"},
 "elements": [...]}
```

本模块只管**卡片长什么样**，不管「什么时候发」「发给谁」「发失败怎么办」
（那是 T11b 的 `feishu_api.py` / `gateway.py` 的事）。

硬规则（`docs/feishu-touch.md` 与 TASK-020 §2.1）：

1. **审批卡按钮**：`value` 必须是 **JSON 字符串**（飞书要求 string），
   形如 `{"action":"approval","card_id":3,"item_id":"...","choice":"继续"}`；
   按钮类型：第一个（继续）`primary`、取消类 `danger`、其余 `default`；
2. **`cost_micro_usd is None` ⇒ 不出现金额字段** —— 无价格源不许造数
   （与治理口径一致：没有价目表就不许瞎写钱）；
3. **文本截断**：`summary` ≤ 200 字、`text` ≤ 800 字、单条 evidence ≤ 200 字，
   超出用 `…` 截断；
4. **不含凭据/密钥字段** —— `validate_card` 会查；
5. **纯函数**：不读文件 / 环境 / 网络，不打印。

**日报卡的额外红线（TASK-033 §2.2）**
日报卡是**老板看的东西** ⇒ 备注区（note 灰字）里**不许出现技术细节**：
URL、异常类名、JSON、run_id 长串一律不许上卡（明细只进日志文件）。
本模块只负责**排版上限**（最多 3 行、每行 ≤ 80 字），
**把人话化的责任在 `v2.touch.daily.humanize_notes`**。

**结果卡的额外红线（TASK-039 §1.1）**
结果卡补「耗时 + 用量」一行 ⇒ **取不到就不显示，绝不造数**：

* `tokens=None` / `duration_s=None` ⇒ 对应的那半行**不出现**；
* `tokens=0` ⇒ 视为「没有用量」⇒ **不显示**（显示「用量 0 tokens」会被老板
  误读成「真花了 0 个 token」，而它其实意味着 M1 那边没记上）；
* 有值时格式固定：`耗时 37.4s · 用量 19,618 tokens`（千分位 + 一位小数）。

**提醒卡（TASK-039 §1.2）**
审批卡超时提醒**不带按钮** —— 点提醒卡不该误触发审批（老板要点的是**原审批卡**）。
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

# ── 截断上限（字）──
SUMMARY_MAX = 200
TEXT_MAX = 800
EVIDENCE_MAX = 200

#: 日报卡备注区：**每行**最多这么多字（TASK-033 §2.2：≤ 80 字）。
NOTES_LINE_MAX = 80

#: 日报卡备注区：**最多**这么多行（TASK-033 §2.2：≤ 3 行）。
NOTES_MAX_LINES = 3

#: 审批卡的**标准两个选项**（与 `v2.chain.resolve_approval` 的 ask_options 一致）。
APPROVAL_OPTIONS: tuple[str, ...] = ("继续", "取消")

#: 按钮 `value` 里必须带的动作名（`validate_card` 查它）。
ACTION_APPROVAL = "approval"

#: `validate_card` 禁止出现的键名（凭据/密钥类，**不查字符串内容**）。
_FORBIDDEN_KEYS = frozenset(
    {
        "token",
        "access_token",
        "tenant_access_token",
        "secret",
        "app_secret",
        "password",
        "credential",
        "credentials",
    }
)


def _trunc(text: str, limit: int) -> str:
    """把 `text` 截到 ≤ `limit` 字；超了用 `…` 收尾（**长度算 `…`**）。

    截断后总长**正好** `limit`（`limit-1` 个正文字 + 1 个省略号），
    这样「≤ 上限」的断言在任何 limit 下都成立。
    """
    text = "" if text is None else str(text)
    if len(text) <= limit:
        return text
    if limit <= 1:
        return "…"
    return text[: limit - 1] + "…"


def _micro_to_usd(micro: int) -> str:
    """micro-USD → 人读的美元串（保留 6 位小数，最小单位不丢）。"""
    return f"${micro / 1_000_000:.6f}"


def _is_cancel_like(label: str) -> bool:
    """这个选项是不是「取消类」（⇒ 按钮用 `danger` 红色）。"""
    return any(word in label for word in ("取消", "中止", "驳回", "拒绝", "cancel", "abort"))


def _button(label: str, value: str, button_type: str) -> dict[str, Any]:
    """一个按钮 element（`value` 已是 JSON 字符串）。"""
    return {
        "tag": "button",
        "text": {"tag": "plain_text", "content": label},
        "type": button_type,
        "value": value,
    }


def _div(content: str) -> dict[str, Any]:
    """一个 markdown 文本 element。"""
    return {"tag": "div", "text": {"tag": "lark_md", "content": content}}


def _note(content: str) -> dict[str, Any]:
    """一个小灰字 note element。"""
    return {
        "tag": "note",
        "elements": [{"tag": "plain_text", "content": content}],
    }


def _card(title: str, elements: Sequence[Mapping[str, Any]], template: str = "blue") -> dict[str, Any]:
    """卡片骨架（classic 交互卡）。"""
    return {
        "config": {"wide_screen_mode": True},
        "header": {"title": {"tag": "plain_text", "content": title}, "template": template},
        "elements": [dict(element) for element in elements],
    }


def _metrics_line(duration_s: float | None, tokens: int | None) -> str | None:
    """结果卡的「耗时 / 用量」那一行（**取不到就不显示** ⇒ 返回 `None`）。

    * `duration_s` —— 网关侧实测的耗时（秒）⇒ `耗时 37.4s`（一位小数）；
    * `tokens` —— M1 记的 `budget.used_tokens` ⇒ `用量 19,618 tokens`（千分位）。

    **两个值都没有 ⇒ 整行不出现**（卡片里连「耗时」两个字都不许有）。
    **`tokens=0` 当「没有用量」** ⇒ 不显示（不许显示「用量 0 tokens」——
    那会被老板误读成「真花了 0 个 token」，其实只是 M1 没记上）。
    """
    parts: list[str] = []

    if duration_s is not None:
        try:
            seconds = float(duration_s)
        except (TypeError, ValueError):
            seconds = None
        if seconds is not None and seconds >= 0:
            parts.append(f"耗时 {seconds:.1f}s")

    if tokens is not None:
        try:
            count = int(tokens)
        except (TypeError, ValueError):
            count = 0
        if count > 0:
            parts.append(f"用量 {count:,} tokens")

    if not parts:
        return None
    return " · ".join(parts)


def build_dispatch_ack(
    *,
    dispatch_id: str,
    run_id: str,
    to: str,
    summary: str,
    eta: str | None = None,
) -> dict[str, Any]:
    """派活确认卡 —— 「接到了、派给谁、预计多久、run_id」。

    只有一个 element（一条摘要），标题里带 `dispatch_id` 与 `run_id`
    （老板一眼能看到是哪个活、对应哪个 run）。
    """
    body = _trunc(summary, SUMMARY_MAX)
    lines = [body if body else "（无摘要）", f"派给：{to}"]
    if eta:
        lines.append(f"预计：{eta}")
    return _card(
        f"已接单 {dispatch_id} · run {run_id}",
        [_div("\n".join(lines))],
        template="green",
    )


def build_approval_card(
    *,
    card_id: int,
    item_id: str,
    run_id: str,
    title: str,
    text: str,
    options: Sequence[str],
) -> dict[str, Any]:
    """审批卡 —— 「要动生产库，继续/取消」+ 事项上下文。

    **每个 option 一个 button**；`value` 是**对象**（飞书新版卡片回调
    `card.action.trigger` 的 SDK 模型要求 `value` 为 dict）
    `{"action":"approval","card_id":…,"item_id":"…","run_id":"…","choice":"…"}`。
    按钮点击回调只带 `value` ⇒ `run_id` 必须在**发卡时**就写进 `value`，
    否则点了按钮也不知道该续哪个 run（卡片回调的上下文里没有 run_id）。

    按钮配色：取消类 ⇒ `danger`；其余第一个 ⇒ `primary`；再其余 ⇒ `default`。
    """
    labels = [str(option) for option in options]
    buttons: list[dict[str, Any]] = []
    for index, label in enumerate(labels):
        value = {
            "action": ACTION_APPROVAL,
            "card_id": int(card_id),
            "item_id": str(item_id),
            "run_id": str(run_id),
            "choice": label,
        }
        if _is_cancel_like(label):
            button_type = "danger"
        elif index == 0:
            button_type = "primary"
        else:
            button_type = "default"
        buttons.append(_button(label, value, button_type))

    elements: list[dict[str, Any]] = [_div(_trunc(text, TEXT_MAX))]
    if buttons:
        elements.append({"tag": "action", "actions": buttons})
    return _card(
        f"待审批：{_trunc(str(title), SUMMARY_MAX)} · run {run_id}",
        elements,
        template="orange",
    )


def build_approval_reminder_card(
    *,
    card_id: int,
    item_id: str,
    run_id: str,
    title: str,
    waited_minutes: int,
) -> dict[str, Any]:
    """审批卡超时提醒卡（TASK-039 §1.2）—— 「原审批卡还在等你」。

    **不带任何按钮** —— 提醒卡只是「戳一下」，点了它**不该**触发审批
    （老板要拍板得点**原审批卡**）。

    * `waited_minutes` —— 已经等了多久（分钟）⇒ 老板一眼看出「等太久了」；
    * `title` —— 原审批卡的标题（提醒卡里复述，让人认得出是哪件事）。
    """
    body = "\n".join(
        [
            f"这件事已经等了 {int(waited_minutes)} 分钟，还没有拍板。",
            "原审批卡还在等你 —— 请回到**原审批卡**点「继续」或「取消」。",
            f"事项：{_trunc(str(item_id), SUMMARY_MAX)}",
        ]
    )
    return _card(
        f"⏰ 审批提醒 · 第 {int(card_id)} 张卡还在等你",
        [_div(body)],
        template="orange",
    )


def build_result_card(
    *,
    run_id: str,
    status: str,
    summary: str,
    evidence: Sequence[str],
    cost_micro_usd: int | None,
    tokens: int | None = None,
    duration_s: float | None = None,
) -> dict[str, Any]:
    """结果卡 —— 一段人话 + 证据（改了啥 / 跑了啥测试 / 花了多少）。

    **`cost_micro_usd is None` ⇒ 卡片里不出现任何金额字段**
    （没有价格源就不许造数）。

    **TASK-039 §1.1**：多一行「耗时 / 用量」——
    * `duration_s` 有值 ⇒ `耗时 37.4s`（一位小数）；
    * `tokens` 有值 ⇒ `用量 19,618 tokens`（千分位）；
    * **两个都没有 ⇒ 整行不出现**；`tokens=0` 也当「没有」⇒ **不显示**
      （不许出现「0 tokens」）。
    """
    elements: list[dict[str, Any]] = [_div(_trunc(summary, SUMMARY_MAX))]
    metrics = _metrics_line(duration_s, tokens)
    if metrics is not None:
        elements.append(_div(metrics))
    items = list(evidence)
    if items:
        lines = "\n".join(f"· {_trunc(str(item), EVIDENCE_MAX)}" for item in items)
        elements.append(_div(lines))
    if cost_micro_usd is not None:
        # 键名刻意避开 "cost" —— 无金额时整个 JSON 里就不该出现金额相关字样
        elements.append(_div(f"金额：{_micro_to_usd(int(cost_micro_usd))}"))
    return _card(
        f"完成 {run_id} · {status}",
        elements,
        template="green" if str(status) in ("succeeded", "success", "done") else "red",
    )


def build_daily_card(
    *,
    date: str,
    runs_total: int,
    succeeded: int,
    failed: int,
    denied: int,
    cost_micro_usd: int | None,
    pending_approvals: int,
    notes: Sequence[str],
    tokens: int | None = None,
) -> dict[str, Any]:
    """日报卡 —— **老板视角**：昨天共派几件、成了几件、今天要他拍几件。

    **口径（TASK-033 §2.2）**

    * 正文固定三行短句（老板一眼看完）+ 可选的「用量」行；
    * `tokens` 给了 ⇒ 多一行 `用量：19,618 tokens`（**千分位**）；
      `tokens=None` ⇒ **不出现 "tokens" 字样**；
    * `cost_micro_usd is None` ⇒ **不出现金额字段**（无价格源不造数）；
    * `notes` 走 note 灰字 —— **最多 `NOTES_MAX_LINES` 行、每行 ≤ `NOTES_LINE_MAX` 字**
      （**技术细节不许上卡** ⇒ 人话化在 `v2.touch.daily.humanize_notes` 做）。
    """
    lines = [
        f"昨天共派：{runs_total} 件",
        f"成功 {succeeded} · 失败 {failed} · 你否掉 {denied}",
        f"待你拍板：{pending_approvals}",
    ]
    if tokens is not None:
        lines.append(f"用量：{int(tokens):,} tokens")
    elements: list[dict[str, Any]] = [_div("\n".join(lines))]
    if cost_micro_usd is not None:
        elements.append(_div(f"金额：{_micro_to_usd(int(cost_micro_usd))}"))
    note_items = [str(note) for note in notes][:NOTES_MAX_LINES]
    if note_items:
        elements.append(
            _note("\n".join(_trunc(note, NOTES_LINE_MAX) for note in note_items))
        )
    return _card(f"班底日报 · {date}", elements, template="blue")


def _iter_buttons(card: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """找出卡片里所有 button（走 `elements[].actions[]` 这条唯一路径）。"""
    buttons: list[Mapping[str, Any]] = []
    for element in card.get("elements") or []:
        if not isinstance(element, Mapping):
            continue
        for action in element.get("actions") or []:
            if isinstance(action, Mapping) and action.get("tag") == "button":
                buttons.append(action)
    return buttons


def _walk_keys(node: Any):
    """深度遍历所有 dict 键（用来查凭据类字段）。"""
    if isinstance(node, Mapping):
        for key, value in node.items():
            yield key
            yield from _walk_keys(value)
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _walk_keys(item)


def validate_card(card: Mapping[str, Any]) -> None:
    """校一张卡片；**不合法抛 `ValueError`**（带中文原因）。

    查三件事（外加一条凭据红线）：

    1. 有 `header.title.content`（非空字符串）；
    2. `elements` 非空（列表且非空）；
    3. 所有 button 的 `value` 能 `json.loads` 且含 `action` 键；
    4. 不含凭据/密钥类键名。
    """
    if not isinstance(card, Mapping):
        raise ValueError(f"卡片必须是 Mapping，实际 {type(card).__name__}")

    header = card.get("header")
    if not isinstance(header, Mapping):
        raise ValueError("卡片缺少 header")
    title = header.get("title")
    if not isinstance(title, Mapping):
        raise ValueError("卡片缺少 header.title")
    content = title.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("卡片缺少 header.title.content（或为空）")

    elements = card.get("elements")
    if not isinstance(elements, list) or not elements:
        raise ValueError("卡片的 elements 必须是非空列表")

    for button in _iter_buttons(card):
        raw = button.get("value")
        # 飞书新版卡片回调要求 value 是对象（SDK 模型 Dict）；为兼容旧卡片也接受 JSON 字符串。
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"按钮 value 不是合法 JSON：{raw!r}（{exc}）") from exc
        if not isinstance(raw, Mapping) or "action" not in raw:
            raise ValueError(f"按钮 value 必须是含 action 键的对象：{raw!r}")

    for key in _walk_keys(card):
        if isinstance(key, str) and key.lower() in _FORBIDDEN_KEYS:
            raise ValueError(f"卡片里出现凭据类字段：{key!r}（凭据绝不进卡片）")
