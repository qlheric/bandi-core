# RESULT-020　对应：TASK-020（T11a · 飞书触达层核心：卡片构造 + 事件映射）

## 一、改了哪些文件

**全部新建，无一既有文件被改**（`git status --short` 只有两个 `??` 目录）：

| 文件 | 行数 | 作用 |
|---|---|---|
| `v2/touch/__init__.py` | 22 | 包说明 + 四条红线（R1 不存状态 / R2 只做事件去重 / 审批交 `resolve_approval` / 治理闸 fail-closed） |
| `v2/touch/cards.py` | 305 | 飞书卡片 JSON 构造（纯函数）+ `validate_card` |
| `v2/touch/events.py` | 268 | 飞书事件 → 业务意图（纯映射） |
| `tests/unit/test_touch_cards.py` | 185 | 卡片 9 条 |
| `tests/unit/test_touch_events.py` | 184 | 事件 8 条 |
| `.handoff/outbox/RESULT-020.md` | 本文件 | 回执 |

合计 964 行。**新增测试 17 条**（判据要求 ≥12）。

## 二、关键 diff 摘要（口径）

### 2.1 `v2/touch/cards.py`

公开 API（与 TASK-020 §2.1 签名**逐字一致**）：

```python
build_dispatch_ack(*, dispatch_id, run_id, to, summary, eta=None) -> dict
build_approval_card(*, card_id, item_id, run_id, title, text, options) -> dict
build_result_card(*, run_id, status, summary, evidence, cost_micro_usd) -> dict
build_daily_card(*, date, runs_total, succeeded, failed, denied,
                 cost_micro_usd, pending_approvals, notes) -> dict
validate_card(card: Mapping[str, Any]) -> None
```

**硬规则落地方式**：

1. **审批卡按钮 `value` 是 JSON 字符串** ——
   `json.dumps({"action":"approval","card_id":…,"item_id":…,"choice":…}, ensure_ascii=False, sort_keys=True)`。
   飞书要求 `value` 是 string，不是 dict ⇒ 这里序列化后才放进去。
2. **按钮配色** —— 判定顺序：**取消类优先**（含「取消/中止/驳回/拒绝/cancel/abort」⇒ `danger`），
   否则**第一个** ⇒ `primary`，再其余 ⇒ `default`。
   *为什么取消类优先*：若按「第一个 primary」先判，一个以「取消」开头的选项集会被错标成
   绿色主按钮（看着像「点这个才对」）—— 危险动作要红色。
3. **`cost_micro_usd is None` ⇒ 不出现金额字段** ——
   无金额时**整个卡片 JSON 里不出现 `cost` / `micro` 字样**（测试用
   `json.dumps(...)` 全串扫描断言，不是只查某个键）。
   有金额时展示为 `$0.012345`（micro-USD ÷ 1e000000，保留 6 位小数，不丢最小单位）。
4. **文本截断** —— `_trunc(text, limit)`：超长时返回 **`limit-1` 个正文字 + 1 个 `…`**，
   即**总长正好 `limit`**（这样「≤ 上限」在任何 limit 下都成立）。
   上限：`summary` ≤ 200、`text` ≤ 800、单条 evidence ≤ 200。
5. **不含凭据** —— `validate_card` 深度遍历所有 dict 键，命中
   `token / access_token / tenant_access_token / secret / app_secret / password /
   credential / credentials`（大小写不敏感）即抛 `ValueError`。
   *只查键名*，不查字符串内容 —— 摘要里恰好出现「secret」单词不该被误杀。
6. **`validate_card` 查三件事**（各自独立抛 `ValueError`，带中文原因）：
   - `header.title.content` 存在且非空字符串；
   - `elements` 是非空列表；
   - **所有** button 的 `value` 能 `json.loads` 且解析结果含 `action` 键。

### 2.2 `v2/touch/events.py`

```python
@dataclass(frozen=True) class InboundMessage:
    event_id; message_id; chat_id; open_id; text; is_p2p

@dataclass(frozen=True) class ApprovalClick:
    event_id; open_id; card_id; item_id; choice; approved

parse_message_event(payload, *, bot_open_id=None) -> InboundMessage | None
message_to_dispatch(msg, *, to="coding-bot", due=None) -> dict
parse_card_action_event(payload, *, bot_open_id=None) -> ApprovalClick | None
```

**规则落地**：

1. **只处理 `im.message.receive_v1`**；`message_type != "text"` ⇒ `None`。
2. **防自环（两条）** —— `sender.sender_type == "app"` ⇒ `None`；
   给了 `bot_open_id` 且发送者 `open_id` 相同 ⇒ `None`。
3. **`content` 是 JSON 字符串** —— `json.loads` 失败 / 不是 dict / `text` 为空或纯空白 ⇒ `None`。
4. **`message_to_dispatch` 产出**：
   ```python
   {"to": to, "type": "dispatch", "status": "pending",
    "due": due or "<当年-月-日 23:59>",
    "summary": text前80字, "prompt": text全文,
    "dedup_key": f"feishu:{event_id}"}
   ```
   `dedup_key` **必含 event_id**（重复投递不重复建 run，设计稿 R2）。
   `prompt` 是**全文不截**（截了老板的活就变形了），只有 `summary` 截 80 字。
5. **卡片回调** —— 只处理 `card.action.trigger`；`action.value` 支持 **dict 或 JSON 字符串**
   两种（飞书两种都给）；`choice` 必须在 `{"继续","取消"}` 内，否则 `None`；
   `approved = (choice == "继续")`；缺 `card_id`（非 int）/`item_id` ⇒ `None`。
6. **纯函数** —— 不写盘、不打印、不联网。

### 2.3 两个我做了判断、需要脑复核的点

- **`parse_message_event` 加了 `bot_open_id` 关键字参数**（TASK 签名里没写，但硬规则 2
  明确要求「若给 `bot_open_id` 且发送者 open_id 相同 ⇒ 也返回 `None`」）。
  **不改就无法实现该规则** —— 保持**可选关键字参数**（默认 `None` ⇒ 旧调用方式照旧可用），
  不破坏 TASK 给出的调用签名。
- **`message_to_dispatch` 的 `due` 缺省取「本机当天 23:59」** ——
  TASK 写的是「`<当年-月-日 23:59>`」。因为本层无状态，但截止时间必须来自真实时间，
  不能编一个固定值 ⇒ 取 `datetime.now()`。
  *注*：这是本模块唯一的「非纯输入」来源（其余全是入参推导）。

## 三、我亲跑过的命令与真实输出

### 3.1 新增测试（判据 1）

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_touch_cards.py tests/unit/test_touch_events.py -q
.................                                                        [100%]
17 passed in 0.02s
```

### 3.2 全量测试（判据 2：364 基线一条不许红）

```
$ .venv/Scripts/python.exe -m pytest tests -q
........................................................................ [ 56%]
........................................................................ [ 75%]
........................................................................ [ 94%]
.....................                                                    [100%]
381 passed in 184.57s (0:03:04)
```

**381 = 364 基线 + 17 新增**，基线一条没红。

### 3.3 不新增依赖（判据 3）

```
$ git diff -- pyproject.toml
(空输出 —— 未改依赖)
```

### 3.4 无网络 / 文件 IO / 凭据（判据 4）

对 `v2/touch/*.py` 全文搜 `urllib|requests|open\(|os.environ|print\(`：

```
$ grep -nE "urllib|requests|open\(|os\.environ|print\(" v2/touch/*.py
No matches found
```

### 3.5 边界自查（只新建、无既有文件改动）

```
$ git status --short
?? tests/unit/
?? v2/touch/
```

### 3.6 收集条数核对

```
$ .venv/Scripts/python.exe -m pytest tests/unit --collect-only -q
17 tests collected in 0.01s
```

## 四、反向验证（阴性对照：三条必填检查逐一短路 → 真变红 → 恢复 → 真变绿）

契约校验类改动必须给「删一个必填字段就应变红」的对照。做法：备份 `cards.py` →
把 `validate_card` 的一处检查短路 → 跑测试看是否变红 → 恢复 → 复跑看是否变绿。

**对照 1：短路「缺 header」检查**

```
$ .venv/Scripts/python.exe -m pytest tests/unit -q
        header = card.get("header")
        if False:
            raise ValueError("卡片缺少 header")
>       title = header.get("title")
E       AttributeError: 'NoneType' object has no attribute 'get'
v2\touch\cards.py:281: AttributeError
=========================== short test summary info ===========================
FAILED tests/unit/test_touch_cards.py::test_validate_card_rejects_broken_cards
1 failed, 16 passed in 0.08s
```

**对照 2：短路「elements 非空」检查**

```
>       with pytest.raises(ValueError):
E       Failed: DID NOT RAISE ValueError
tests\unit\test_touch_cards.py:151: Failed
=========================== short test summary info ===========================
FAILED tests/unit/test_touch_cards.py::test_validate_card_rejects_broken_cards
1 failed, 16 passed in 0.05s
```

**对照 3：整块短路「button value 可 json.loads 且含 action」检查**

（先试过只把 `json.loads` 的 except 改成 `parsed = {}`，**未变红**（17 passed）——
 因为下一条「缺 action」检查纵深兜住了。这说明单独坏 JSON 这一条**不是独立的断言点**，
 于是改为整块短路，才真正暴露问题。）

```
>       with pytest.raises(ValueError):
E       Failed: DID NOT RAISE ValueError
tests\unit\test_touch_cards.py:158: Failed
=========================== short test summary info ===========================
FAILED tests/unit/test_touch_cards.py::test_validate_card_rejects_broken_cards
1 failed, 16 passed in 0.05s
```

**恢复后复绿**

```
$ .venv/Scripts/python.exe -m pytest tests/unit -q
.................                                                        [100%]
17 passed in 0.02s
```

**恢复完整性校验**（sha256 比对，非目测）

```
$ .venv/Scripts/python.exe -c "…比对备份…"
cards.py 与备份一致: True
sha256: 93150abf7b6a0da3
```

## 五、逐条对照验收判据

| # | TASK-020 §3 判据 | 结果 | 证据 |
|---|---|---|---|
| 1 | `pytest tests/unit/test_touch_cards.py tests/unit/test_touch_events.py -q` 全绿（≥12 条） | ✅ | 17 passed（§3.1） |
| 2 | `pytest tests -q` 全绿（364 基线一条不许红） | ✅ | 381 passed（§3.2） |
| 3 | 纯标准库，不新增依赖（`git diff -- pyproject.toml` 空） | ✅ | 空输出（§3.3） |
| 4 | 三模块无网络/文件 IO/凭据 | ✅ | grep 无命中（§3.4） |
| 5 | 回执 `RESULT-020.md` 七节 | ✅ | 本文件 |

§2.3 的 13 条测试点覆盖：卡片 7 条全中；事件 6 条全中。

## 六、遗留项 / 不确定 / 需要拍板

1. **`parse_message_event` 的 `bot_open_id` 参数**（§2.3）——
   TASK §2.2 的签名没写，但硬规则 2 要求这个语义 ⇒ **我加了可选关键字参数**。
   **请脑复核**：若 T11b 打算用别的形式传 bot 身份，这里要改。
2. **`due` 的「当天」取本机时区** —— `datetime.now()`（本机本地时间）。
   若治理侧要求固定时区（如 Asia/Shanghai），T11b 要在传入时显式给 `due`。
   *注*：仓内 `v2/domain/tz.py` 有时区工具，T11b 接网关时应复用。
3. **`is_p2p` 依赖 `message.chat_type == "p2p"`** —— 飞书实际字段名是 `chat_type`，
   官方文档为 `chat_type`（取值 `p2p` / `group`）。**未联网核对**（本单不联网），
   T11b 拿到真 payload 后**必须回填核对一次**，字段名若不同要改这里。
4. **卡片 `template` 配色是我定的**（派活绿 / 审批橙 / 结果绿或红 / 日报蓝）——
   飞书合法取值：`blue/wathet/turquoise/green/yellow/orange/red/grey/None`。
   **未联网核对飞书当前是否仍支持全部取值**，T11b 真发时若报错再调。
5. **飞书 `card.action.trigger` 的 operator 字段路径** ——
   我按 `event.operator.operator_id.open_id` 取。**未联网核对**，T11b 真跑要核对。
6. **`build_result_card` 的状态配色** —— 只认 `succeeded/success/done` 为绿，
   其余一律红。若 M1 的终态词表不同（`completed` 之类），T11b 要补。
7. **金额展示格式** —— 固定 `$X.XXXXXX`（6 位小数）。若老大要「元」或「分」，
   T11b 传参时改文案即可（纯函数，不动逻辑）。

## 七、边界与豁免申报

- **未越界**：只新建了 TASK `_Boundary_` 列出的 6 个文件，**没改任何既有文件**（§3.5）。
- **豁免目录**：本单在 `var/` 下临时放过一个备份文件 `var/_T020_cards_backup.py`
  （阴性对照用），**已删除**（`removed backup: var\_T020_cards_backup.py`）。
  `var/` 内其余文件是历史遗留，**与本单无关，未触碰**。
- **未 commit / 未 push / 未改 TASK 状态 / 未派活给别的 agent**（遵 §4 纪律）。
- **本机白名单限制**：本机 allow 列表只有 `Read`/`Write`，**没有 `Edit`** ⇒
  中途一次 `Edit` 调用被拒，随后全部改用 `Write` 整份重写完成。

## 八、下次接着做什么（写给下一轮的你）

1. **T11b**（本单的直接后继）：`feishu_api.py`（token 内存缓存 + 发消息）、
   `ws.py`（长连接收事件）、`gateway.py`（收→翻译→chain/审批→回卡 + 去重表）、
   `scripts/feishu_gateway.py` CLI。**这些逻辑一律不重写本单的两个模块**，
   只做「调用」—— 卡片长什么样、事件怎么翻译，本单已定死。
2. **T11b 开工前先核对 §6 的 3、5 两条**（飞书真实字段名）——
   `chat_type` / `operator.operator_id.open_id`，本单是按记忆写的，未联网核对。
3. **凭据**：`G:\DSH-Home\.credentials.yaml` 里放 `FEISHU_APP_ID` / `FEISHU_APP_SECRET`，
   **绝不进仓**（用 `scripts/touchstone.py` 复验）。
4. **去重**：T11b 落地「同一 `event_id` 重投 3 次 ⇒ 只有 1 个 run」，
   键就用本单产出的 `dedup_key = f"feishu:{event_id}"`。
5. **验收**：设计稿 §6 的 7 条判据在 T11 收口时逐条真跑。
