# TASK-020（V2；T11a）· 飞书触达层核心：卡片构造 + 事件映射（纯逻辑）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-06 02:15 脑验收：17 新测 + 381 全绿；无网络/无 IO 自检空；pyproject 未动；飞书真事件字段已验证 chat_id/message_type/content/open_id 全对；卡片回调待实测） |
| _Boundary:_ | 只许**新建**：`v2\touch\__init__.py`、`v2\touch\cards.py`、`v2\touch\events.py`、`tests\unit\test_touch_cards.py`、`tests\unit\test_touch_events.py`、`.handoff\outbox\RESULT-020.md`（**不改任何既有文件**） |
| _Depends:_ | 设计稿 `docs/feishu-touch.md`（已定）；审批语义见 `v2/chain.py::resolve_approval`；治理闸 `v2/governance/state.py` |
| 依据 | 老板 2026-11-06 拍「IM 触达层选飞书」 |

## 1. 目标（一句话）

把"飞书卡片长什么样"和"飞书事件怎么翻译成派单/审批决定"做成**纯函数 + 测试**：零网络、零新依赖、零凭据；下一单（T11b）只接 API 与长连接，不改这些逻辑。

## 2. 要交付什么

### 2.1 `v2/touch/cards.py`（飞书消息卡片 JSON 构造，纯函数）

飞书 `msg_type=interactive` 卡片结构（classic 版：`{"config":{"wide_screen_mode":true},"header":{"title":{"tag":"plain_text","content":...},"template":"blue"},"elements":[...]}`）。

必须提供：

```python
def build_dispatch_ack(*, dispatch_id: str, run_id: str, to: str, summary: str, eta: str | None = None) -> dict
def build_approval_card(*, card_id: int, item_id: str, run_id: str, title: str, text: str, options: Sequence[str]) -> dict
def build_result_card(*, run_id: str, status: str, summary: str, evidence: Sequence[str], cost_micro_usd: int | None) -> dict
def build_daily_card(*, date: str, runs_total: int, succeeded: int, failed: int, denied: int,
                     cost_micro_usd: int | None, pending_approvals: int, notes: Sequence[str]) -> dict
def validate_card(card: Mapping[str, Any]) -> None
```

硬规则：
1. **审批卡按钮**：每个 option 一个 button，`value` 必须是 **JSON 字符串**（飞书要求 string），形如 `{"action":"approval","card_id":3,"item_id":"...","choice":"继续"}`；按钮类型：第一个（继续）`primary`，取消类 `danger`，其余 `default`；
2. **`cost_micro_usd is None` ⇒ 不出现金额字段**（无价格源不许造数；与治理口径一致）；
3. 文本截断：`summary` ≤ 200 字、`text` ≤ 800 字、单条 evidence ≤ 200 字，超出用 `…` 截断（写 helper `_trunc`）；
4. 不得包含凭据/密钥字段；`validate_card` 检查：有 `header.title.content`、`elements` 非空、所有 button 的 `value` 可 `json.loads` 且含 `action`；
5. 纯函数：不读文件/环境/网络，不打印。

### 2.2 `v2/touch/events.py`（飞书事件 → 业务意图，纯映射）

```python
@dataclass(frozen=True)
class InboundMessage:   # 已解析的一条飞书消息
    event_id: str; message_id: str; chat_id: str; open_id: str; text: str; is_p2p: bool

@dataclass(frozen=True)
class ApprovalClick:
    event_id: str; open_id: str; card_id: int; item_id: str; choice: str; approved: bool

def parse_message_event(payload: Mapping[str, Any]) -> InboundMessage | None
def message_to_dispatch(msg: InboundMessage, *, to: str = "coding-bot", due: str | None = None) -> dict
def parse_card_action_event(payload: Mapping[str, Any], *, bot_open_id: str | None = None) -> ApprovalClick | None
```

规则：
1. 只处理 `header.event_type == "im.message.receive_v1"`；`message_type != "text"` ⇒ 返回 `None`（T11b 会回一句"暂只支持文本"）；
2. `sender.sender_type == "app"` ⇒ 返回 `None`（**防自环**：机器人自己的消息不许再进链）；若给 `bot_open_id` 且发送者 open_id 相同 ⇒ 也返回 `None`；
3. `content` 是 JSON 字符串，形如 `{"text":"..."}`；解析失败/空文本 ⇒ `None`；
4. `message_to_dispatch` 产出：`{"to": to, "type": "dispatch", "status": "pending", "due": due or "<当年-月-日 23:59>", "summary": text前80字, "prompt": text, "dedup_key": f"feishu:{event_id}"}`——**dedup_key 必须含 event_id**（重复投递不重复建 run）；
5. 卡片回调：只处理 `card.action.trigger`；`action.value` 可能是 dict 或 JSON 字符串，解析失败 ⇒ `None`；`choice` 必须在 `{"继续","取消"}` 内（其它值 ⇒ `None`）；`approved = (choice=="继续")`；缺 `card_id`/`item_id` ⇒ `None`；
6. 纯函数：不写盘、不打印、不联网。

### 2.3 测试（`tests/unit/`，≥12 条，用 pytest）

卡片：
1. 派活确认卡：header 标题含 dispatch_id/run_id，有 1 个 element；
2. 审批卡：按钮数 == options 数；每个 value 可 `json.loads` 且 `choice` 对应；
3. 审批卡：第一个按钮 primary、取消按钮 danger；
4. 结果卡：`cost_micro_usd=None` ⇒ 卡片 JSON 文本里**不出现** `cost` 字样；
5. 结果卡：`cost_micro_usd=12345` ⇒ 出现按 micro-USD 展示（`$` 或 `micro` 字样）；
6. 超长 summary/text 被截断到上限（长度断言）；
7. `validate_card` 对缺 header / 空 elements / button value 非 JSON 各抛 `ValueError`。

事件：
8. 文本消息解析：`event_id/message_id/chat_id/open_id/text` 正确；
9. 非 text 消息 ⇒ `None`；
10. `sender_type=="app"` ⇒ `None`；`bot_open_id` 相同 ⇒ `None`；
11. `message_to_dispatch`：`dedup_key == f"feishu:{event_id}"`、`status=="pending"`、`prompt==原文`、`summary` ≤80；
12. 卡片回调「继续」⇒ `approved=True`；「取消」⇒ `False`；
13. 卡片回调 value 坏 JSON / 未知 choice / 缺 item_id ⇒ `None`。

## 3. 判据
1. `pytest tests/unit/test_touch_cards.py tests/unit/test_touch_events.py -q` 全绿（≥12 条）。
2. `pytest tests -q` 全绿（**364 基线一条不许红**）。
3. 纯标准库，**不新增依赖**（`git diff -- pyproject.toml` 空）。
4. 三个新模块不含网络/文件 IO/凭据（`grep -E "urllib|requests|open\(|os.environ"` 为空）。
5. 回执 `RESULT-020.md` 七节。

## 4. 纪律
先写代码再跑测试；只新建边界内文件；不 commit/push/改 TASK 状态；遇到错误原样报停。
