# TASK-021（V2；T11b-1）· 飞书网关逻辑：去重 / 鉴权 / 派单 / 审批回传（注入式，不连真飞书）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-06 02:30 脑验收：19 新测 + 400 全绿；两组阴性对照真红；两个落差已并入 TASK-022 §3.0） |
| _Boundary:_ | 只许**新建/修改**：`v2\touch\feishu_api.py`（新建）、`v2\touch\gateway.py`（新建）、`tests\unit\test_touch_gateway.py`（新建）、`.handoff\outbox\RESULT-021.md`；**不改** `cards.py`/`events.py`/既有测试 |
| _Depends:_ | T11a（`cards.py`/`events.py`，381 绿）；真机已验证：长连接、收发消息、卡片、按钮回传全部 OK |
| 依据 | `docs/feishu-touch.md`；真机事实：按钮 `value` 为对象、回调经 event 帧到达、处理器必须**返回** toast/卡片否则按钮转圈 |

## 1. 目标（一句话）

把"飞书来的一条消息/一次点击"变成"调一次链/一次审批"，**逻辑可测、传输可注入**：本单不连真飞书（真连接在 T11b-2 接），测试用假 transport 覆盖全部分支。

## 2. 要交付什么

### 2.1 `v2/touch/feishu_api.py` — 发送抽象（标准库 urllib，无 SDK 依赖）

```python
class FeishuApi:
    def __init__(self, app_id: str, app_secret: str, *, timeout_s: float = 10.0)
    def send_text(self, chat_id: str, text: str) -> str          # 返回 message_id
    def send_card(self, chat_id: str, card: Mapping[str, Any]) -> str
    def _tenant_token(self) -> str                                # 内存缓存，提前 60s 刷新
```
- token 只存**内存**，**绝不打印/落盘**；
- 失败抛 `FeishuApiError(code, msg)`（自定义异常，含飞书返回码）；
- 单测不真连：用**注入的 `_post` 函数**（构造参数 `transport: Callable[[str, dict, str|None], dict] | None = None`）模拟 token/发消息响应；断言：token 复用（第二次不再取）、`code != 0` 抛错、content 是 JSON 字符串。

### 2.2 `v2/touch/gateway.py` — 网关核心（全部依赖注入，可纯单测）

```python
@dataclass
class GatewayConfig:
    owner_open_ids: frozenset[str]        # 只有这些人能下指令（防冒充）
    default_to: str = "coding-bot"
    dedupe_path: Path = Path("var/feishu-events.jsonl")

class Gateway:
    def __init__(self, api, *, runner: Callable[[dict, str], dict],
                 resolver: Callable[[int, str, bool], dict],
                 config: GatewayConfig)
    def handle_message(self, msg: InboundMessage) -> dict | None
    def handle_card_action(self, click: ApprovalClick) -> dict   # 必须返回响应（toast）
```
行为：
1. **鉴权**：`msg.open_id not in owner_open_ids` ⇒ 回一条文本「无权限」+ 返回 `{"status":"rejected"}`（**不建 run**）；
2. **去重**：`event_id` 或 `message_id` 已出现过（读 `dedupe_path`，JSONL 每行 `{"key":…}`）⇒ 返回 `{"status":"duplicate"}`，**不再派单**；
3. **派单**：`message_to_dispatch(msg, to=config.default_to)` → `runner(dispatch, msg.event_id)`（真实实现是 `run_dispatch_guarded`；本单注入假函数）→ 成功后 `api.send_card(chat_id, build_dispatch_ack(...))`；
4. **异常**：runner 抛任何异常 ⇒ `api.send_text(chat_id, "失败：…（已记录）")`，**不向飞书抛**（网关不许因一条消息崩）；
5. **卡片点击**：`click.open_id` 不在白名单 ⇒ toast `{"type":"error","content":"无权限"}`；在白名单 ⇒ `resolver(click.card_id, click.item_id, click.approved)` → 返回 toast（`success` 说"已收到：继续/取消"，或 `error` 说失败原因）；**必须返回 dict**（真机教训：返回 None ⇒ 按钮一直转圈）；
6. 去重写入用**追加 + fsync**（`os.fsync`），防止崩溃丢记录。

### 2.3 `tests/unit/test_touch_gateway.py`（≥12 条）

1. 白名单内消息 ⇒ runner 被调 1 次、发了派活确认卡、返回 dispatch 状态；
2. 白名单外 ⇒ 不发卡、runner 0 次、发"无权限"文本；
3. 同一 event_id 两次 ⇒ 第二次 duplicate、runner 仍 1 次；
4. 不同 event_id 但同 message_id ⇒ duplicate（双键去重）；
5. runner 抛异常 ⇒ 发失败文本、不抛、记录继续可用；
6. 卡片点击白名单内「继续」⇒ resolver(card_id,item_id,True) 被调、返回 toast success 且含"继续"；
7. 点击「取消」⇒ resolver(...,False)；
8. 点击者不在白名单 ⇒ resolver 未被调、toast error"无权限"；
9. `handle_card_action` 返回**非 None dict**（回归：真机按钮转圈根因）；
10. feishu_api：token 复用（transport 只回一次 token，第二次仍正常）；
11. feishu_api：`code != 0` ⇒ `FeishuApiError`，消息含 code；
12. 去重文件坏行（非法 JSON）⇒ 不崩（跳过该行）仍能判重已有键。

## 3. 判据
1. `pytest tests/unit/test_touch_gateway.py -q` 全绿（≥12 条）。
2. `pytest tests -q` 全绿（**381 基线一条不许红**）。
3. 纯标准库（`feishu_api.py` 不 import lark_oapi；`gateway.py` 不 import 网络）。
4. 回执 `RESULT-021.md` 七节，含"每条用例 ↔ 需求"对照。

## 4. 纪律
先写代码再跑测试；只碰边界内文件；不 commit/push/改 TASK 状态；遇到错误原样报停。
