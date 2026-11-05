# TASK-022（V2；T11b-2）· 飞书网关接真连接：CLI 常驻 + 事件适配 + 真机跑通

| 项 | 值 |
|---|---|
| 状态 | **已完成（代码层）**（2026-11-06 05:15 脑验收：432 绿；网关+M1 真在跑；长连接/出站/去重真机验过；入站判据转 T11b-3 引导期认领；两处越界已确认授权内） |
| _Boundary:_ | 只许**新建/修改**：`v2\touch\ws.py`（新建）、`v2\touch\config.py`（新建）、`scripts\feishu_gateway.py`（新建）、`v2\touch\gateway.py`（**仅可小改**：把可注入点接到真实现，不改已验收行为）、`pyproject.toml`（加 `lark-oapi` 依赖）、`tests\unit\test_touch_config.py`（新建）、`.handoff\outbox\RESULT-022.md` |
| _Depends:_ | T11b-1（`feishu_api.py`/`gateway.py` 逻辑，真机已验：长连接/收发/卡片/按钮全通） |
| 依据 | `docs/feishu-touch.md` §3/§4；真机事实见 TASK-021 回执与本单 §5 |

## 1. 目标（一句话）

让 `python scripts/feishu_gateway.py start` 一条命令把网关跑起来：飞书长连接收消息 → 鉴权去重 → `run_dispatch_guarded` → 回派活确认卡；按钮点击 → `resolve_approval` → 回 toast；进程常驻、断线自愈。

## 2. 要交付什么

### 2.1 `v2/touch/config.py`
```python
@dataclass(frozen=True)
class FeishuConfig:
    app_id: str; app_secret: str
    owner_open_ids: frozenset[str]
    allowed_chat_ids: frozenset[str]
    m1_base_url: str
    data_dir: Path

def load_config(credentials: Path = Path(r"G:\DSH-Home\.credentials.yaml"),
                allow_file: Path = Path("var/feishu-allow.json")) -> FeishuConfig
```
- 凭据从 `credentials` 文件读 `FEISHU_APP_ID`/`FEISHU_APP_SECRET`（正则行解析，**不打印值**）；也支持环境变量覆盖；
- `allow_file`（JSON，不存在则空）：`{"owner_open_ids": [...], "allowed_chat_ids": [...]}`；
- **引导期**：`allowed_chat_ids` 为空时，**只允许 `var/feishu-bootstrap-chat.txt` 里那一个 chat_id**（真机实测的 `oc_7e3388c2860f665ff82ef8f6a4234384`），并**记录**首次消息的完整 `open_id` 到 `var/feishu-first-sender.json`（供老大确认后锁死）；
- 任何日志不得出现 secret。

### 2.2 `v2/touch/ws.py`
```python
def run_long_connection(*, config: FeishuConfig, gateway: Gateway, log_level: str = "INFO") -> None
```
- 用 `lark_oapi.ws.Client(app_id, app_secret, event_handler=handler, log_level=lark.LogLevel.INFO)`（**参数必须关键字**，`log_level` 用 SDK 枚举——真机踩过）；
- 注册 `register_p2_im_message_receive_v1` 与 `register_p2_card_action_trigger`；
- **事件适配**：SDK 给的是**类型对象**，不是 dict。请先用 `vars()`/`__dict__` 探明结构（本机 SDK 已装，`G:\Agentwork_v2\.venv`），把真实字段（`header.event_id`、`event.message.chat_id`、`message_type`、`content`、`sender.sender_id.open_id`、卡片 `event.action.value`、`event.operator.*`）映射成 `InboundMessage`/`ApprovalClick`（复用 `events.py` 的 dataclass）；
- 消息处理回调 **必须返回** `tools`/`toast` 之类的响应（真机教训：返回 `None` ⇒ 按钮一直转圈）；
- 卡片点击处理返回 toast dict；**所有异常都在回调内吞掉并打印一行摘要**，不许让 SDK 线程死掉。

### 2.3 `scripts/feishu_gateway.py`
```bash
python scripts/feishu_gateway.py start            # 常驻（长连接）
python scripts/feishu_gateway.py send-test "hi"   # 给引导 chat 发一条文本（自检）
python scripts/feishu_gateway.py show-owner       # 打印已记录的 first sender / allow 配置（不含 secret）
```
- `start`：
  - 构造 `FeishuApi`、`Gateway`（`runner = 真链`、`resolver = 真审批`）；
  - 真链：`client=M1Client(base_url=config.m1_base_url)`；`run_dispatch_guarded(dispatch, dispatch_id=event_id, client=client, fact_log=var/feishu-chain.jsonl, governor=Governor(...), governance_dir=var/governance)`；worker 用 `--worker` 开关（默认不跑 worker，只建 run + 回确认卡；接 worker 需凭据环境，**留给 T11b-3**）；
  - 真审批：按 `v2.chain.resolve_approval` 的真实签名接线（hand 先读代码，不许猜）；
  - 打印启动摘要：`chat 白名单 / owner 白名单 / M1_BASE_URL / 数据目录`（不回显 secret）；
  - 收到 SIGINT 优雅退出。

### 2.4 `tests/unit/test_touch_config.py`（≥5 条）
1. 凭据文件解析（用 tmp 文件，假值）；2. 环境变量覆盖；3. allow 文件解析；4. 引导期只放行 bootstrap chat；5. 缺凭据 ⇒ 明确报错（异常消息含键名，不含值）。

## 3. 判据（真机，逐步贴证据）

### 3.0 T11b-1 交回的两个落差（本单必须处理，回执里各写一行结论）
1. **`resolver` 三参对不上真签名**：`chain.resolve_approval(decision, *, client, run_id, item_id, …)` **不收 `card_id`** ⇒ 适配层必须带上 `run_id`。做法：**按钮 `value` 里增加 `run_id`**（T11a 的 `build_approval_card` 已有 `run_id` 参数但 value 未写入？hand 先看 `cards.py` 实际内容；缺就在本单边界内加，并补一条测试）。
2. **去重表路径必须是绝对路径**：`GatewayConfig.dedupe_path` 缺省相对路径，换 cwd 启动会另起表、去重失效 ⇒ `scripts/feishu_gateway.py` 启动时用 `Path(__file__).resolve().parents[1] / "var" / ...` 覆盖。
3. `v2/touch/__init__.py` 的 `__all__` 收口（加入新模块）——本单边界内含它。
1. `pytest tests -q` 全绿（381+新增，不许红）。
2. `python scripts/feishu_gateway.py start` 起来后日志出现 `connected to wss://`。
3. **我在飞书发一句**「帮我看下今天有没有待办」⇒ 收到**派活确认卡**（含 run_id），M1 `GET /runs/{id}` 能查到该 run。
4. 再点卡片按钮（若有审批卡）⇒ toast 回来；若无审批卡，用 `send-test` 验证出站即可。
5. 同一条消息重投（飞书重试）⇒ 只有 1 个 run（去重文件可证）。
6. 杀掉进程重启 ⇒ 不再重复建 run；`var/feishu-first-sender.json` 记录到 owner open_id。
7. 契约零改动 `git status --porcelain -- vendor` 空。

## 4. 纪律
真机测试**最多连一次**、之后用 `send-test`/单测覆盖；凭据只在内存与 credentials 文件；不 commit/push/改 TASK 状态；遇到错误原样报停。
