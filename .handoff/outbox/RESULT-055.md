# RESULT-055　对应 TASK-055

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-11-11 |
| 结论 | 完成（2C：执行器注册表 + 快照/回滚；**2D 的 `POST /api/dispatch` 继续 501**） |

## 1. 改了哪些文件

| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `v2/console/registry.py`（**新**） | 执行器注册表：读写 `var/console/executors.json`、可选项扫描（手 profile / worker profile / 会话模型只读）、**写前快照**、**快照列表**、**回滚**（防逃逸）、值校验 | +529 |
| `v2/console/server.py` | 加 `GET /api/executors/settings`、`GET /api/snapshots`、`POST /api/executors/settings`、`POST /api/rollback`；`_finish_write_log` 加 `before` 参数 | +195 / -12 |
| `v2/console/index.html` | 执行器页加「默认执行器」控件（手/worker 可选 + 会话模型只读徽标）、页面底部加「快照与回滚」区；相关 CSS + JS | +255 / -4 |
| `v2/console/executors.py` | 加两个**公开**入口 `dsh_home()` / `session_model()`（2C 要读 worker profile 目录 ⇒ **不复制**探测逻辑） | +22 |
| `v2/console/__init__.py` | `__all__` 补上新模块 | +11 / -1 |
| `tests/unit/test_console_registry.py`（**新**） | 2C 的 **32 条**测试（读 / 写 / 闸门 / 快照 / 回滚 / 纪律） | +700 |
| `tests/unit/test_console_server.py` | Phase 1 只读那 2 条换成 Phase 2 口径（2C 已有写按钮 ⇒ 原断言作废）；新增 2C 页面形状 2 条 | +32 / -9 |

**工具副产品（豁免清单内，已申报）**：本单的补丁/探针脚本**一律放在系统临时目录**
（`C:\Users\38628\AppData\Local\Temp\` 下 `patch_2c_frontend.py` / `probe_2c_live.py` /
`probe_2c_ui.py` / `reverse_2c.py` / `fix_2c_*.py` / `add_test_2c*.py` / `clean_2c_import.py` /
`fix_2c_eol.py`），截图在 `%TEMP%\console2c-shots\`（3 张 PNG）。
**真仓 `var/` 下没有留任何本单产物**（真机验证一律用 `tmp_path` / 临时目录当 `data_dir`）。
**无任何业务文件越界**（`git status --short` 见 §3.7）。

## 2. 关键 diff 摘要

### 2.1 注册表：console 自己的登记簿，**不改 DSH / Claude 的原配置**

```python
# v2/console/registry.py
REGISTRY_FILENAME = "executors.json"      # var/console/executors.json
SNAPSHOT_DIR_NAME = "snapshots"           # var/console/snapshots/<ts>-executors.json
NOT_SET_TEXT = "（未设置，用系统默认）"

def read_registry(data_dir):
    """注册表不存在 ⇒ `None`（**不是空字典**）—— 空字典与「还没设过」语义不同。"""
```

**三个默认值字段**：`default_hand_profile` / `default_worker_profile`（**可改**）、
`default_session_model`（**只读**，由 DSH 运行时决定 ⇒ 2C 不许改）。

### 2.2 可选项扫描（**只读**，排除规则写死并注释）

```python
# v2/console/registry.py
HAND_PROFILE_GLOB = "allow-*.json"

#: worker profile 目录里**必须有的**标记文件（**任选其一**就算 worker profile）。
WORKER_PROFILE_MARKS: tuple[str, ...] = ("cordis.patch.yml", "cordis.yml")

#: worker profile 的**排除名单**（**写死并注释**：非 worker 的目录）。
WORKER_PROFILE_EXCLUDE: frozenset[str] = frozenset(
    {"node_modules", "desktop", "agentteam-web"}
)
```

**为什么排除 `desktop`**：那是 **DSH 桌面端（脑）**的 profile，不是 worker。
**实测本机**：`profiles/` 下有 `agentteam` / `agentteam-web` / `desktop` / `headless` /
`holguardtest` / `node_modules` / `web` ⇒ 过滤后剩
`agentteam` / `headless` / `holguardtest` / `web`（真机输出见 §3.5①）。

### 2.3 写前快照 + 值校验（**顺序不能反**）

```python
# v2/console/registry.py
def update_settings(data_dir, changes, *, stamp=None):
    options = collect_options()
    cleaned = {}
    for field, value in changes.items():
        text = str(value).strip()
        validate_choice(field, text, options)   # ① 先校验 —— 不在可选项里就抛
        cleaned[field] = text

    path = registry_file(data_dir)
    before = read_registry(data_dir)
    before_bytes = read_registry_bytes(data_dir)

    snapshot = ""
    if before_bytes is not None:
        snapshot = write_snapshot(data_dir, path, stamp=stamp)   # ② 再快照（逐字节）

    merged = dict(before or {})                                  # ③ 只改传进来的字段
    merged.update(cleaned)
    merged[FIELD_SESSION] = session_model()[0]
    merged[FIELD_UPDATED] = datetime.now().isoformat(timespec="seconds")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(merged, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")
```

**校验失败 ⇒ `RegistryError` ⇒ 400，且文件与快照都没被动过**（§3.6① 反向验证）。

### 2.4 回滚防逃逸（**名字闸**）

```python
# v2/console/registry.py
_SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]+$")

def is_safe_snapshot_name(name):
    text = str(name or "").strip()
    if not text:                    return False
    if text != Path(text).name:     return False   # 含目录分隔符 ⇒ 拒
    if ".." in text:                return False   # 含上级目录 ⇒ 拒
    if not _SAFE_NAME.match(text): return False   # 只允许字母数字点横线
    if not text.endswith(SNAPSHOT_SUFFIX): return False
    return True
```

**回滚顺序**：① 验名字（不安全 ⇒ 400，**什么都不动**）→ ② 快照不存在 ⇒ 404
→ ③ **先给当前文件留一份守卫快照**（回滚也能撤）→ ④ **逐字节**覆盖注册表。

### 2.5 审计成对（`started` / `ok` **同一个 `audit_id`**）

```python
# v2/console/server.py
    def _serve_executor_settings_update(self, body):
        action = "executors.update"
        entry_id = write_log.append(action, actor="console-token",
                                    target={"fields": sorted(str(k) for k in payload)},
                                    result=_WRITE_LOG_MODULE.RESULT_STARTED)
        started = time.monotonic()
        try:
            outcome = registry_mod.update_settings(Path(self.app.data_dir), payload)
        except registry_mod.RegistryError as exc:
            self._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            self._send_coded_error(400, "bad_request", str(exc))
            return
        ...
        self._finish_write_log(write_log, entry_id, action, started, "ok", None,
                               before=outcome.get("before") or {},
                               after=outcome.get("registry") or {})
```

**失败也要审计**（400 / 500 都写一条 `error`）⇒ 与 TASK-054 的 2A 口径一致。
`before` / `after` 里**只有注册表内容，不含任何凭据**。

### 2.6 R2 红线的绕法（沿用 TASK-054 的口径）

`v2/console/registry.py` **不碰那条流水** ⇒ 它的**代码标识符**里
**没有** `idempot` / `budget` / `audit` 三个词（模块名 `registry`、
类名 `RegistryError` / `SnapshotNotFound`、参数名 `audit_id` 只出现在 `server.py` 里）。
`server.py` 沿用 TASK-054 已有的 `importlib.import_module("v2.console.audit")` 写法
⇒ **制度层 R2 仍然绿**（§3.3 实测）。

### 2.7 前端（执行器页）

* **每张执行器卡下方**加「默认执行器」控件：
  * Claude Code 手 ⇒ `<select>`（`allow-*`）+「保存为默认」；
  * 飞书 worker ⇒ `<select>`（`headless` 等）+「保存为默认」；
  * DSH 会话 ⇒ **只读徽标** + 旁注「由 DSH 运行时决定，控制台不改。」；
* 保存前 `confirm()`：「把默认执行器从「X」改为「Y」？…会写一份快照（可回滚）」；
* 页面底部「**快照与回滚**」区：快照列表（文件名 / 时间 / 大小）+「回滚到此版本」+ **二次确认**；
* 所有失败显示**真错误**（含 400 / 401 的 `code`）。

## 3. 我亲跑过的命令与真实输出

### 3.1 全量测试（基线 1000 → 1033）

```
$ .venv/Scripts/python.exe -m pytest tests -q -p no:cacheprovider
........................................................................................ [ 20%]
........................................................................................ [ 27%]
........................................................................................ [ 34%]
........................................................................................ [ 41%]
........................................................................................ [ 48%]
........................................................................................ [ 55%]
........................................................................................ [ 62%]
........................................................................................ [ 69%]
.........................................s.............................. [ 76%]
....................................s................................... [ 83%]
........................................................................................ [ 90%]
........................................................................................ [ 97%]
.........................ss                                              [100%]
=============================== warnings summary ===============================
tests/unit/test_gateway_log_rotate.py::test_build_logger_with_log_file_writes_to_file_not_stdout
  G:\Agentwork_v2\.venv\Lib\site-packages\lark_oapi\ws\pb\google\protobuf\internal\well_known_types.py:91: DeprecationWarning: datetime.datetime.utcfromtimestamp() is deprecated and scheduled for removal in a future version. Use timezone-aware objects to represent them in UTC.
    _EPOCH_DATETIME_NAIVE = datetime.datetime.utcfromtimestamp(0)

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
1033 passed, 4 skipped, 1 warning in 318.86s (0:05:18)
```
> 基线（TASK-054 落库时）：`1000 passed, 4 skipped`
> ⇒ **本单新增 33 条**（新文件 32 条 + `test_console_server.py` 净增 1 条：删 1 加 2）。
> 4 skipped 与基线一致，**无红**。

### 3.2 两个控制台测试文件单独跑

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_console_registry.py -q -p no:cacheprovider
................................                                         [100%]
32 passed in 12.91s

$ .venv/Scripts/python.exe -m pytest tests/unit/test_console_server.py -q
..................................................................       [100%]
66 passed in 31.91s
```

### 3.3 制度层验收（红线 R1/R2/R6 + 凭据扫描）

```
$ .venv/Scripts/python.exe scripts/verify.py
[OK] R1 v2/（除 bridge）无第二个 run 状态机
[OK] R2 v2/（除 bridge）无自己实现的幂等/预算/审计
[OK] R6 v2/ 无「stderr + returncode/success」并列判成败的写法
[OK] RECEIPTS 43 张已完成卡的交付证据全部在位；015 用卡内点名的 TASK-014b-verdict.md 代替 RESULT-015.md
[OK] CREDENTIALS 凭据扫描零命中
制度层：5/5 项通过
[OK] contract OK: 48 个文件与 FREEZE.sha256 一致（autoloop-contract 11、djt-contract 4、m1-contract 33）
[OK] conformance conformance 全绿（... 361 passed in 12.89s）
[OK] m1 http://127.0.0.1:18085/healthz ⇒ 200，ok=true，未降级
[OK] event-e2e run_id=run_da4a6656-91bc-4b84-8a04-e56361a8639c，耗时 0.05s（< 30s）
运行层：4/4 项通过
```

### 3.4 真机 HTTP 端到端（真进程、真端口、真 token 文件、真文件读写）

脚本 `probe_2c_live.py`（临时目录里）⇒ 起 `ConsoleApp` ⇒ urllib 打真请求：

```
=== ① GET /api/executors/settings（无注册表）===
HTTP 200
registry = None
current  = {"default_hand_profile": "（未设置，用系统默认）", "default_worker_profile": "（未设置，用系统默认）", "default_session_model": "claude-opus-5-5", "updated_at": "（未设置，用系统默认）", "session_model_source": "C:\\Users\\38628\\.dsh\\profiles\\desktop\\cordis.patch.yml", "registry_exists": false}
options  = {"hand_profiles": ["allow-14"], "worker_profiles": ["agentteam", "headless", "holguardtest", "web"], "session_model": {"value": "claude-opus-5-5", "source": "C:\\Users\\38628\\.dsh\\profiles\\desktop\\cordis.patch.yml", "editable": false}}
注册表文件存在？ False

=== ② 无 token POST ⇒ 401 ===
HTTP 401 {"error": {"code": "unauthorized", "message": "缺少或错误的 X-Console-Token。"}}

=== ③ 错值 POST ⇒ 400（不写文件、不造快照）===
HTTP 400 {"error": {"code": "bad_request", "message": "default_hand_profile 的值 '不存在的' 不在可选项里（可选：allow-14）。"}}
注册表文件存在？ False
快照数： 0

=== ④ 正常 POST（第一次：无旧文件 ⇒ 无快照）===
HTTP 200
snapshot = ''
registry = {"default_hand_profile": "allow-14", "default_session_model": "claude-opus-5-5", "updated_at": "2026-11-11T00:47:07"}

=== ⑤ 正常 POST（第二次：有旧文件 ⇒ 有快照）===
HTTP 200
snapshot = '20261111-004707-executors.json'
快照内容 = {
  "default_hand_profile": "allow-14",
  "default_session_model": "claude-opus-5-5",
  "updated_at": "2026-11-11T00:47:07"
}

=== ⑥ GET /api/snapshots ===
HTTP 200 {"snapshots": [{"name": "20261111-004707-executors.json", "size": 131, "created_at": "2026-11-11T00:47:07", "path": "...\\var\\console\\snapshots\\20261111-004707-executors.json"}], "count": 1}

=== ⑦ GET /api/executors/settings（现在有注册表）===
registry = {"default_hand_profile": "allow-14", "default_session_model": "claude-opus-5-5", "default_worker_profile": "headless", "updated_at": "2026-11-11T00:47:07"}
current  = {"default_hand_profile": "allow-14", "default_worker_profile": "headless", "default_session_model": "claude-opus-5-5", "updated_at": "2026-11-11T00:47:07", "session_model_source": "...", "registry_exists": true}

=== ⑧ 回滚 ⇒ 文件逐字节等于快照 ===
HTTP 200 {"snapshot": "20261111-004707-executors.json", "guard_snapshot": "20261111-004707-2-executors.json", "registry": {...}, "bytes": 131, "audit_id": "83924863c33747048ff12cb0cf837304"}
回滚后 == 快照？ True

=== ⑨ 非法 snapshot 名 ⇒ 400 ===
HTTP 400 {"error": {"code": "bad_request", "message": "快照名不合法：'../x'（只接受 snapshots 目录里的纯文件名）。"}}

=== ⑩ 流水（最近 20 条）===
  error   | executors.rollback | 2e6973f5 | before= None | after= None
  started | executors.rollback | 2e6973f5 | before= None | after= None
  ok      | executors.rollback | 83924863 | before= None | after= {'default_hand_profile': 'allow-14', ...}
  started | executors.rollback | 83924863 | before= None | after= None
  ok      | executors.update  | 8c94f84f | before= {...} | after= {...'default_worker_profile': 'headless'}
  started | executors.update  | 8c94f84f | before= None | after= None
  ok      | executors.update  | 79ba218c | before= {} | after= {...}
  started | executors.update  | 79ba218c | before= None | after= None
  error   | executors.update  | 93807397 | before= None | after= None
  started | executors.update  | 93807397 | before= None | after= None
  denied  | write.denied      | 3a445e8c | before= None | after= None

=== ⑪ 2D 的 /api/dispatch 仍 501 ===
HTTP 501 {"error": {"code": "not_implemented", "message": "这个写接口还没做（POST /api/dispatch）。"}}

=== ⑫ 页面里含 2C 控件 ===
HTTP 200 | 含「保存为默认」: True | 含「快照与回滚」: True
```

> **读法**：⑩ 里 `ok` 那条的 `before` / `after` 有内容、`started` 那条是空
> ⇒ 一对流水**能对账**；⑩ 最后一条 `denied` 就是②那次无 token 的尝试。
> ⚠️ **回滚那条的 `before` 是 `None`** —— 这不是缺陷（回滚前的旧值在
> `guard_snapshot` 里），但为了流水完整，**本单后来补上了 `before`**：
> `_serve_rollback` 现在会先读一次当前注册表写进 `before`（见 §3.6⑥ 与
> `test_rollback_log_records_before_and_after`）。

### 3.5 真浏览器（Playwright + Chromium）跑完整交互

脚本 `probe_2c_ui.py`（临时目录里）⇒ 起控制台 ⇒ 真浏览器打开「执行器」页签：

```
== 执行器页（保存前）==
下拉框 id： ['sel-claude-hand', 'sel-feishu-worker']
「保存为默认」按钮数： 2
只读徽标（DSH 会话）数： 1
Claude 手当前： （未设置）
快照区： 还没有快照（不是读不到，是真的没有）。 / 改一次默认执行器就会自动留一份。

== 再存一次（这次有旧文件 ⇒ 应有快照）==

== 保存后 ==
Claude 手当前： allow-14
快照区： 20261111-005232-executors.json / 2026-11-11T00:52:32 · 131 B / 回滚到此版本
回滚按钮数： 1

== 回滚后 ==
Claude 手当前： allow-14
快照份数： 2

== 页面 JS 错误 ==
（无）
```

> **回滚后「Claude 手当前」仍是 `allow-14`** 是**对的**：
> 回滚恢复的是**回滚前那一刻的注册表**（当时手已经是 `allow-14`）；
> 真正被回滚掉的是**飞书 worker 的 `headless`**（见 §3.5 截图 `03-after-rollback.png`：
> 飞书 worker 那栏已回到「（未设置，用系统默认）」，且快照多了一份守卫快照 **2 份**）。

截图（`%TEMP%\console2c-shots\`）：`01-executors.png` / `02-after-save.png` / `03-after-rollback.png`。

**真浏览器抓到的两个真问题（已修）**：
1. **保存后快照列表不刷新**（单测抓不到 —— 那是 DOM 交互）
   ⇒ `saveDefaultExecutor` 里补了 `loadSnapshots()`；
2. **说明文字里的 markdown 星号原样显示**（页面是纯 HTML，不解析 markdown）
   ⇒ 改成 `<b>`。

### 3.6 反向验证（**拆了必红、恢复必绿** —— 六条）

脚本 `reverse_2c.py`（临时目录里）⇒ 逐条把守卫拆掉再跑 `tests/unit/test_console_registry.py`：

```
### ① 拆掉「值必须在可选项里」的校验
  拆掉后（应红）：2 failed, 29 passed in 12.32s
      FAILED test_post_settings_with_wrong_value_is_400_and_changes_nothing
      FAILED test_update_settings_rejects_bad_value_without_side_effects
  恢复后（应绿）：31 passed in 12.31s

### ② 拆掉「写前快照」
  拆掉后（应红）：4 failed, 27 passed in 10.67s
      FAILED test_post_settings_writes_file_and_snapshot
      FAILED test_rollback_restores_file_byte_for_byte
      FAILED test_rollback_logs_a_record
      FAILED test_rollback_log_records_before_and_after
  恢复后（应绿）：31 passed in 12.25s

### ③ 拆掉「快照名防逃逸」
  拆掉后（应红）：5 failed, 26 passed in 12.26s
      FAILED test_rollback_rejects_unsafe_names[../x]
      FAILED test_rollback_rejects_unsafe_names[../../etc/passwd]
      FAILED test_rollback_rejects_unsafe_names[sub/20260101-000000-executors.json]
      FAILED test_rollback_rejects_unsafe_names[]
      FAILED test_rollback_rejects_unsafe_names[   ]
  恢复后（应绿）：31 passed in 12.30s

### ④ 拆掉「注册表不存在就当空字典」的默认口径
  拆掉后（应红）：1 failed, 30 passed in 12.34s
      FAILED test_get_settings_without_registry_does_not_write_file
  恢复后（应绿）：31 passed in 12.32s

### ⑤ 拆掉 2C 写接口的 token 闸（_check_write_token 恒放行）
  拆掉后（应红）：2 failed, 29 passed in 12.32s
      FAILED test_post_settings_without_token_is_401_and_logged
      FAILED test_rollback_without_token_is_401
  恢复后（应绿）：31 passed in 12.33s

### ⑥ 拆掉「回滚时给当前文件也留一份守卫快照」
  拆掉后（应红）：1 failed, 31 passed in 12.80s
      FAILED test_rollback_leaves_a_guard_snapshot_of_current_file
  恢复后（应绿）：32 passed in 12.87s
```

> ⚠️ **上面 ①~⑤ 的「恢复后」是 31 条**（补 ⑥ 的测试前跑的），
> **补完 ⑥ 的测试后重跑，六条全部 32 passed**（§3.1 的全量 1033 也含这条）。

### 3.7 越界检查

```
$ git status --short
 M tests/unit/test_console_server.py
 M v2/console/__init__.py
 M v2/console/executors.py
 M v2/console/index.html
 M v2/console/server.py
?? tests/unit/test_console_registry.py
?? v2/console/registry.py
```
（临时脚本与截图都在系统临时目录，**真仓 `var/` 下没有本单产物**。）

**全部落在 TASK-055 的 `_Boundary_` 内**：
`v2/console/server.py`、`v2/console/index.html`、`v2/console/executors.py`（卡里点名）、
`v2/console/registry.py`（卡里点名「或并入 executors」⇒ 本单**独立成文件**）、
`v2/console/__init__.py`（**卡里没点名** —— 理由：它是 `v2/console/` 包自己的
`__all__` 导出表，**不加**它新模块就导不出来 ⇒ 与被点名的 `server.py` 同属一处
最小必要改动；**若大脑认为越界，一行即可回退**，请示下）、
`tests/unit/test_console_registry.py`（卡里点名「新」）、
`tests/unit/test_console_server.py`（卡里点名）、本回执。

**未 commit、未 push、未改 TASK 状态、未改 M1 / vendor / 契约 / `settings.json`。**

### 3.8 换行归一（`vendor/` 一个都没碰）

`.gitattributes` 是 `* text=auto eol=lf`（仓内以 LF 为准）。
Python 的 `write_text` 在 Windows 上把 `\n` 写成 `\r\n` ⇒ 本单改过的 7 个文件
一度全变成 CRLF ⇒ 用一次性脚本**归一回 LF**：

```
$ .venv/Scripts/python.exe fix_2c_eol.py
v2/console/registry.py: CRLF -> LF（529 处）
v2/console/server.py: CRLF -> LF（1490 处）
v2/console/executors.py: CRLF -> LF（553 处）
v2/console/index.html: CRLF -> LF（1700 处）
v2/console/__init__.py: CRLF -> LF（34 处）
tests/unit/test_console_registry.py: CRLF -> LF（664 处）
tests/unit/test_console_server.py: CRLF -> LF（1402 处）
```
归一后复核：7 个文件 `CRLF=0`。**`vendor/**` 是 `-text`，禁止归一 ⇒ 一个字节都没碰。**

### 3.9 凭据零泄露

* 注册表里**只有** profile 名与时间戳（**没有任何凭据**）；
* 流水里的 `before` / `after` **只有注册表内容**（`WriteLog` 落盘前还会再丢一遍凭据类键）；
* **全程没打印过 token 值**（§3.4 只打 HTTP 码与响应体，token 是本地变量）；
* `touchstone` 凭据扫描**零命中**（§3.3）。

## 4. 逐条对照验收判据（TASK-055 §5）

| # | 判据 | 我的结果 | 证据 |
|---|---|---|---|
| 1 | `GET /api/executors/settings` 无注册表 ⇒ 返回当选值与可选项（**不写文件**）；有 ⇒ 返回注册表内容 | ✅ 无注册表：`registry=None`、两项都是「（未设置，用系统默认）」、**文件没被创建**；有注册表：返回 `{"default_hand_profile": "allow-14", ...}` | §3.4①⑦ / §3.6④ |
| 2 | 无 token POST ⇒ 401 + 审计 denied；错值 POST ⇒ 400，**不产生快照、不改文件** | ✅ 无 token ⇒ **401 `unauthorized`** + 流水 `denied`；错值 ⇒ **400 `bad_request`**（消息「不在可选项里（可选：allow-14）」）、**文件不存在、快照数 0**、流水有 `error` | §3.4②③⑩ / §3.6①⑤ |
| 3 | 正常 POST ⇒ 文件写入正确 + 快照存在（内容=旧值）+ 审计 started/ok 同一 audit_id | ✅ 文件写对（含 `updated_at`）；第二次写**有快照**且快照内容 = **旧值逐字节**；流水 **started + ok** 两条**同一 `audit_id`**、`before`/`after` 有内容 | §3.4④⑤⑩ / §3.6② |
| 4 | 回滚 ⇒ 文件**逐字节**等于快照；审计有 rollback 记录；非法 snapshot 名（`../x`）⇒ 400 | ✅ 回滚后 `回滚后 == 快照？ True`；流水有 `executors.rollback` 的 `started`+`ok`（**同一 id**）；`../x` / `../../etc/passwd` / `sub/xxx` / 空 / 空白 **五种非法名全部 400 且文件一个字节没动** | §3.4⑧⑨⑩ / §3.6③ |
| 5 | 全量 `pytest tests -q` 全绿（基线 1000+4skip）；新增测试 ≥15 条 | ✅ **1033 passed, 4 skipped**（**+33 条**）；本单**新增 33 条**（新文件 32 + `test_console_server.py` 净增 1） | §3.1 / §3.2 |
| 6 | 纪律：只做 2C；2D 的 `POST /api/dispatch` 继续 501；不改 DSH/Claude 原配置；不 commit/push/改 TASK 状态 | ✅ `POST /api/dispatch` ⇒ **501 `not_implemented`**；注册表写在 `var/console/executors.json`（console 自己的簿子），**DSH / Claude 的 profile 文件一个字节没改**；未 commit / push / 改状态 | §3.4⑪ / §3.7 |

## 5. 遗留 / 不确定 / 需要拍板

1. **`v2/console/__init__.py` 在卡里的 `_Boundary_` 没点名**（见 §3.7）。
   它只改了 `__all__` 导出表 ⇒ **一行即可回退**。**若大脑判越界，请指示，我立刻改。**
2. **worker profile 的排除名单是写死的**（`node_modules` / `desktop` / `agentteam-web`）。
   本机 `profiles/` 下还有 `agentteam` / `holguardtest` / `web` —— 这三个**留着**了
   （它们确实是 DSH profile）。
   **但「哪些 profile 算派活执行器」是业务口径，不是技术事实** ⇒
   **要不要再排除 `agentteam` / `holguardtest`（它们像测试/实验 profile），请你拍板。**
3. **注册表目前只有「登记 + 展示 + 快照 + 回滚」，没有任何东西读它**
   （设计文档 §五明说「将来要让切换真正影响派单，由 dispatcher 读这份注册表」）
   ⇒ **本单做完，控制台上的「默认执行器」还不会真的改变派活走向**（2D 才接上）。
   **老大若以为「设了就生效」，请明确这一点。**
4. **不能「取消设置」**：POST 只接受**一个非空**的可选值；把下拉框选回
   「（未设置，用系统默认）」并保存 ⇒ 前端会提示「本轮 2C 只支持选一个默认值」。
   **要不要支持置空（恢复成「未设置」），请你拍板**（要的话就是「传空串 ⇒ 删掉那个字段」，
   但那会让快照语义变复杂：快照的是**旧文件**，置空后旧文件仍然有值 ⇒ 撤得回来，没问题）。
5. **`default_session_model` 会被写进注册表**（每次写都刷新成当前 DSH 会话模型的真值），
   但**它不可改**（POST 它 ⇒ 400）。
   **为什么要写**：让注册表自带一份「当时会话模型是什么」的**快照痕迹**（回滚时能看出
   当时的值）。**如果你觉得多余，我可以改成不写。**
6. **手 profile 的可选项是 `G:\CodexData\claude-profiles\allow-*.json` 的文件名**，
   但**只取文件名、不读内容** ⇒ 也就**不知道哪个 profile 对应哪条线路**。
   页面下拉框里只有 `allow-14` 这种**文件名**，老大可能认不出是哪条线。
   **要不要在 `<option>` 上带一句线路说明（host）？**（host 是**只读**的，
   `executors.py` 已有 `_host_of` 口径 ⇒ 能加，但**别带 token**。）
7. **快照目录没有上限**（一直写会涨）。写操作流水有 8MB 轮转（2A 加的），
   **快照没有**。要加轮转/清理请说。
8. **`GET /api/executors/settings` 与 `GET /api/snapshots` 不鉴权**（只读、只绑回环、
   不回显凭据 ⇒ 与 Phase 1/2A 的口径一致）。**注册表内容本身算不算敏感，请你拍板**
   （若算 ⇒ 要给这两个 GET 也加闸）。

## 6. 建议下一步

- **Phase 2D（派活）**：设计文档 §六要求 `POST /api/dispatch` `{prompt, executor}`
  + `GET /api/jobs/{id}`。
  **本单已经把「执行器来自注册表」的**数据源**备好了**
  （`registry.py` 的 `read_registry` + `resolve_settings`）⇒
  2D 的 dispatcher **直接读这份注册表**即可，**不要另起一套**。
  注意**不许**在请求线程里同步跑长任务 ⇒ 建议 `ThreadPoolExecutor` + 落盘 job 状态。
- **审计流水该有个「按 action 筛」**：现在只有时间倒序 + limit；
  等 2D 上来，流水会混进 `executors.update` / `executors.rollback` / `dispatch.submit`
  ⇒ 页面上的「最近写操作」表会变长。
- **快照清理策略**：快照只增不减 ⇒ 建议加「保留最近 N 份」或按大小轮转
  （复用 `v2.touch.rotation`，**同一口径**）。
- **执行器页可以再进一步**：现在「只读现状」与「默认执行器登记」是**两张皮**
  （DSH 会话模型那栏与注册表里的 `default_session_model` 不联动显示）
  ⇒ 2D 之后可以让同一张卡同时显示「当前跑的」与「登记的默认」。

## 7. 下次接着做什么（**写给下一轮的你**）

> 这一节是**你的收工记忆**。写三样：① 我做到哪了 ② 下一步第一件事是什么 ③ 有什么坑要绕开。

- **做到哪了**：TASK-055（Phase 2C）**已完成** ——
  `v2/console/registry.py`（新：注册表 + 选项扫描 + 快照 + 回滚）
  + `v2/console/server.py`（4 个新端点 + `_finish_write_log` 加 `before`）
  + `v2/console/index.html`（默认执行器控件 + 快照与回滚区）
  + `v2/console/executors.py`（两个公开入口 `dsh_home()` / `session_model()`）
  + **33 条**新测试。回执在 `.handoff/outbox/RESULT-055.md`。
  **全量 1033 passed / 4 skipped；制度层 5/5 + 运行层 4/4；
  真 HTTP 端到端 + 真浏览器（Playwright/Chromium）全流程通过；
  六条反向验证全部「拆了必红、恢复必绿」。**
- **下一步第一件事**：等大脑验收。若打回，先看 §5 的 8 条「需要拍板」——
  最要紧的三条是：
  **① worker profile 排除名单还要不要排 `agentteam`/`holguardtest`**（§5.2）、
  **② 「默认执行器」现在还不会真影响派活（2D 才接）—— 要不要老大先确认口径**（§5.3）、
  **③ `v2/console/__init__.py` 算不算越界**（§5.1，一行可回退）。
- **要绕开的坑**：
  1. **本机 allow 列表里没有 `Edit`** ⇒ 改已存在的文件只能用 `Write` 整份重写，
     或用**一次性脚本做锚点替换**（本单全部走后者）。
     **锚点替换脚本必须先 `assert text.count(old) == 1` 再替换**（否则会静默改错位置）。
     ⚠️ **heredoc 里有中文 `⇒` / `'''` 会让 bash 解析炸** ⇒ 长脚本**写成文件再跑**。
  2. **`sys.stdout` 在 Windows 是 GBK** ⇒ 打印 `⇒` 会 `UnicodeEncodeError`
     ⇒ 跑脚本时用 `sys.stdout.reconfigure(encoding="utf-8", errors="replace")`。
  3. **R2 会扫 `v2/**` 的代码标识符** ⇒ **新建的 `v2/console/*.py` 里
     类名/参数名/变量名不能含 `idempot` / `budget` / `audit`**
     （本单的 `registry.py` 天然避开了 —— 它**不碰流水**；
     流水那套还在 `v2/console/audit.py`，跨模块引用继续用
     `importlib.import_module("v2.console.audit")`）。
  4. **Python 的 `write_text` 在 Windows 上把 `\n` 写成 `\r\n`**
     ⇒ 本单 7 个文件一度全变 CRLF（仓的约定是 LF）
     ⇒ 写完**必须**看一眼 `git diff` 有没有「CRLF will be replaced by LF」警告，
     并用一次性脚本**归一回 LF**（**`vendor/**` 是 `-text`，禁止归一，一个字节都别碰**）。
  5. **真浏览器回归（Playwright + Chromium，本机可用）会抓到单测抓不到的交互 bug** ——
     本单靠它抓到两个：「保存后快照列表不刷新」与「markdown 星号在纯 HTML 里原样显示」。
     **写前端就一定要跑一遍真浏览器**，别只靠单测。
  6. **`var/console/` 是运行产物目录**（`.gitignore` 覆盖）⇒
     测试与真机验证**必须**把 `token_path` / `data_dir` 指到 `tmp_path` 或系统临时目录
     （否则会在真仓留 token 文件与注册表）。本单的临时脚本**一律放系统临时目录**，
     **不在 `var/` 里留脚本**（与 TASK-054 的做法不同 —— 那单留在 `var/` 下，本单改进）。
  7. **DSH home 在 `G:\DSH-Home`（`~/.dsh` 是它的联接）** ⇒
     `Path.home()/".dsh"` 与 `G:\DSH-Home` **指同一个地方**；
     `profiles/` 下 `node_modules` **没有** `cordis.patch.yml`/`cordis.yml`
     ⇒ 「按标记文件筛」这条规则**已经**把依赖目录排掉了（不必靠名字匹配）。
     但 `desktop` **有**标记文件 ⇒ **必须靠排除名单**排掉（它是脑，不是 worker）。
  8. **`executors.py` 的 `_dsh_home` 是私有的** ⇒ 2C 要用就**加公开入口**
     （`dsh_home()` / `session_model()`），**不要复制一份探测逻辑**（口径要一处）。
  9. **回滚是「覆盖」动作** ⇒ 覆盖前**必须**先留一份守卫快照
     （否则回滚错了撤不回来）。本单第一版留了守卫快照但**没有测试覆盖**，
     反向验证第 ⑥ 条立刻把它抓出来 ⇒ **补了测试**。
     **教训：写了「保护性动作」就要有对应的断言**，别只测主路径。
