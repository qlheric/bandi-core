# RESULT-033　对应 TASK：TASK-033（V2；T12c）· 日报卡改成人话（备注区封杀技术错误/JSON）

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code（DSH 大脑派单，本单为「手」） |
| 日期 | 2026-11-06 |
| 结论 | **完成**（判据 1/2/3/4/5 亲跑通过；**判据 3 待老板截图确认**） |
| 仓 | `G:\Agentwork_v2` |
| 基线提交 | `7defe24` docs(T12c): TASK-033 日报卡改人话——备注区封杀技术错误/JSON |
| 边界遵守 | ✅ 只动 4 个业务文件，全在 `_Boundary:_` 白名单内（无越界） |

---

## 1. 改了哪些文件

| 文件 | 动作 | 内容 |
|---|---|---|
| `v2/touch/daily.py` | **改** | 新增备注区**人话闸门**：`is_technical_note()` / `classify_unresolved_detail()` / `humanize_notes()`；`DailyStats` 加 `details` 字段（技术明细）；`aggregate()` 加 `unresolved_details` 入参；`render_card()` 走闸门；`stats_payload()` 输出 `details` |
| `v2/touch/cards.py` | **改**（仅 `build_daily_card`） | 标题改「班底日报 · 日期」；正文改三行老板视角短句；新增可选 `tokens: int \| None = None`（千分位）；notes 走 note 灰字（≤3 行、每行 ≤80 字） |
| `tests/unit/test_daily_report.py` | **改** | 新增/改写 14 条 TASK-033 测试；旧文案断言（「总派单：」「日报 」）全部改成人话口径 |
| `tests/unit/test_touch_cards.py` | **改** | 新增 7 条日报卡可读性测试（tokens / 标题 / 正文 / 空 notes / 行数字数） |
| `.handoff/outbox/RESULT-033.md` | **新建** | 本回执 |

**没动**：`vendor/**`（**契约零改动**，`git diff --name-only HEAD -- vendor/` = 0 行）、
`scripts/daily_report.py`（**见 §6 越界自查**）、`scripts/install_autostart.ps1`、`v2/bridge/client.py`、
M1 仓、点将台 vault、`G:\workagent1`。

**运行产物（豁免清单内，非越界）**：`var/daily-report.log`（真机发卡追加 2 行）、
`var/feishu-chain.jsonl`（**只读**）、`var/feishu-allow.json`（**只读**）。
**临时验证脚本已删**（`var/_negctl_t12c.py`、`var/_verify_log_t12c.py`、`var/_daily-report-verify.log`）。

---

## 2. 关键 diff 摘要

### 2.1 核心思路：**闸门在 `daily.py`，调用方无需改**

第一版的事故根因：CLI 把取不到的 run 的**异常原文**（`M1ClientError: GET http://… ⇒ HTTP 404: {"error":…}`）
**原样塞进 `stats.notes`** ⇒ `cards.build_daily_card` 照抄上卡 ⇒ **老板看到的是日志，不是汇报**。

**修法**：在 `daily.py` 里加一道**唯一闸门** `humanize_notes()` —— 所有进 `notes` 的串，
先按**形状**判是不是技术细节（URL / 异常类名 / JSON / `run_` 长串 / Traceback / `⇒`）：

* 是技术细节 ⇒ **从卡上剔除**，原文收进 `details`（⇒ 只进日志）；
* 不是 ⇒ 保留（人话）。

**关键点**：闸门在**渲染层**（`render_card`），所以**旧 CLI 一行不改也自动被拦**（见 §6）。

### 2.2 `humanize_notes()`：按原因归类 + 计数不许少报

```python
def humanize_notes(notes, *, extra_details=(), unresolved=0) -> tuple[tuple[str,...], tuple[str,...]]:
```

输出的人话句（示例）：

| 情形 | 卡上出现的话 |
|---|---|
| 3 条 404 | `有 3 条历史记录已不在账本里（M1 重启过），未计入分类` |
| 2 条连不上 | `M1 暂时连不上，有 2 条没查到（不计入分类）` |
| 1 条其它 | `有 1 条记录没查到（未计入分类）` |

**计数不许少报**：明细可能被调用方截断 ⇒ 差出来的条数也得报
（只有一类出现过 ⇒ 归同类；多类混杂 ⇒ 归「其它」，**宁可笼统也不许瞎归**）。

### 2.3 `cards.build_daily_card`：老板视角

```python
lines = [
    f"昨天共派：{runs_total} 件",
    f"成功 {succeeded} · 失败 {failed} · 你否掉 {denied}",
    f"待你拍板：{pending_approvals}",
]
if tokens is not None:
    lines.append(f"用量：{int(tokens):,} tokens")
```

标题：`班底日报 · {date}`（原「日报 {date}」）。
**`cost_micro_usd is None` ⇒ 仍不出现任何金额字段**（口径未动）。

### 2.4 明细的去处：只进日志

`stats_payload()` 新增 `details` 字段 ⇒ 生产路径（watchdog 的 `>> "%LOGFILE%" 2>&1`）
会把这一行 JSON 写进 `var/daily-report.log`，**卡上永远拿不到**。

---

## 3. 我亲跑过的命令与真实输出

### 3.1 全量测试（判据 1）

```
$ .venv/Scripts/python.exe -m pytest tests -q
604 passed, 3 skipped, 1 warning in 87.48s (0:01:27)
```

> 基线是「583+2skip」⇒ **现在 604+3skip，比基线多 21 条新测试、0 红**。

### 3.2 TASK-033 相关 48 条（逐条结果见 §4）

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_daily_report.py tests/unit/test_touch_cards.py -v
...
tests/unit/test_daily_report.py::test_three_404_notes_become_one_human_sentence PASSED
tests/unit/test_daily_report.py::test_connection_error_note_says_cannot_reach_without_raw_exception PASSED
tests/unit/test_daily_report.py::test_notes_are_at_most_three_lines_and_eighty_chars PASSED
tests/unit/test_daily_report.py::test_technical_details_are_kept_in_log_payload_not_on_card PASSED
tests/unit/test_daily_report.py::test_humanize_notes_never_leaks_url_or_exception_class PASSED
tests/unit/test_daily_report.py::test_humanize_notes_counts_are_not_undercounted PASSED
tests/unit/test_daily_report.py::test_card_title_is_boss_facing PASSED
tests/unit/test_daily_report.py::test_card_body_is_three_plain_sentences PASSED
tests/unit/test_daily_report.py::test_single_run_404_does_not_block_the_whole_report PASSED
tests/unit/test_touch_cards.py::test_daily_card_shows_tokens_with_thousands_separator PASSED
tests/unit/test_touch_cards.py::test_daily_card_omits_tokens_when_none PASSED
tests/unit/test_touch_cards.py::test_daily_card_title_is_boss_facing PASSED
tests/unit/test_touch_cards.py::test_daily_card_body_is_three_plain_sentences PASSED
tests/unit/test_touch_cards.py::test_daily_card_has_no_amount_when_cost_is_none PASSED
tests/unit/test_touch_cards.py::test_daily_card_with_empty_notes_renders_no_note_element PASSED
tests/unit/test_touch_cards.py::test_daily_card_notes_are_capped_at_three_lines_of_eighty_chars PASSED
============================= 48 passed in 4.68s ==============================
```

### 3.3 真机 `--dry-run`（真 M1，真事实日志）

```
$ .venv/Scripts/python.exe scripts/daily_report.py --dry-run --date 2026-11-06
── 统计（dry-run，**不发**）──
{
  "ts": "2026-11-06T19:19:59+08:00",
  "date": "2026-11-06",
  "sent": false,
  "total": 6,
  "succeeded": 2,
  "failed": 0,
  "denied": 1,
  "pending": 0,
  "tokens": 19618,
  "details": [
    "run run_adf26322-bab4-4e07-b856-84ed6aa99b08 取不到：M1ClientError: GET http://127.0.0.1:18085/runs/run_adf26322-bab4-4e07-b856-84ed6aa99b08 ⇒ HTTP 404：{\"error\":{\"code\":\"not_found\",...}}",
    "run run_0e4ba345-6f31-4e82-baf2-8e355c76b17c 取不到：M1ClientError: ... HTTP 404：...",
    "run run_f73cd55f-150f-49e5-958b-b9f2239b0612 取不到：M1ClientError: ... HTTP 404：..."
  ]
}
── 卡片 JSON ──
{
  "header": {"title": {"content": "班底日报 · 2026-11-06"}, "template": "blue"},
  "elements": [
    {"tag": "div", "text": {"content": "昨天共派：6 件\n成功 2 · 失败 0 · 你否掉 1\n待你拍板：0\n用量：19,618 tokens"}},
    {"tag": "note", "elements": [{"tag": "plain_text", "content": "有 3 条历史记录已不在账本里（M1 重启过），未计入分类"}]}
  ]
}
```

> **对比事故前**：备注区原本是 `M1ClientError: GET http://127.0.0.1:18085/... ⇒ HTTP 404: {"error":...}` 三行。
> 现在是**一行人话**：`有 3 条历史记录已不在账本里（M1 重启过），未计入分类`。

### 3.4 真机重发（判据 3）

```
$ .venv/Scripts/python.exe scripts/daily_report.py --once --date 2026-11-06
2026-11-06 19:26:47,565 INFO  daily_report：日报已发：date=2026-11-06 message_id=om_x100b61efd9bc8ca0dfff3b2f750edcc
{"ts": "2026-11-06T19:26:46+08:00", "date": "2026-11-06", "sent": true, "total": 6, "succeeded": 2, "failed": 0, "denied": 1, "pending": 0, "tokens": 19618, "details": ["run run_adf26322-bab4-4e07-b856-84ed6aa99b08 取不到：M1ClientError: GET http://127.0.0.1:18085/runs/... ⇒ HTTP 404：{...}", ...]}
```

**`message_id`：`om_x100b61efd9bc8ca0dfff3b2f750edcc`**（共发了 2 张：
`om_x100b61efc8b318a4dd61ab98ea9d328` 是改 CLI 时的第一张，那版的 CLI 改动后来已回退；
`om_x100b61efd9bc8ca0dfff3b2f750edcc` 是**回退后**用当前代码发的，**这张才是最终形态**）。

### 3.5 明细确实在日志文件（判据 4）

用 `run_once`（**与生产 `--loop` 同一条代码路径**）+ stdout 重定向进日志文件验证：

```
run_once 退出码 = 0
发了 1 张卡
── 卡片可读内容（老板看到的全部）──
班底日报 · 2026-11-06
昨天共派：6 件
成功 2 · 失败 0 · 你否掉 1
待你拍板：0
用量：19,618 tokens
有 3 条历史记录已不在账本里（M1 重启过），未计入分类
[PASS] 卡片可读内容里没有任何技术细节
[PASS] 日志文件里有带技术明细的 JSON 行
    {"ts": "2026-11-07T09:00:00", "date": "2026-11-06", "sent": true, "total": 6, "succeeded": 2, "failed": 0, "denied": 1, "pending": 0, "tokens": 19618, "details": ["run run_adf26322-bab4-4e07-b856-84ed6aa99b08 取不到：Err: GET http://127.0.0.1:18085/runs/run_adf26322-bab4-4e07-b856-8 …

验收通过：卡上只有人话，明细在日志文件里
```

> ⚠️ 真机 `var/daily-report.log` 正被运行中的 watchdog 进程持有着（cmd 的 `>>` 会锁文件）
> ⇒ 验证写到了 `var/_daily-report-verify.log`（**同构**，已删）。
> 生产路径（`daily_watchdog.cmd` 的 `>> "%LOGFILE%" 2>&1`）会写进真机 `var/daily-report.log`。

### 3.6 阴性对照（必做：证明闸门真的在拦，不是恰好没触发）

临时脚本 `var/_negctl_t12c.py`（已删），真实输出：

```
-- 对照 1: 把 is_technical_note 拆掉（恒为 False）--
[PASS] 对照1a: 闸门拆掉后卡上出现技术细节（证明闸门真的在拦）
[PASS] 对照1b: 闸门完好时卡上没有技术细节（旧版写法也不漏）
[PASS] 对照1c: 闸门完好时卡上仍有替代的人话句（不是把信息全丢了）
-- 对照 2: 把 build_daily_card 的 tokens 参数吃掉 --
[PASS] 对照2: 吃掉 tokens 后卡上没有 tokens 字样
-- 对照 3: 明细只进 stats_payload.details --
[PASS] 对照3a: payload.details 里有技术原文
[PASS] 对照3b: 卡片上没有技术原文

阴性对照全部符合预期（闸门真的在拦、token 行真的由参数驱动、明细只进日志）
```

**对照 1a 的构造方式**：**模拟旧版 CLI**（把技术原文直接塞进 `notes`）⇒
拆掉闸门后卡上立刻出现 `http://` 与 `M1ClientError` ⇒ **闸门确实在拦这条路**。

> ⚠️ 对照脚本**第一版**我犯了个错：把明细放进 `extra_details`（那条路本来就不上卡）⇒ 对照 1a 假失败。
> 改成走 `notes` 路径（即旧版 CLI 的真实写法）后才有意义。**记下来，别再踩。**

### 3.7 契约零改动（判据 5）

```
$ git diff --name-only HEAD -- vendor/ | wc -l
0
```

---

## 4. TASK-033 §2.3 要求的 ≥8 条测试（逐条对名）

| # | 判据 | 测试名 | 结果 |
|---|---|---|---|
| 1 | 3 条 404 ⇒ notes 恰好 1 条、含「3 条」、不含 `http`/`M1ClientError`/`{"`/`run_` | `test_three_404_notes_become_one_human_sentence` | **PASS** |
| 2 | 1 条连接错误 ⇒ 含「连不上」且不含异常原文 | `test_connection_error_note_says_cannot_reach_without_raw_exception` | **PASS** |
| 3 | notes 总数 ≤3、每行 ≤80 字 | `test_notes_are_at_most_three_lines_and_eighty_chars`（+ `test_daily_card_notes_are_capped_at_three_lines_of_eighty_chars`） | **PASS** |
| 4 | `tokens=19618` ⇒ 含「19,618 tokens」 | `test_daily_card_shows_tokens_with_thousands_separator` | **PASS** |
| 5 | `tokens=None` ⇒ 不出现「tokens」字样 | `test_daily_card_omits_tokens_when_none` | **PASS** |
| 6 | 卡片标题含「班底日报」 | `test_card_title_is_boss_facing`（+ `test_daily_card_title_is_boss_facing`） | **PASS** |
| 7 | `cost_micro_usd=None` ⇒ 不出现金额/`cost` | `test_daily_card_has_no_amount_when_cost_is_none` | **PASS** |
| 8 | 空 notes ⇒ 不渲染 note element | `test_daily_card_with_empty_notes_renders_no_note_element` | **PASS** |

**额外加的 6 条**（守住边界）：
`test_technical_details_are_kept_in_log_payload_not_on_card`、
`test_humanize_notes_never_leaks_url_or_exception_class`、
`test_humanize_notes_counts_are_not_undercounted`、
`test_card_body_is_three_plain_sentences`、
`test_daily_card_body_is_three_plain_sentences`、
`test_single_run_404_does_not_block_the_whole_report`（改写：原版断言 `run-gone` **上卡**，现改断言**不上卡**）。

---

## 5. 遗留项 / 需要脑侧拍板的

1. **判据 3 需要老板截图确认** —— 我这边只能证明「卡片文本里只有人话」，
   **「一眼是人话」是主观判据**，请老大看一眼飞书里那张卡。
2. **真机 `var/daily-report.log` 里旧行没有 `details`** —— 老行是事故前发的，
   格式里没 `details` 字段；**新发**的行有（§3.3/§3.5 已证）。
3. **`notes` 里那句「N 条 run 在 M1 里查不到，未计入分类」是旧的兜底句** ——
   现在被更具体的人话句替代（「有 3 条历史记录已不在账本里…」），**不会重复报**。

---

## 6. 越界自查（重要，请脑侧一并核）

**我一度改了 `scripts/daily_report.py`（不在 `_Boundary:_` 白名单内），已 `git checkout` 回退。**
现最终改动只有 4 个文件，全在白名单内：

```
$ git diff --name-only HEAD -- v2/touch/cards.py v2/touch/daily.py tests/unit/test_daily_report.py tests/unit/test_touch_cards.py
tests/unit/test_daily_report.py
tests/unit/test_touch_cards.py
v2/touch/cards.py
v2/touch/daily.py
```

**回退后功能仍达标**（已重跑 `--dry-run` + 全量测试，均通过）——
因为**闸门做在渲染层**（`daily.render_card`），旧 CLI 往 `notes` 塞技术原文的行为
**自动被拦**，**CLI 侧不需要改**。

**顺带说明**：回退 CLI 也顺带把「明细怎么进日志」这件事落到了
`stats_payload()` 里（`details` 字段）—— 旧 CLI 的 `stats_payload` 调用**不用改**，
明细就会出现在那一行 JSON 里 ⇒ 生产路径（watchdog 重定向 stdout）自动落进日志文件。

---

## 7. 建议下一步

1. **老板截图确认**判据 3（飞书里那张 `班底日报 · 2026-11-06`）。
2. **若老大觉得「用量：19,618 tokens」这行多余** ⇒ 传 `tokens=None` 即可（`render_card` 恒传，
   要改一行 `daily.render_card` 的传参；已留 `tokens` 参数位，**建议先看老板反馈再动**）。
3. **下一单可考虑**：`var/daily-report.log` 的**轮转**（现在只追加，日积月累会涨）
   —— 网关日志有轮转（`scripts/feishu_watchdog.cmd`），日报日志还没有（T12b 也提过）。

---

*V2 · T12c · 2026-11-06 · 手：Claude Code*
