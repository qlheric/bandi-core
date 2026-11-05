# RESULT-021　对应 TASK-021

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-11-06 |
| 结论 | 完成 |

## 1. 改了哪些文件

| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `v2/touch/feishu_api.py` | **新建**。`FeishuApi`（`send_text`/`send_card`/`_tenant_token`）+ `FeishuApiError(code, msg)`；传输可注入（`transport` 参数），默认走 `urllib`；token 只存内存、提前 60s 刷新 | 约 245 |
| `v2/touch/gateway.py` | **新建**。`GatewayConfig`（`owner_open_ids`/`default_to`/`dedupe_path`）+ `Gateway`（`handle_message`/`handle_card_action`）；鉴权、双键去重、派单、异常吞掉、点击必返 toast；去重表追加 + `os.fsync` | 约 225 |
| `tests/unit/test_touch_gateway.py` | **新建**。19 条测试（判据要求的 12 条 + 7 条补充） | 约 440 |
| `.handoff/outbox/RESULT-021.md` | **新建**。本回执 | — |

**未改动**（边界外，一律没碰）：`v2/touch/cards.py`、`v2/touch/events.py`、`v2/touch/__init__.py`、既有测试、`pyproject.toml`、`vendor/**`。
（`v2/touch/__init__.py` 的 `__all__` 没动 —— TASK-021 的 `_Boundary_` 不含它；新模块按需 `from v2.touch import cards, events` 导入即可，T11b-2 若要收口 `__all__` 请在大脑那边派。）

## 2. 关键 diff 摘要

### 2.1 `feishu_api.py` —— 传输注入 + 内存 token

```python
Transport = Callable[[str, dict, "str | None"], dict]

class FeishuApi:
    def __init__(self, app_id, app_secret, *, timeout_s=10.0, transport: Transport | None = None):
        self._transport = transport if transport is not None else self._urllib_transport
        self._token: str | None = None          # token 只在内存
        self._token_expire_at: float = 0.0

    def _tenant_token(self) -> str:
        now = time.monotonic()
        if self._token is not None and now < self._token_expire_at:
            return self._token                   # ← 复用（提前 60s 过期）
        ...
        self._token_expire_at = time.monotonic() + max(ttl_s - TOKEN_REFRESH_MARGIN_S, 0.0)
        return token

    def send_text(self, chat_id, text) -> str:
        content = json.dumps({"text": str(text)}, ensure_ascii=False)   # ← content 是 JSON 字符串
        return self._send(chat_id, "text", content)

    def send_card(self, chat_id, card) -> str:
        content = json.dumps(card, ensure_ascii=False)                 # ← 同上
        return self._send(chat_id, "interactive", content)
```

失败统一抛 `FeishuApiError(code, msg)`，`str(exc)` 里**必含 code**；`repr(FeishuApi)` 只有 `app_id` 与 `token_cached`（**不回显 secret / token**）。

### 2.2 `gateway.py` —— 五条行为

```python
# 1. 鉴权（最前）
if msg.open_id not in self._config.owner_open_ids:
    self._safe_send_text(msg.chat_id, "无权限：只有指定的人能下指令。")
    return {"status": "rejected", "reason": "not_owner"}

# 2. 去重（双键）
keys = self._message_keys(msg)          # ("event:<event_id>", "message:<message_id>")
seen = self._seen_keys()
if any(key in seen for key in keys):
    return {"status": "duplicate", ...}

# 3. 先落账再派单（追加 + fsync）
self._append_keys(keys)

# 4. 派单（runner 抛异常 ⇒ 不向飞书抛）
try:
    result = self._runner(dispatch, msg.event_id)
except Exception as exc:
    self._safe_send_text(msg.chat_id, f"失败：{exc}（已记录）")
    return {"status": "failed", ...}

# 5. 回派活确认卡
ack = cards.build_dispatch_ack(dispatch_id=..., run_id=..., to=..., summary=...)
ack_sent = self._safe_send_card(msg.chat_id, ack)
```

`handle_card_action` **任何路径都返回 dict**（白名单外 / resolver 抛异常 / 成功 三条路都有返回值）——
这是真机「按钮一直转圈」的根因，单测第 9 条专门锁它。

`_seen_keys()` 读去重表时**坏行跳过**（`json.loads` 失败只 `continue`），文件不存在 ⇒ 空集。

## 3. 我亲跑过的自测（真实输出）

### 3.1 基线（改动前）

```
$ .venv/Scripts/python.exe -m pytest tests -q
........................................................................ [ 56%]
........................................................................ [ 75%]
........................................................................ [ 94%]
.....................                                                    [100%]
381 passed in 218.09s (0:03:38)
```

### 3.2 新增单测

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_touch_gateway.py -q
...................                                                      [100%]
19 passed in 0.11s
```

### 3.3 全量回归（改动后）

```
$ .venv/Scripts/python.exe -m pytest tests -q
........................................................................ [ 72%]
........................................................................ [ 90%]
........................................                                 [100%]
400 passed in 198.08s (0:03:18)
```

**381 基线一条没红**（381 → 400，多出的 19 条全是本单新增）。

### 3.4 反向验证（阴性对照）：改坏代码 ⇒ 必须变红

**(a) 去掉去重判断**（`gateway.py` 里把 `seen = self._seen_keys()` 那段注掉）：

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_touch_gateway.py -q
E       AssertionError: assert 'dispatched' == 'duplicate'
E         - duplicate
E         + dispatched
tests\unit\test_touch_gateway.py:397: AssertionError
=========================== short test summary info ===========================
FAILED tests/unit/test_touch_gateway.py::test_same_event_id_twice_is_duplicate
FAILED tests/unit/test_touch_gateway.py::test_same_message_id_different_event_id_is_duplicate
FAILED tests/unit/test_touch_gateway.py::test_runner_exception_sends_failure_text_and_does_not_raise
FAILED tests/unit/test_touch_gateway.py::test_broken_dedupe_line_is_skipped_and_known_key_still_deduped
4 failed, 15 passed in 0.14s
```

**(b) `handle_card_action` 白名单外返回 `None`**（真机按钮转圈根因）：

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_touch_gateway.py -q
        boom_toast = boom_gw.handle_card_action(_click())
        for toast in (ok_toast, denied_toast, boom_toast):
>           assert toast is not None
E           assert None is not None
tests\unit\test_touch_gateway.py:277: AssertionError
=========================== short test summary info ===========================
FAILED tests/unit/test_touch_gateway.py::test_card_action_non_owner_toast_error_no_resolver
FAILED tests/unit/test_touch_gateway.py::test_card_action_always_returns_non_none_dict
2 failed, 17 passed in 0.15s
```

**(c) token 不查缓存**（每次都去取 token）：

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_touch_gateway.py -q
        token_calls = [c for c in calls if c[0] == feishu_api.TOKEN_URL]
>       assert len(token_calls) == 1
E       AssertionError: assert 2 == 1
tests\unit\test_touch_gateway.py:305: AssertionError
=========================== short test summary info ===========================
FAILED tests/unit/test_touch_gateway.py::test_card_action_non_owner_toast_error_no_resolver
FAILED tests/unit/test_touch_gateway.py::test_card_action_always_returns_non_none_dict
FAILED tests/unit/test_touch_gateway.py::test_feishu_api_token_is_reused_and_content_is_json_string
3 failed, 16 passed in 0.28s
```

**恢复全部改动后变绿**（三处临时改动已全部还原，源码与交付版一致）：

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_touch_gateway.py -q
...................                                                      [100%]
19 passed in 0.11s
```

### 3.5 越界检查

```
$ git status --short
?? .handoff/inbox/TASK-022.md
?? tests/unit/test_touch_gateway.py
?? v2/touch/feishu_api.py
?? v2/touch/gateway.py
```

只有本单允许的新建文件 + 大脑新投的 `TASK-022.md`（**不是我建的**，是它自己出现在 inbox 的，未改未读入业务）。
**没有**任何对既有文件的修改 ⇒ `cards.py`/`events.py`/既有测试/契约/vendor 全未动。

### 3.6 纯标准库检查（判据 3）

```
$ grep -rn "import\|from" v2/touch/feishu_api.py v2/touch/gateway.py | grep -E "^\S+:[0-9]+:(import|from)"
v2/touch/feishu_api.py:26:from __future__ import annotations
v2/touch/feishu_api.py:28:import json
v2/touch/feishu_api.py:29:import time
v2/touch/feishu_api.py:30:import urllib.error
v2/touch/feishu_api.py:31:import urllib.request
v2/touch/feishu_api.py:32:from typing import Any, Callable, Mapping
v2/touch/gateway.py:27:from __future__ import annotations
v2/touch/gateway.py:29:import json
v2/touch/gateway.py:30:import os
v2/touch/gateway.py:31:from dataclasses import dataclass
v2/touch/gateway.py:32:from datetime import datetime
v2/touch/gateway.py:33:from pathlib import Path
v2/touch/gateway.py:34:from typing import Any, Callable, Mapping
v2/touch/gateway.py:36:from v2.touch import cards, events
```

`feishu_api.py` **不 import `lark_oapi`**；`gateway.py` **零网络 import**（这两条另有 AST 级的单测守着，
不是靠 grep 关键词 —— 第一版我用 grep 时被文档字符串里的 "lark_oapi" 字样误伤，已改成 AST 解析 import 节点）。

## 4. 逐条对照验收判据

### 4.1 TASK §3 验收判据（4 条）

| # | 判据 | 我的结果 | 证据 |
|---|---|---|---|
| 1 | `pytest tests/unit/test_touch_gateway.py -q` 全绿（≥12 条） | ✅ 19 条全绿 | §3.2 |
| 2 | `pytest tests -q` 全绿（381 基线一条不许红） | ✅ 400 passed，零红 | §3.3 |
| 3 | 纯标准库（`feishu_api.py` 不 import lark_oapi；`gateway.py` 不 import 网络） | ✅ 见 import 清单 + AST 单测 | §3.6、`test_gateway_module_has_no_network_import`、`test_feishu_api_module_does_not_import_lark_oapi` |
| 4 | 回执七节，含「每条用例 ↔ 需求」对照 | ✅ 本文件 §1–§7；用例对照见 §4.2 | — |

### 4.2 TASK §2.3 每条用例 ↔ 需求对照（12 条必做 + 7 条补充）

| # | 需求 | 测试函数 | 结果 |
|---|---|---|---|
| 1 | 白名单内消息 ⇒ runner 1 次 + 派活确认卡 + dispatch 状态 | `test_owner_message_dispatches_and_sends_ack_card` | ✅ |
| 2 | 白名单外 ⇒ 不发卡、runner 0 次、发「无权限」文本 | `test_non_owner_message_rejected_without_dispatch` | ✅ |
| 3 | 同一 event_id 两次 ⇒ 第二次 duplicate、runner 仍 1 次 | `test_same_event_id_twice_is_duplicate` | ✅ |
| 4 | 不同 event_id 同 message_id ⇒ duplicate（双键去重） | `test_same_message_id_different_event_id_is_duplicate` | ✅ |
| 5 | runner 抛异常 ⇒ 发失败文本、不抛、记录继续可用 | `test_runner_exception_sends_failure_text_and_does_not_raise` | ✅ |
| 6 | 点击「继续」⇒ resolver(card_id,item_id,True) + toast success 含「继续」 | `test_card_action_continue_calls_resolver_true` | ✅ |
| 7 | 点击「取消」⇒ resolver(...,False) | `test_card_action_cancel_calls_resolver_false` | ✅ |
| 8 | 点击者不在白名单 ⇒ resolver 未调、toast error「无权限」 | `test_card_action_non_owner_toast_error_no_resolver` | ✅ |
| 9 | `handle_card_action` 返回**非 None dict**（按钮转圈根因回归） | `test_card_action_always_returns_non_none_dict` | ✅（覆盖三条路径：成功/无权限/resolver 抛异常） |
| 10 | feishu_api：token 复用（transport 只回一次 token） | `test_feishu_api_token_is_reused_and_content_is_json_string` | ✅（顺带断言 content 是 JSON 字符串） |
| 11 | feishu_api：`code != 0` ⇒ `FeishuApiError`，消息含 code | `test_feishu_api_nonzero_code_raises_with_code` | ✅ |
| 12 | 去重文件坏行 ⇒ 不崩（跳过该行）仍能判重已有键 | `test_broken_dedupe_line_is_skipped_and_known_key_still_deduped` | ✅ |
| +13 | 发卡片时 content 也是 JSON 字符串 | `test_feishu_api_send_card_content_is_json_string` | ✅ 补充 |
| +14 | 取 token 失败也抛 `FeishuApiError` | `test_feishu_api_token_error_raises` | ✅ 补充 |
| +15 | repr 不泄 secret | `test_feishu_api_does_not_leak_secret_in_repr` | ✅ 补充 |
| +16 | 去重表按追加写，每条消息两行（event + message） | `test_dedupe_file_written_with_both_keys_and_fsync` | ✅ 补充 |
| +17 | 飞书发不出去（API 抛异常）⇒ 业务照跑、不往上抛 | `test_send_failure_does_not_break_business` | ✅ 补充 |
| +18 | `gateway.py` 零网络 import（AST 级） | `test_gateway_module_has_no_network_import` | ✅ 补充 |
| +19 | `feishu_api.py` 只许标准库（AST 级） | `test_feishu_api_module_does_not_import_lark_oapi` | ✅ 补充 |

### 4.3 TASK §2.2 行为条款对照（6 条）

| # | 条款 | 落点 | 结果 |
|---|---|---|---|
| 1 | 鉴权：不在白名单 ⇒ 回「无权限」+ `{"status":"rejected"}`，不建 run | `handle_message` 开头 | ✅ |
| 2 | 去重：event_id/message_id 出现过 ⇒ `{"status":"duplicate"}`，不再派单 | `_seen_keys` + 双键 | ✅ |
| 3 | 派单：`message_to_dispatch` → `runner(dispatch, event_id)` → 成功后 `send_card(build_dispatch_ack(...))` | `handle_message` 步骤 3–5 | ✅ |
| 4 | 异常：runner 抛异常 ⇒ 发失败文本，**不向飞书抛** | `handle_message` 的 `except Exception` | ✅ |
| 5 | 卡片点击：白名单外 toast error；白名单内调 resolver 并返 toast；**必返 dict** | `handle_card_action` | ✅ |
| 6 | 去重写入用**追加 + fsync** | `_append_keys`（`open("a")` + `flush` + `os.fsync`） | ✅ |

## 5. 遗留 / 不确定 / 需要拍板

1. **`v2/touch/__init__.py` 的 `__all__` 没加 `feishu_api` / `gateway`** ——
   TASK-021 的 `_Boundary_` 只列了 `feishu_api.py` / `gateway.py` / 两个测试文件，
   **不含 `__init__.py`**，所以我**没碰**。若大脑希望 `from v2.touch import gateway` 这种写法更顺，
   请在下一单把 `__init__.py` 加进边界。
2. **`handle_message` 的返回类型标成 `dict | None`，但实现里所有路径都返回 dict** ——
   保留 `| None` 是为了对齐 TASK §2.2 给的签名（`def handle_message(self, msg) -> dict | None`）。
   **不需要拍板**，只是提醒 T11b-2 接线时别按「可能是 None」写多余的空判断。
3. **`runner` / `resolver` 的真实返回值形状没在本单定死** ——
   本单是注入式的假函数；T11b-2 接真链时，`run_dispatch_guarded` 返回的键是
   `{"needs_approval", "ask", "card_id", "run_id", "item_id", "hit"}`，
   **注意它没有 `dispatch_id` / `eta`** ⇒ 我的确认卡会把 `dispatch_id` 退化成 `event_id`、`eta` 省略。
   这是**有意的降级**（不编数据），但 T11b-2 接真链后建议在大脑那边确认这算不算要修。
4. **`resolve_approval` 的真实签名与 TASK §2.2 的 `resolver(card_id, item_id, approved)` 三参不一致** ——
   真签名是 `resolve_approval(decision, *, client, run_id, item_id, context_store, ...)`，
   **没有 `card_id` 参数**（`card_id` 是结果里的一个字段，不是入参）。
   所以 T11b-2 里那个适配层（把 `(card_id, item_id, approved)` 转成真调用）**必然要另存 run_id 上下文**。
   我在 TASK-022 任务卡里也写了「不许猜」，建议 T11b-2 明确这个上下文怎么带（飞书 `value` 里塞 run_id？）。
5. **真机一次都没连** —— 按 TASK §3「本单不连真飞书」的要求，全部用假 transport / 假 api 覆盖。

## 6. 建议下一步

1. **T11b-2 接线时优先解决 §5.4 的 `resolver` 签名落差**：
   飞书按钮 `value` 里现在只有 `{"action","card_id","item_id","choice"}`，
   要调 `resolve_approval` 就得知道 `run_id` ⇒ 建议 T11a 的 `build_approval_card` 之后
   由 T11b-2 在发卡时把 `run_id` 也塞进 `value`（本单**没改** `cards.py`，边界外）。
2. **`dispatch_id` 的来源**：真链 `run_dispatch_guarded(dispatch, dispatch_id=event_id, ...)` ⇒
   确认卡的 `dispatch_id` 用 `event_id` 兜底是可接受的；但若点将台有独立的派单 id 生成器，
   建议 T11b-2 显式传。
3. **去重表位置**：`GatewayConfig.dedupe_path` 缺省 `var/feishu-events.jsonl`（相对路径）——
   T11b-2 的 CLI 里**建议覆盖成绝对路径**（`config.data_dir` 下），否则「从别的 cwd 启动」会另起一张表 ⇒ 去重失效。
   这是**真会踩的坑**，写在这里给下一单。
4. **`var/` 目录**：本单测试全用 `tmp_path`，没在仓里落任何 `var/` 产物。

## 7. 下次接着做什么（**写给下一轮的你**）

> 这一节是**你的收工记忆**。写三样：① 我做到哪了 ② 下一步第一件事是什么 ③ 有什么坑要绕开。

- **做到哪了**：TASK-021（T11b-1）已完成并验收 ——
  `v2/touch/feishu_api.py`（发送抽象，传输注入）、`v2/touch/gateway.py`（网关逻辑，全注入）
  两个新模块 + `tests/unit/test_touch_gateway.py`（19 条）。**381 → 400 全绿**，
  三组阴性对照（去重/返回 None/token 缓存）都验过「改坏⇒红、还原⇒绿」。
  回执在本文件。**未 commit**（按纪律手不 commit）。
- **下一步第一件事**：TASK-022（T11b-2）—— 读 `.handoff/inbox/TASK-022.md`，
  新建 `v2/touch/config.py`（凭据解析 + allow 文件 + 引导期 bootstrap chat）、
  `v2/touch/ws.py`（`lark_oapi.ws.Client`，**参数必须关键字**）、
  `scripts/feishu_gateway.py`（`start`/`send-test`/`show-owner`），
  并**只小改** `v2/touch/gateway.py` 把注入点接到真实现（**不改已验收行为**）。
  第一件事具体是：**先用 `vars()` 探明本机 `lark_oapi` SDK 的事件对象结构**，
  再写适配层 —— TASK-022 §2.2 明写「先用 `vars()`/`__dict__` 探明结构，不许猜」。
- **要绕开的坑**：
  1. **`resolver` 签名落差**（见 §5.4）：`resolve_approval` 不收 `card_id`，要另带 `run_id` 上下文 ——
     别硬凑，先在大脑那边定方案（建议塞进按钮 `value`）。
  2. **去重表用相对路径会因 cwd 不同而失效** —— CLI 里一律用绝对路径。
  3. **`lark_oapi.ws.Client` 的参数必须用关键字**（真机踩过），`log_level` 用 SDK 的 `lark.LogLevel` 枚举。
  4. **回调必须返回值** —— 返回 `None` ⇒ 真机按钮一直转圈；本单已用单测锁死，别在 T11b-2 接线时改丢。
  5. **本机 allow 列表里只有 `Read`/`Write`，没有 `Edit`** —— 改已有文件用 `Write` 整份重写。
  6. **判据命令用 `G:/Agentwork_v2/.venv/Scripts/python.exe`（正斜杠、不带 `./`）**，否则会被权限拦。
  7. **`tests` 全量跑要 3 分多钟** —— 放后台跑，别卡前台 120s 超时。
