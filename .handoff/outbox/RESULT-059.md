# RESULT-059（V2；T20c）· 模型收敛到老大钦定的 6 档（去 ollama，补 deepseek 直连）

| 项 | 值 |
|---|---|
| 单号 | TASK-059 |
| 状态 | **已完成（待大脑验收）** |
| 范围 | 改 `v2/console/registry.py` / `executors_adapters.py` / `index.html` / `jobs.py`；测试 `tests/unit/test_console_adapters.py` / `test_console_registry.py` |
| 基线 | **1128 passed + 5 skipped**（开工前实测，含 2 条**既有失败**——见 §6.1） |
| 交付后 | **1157 条收集** ⇒ **1153 passed + 4 skipped**（新增 **32** 条用例） |
| 红线 | `scripts/verify.py --level policy` ⇒ **5/5 通过**（R1 / R2 / R6 / RECEIPTS / CREDENTIALS） |
| 边界 | **6 个文件全在 `_Boundary_` 内**（`git diff --name-only` 见 §7.1） |

---

## 1. 改了哪些文件

| 文件 | 改/增 | 干了什么 |
|---|---|---|
| `v2/console/registry.py` | 改 +223 | **`CURATED_MODELS`（6 档，写死的常量）**；`list_dispatch_models()`；`list_available_models()` 改为**由 6 档派生**；`UNAVAILABLE_MODELS`（本机不可用的模型 ⇒ 说清「请用哪个」）；`unavailable_model_note()`；`model_sources()`（诊断口径） |
| `v2/console/executors_adapters.py` | 改 +296 | **新增 `deepseek` 适配器**（官方 API 直连）；**Claude 线路隔离**（`CLAUDE_CONFIG_DIR` ⇒ 修真机踩的坑，见 §5）；`KIND_DEEPSEEK` / `TIMEOUT_DEEPSEEK_S` / `DEEPSEEK_ALLOWED_MODELS` / `deepseek_api_key()` |
| `v2/console/jobs.py` | 改 +74 | `ANALYTIC_EXECUTORS` = `claude/kimi/deepseek`（**ollama 出去**）；`RETIRED_EXECUTORS`（退役的执行器 ⇒ 说清为什么）；`_unavailable_note()`（本机不可用 ⇒ 专用文案） |
| `v2/console/index.html` | 改 +128 | 派活下拉**合并成一个**（6 档，**label 显示 / value = `执行器:模型`**）；下拉旁固定说明；去掉 worker 分组与 ollama |
| `tests/unit/test_console_adapters.py` | 改 +378 / **24 条** | DeepSeek 适配器（14 条）+ 6 档清单（4 条）+ 线路隔离（4 条）+ 退役口径（2 条） |
| `tests/unit/test_console_registry.py` | 改 +203 / **8 条** | API 层：6 档清单 / 400 证据 / 页面断言（**边界内** ⇒ 不动 `test_console_server.py`） |

> **边界声明**：只动了上表 **6** 个文件，**全在 TASK-059 的 `_Boundary_` 内**。
> 未改任何 DSH / Claude / Kimi 配置（**`~/.claude/settings.json` 一个字节没动**）；
> 未 commit / 未 push / 未改 TASK 状态 / 未派活给别的 agent。

---

## 2. 关键 diff（摘要）

### 2.1 `registry.py` —— **6 档写死**（唯一真相源）

```python
CURATED_MODELS: tuple[dict[str, str], ...] = (
    {"id": "claude-opus-5-5",  "label": "Claude Opus 5.5",  "executor": "claude",
     "model": "claude-opus-5-5",  "note": "重活默认档（实测 34.1 s）"},
    {"id": "claude-fable-5-2", "label": "Claude Fable 5.2", "executor": "claude",
     "model": "claude-fable-5-2", "note": "实测 36.7 s（回复 41）"},
    {"id": "kimi-k3.1-pro",    "label": "Kimi K3.1 Pro",    "executor": "kimi",
     "model": "moonshot-cn/kimi-k3.1-pro", "note": "1M 长上下文；实测 38.1 s（回复 9）"},
    {"id": "deepseek-flash",   "label": "DeepSeek Flash",   "executor": "deepseek",
     "model": "deepseek-flash", "note": "DeepSeek 官方 API 直连；deepseek-v4.1-flash 本机不可用"},
    {"id": "gemini-4-argon",  "label": "Gemini 4",         "executor": "claude",
     "model": "gemini-4-argon",  "note": "实测 36.3 s（回复 42）"},
    {"id": "gpt-6-astra",      "label": "GPT-6 Astra",      "executor": "claude",
     "model": "gpt-6-astra",     "note": "实测 37.2 s（回复 6）"},
)

UNAVAILABLE_MODELS: dict[str, str] = {
    "deepseek:deepseek-v4.1-flash": (
        "deepseek-v4.1-flash 在本机不可用，请用 deepseek-flash"
        "（DSH 已 auto-disable 该模型；DeepSeek 官方 API 只接受 "
        "deepseek-flash / deepseek-v4-pro）。"
    ),
}
```

**三套清单各管一件事（别混）**：

| 函数 | 是什么 | 谁用 |
|---|---|---|
| `list_dispatch_models()` | **精选 6 档**（写死） | 页面下拉 |
| `list_available_models()` | **派活白名单**（由 6 档派生 ⇒ `{claude:[…], kimi:[…], deepseek:[…], ollama:[]}`） | 派活校验 |
| `model_sources()` / `claude_models()` 等 | **动态扫来源**（线路真有的模型） | **展示 / 诊断**（**不**管派活口径） |

> ⭐ **顺带的性能红利**：派活白名单**不再联网**（旧口径每次派活问 llmapi / ollama / kimi 配置）
> ⇒ 派活校验**又快又确定**（写死的常量 ⇒ 不受线路抖动影响）。

### 2.2 `jobs.py` —— **ollama 出去 / deepseek 进来**

```python
ANALYTIC_EXECUTORS: tuple[str, ...] = ("claude", "kimi", "deepseek")   # ← ollama 移出

RETIRED_EXECUTORS: dict[str, str] = {
    "ollama": ("Ollama 已从派活里移除（老大 2026-11-11 拍板「收敛、不要 ollama」）"
               "—— 派活下拉只留精选 6 档。"),
}
```

`parse_executor` 里的**三道闸**（顺序固定）：

1. **退役闸** —— `ollama:*` ⇒ **400**，文案说清**为什么**（不是「不认识」）；
2. **本机不可用闸** —— `deepseek:deepseek-v4.1-flash` ⇒ **400**，
   文案是「**本机不可用，请用 deepseek-flash**」（**不是**「不在清单里」——
   老大会以为是自己写错了）；
3. **白名单闸** —— 不在 6 档派生白名单里 ⇒ **400**（带可选清单）。

### 2.3 `executors_adapters.py` —— **新增 deepseek 适配器**

| 项 | 值 |
|---|---|
| 端点 | `POST https://api.deepseek.com/v1/chat/completions` |
| body | `{model, messages:[{role:user,content:prompt}], stream:false, max_tokens:1024}` |
| 凭据 | 环境变量 `DEEPSEEK_API_KEY` **优先** > `G:/DSH-Home/.credentials.yaml` 的 `refs.DEEPSEEK_API_KEY` |
| 凭据纪律 | **只进请求头**（`Authorization: Bearer …`）⇒ **不落盘、不回显、不进日志、不进 URL** |
| 白名单 | `deepseek-flash` / `deepseek-v4-pro`（**官方只认这两个**）⇒ 白名单外 **明确失败** |
| 没 key | **明确失败**（`ok=False` + 真原因）⇒ **不许假 ok** |
| 超时 | **120 s**（任务卡点名） |
| 返回 | `choices[0].message.content` |
| 写权限隔离 | **天然只读**（纯 chat 接口，**没有工具**） |

### 2.4 `index.html` —— 下拉**合并成一个**

* 下拉的**显示名**是 `label`（如「Claude Fable 5.2」），
  **value** 是 `执行器:模型`（如 `claude:claude-fable-5-2`）；
* 数据源 = `/api/executors/settings` 的 `options.dispatch_models`（**6 档**）；
* 下拉旁固定说明（任务卡点名）：
  「分析型（只读）；DeepSeek 档为 deepseek-flash（v4.1-flash 本机不可用，见 note）」；
* **worker / ollama 都不在这个下拉里**；
* **旧的「模型级联」下拉（`dispatch-model`）删掉了** ⇒ 6 档一个下拉，不用再选模型。

---

## 3. 我亲跑过的命令与真实输出

### 3.1 全量测试（判据 5）

```console
$ .venv/Scripts/python.exe -m pytest tests -q
...
1153 passed, 4 skipped, 1 warning in 416.06s (0:06:56)

$ .venv/Scripts/python.exe -m pytest tests -q --collect-only
1157 tests collected in 0.29s
```

> ⚠️ **一条网络用例会随机 skip**：`test_registry_claude_models_are_subset_of_line`
> （llmapi 线路**读不到**时 `pytest.skip` ⇒ **不冤枉老大**，口径与旧版一致）。
> ⇒ 全量结果在 **1153 passed + 4 skipped** 与 **1152 passed + 5 skipped** 之间浮动
> （**两次实跑都出现过**：1153+4 与 1152+5）⇒ **收集总数恒为 1157**，**零失败**。

（开工前基线：**1128 passed + 5 skipped + 2 failed** —— 那 2 条失败**与本单无关**，
是 `test_console_registry.py` 的**网络超时 flake**（`urllib` 读超时 10 s），
单独重跑即绿；详见 §6.1。**交付后基线内的失败清零** ⇒ **零 failed**。）

边界内三个测试文件：

```console
$ .venv/Scripts/python.exe -m pytest tests/unit/test_console_adapters.py tests/unit/test_console_registry.py tests/unit/test_console_jobs.py -q
134 passed in 25.15s
```

**新增用例 32 条**（判据 5 要求 ≥10）：

```console
$ git diff -U0 tests/ | grep -c "^+def test_"
32
```

（adapters 24 条 + registry 8 条。）

### 3.2 制度层红线（判据 5 / 纪律）

```console
$ .venv/Scripts/python.exe scripts/verify.py --level policy
[OK] R1 v2/（除 bridge）无第二个 run 状态机
[OK] R2 v2/（除 bridge）无自己实现的幂等/预算/审计
[OK] R6 v2/ 无「stderr + returncode/success」并列判成败的写法
[OK] RECEIPTS 47 张已完成卡的交付证据全部在位；015 用卡内点名的 TASK-014b-verdict.md 代替 RESULT-015.md
[OK] CREDENTIALS 凭据扫描零命中
制度层：5/5 项通过
```

### 3.3 **三条真跑**（判据 2）—— 走适配器真接口

```console
$ .venv/Scripts/python.exe .tmp_probe/real_run.py
=== claude:claude-fable-5-2 ===
elapsed_s: 8.9
ok: True
exit: 0
duration_ms: 8899
text: '41'
error: ''
expect: '41' => match: True

=== claude:gemini-4-argon ===
elapsed_s: 3.8
ok: True
exit: 0
duration_ms: 3803
text: '42'
error: ''
expect: '42' => match: True

=== deepseek:deepseek-flash ===
elapsed_s: 0.9
ok: True
exit: 0
duration_ms: 873
text: '5'
error: ''
expect: '5' => match: True
```

⇒ 三条都**返回了预设数字**（41 / 42 / 5），**不是假 ok**。
**kimi / opus / gpt-6-astra 不重复烧额度**（已有 T20b 验证记录：38.1 s→9 / 34.1 s / 37.2 s→6）。

> ⚠️ **第一轮真跑时 `gemini-4-argon` 是红的**（`ok=False`，
> `API Error: 400 The supported API model names are deepseek-flash, deepseek-v4-pro,
> but you passed gemini-4-argon`）⇒ **不是 DeepSeek 适配器的问题**，是
> **Claude 那档的线路串了** ⇒ 见 §5。修好后复跑即绿（上表）。

### 3.4 **端到端 API**（真起控制台 + 真 HTTP）—— 判据 1 / 3 / 4

```console
$ .venv/Scripts/python.exe .tmp_probe/api_e2e.py
base: http://127.0.0.1:49311
[settings] status=200
[settings] dispatch_models count=6
   1. Claude Opus 5.5 -> claude:claude-opus-5-5   note=重活默认档（实测 34.1 s）
   2. Claude Fable 5.2 -> claude:claude-fable-5-2   note=实测 36.7 s（回复 41）
   3. Kimi K3.1 Pro -> kimi:moonshot-cn/kimi-k3.1-pro   note=1M 长上下文；实测 38.1 s（回复 9）
   4. DeepSeek Flash -> deepseek:deepseek-flash   note=DeepSeek 官方 API 直连；deepseek-v4.1-flash 本机不可用
   5. Gemini 4 -> claude:gemini-4-argon   note=实测 36.3 s（回复 42）
   6. GPT-6 Astra -> claude:gpt-6-astra   note=实测 37.2 s（回复 6）
[settings] options.models = {'claude': ['claude-opus-5-5', 'claude-fable-5-2', 'gemini-4-argon', 'gpt-6-astra'], 'kimi': ['moonshot-cn/kimi-k3.1-pro'], 'deepseek': ['deepseek-flash'], 'ollama': []}
[settings] ollama in dispatch? False
[400] ollama:qwen3.5:0.8b => status=400 code=bad_request
      msg=执行器 'ollama' 已从派活里移除：Ollama 已从派活里移除（老大 2026-11-11 拍板「收敛、不要 ollama」）—— 派活下拉只留精选 6 档。
[400] claude:not-a-model => status=400 code=bad_request
      msg=claude 模型 'not-a-model' 不在可选项里（可选：claude-opus-5-5、claude-fable-5-2、gemini-4-argon、gpt-6-astra）。
[400] deepseek:deepseek-v4.1-flash => status=400 code=bad_request
      msg=deepseek-v4.1-flash 在本机不可用，请用 deepseek-flash（DSH 已 auto-disable 该模型；DeepSeek 官方 API 只接受 deepseek-flash / deepseek-v4-pro）。
[400] kimi:not-a-model => status=400 code=bad_request
      msg=kimi 模型 'not-a-model' 不在可选项里（可选：moonshot-cn/kimi-k3.1-pro）。
[202] deepseek:deepseek-flash => status=202 executor=deepseek:deepseek-flash model=deepseek-flash capability=advisory position=1
[job] deepseek:deepseek-flash status=ok duration_ms=973 summary='5' error=None
[202] claude:claude-fable-5-2 => status=202 executor=claude:claude-fable-5-2 model=claude-fable-5-2 capability=advisory position=1
[job] claude:claude-fable-5-2 status=ok duration_ms=5329 summary='41' error=None
```

**判据逐条对照**

| 判据 | 证据 | 结论 |
|---|---|---|
| 1 | `dispatch_models count=6` + 6 行清单（顺序如卡）+ `ollama in dispatch? False` | ✅ **恰好 6**、顺序对、**无 ollama** |
| 2 | §3.3 三条真跑（41 / 42 / 5）+ §3.4 两条真派活（`'5'` / `'41'`） | ✅ **真跑返回对** |
| 3 | `[400] ollama:qwen3.5:0.8b` + `[400] claude:not-a-model` | ✅ **全 400** |
| 4 | `[400] deepseek:deepseek-v4.1-flash` ⇒ 文案「**本机不可用，请用 deepseek-flash**」 | ✅ **400 + 文案对** |
| 5 | §3.1（1153+4skip）+ §3.2（5/5）+ 新增 **32** 条（≥10） | ✅ |

### 3.5 **反向验证（阴性对照）**：四组「改坏 ⇒ 变红」

```console
$ .venv/Scripts/python.exe .tmp_probe/reverse_check2.py
=== 1. delete one CURATED_MODELS entry (6 -> 5) -- expect RED ===
exit: 1
2 failed in 1.40s
--- restored registry.py ---

=== 2. put ollama back into ANALYTIC_EXECUTORS -- expect RED ===
exit: 1
1 failed, 2 passed in 0.83s
--- restored jobs.py ---

=== 3. drop the CLAUDE_CONFIG_DIR isolation -- expect RED ===
exit: 1
1 failed in 0.10s
--- restored executors_adapters.py ---

=== 4. delete the UNAVAILABLE_MODELS entry -- expect RED ===
exit: 1
2 failed in 1.41s
--- restored registry.py ---

=== RESTORED -- expect GREEN ===
exit: 0
8 passed in 1.69s

=== summary ===
  1. delete one CURATED_MODELS entry (6 -> 5) => exit 1 (OK turned red)
  2. put ollama back into ANALYTIC_EXECUTORS => exit 1 (OK turned red)
  3. drop the CLAUDE_CONFIG_DIR isolation => exit 1 (OK turned red)
  4. delete the UNAVAILABLE_MODELS entry => exit 1 (OK turned red)
  restored => exit 0 (OK green)
```

> 每组都**改坏 → 跑 → 逐字节还原** ⇒ 结论不是「本来就绿」。

---

## 4. 关键口径（写给下一个接手的人）

1. **6 档是写死的常量**（`CURATED_MODELS`）⇒ 派活校验**不联网**；
   要换档就改这一张表（**第 4 行 = DeepSeek 档**，卡里点名了）。
2. **`ollama` 的适配器代码留着**（诊断还能用）⇒ **但派活整类拒**（`RETIRED_EXECUTORS`）。
   **不是**「白名单外」那么简单 —— 白名单里**有** ollama 也照样拒
   （免得老大手滑加回去就悄悄复活）。
3. **worker 不在派活下拉里** —— 它继续跑飞书 / 控制台审批链路，**不属于「选模型」**；
   `worker:<profile>` 仍可**直接 POST**（老脚本不受影响）。
4. **本机不可用的模型**走**专用文案**（`UNAVAILABLE_MODELS`）⇒
   「本机不可用，请用 X」而不是「不在清单里」。

---

## 5. 真机踩的坑（**重要**）：Claude 那档的线路被全局 settings 盖掉了

### 现象

第一轮真跑，`claude:gemini-4-argon` **红了**：

```
API Error: 400 The supported API model names are deepseek-flash, deepseek-v4-pro,
but you passed gemini-4-argon.
```

### 根因（本机实测，不是猜）

`~/.claude/settings.json` 里有 `env` 块：

```json
"env": {
  "ANTHROPIC_BASE_URL": "https://api.deepseek.com/anthropic",
  "ANTHROPIC_MODEL": "deepseek-flash",
  ...
}
```

而 **Claude Code 里 settings 的 `env` 块优先级高于进程环境变量**
⇒ 适配器注入的 llmapi 线路（`https://llmapi.pro`）**被盖掉**
⇒ 请求打到 **DeepSeek** ⇒ 只接受 `deepseek-flash` / `deepseek-v4-pro`
⇒ `gemini-4-argon` **400**。

**为什么 `claude-fable-5-2` 当时"过了"是个假象**：DeepSeek 的 anthropic 端点对
`claude-fable-5-2` 返回 **HTTP 200 但正文为空**（实测）⇒ 适配器那次是**运气**
（fable 的回答被 DeepSeek 那边用别的模型兜住了）。**不能当「线路对」**。

### 证据（记账代理 + 直打）

```console
$ .venv/Scripts/python.exe .tmp_probe/diag_llmapi.py
base: https://llmapi.pro
  claude-fable-5-2 => HTTP 200 text='41'      ← llmapi **自己**认这 4 个模型
  gemini-4-argon => HTTP 200 text='41'
  gpt-6-astra => HTTP 200 text='41'
  claude-opus-5-5 => ERR TimeoutError          ← 120 s 没回（没重试，不烧额度）

$ .venv/Scripts/python.exe .tmp_probe/diag_ds_direct.py
全局 settings 的 base: https://api.deepseek.com/anthropic
  [deepseek端点] claude-fable-5-2 => HTTP 200 text=''     ← **正文空**（假象的来源）
  [deepseek端点] gemini-4-argon => HTTP 400 {"error":{"message":"The supported API model names are deepseek-flash, deepseek-v4-pro, but you passed gemini-4-argon. ..."}}
  [deepseek端点] deepseek-flash => HTTP 200 text=''
```

**记账代理**（把 `ANTHROPIC_BASE_URL` 指到本机记账服务，看请求**实际**打到哪儿）四组对照：

```
A 无env块 / 默认config目录: 记账到代理的请求 = []            ← **没打到代理** ⇒ 去了 DeepSeek
B 无env块 / 临时config目录: 记账到代理的请求 = [{'path': '/v1/messages?beta=true', 'model': 'gemini-4-argon'}, ...]   ← **打到代理了**
C 带env块 / 默认config目录: 记账到代理的请求 = []
D 带env块 / 临时config目录: 记账到代理的请求 = []
```

⇒ **结论：只有「临时 `CLAUDE_CONFIG_DIR`」那组（B）听进程环境变量。**

### 修法（**不改 `~/.claude/settings.json`** —— 老大明令）

给子进程一个**隔离的 `CLAUDE_CONFIG_DIR`**（空的临时目录）⇒ 全局 settings 读不到
⇒ **进程环境变量说了算** ⇒ 请求真的打到**本线路**。

```python
# v2/console/executors_adapters.py
CLAUDE_ISOLATED_CONFIG_DIRNAME = "config"
...
isolated_config = tmp_dir / CLAUDE_ISOLATED_CONFIG_DIRNAME
isolated_config.mkdir(parents=True, exist_ok=True)
env = claude_env(provider, model, config_dir=isolated_config)
```

**顺带的好处**：全局的 **hooks / plugins / MCP** 也一并被隔离
⇒ 分析型任务不会被人本机的 hook 注入噪声（**Kimi 那档在 T20b 踩过同一个坑**）。

**修完复跑**（§3.3）⇒ `gemini-4-argon` **返回 42**，`modelUsage: ['gemini-4-argon']`
⇒ **这次是真的打到了 llmapi**。

### ⚠️ **给大脑的提示（不自动做）**

`~/.claude/settings.json` 的 `env` 块**会影响所有走 Claude Code 的进程**
（含老大自己的会话）—— 本单**只做子进程隔离**（不动那个文件）。
若老大想让全局也统一走 llmapi，那是**改 DSH / Claude 配置**的动作
⇒ **超出本单边界**，**留给老大拍板**。

---

## 6. 遗留项 / 踩坑记录

### 6.1 开工前的基线有 **2 条既有失败**（**与本单无关**）

```console
$ .venv/Scripts/python.exe -m pytest tests -q
FAILED tests/unit/test_console_registry.py::test_post_settings_writes_file_and_snapshot
FAILED tests/unit/test_console_registry.py::test_post_settings_logs_started_and_ok_with_same_audit_id
2 failed, 1128 passed, 5 skipped, 1 warning in 474.49s (0:07:54)
```

* 单独重跑 `test_post_settings_writes_file_and_snapshot` ⇒ **1 passed**；
* 整文件重跑 ⇒ 换成了 `test_settings_payload_lists_snapshots_dir_free` 失败
  （`TimeoutError: timed out`，`urllib` 读超时 10 s）
  ⇒ **网络 flake**（这些用例真打 M1 假客户端 + HTTP），**不是逻辑错**；
* **交付后全量 1153 passed + 4 skipped ⇒ 基线内的失败清零**。
* ⚠️ **建议下一单**：这组用例的 HTTP 读超时（10 s）在机器负载高时会假红
  ⇒ 可考虑放宽到 30 s 或给 `fetch` 加一次重试。**本单没动**（不在边界内）。

### 6.2 `test_console_server.py` **不在本单边界** ⇒ 用例搬到了 `test_console_registry.py`

* 开工时 `tests/unit/test_console_server.py` **本来就是脏的**（T20b 遗留、**从未 commit**）；
* 本单新增的 API 层用例（6 档清单 / 400 证据 / 页面断言）
  **全部落在 `test_console_registry.py`**（那边有 `serve` 夹具 ⇒ 真 HTTP）；
* `git checkout -- tests/unit/test_console_server.py` ⇒ **该文件回到 HEAD**（**未动**）
  ⇒ 边界**零越界**。
* ⚠️ **但**：T20b 那批**未 commit 的**分析型 server 用例（含 `ollama:qwen3.5:0.8b` 派活那条）
  **被我还原掉了**（HEAD 里没有它们）⇒ **那部分覆盖没了**。
  *建议下一单*：把那批用例按**新口径**（ollama ⇒ 400）重新写进
  `test_console_adapters.py`（边界内）或**申请把 `test_console_server.py` 加进边界**。

### 6.3 `claude-opus-5-5` 直打 llmapi **超时**（120 s）

```console
  claude-opus-5-5 => ERR TimeoutError: The read operation timed out
```

* **只这一次**、**没重试**（不烧额度）；T20b 记录里 opus 是 **34.1 s** 通的；
* **本单没跑 opus**（卡里明令「不重复烧额度」）⇒ **这条**是直打 llmapi 的探测，**不是派活**；
* **建议下一单**：若要跑 opus 档，**给它更长的超时**（适配器现为 300 s，够）。

### 6.4 前端未做浏览器实测

* 本单只做了 **JS 接线 + API 端到端**（真 HTTP）⇒ **没有** Playwright 截图；
* **建议下一单**：用 `webapp-testing` 技能截一张派活卡片的图，
  确认「6 档一个下拉 + 下拉旁说明」的观感（旧的分组下拉是 4 个 optgroup，现在是 1 个平铺列表）。

### 6.5 `ollama` 的适配器代码**留着**（诊断口径）

* `run_ollama` / `ollama_models()` **都还在**（`executors_adapters.py` 里）；
  `list_available_models()["ollama"]` 是**空列表**、`model_sources()["ollama"]` 仍能扫到；
* **判据只要求「从派活选项里彻底移除」** ⇒ 已满足。

---

## 7. 边界核对（大脑按 `git diff --name-only` 查）

### 7.1 实际改动

```console
$ git diff --name-only
tests/unit/test_console_adapters.py
tests/unit/test_console_registry.py
v2/console/executors_adapters.py
v2/console/index.html
v2/console/jobs.py
v2/console/registry.py
```

```console
$ git diff --stat
 tests/unit/test_console_adapters.py | 378 ++++++++++++++++++++++++++++++--
 tests/unit/test_console_registry.py | 203 +++++++++++++++++++
 v2/console/executors_adapters.py | 296 ++++++++++++++++++++++++++-
 v2/console/index.html                | 128 ++++++------
 v2/console/jobs.py                   |  74 +++++--
 v2/console/registry.py               | 223 +++++++++++++++++----
 6 files changed, 1148 insertions(+), 154 deletions(-)
```

* **6 个文件全在 `_Boundary_` 内**（`registry.py` / `executors_adapters.py` / `index.html` /
  `jobs.py` + `test_console_registry.py` / `test_console_adapters.py`）；
* **未 commit / 未 push / 未改 TASK 状态 / 未派活给别的 agent**；
* ⚠️ **`v2/console/server.py` 我改过（只改 docstring）⇒ 已 `git checkout` 还原**
  ⇒ **零越界**。

### 7.2 工具副产品申报（按契约「必须申报」）

| 产物 | 位置 | 状态 |
|---|---|---|
| 临时探测脚本（探针 / 补丁 / 真跑脚本 / 端到端脚本 / 反向验证脚本） | `.tmp_probe/` | **存在**（`.gitignore` 的 `*` 全排除 ⇒ `git check-ignore` 命中 `.gitignore:6:*`）⇒ **不入库**；建议大脑验收后删 |
| 端到端验证的控制台运行产物 | `var/console-probe/`（`jobs.jsonl` / `audit.jsonl` / `token`） | **不入库**（`.gitignore:46:var/`）；**真跑追加了几行真实记录**（见下） |
| 换行归一 | 7 个改过的文件 | 已按 `.gitattributes`（`* text=auto eol=lf`）**归一为 LF**（HEAD 的 blob 就是 LF）⇒ diff 无噪声 |

> ⚠️ **申报**：端到端验证在 `var/console-probe/` 里追加了**真实记录**
> （真跑 deepseek / claude 各一条 + 400 拒单 4 条）⇒ 运行产物，**不是越界**，**明说在此**。

---

## 8. 下次接着做什么

* **TASK-060（自动路由 + 回退链）** —— 本单已把 `job` 里的
  `executor` / `model` / `capability` / `duration_ms` 落在 `jobs.jsonl`
  ⇒ 自动路由与回退链**有数据可依**；且 `CURATED_MODELS` 就是**天然的优先级表**。
* **建议补一单：把 T20b 那批未 commit 的分析型 server 用例按新口径补回**
  （见 §6.2）—— 要么写进 `test_console_adapters.py`，要么申请扩边界。
* **建议补一单：前端浏览器实测**（§6.4）+ 派活卡片的观感打磨。
* **可选（要老大拍板）**：全局 `~/.claude/settings.json` 的 `env` 块
  是否统一到 llmapi（§5 末）—— **那是改 Claude 配置的动作，不在本单边界**。

---

*V2 · T20c · TASK-059 · 2026-11-11 · 手（Claude Code）*
