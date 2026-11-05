# RESULT-023　对应 TASK-023（T11b-3：引导期「认领即用」）

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-11-06 |
| 结论 | **代码层完成**（代码 + 测试 + 阴性对照 + 演练全绿）；**真机判据留给脑侧**（判据 3 需要老大在飞书里发一句） |

---

## 0. 一句话

引导期（owner 名单空 + 引导会话）老板的**第一条消息直接派活**：记 first-sender、
发一次「已认领」提示、回派活确认卡；锁白名单后引导通道自动关闭。
**没改 `scripts/feishu_gateway.py`**（它不在边界内）—— 网关从 `dedupe_path` 的父目录反推 `data_dir`。

---

## 1. 改了哪些文件

| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `v2/touch/config.py` | 新增引导期三件套：`is_bootstrap_session`/`is_bootstrap`、`record_first_sender`（幂等 + `others[]` 追加 + chat_id 回填）、`claim_bootstrap`（`claimed_at`/`claimed_by`/`notice_sent_at` 标记）；新增 `FirstSenderRecord`/`ClaimResult` 两个 dataclass；新增 `mask_open_id` 脱敏 | +335 / -13 |
| `v2/touch/gateway.py` | 鉴权顺序改为「owner → 引导期放行 → 拒绝」；`handle_message` 引导期认领 + 一次性提示；`handle_card_action` 引导期放行；`GatewayConfig` 加 `data_dir`/`bootstrap_chat_id` 两个**可选**字段（老造法一字不变） | +147 / -12 |
| `scripts/feishu_allow.py` | 新增 `--show`（只读打印，不含 secret）；open_id 一律只显示**前 8 位**；`--confirm` 后提示**需要重启网关** | +106 / -14 |
| `tests/unit/test_touch_config.py` | 追加 15 条（引导期判定 A / 幂等与不覆盖 B / 一次性标记 C / 脱敏 D） | +228 / -5 |
| `tests/unit/test_touch_gateway.py` | 追加 15 条（TASK §2.4 的 6 条 + 补充 9 条） | +356 / -2 |

**未改**：`scripts/feishu_gateway.py`、`v2/touch/events.py`、`v2/touch/cards.py`、`v2/touch/ws.py`、任何契约文件。

### 边界外副产品（**申报**）

`var/` 下的三个探针脚本（`.handoff` 与 `var/` 按豁免清单不算越界，但必须申报）：

- `var/t11b3_negctl.py` —— 阴性对照脚本（改坏 ⇒ 变红 ⇒ 还原 ⇒ 变绿）；
- `var/t11b3_e2e_dryrun.py` —— 端到端演练（假 api + 假 runner，**不碰真飞书**）；
- `var/t11b3_wiring_probe.py` —— 接线探针（验「不改 `feishu_gateway.py` 也能认引导期」）。

**`var/feishu-first-sender.json` 已删除**（我为验证 `--show` 造的假 open_id 记录，**不能让假数据留在真机要用的文件里**）。

---

## 2. 关键 diff 摘要

### 2.1 `v2/touch/config.py` —— 引导期判定与认领

```python
def is_bootstrap_session(*, owner_open_ids, chat_id, data_dir, bootstrap_chat_id="") -> bool:
    if owner_open_ids:
        return False                       # 名单非空 ⇒ 引导通道关闭（锁死生效）
    bootstrap = str(bootstrap_chat_id or "") or (read_bootstrap_chat_id(data_dir) or "")
    return bool(bootstrap) and str(chat_id) == bootstrap
```

```python
def record_first_sender(data_dir, open_id, *, chat_id="", at="") -> FirstSenderRecord:
    path = first_sender_file(data_dir)
    payload = _read_first_sender_payload(path)
    if not payload:
        payload = {"open_id": str(open_id), "chat_id": str(chat_id), "at": str(at)}
        _write_first_sender_payload(path, payload)
        return FirstSenderRecord(..., is_new=True, is_owner=True, ...)
    owner = str(payload.get("open_id") or "")
    others = [str(item) for item in (payload.get("others") or []) if str(item)]
    if str(open_id) == owner:
        # 同一个 open_id ⇒ 幂等（不重写，不改主人字段）。
        # **例外**：记录的 chat_id 是空的（卡片点击先到）⇒ 这次补上。
        if chat_id and not str(payload.get("chat_id") or ""):
            payload["chat_id"] = str(chat_id)
            _write_first_sender_payload(path, payload)
        return FirstSenderRecord(..., is_owner=True, ...)
    # 不同 open_id ⇒ 追加到 others + 警告，**绝不覆盖**原记录
    ...
```

```python
def claim_bootstrap(data_dir, open_id, *, chat_id="", at="", with_notice=False) -> ClaimResult:
    record = record_first_sender(data_dir, open_id, chat_id=chat_id, at=at)
    ...
    if with_notice and not str(payload.get("notice_sent_at") or ""):
        payload["notice_sent_at"] = str(at); changed = True; notice = True
    if not str(payload.get("claimed_at") or ""):
        payload["claimed_at"] = str(at); payload["claimed_by"] = str(open_id); changed = True
    if changed: _write_first_sender_payload(path, payload)
    return ClaimResult(record=record, first_time=record.is_new, notice=notice, claimed_by=...)
```

### 2.2 `v2/touch/gateway.py` —— 鉴权顺序

```python
# 1. 鉴权（**在最前**：不认识的人连去重表都不该占位）
bootstrap_claimed = False
if msg.open_id not in self._config.owner_open_ids:
    if not self._config.is_bootstrap(msg.chat_id):
        self._safe_send_text(msg.chat_id, "无权限：只有指定的人能下指令。")
        return {"status": "rejected", "reason": "not_owner"}
    # 引导期 ⇒ 认领（记首个发送者 + 标记认领 + 一次性提示）
    self._claim_bootstrap(msg.chat_id, msg.open_id, with_notice=True)
    bootstrap_claimed = True
```

```python
# 引导会话 / 首个发送者文件的位置 —— 从 dedupe_path 的父目录反推
@property
def effective_data_dir(self) -> Path:
    if self.data_dir is not None:
        return Path(self.data_dir)
    return Path(self.dedupe_path).parent
```

### 2.3 `v2/touch/gateway.py` —— 卡片点击（**没有 chat_id**）

```python
if click.open_id not in self._config.owner_open_ids:
    if not self._config.bootstrap_open:
        return {"type": TOAST_ERROR, "content": "无权限"}
    # 引导期 ⇒ 记 first-sender（认领）；**不发**「已认领」提示
    # （点击没有 chat_id ⇒ 提示发不出去 ⇒ 不能吃 `notice_sent_at`）
    self._claim_bootstrap("", click.open_id, with_notice=False)
```

---

## 3. 我亲跑过的自测（真实输出）

### 3.1 全量测试（432 基线一条不许红）

```
$ .venv/Scripts/python.exe -m pytest tests -q
..............................                                           [100%]
============================== warnings summary ===============================
tests/unit/test_touch_config.py::test_flatten_message_event_reads_sdk_object
  G:\Agentwork_v2\.venv\Lib\site-packages\lark_oapi\ws\pb\google\protobuf\internal\well_known_types.py:91: DeprecationWarning: datetime.datetime.utcfromtimestamp() is deprecated and scheduled for removal in a future version. Use timezone-aware objects to represent datetimes in UTC: `datetime.datetime.fromtimestamp(timestamp, datetime.UTC)`.
    _EPOCH_DATETIME_NAIVE = datetime.datetime.utcfromtimestamp(0)

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
462 passed, 1 warning in 203.86s (0:03:23)
```

**462 passed = 432 基线 + 30 新增**，零红。（那 1 条 warning 是 SDK 的 `DeprecationWarning`，与本单无关。）

### 3.2 触达层单测

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_touch_config.py tests/unit/test_touch_gateway.py -q
........................................................................ [ 88%]
.........                                                                  [100%]
81 passed, 1 warning in 3.32s
```

### 3.3 阴性对照（4 处全部「改坏⇒红、还原⇒绿」）

```
$ .venv/Scripts/python.exe var/t11b3_negctl.py
======================================================================
[对照] 对照 1：is_bootstrap 恒 False
======================================================================
  改坏后退出码=1 => 红 [OK]
    FAILED tests/unit/test_touch_gateway.py::test_bootstrap_message_is_accepted_and_records_first_sender
  还原后退出码=0 => 绿 [OK]

======================================================================
[对照] 对照 2：owner 非空也放行
======================================================================
  改坏后退出码=1 => 红 [OK]
    FAILED tests/unit/test_touch_gateway.py::test_locked_allowlist_blocks_bootstrap_chat
  还原后退出码=0 => 绿 [OK]

======================================================================
[对照] 对照 3：静默覆盖首个发送者
======================================================================
  改坏后退出码=1 => 红 [OK]
    FAILED tests/unit/test_touch_config.py::test_record_first_sender_different_open_id_appends_to_others
  还原后退出码=0 => 绿 [OK]

======================================================================
[对照] 对照 4：提示每次都发
======================================================================
  改坏后退出码=1 => 红 [OK]
    FAILED tests/unit/test_touch_gateway.py::test_second_bootstrap_message_does_not_repeat_claim_notice
  还原后退出码=0 => 绿 [OK]

======================================================================
[汇总]
======================================================================
  [OK] 对照 1：is_bootstrap 恒 False => 引导期消息被拒（应变红）
  [OK] 对照 2：owner 非空也放行引导期 => 锁死后仍能派单（应变红）
  [OK] 对照 3：record_first_sender 静默覆盖 => 主人被顶掉（应变红）
  [OK] 对照 4：认领提示每次都发 => 刷屏（应变红）

总判定：全部对照通过（每一处都测得住）
```

### 3.4 端到端演练（假 api + 假 runner，**不碰真飞书**）

```
$ .venv/Scripts/python.exe var/t11b3_e2e_dryrun.py
── 步骤 1：引导会话第一条消息（老板）──
  status=dispatched  bootstrap_claimed=True  run_id=run-1
  发出的文本：[('oc_bootstrap_dry', '已认领：这个会话已绑定为老板的指令入口（后续可用 scripts/feishu_allow.py --confirm 锁死）')]
  发出的卡片数：1  标题='已接单 evt-1 · run run-1'
  first-sender 文件：open_id=ou_boss_dry  chat_id=oc_bootstrap_dry
  认领标记：claimed_by=ou_boss_dry  notice_sent_at=2026-11-06T05:43:14

── 步骤 2：引导会话第二条消息 ──
  status=dispatched  run_id=run-2
  累计发出的文本数（应仍为 1）：1
  累计发出的卡片数（应为 2）：2
  累计建 run 数（应为 2）：2

── 步骤 3：非引导会话（陌生人）──
  status=rejected  reason=not_owner
  累计建 run 数（应仍为 2）：2

── 步骤 4：锁白名单后（owner 非空）引导会话也该被拒 ──
  status=rejected  reason=not_owner
  累计建 run 数（应仍为 2）：2

  最终发出的文本（3 条：认领提示 + 两条无权限）：[('oc_bootstrap_dry', '已认领：这个会话已绑定为老板的指令入口（后续可用 scripts/feishu_allow.py --confirm 锁死）'), ('oc_other', '无权限：只有指定的人能下指令。'), ('oc_bootstrap_dry', '无权限：只有指定的人能下指令。')]

总判定：演练通过 [OK]
```

### 3.5 接线探针（**不改** `scripts/feishu_gateway.py` 也能认引导期）

```
$ .venv/Scripts/python.exe var/t11b3_wiring_probe.py
── 接线探针（照抄 feishu_gateway.py 的 GatewayConfig 造法）──
  dedupe_path            = G:\Agentwork_v2\var\feishu-events.jsonl
  effective_data_dir     = G:\Agentwork_v2\var
  effective_bootstrap_id = oc_7e3388c2860f665ff82ef8f6a4234384
  引导会话文件存在？      True
  is_bootstrap(引导会话)  = True
  is_bootstrap(别的会话)  = False
  bootstrap_open（点击用）= True

总判定：接线正确 [OK]
```

### 3.6 契约零改动

```
$ .venv/Scripts/python.exe scripts/check_contract_drift.py
OK: 34 ���ļ��� FREEZE.sha256 һ�£�autoloop-contract 11��djt-contract 4��m1-contract 19��
```

（原文是 GBK 乱码，含义：**34 个文件与 FREEZE.sha256 一致；autoloop-contract 11 条、djt-contract 4 条、m1-contract 19 条。**）

### 3.7 `feishu_allow.py --show`（判据 2）

```
$ .venv/Scripts/python.exe scripts/feishu_allow.py --show
── 白名单文件（不含 secret）──
  文件：G:\Agentwork_v2\var\feishu-allow.json
  （文件不存在 ⇒ 两个名单都空 ⇒ 引导期）
── 首个发送者记录 ──
  文件：G:\Agentwork_v2\var\feishu-first-sender.json
  （还没有记录 ⇒ 引导期第一条消息到达后自动写入）
── 引导会话 ──
  chat_id：oc_7e3388c2860f665ff82ef8f6a4234384
```

**无 secret、无完整 open_id。**

### 3.8 `feishu_allow.py` 干跑（不写盘；open_id 只显示前 8 位）

```
$ .venv/Scripts/python.exe scripts/feishu_allow.py
首个发送者记录：
  open_id：ou_TESTf…
  chat_id：oc_test
将要写入 G:\Agentwork_v2\var\feishu-allow.json
{
  "owner_open_ids": [
    "ou_TESTf…"
  ],
  "allowed_chat_ids": [
    "oc_test"
  ]
}

（**没写盘** —— 确认 open_id 是老大自己的之后，加 --confirm 重跑）
```

（这条用的是我临时造的**假** open_id `ou_TESTfakeopenid1234567890`；验完**已删除** `var/feishu-first-sender.json`。）

---

## 4. 逐条对照验收判据

### TASK §2.4 的 6 条测试

| # | 判据 | 我的结果 | 证据 |
|---|---|---|---|
| 1 | owner 空 + bootstrap chat ⇒ 消息被接受、runner 被调 1 次、first-sender 写入 | ✅ | `test_bootstrap_message_is_accepted_and_records_first_sender` |
| 2 | owner 空 + 非 bootstrap chat ⇒ 仍「无权限」、runner 0 次 | ✅ | `test_non_bootstrap_chat_is_still_rejected` |
| 3 | 第二条 bootstrap 消息 ⇒ 不重复写 first-sender、不再发「已认领」、仍正常派单 | ✅ | `test_second_bootstrap_message_does_not_repeat_claim_notice` |
| 4 | owner 非空 + bootstrap chat + owner 名单不含该 sender ⇒ 拒绝（锁死生效） | ✅ | `test_locked_allowlist_blocks_bootstrap_chat` |
| 5 | 卡片点击：owner 空 + bootstrap ⇒ resolver 被调；非 bootstrap ⇒ toast error | ✅ | `test_card_action_in_bootstrap_calls_resolver` / `test_card_action_without_bootstrap_chat_is_toast_error` / `test_card_action_locked_allowlist_is_toast_error` |
| 6 | `record_first_sender` 遇到**不同** open_id ⇒ 追加到 `others` 且不覆盖原 owner（警告） | ✅ | `test_record_first_sender_appends_other_open_id_without_overwriting` / `test_record_first_sender_different_open_id_appends_to_others` |

（**新增 30 条**测试，比要求的 6 条多 —— 多出来的都是补漏：认领标记只发一次、卡片路径不许白吃标记、chat_id 回填、写盘失败不拖垮业务、去重在引导期照样生效、脱敏工具、锁白名单后卡片也拒。）

### TASK §3 的 4 条判据

| # | 判据 | 我的结果 | 证据 |
|---|---|---|---|
| 1 | `pytest tests -q` 全绿（432 基线一条不许红） | ✅ **462 passed** | §3.1 |
| 2 | `python scripts/feishu_allow.py --show` 能打印当前配置（不含 secret） | ✅ | §3.7 |
| 3 | **真机**：重启网关 ⇒ 老大发一句 ⇒ 收到「已认领」+ 派活确认卡；M1 `GET /runs/{id}` 查得到 run；`var/feishu-first-sender.json` 有 open_id | ⏳ **未做 —— 需要老大在飞书里发一句**（我没有飞书客户端） | 见 §5 第 1 条 |
| 4 | 契约零改动 | ✅ | §3.6（34 文件与 FREEZE 一致） |

---

## 5. 遗留 / 不确定 / 需要拍板

1. **【要脑侧做】真机判据 3**：代码层已验到「假 api + 假 runner」的全链路（§3.4），但**真飞书 + 真 M1** 那一跳我没法自己跑 —— 需要脑侧重启网关后老大发一句。**判据 3 的四个观察点**：
   - 飞书收到「已认领：这个会话已绑定为老板的指令入口…」；
   - 随后收到**派活确认卡**（标题「已接单 …」）；
   - `GET http://127.0.0.1:18085/runs/{id}` 能查到 run；
   - `var/feishu-first-sender.json` 里有 open_id（贴**前 8 位**即可）。

2. **【改了行为，请脑侧知情】网关的启动摘要**（`scripts/feishu_gateway.py` 的 WARNING 行）**没改** —— 它还写着「owner 白名单是空的 ⇒ 任何人的消息都会被『无权限』挡住」。这句话**现在不准确了**：引导会话的第一条消息会被放行并认领。`scripts/feishu_gateway.py` **不在本单边界内**，我没动它。**建议下单一并修**（或者脑侧拍板「这句日志留着也行」）。

3. **【口径说明，不是 bug】卡片点击的引导期判定是粗口径**：`events.ApprovalClick` **不带 chat_id**（`v2/touch/events.py` 不在边界内）⇒ 卡片点击只能按「owner 空 **且** 引导会话已配置」放行，**不做会话级校验**。⇒ 引导期里**任何会话**的卡片点击都能过。影响面：引导期只有老板一个会话（`var/feishu-bootstrap-chat.txt` 只记了一个 chat_id），锁白名单后立刻收紧（owner 非空 ⇒ 一律「无权限」）。**如果老大要求卡片也严格按会话判**，需要把 `chat_id` 加进 `ApprovalClick` ⇒ 那要改 `events.py` + `ws.py`（都在边界外）⇒ **需要单独一单**。

4. **【边界说明】`scripts/feishu_gateway.py` 的入站闸仍然在网关之前调 `record_first_sender`** —— 那不是我加的，是 T11b-2 就有的。它会先建好记录文件 ⇒ 所以「首次认领」**不能**用「文件是不是刚建」判断 ⇒ 我用了独立的 `notice_sent_at` 标记（`tests/unit/test_touch_config.py::test_claim_bootstrap_notice_still_sent_when_file_already_existed` 专门测这条）。

5. **【我自查出并修掉的两个真机隐患】**（写在这里，免得脑侧以为是新需求）：
   - **卡片点击会白吃「已认领」提示标记**：卡片路径没有 chat_id ⇒ 提示发不出去 ⇒ 若照 T11b-2 的写法 `with_notice=True`，`notice_sent_at` 就被白白吃掉 ⇒ **老板第一条消息永远看不到提示**。已改成卡片路径传 `with_notice=False`（`test_card_action_does_not_consume_claim_notice_marker`）。
   - **卡片先到、消息后到 ⇒ 老板被当成「别人」**：卡片路径记的 `chat_id` 是空的 ⇒ 消息到来时主人是同一个人但 chat_id 不同 ⇒ 会进 `others[]`。已加**同 open_id 的 chat_id 回填**（`record_first_sender` 里「唯一例外」分支）+ `test_card_action_first_then_message_keeps_same_sender` / `test_record_first_sender_backfills_missing_chat_id`。

6. **【没做】`--confirm` 的真写盘我没跑**（会往 `var/feishu-allow.json` 写进**假的** open_id，污染真机状态）⇒ 只验了干跑路径（§3.8）+ 代码分支。真机时老大跑 `--confirm` 之后需要**重启网关**（脚本里已打印这条提示）。

7. **【没做】worker / `--worker` 路径没碰**（T11b-3 任务卡没要求）。

---

## 6. 建议下一步

- **脑侧重启网关 + 老大飞书发一句** ⇒ 走完判据 3（§5 第 1 条）。
- 判据 3 过了之后：老大确认 open_id 是自己的 ⇒ `python scripts/feishu_allow.py --confirm` ⇒ **重启网关** ⇒ 引导通道关闭（验证：陌生人发消息 ⇒ 「无权限」）。
- **单独一单**修 `scripts/feishu_gateway.py` 的启动摘要措辞（§5 第 2 条）。
- 如果要做**卡片级会话校验**，单独一单加 `ApprovalClick.chat_id`（§5 第 3 条）。

---

## 7. 下次接着做什么（**写给下一轮的你**）

> 这一节是**你的收工记忆**。

- **做到哪了**：T11b-3 代码层完成 —— 引导期「认领即用」全套（`v2/touch/config.py` 引导期三件套 + `v2/touch/gateway.py` 鉴权顺序 + `scripts/feishu_allow.py --show`）+ 30 条新测试 + 4 处阴性对照 + 端到端演练 + 接线探针。`pytest tests -q` ⇒ **462 passed**。**只差真机那一跳**（要老大在飞书发一句）。

- **下一步第一件事**：等脑侧通知真机结果。若真机红了，**先查这三条**：
  1. `var/gateway-run.log` 里有没有「引导期认领」那行 WARNING（没有 ⇒ 消息**没进门**，看入站闸）；
  2. `var/feishu-first-sender.json` 里有没有 `claimed_by`（没有 ⇒ 认领没跑）；
  3. 网关是不是用**旧代码**起的（`owner` 空 + 引导会话 ⇒ 现在**应该**放行；若还是「无权限」⇒ 进程没重启）。

- **要绕开的坑**：
  - **`scripts/feishu_gateway.py` 不在边界内** —— 它只给了 `GatewayConfig(owner_open_ids, dedupe_path)` ⇒ 引导会话/记录文件的位置**只能从 `dedupe_path` 的父目录反推**（`GatewayConfig.effective_data_dir`）。要改它的造法得开新单。
  - **`events.ApprovalClick` 不带 chat_id**（`events.py` 不在边界内）⇒ 卡片路径没法做会话级校验，且**没 chat_id 就发不出提示** ⇒ 必须 `with_notice=False`。
  - **Windows 终端是 GBK** —— 探针脚本里 `print` 走 `⇒` / `✅` 会抛 `UnicodeEncodeError` ⇒ 脚本开头要 `_force_utf8_stdout()`（`var/t11b3_negctl.py` 里有现成的，照抄）。
  - **`Edit` 工具在本机要权限** —— 改已存在的文件用 `Write` **整份重写**（本机 allow 列表只有 `Read`/`Write`）。
  - **`record_first_sender` 的返回值不再是裸 `Path`** —— 是 `FirstSenderRecord`（但**兼容** `path.exists()` / `str(path)` / `Path(result)`，所以 `scripts/feishu_gateway.py` 里那句 `if path.exists():` 照旧能用）。

---

*手 · T11b-3 · 2026-11-06 · 未 commit / 未 push / 未改 TASK 状态*
