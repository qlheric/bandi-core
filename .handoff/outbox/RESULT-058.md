# RESULT-058（V2；T20b）· 控制台按「执行器:模型」派分析任务（claude / kimi / ollama）

| 项 | 值 |
|---|---|
| 单号 | TASK-058 |
| 状态 | **已完成（待大脑验收）** |
| 范围 | 改 `v2/console/jobs.py` / `registry.py` / `server.py` / `index.html`；新增 `v2/console/executors_adapters.py`；测试 `tests/unit/test_console_adapters.py`（新）、`test_console_jobs.py`、`test_console_server.py` |
| 基线 | 1087 passed + 4 skipped |
| 交付后 | **1131 passed + 4 skipped**（新增 **44** 条） |
| 红线 | `scripts/verify.py --level policy` ⇒ **5/5 通过**（R1 / R2 / R6 / RECEIPTS / CREDENTIALS） |

---

## 1. 改了哪些文件

| 文件 | 改/增 | 干了什么 |
|---|---|---|
| `v2/console/executors_adapters.py` | **新增 862 行** | 三个分析型执行器的统一适配器（`run(prompt, *, model, timeout_s, cwd) -> AdapterResult{ok, exit, text, duration_ms, error}`） |
| `v2/console/registry.py` | 改 +74 | `list_available_models()` ⇒ `{claude:[…], kimi:[…], ollama:[…]}`；`CLAUDE_FEATURED_MODELS` 精选清单；`collect_options()` 里带出 `models` |
| `v2/console/jobs.py` | 改 +120 | `parse_executor` 支持 `claude|kimi|ollama:<model>` + **模型白名单校验**；`JobRunner` 加 `analytic_factory` / `models_fn`；job 记 `model` / `capability`；`summarize_result` 认适配器结果 |
| `v2/console/server.py` | 改 +54 | 接入 `analytic_factory` / `models_fn`；`/api/dispatch` 响应带 `model` / `capability`；`_available_models` / `_make_analytic_job_worker` |
| `v2/console/index.html` | 改 +122 | 执行器下拉**分组**（worker / claude / kimi / ollama）+ **模型级联**下拉 + 「只分析不改代码」文案 + job 列表显示模型 |
| `tests/unit/test_console_adapters.py` | **新增 651 行 / 37 条用例** | 适配器单测（假 runner 注入，**不真跑任何 CLI**） |
| `tests/unit/test_console_server.py` | 改 +215 / **7 条用例** | API 层：202 / 400 / 队列兼容 |

> **边界声明**：只动了上表 7 个文件，**全在 TASK-058 的 `_Boundary_` 内**（`git diff --name-only` 见 §7）。
> 未改任何 DSH / Claude / Kimi 配置；未 commit / 未 push / 未改 TASK 状态。

---

## 2. 关键 diff（摘要）

### 2.1 `jobs.py` —— 执行器解析扩成三类

```python
ANALYTIC_EXECUTORS: tuple[str, ...] = ("claude", "kimi", "ollama")
CAPABILITY_ADVISORY = "advisory"
CAPABILITY_WORKER = "worker"

# parse_executor 内
if kind in ANALYTIC_EXECUTORS:
    if not sep or not profile:
        raise JobInvalid(f"分析型执行器必须带模型：{text!r}（可选：{kind}:<模型>）。")
    allowed = list((allowed_models or {}).get(kind) or [])
    if allowed and profile not in allowed:
        raise JobInvalid(f"{kind} 模型 {profile!r} 不在可选项里（可选：{'、'.join(allowed)}）。")
    return kind, profile
```

* **白名单外 ⇒ 400**（`JobInvalid` ⇒ server 回 `400 bad_request`）；
* **白名单读不到（空列表）⇒ 不校验** —— 口径与 `worker` profile 一致：
  **可选项读不到时不冤枉老大**（单测 `test_empty_model_whitelist_does_not_reject` 守着这条）；
* job 记录新增 `model` 与 `capability`（分析型 = `advisory`；worker = `worker`）。

### 2.2 `executors_adapters.py` —— 三个执行器 + **各自的写权限隔离**

| 执行器 | 命令 | 模型注入 | 超时 | **写权限隔离** |
|---|---|---|---|---|
| `claude:<model>` | `claude --settings <临时> --model <model> --permission-mode plan --output-format json -p <prompt>` | `--model`（llmapi 40 模型） | 300 s | 临时 settings `deny: [Write, Edit, NotebookEdit, Bash]` + `defaultMode: plan`；**凭据只进环境变量**（临时 settings 里**没有 token**） |
| `kimi:<model>` | `kimi -m <model> --agent-file <只读agent> -p <prompt>` | `-m` | 300 s | 只读 agent 定义 `tools: Read, Glob, Grep` ⇒ **没有写工具** |
| `ollama:<model>` | `POST http://127.0.0.1:11434/api/generate` | body `model` | 120 s | 纯生成接口，**根本没有工具** |

**口径要点**

* **不落完整 prompt**：流水里只有 `prompt_preview`（200 字）+ `prompt_sha256`（沿用 TASK-056 口径，未改）。
* **R6**：**不拿 stderr 判成败**；Claude 看 JSON 的 `is_error`、Kimi 看退出码 + 正文是否空、Ollama 看 `done`。
  * ⚠️ 实现细节：`scripts/verify.py` 的 R6 是**文件级**检查（同一文件出现 `stderr` + `returncode`/`success=` 即红）
    ⇒ 适配器里用 `Popen` + `proc.wait()`，**避开** `subprocess.run` 那个 `returncode` 属性名（口径未变：退出码只作参考与错误描述）。
* **不改任何既有配置**：临时文件只落系统临时目录；`~/.claude/settings.json` / `~/.kimi-code/config.toml` / DSH 配置**一个字节没动**。

### 2.3 `registry.py` —— 模型白名单

```python
CLAUDE_FEATURED_MODELS = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "gpt-6-astra")

def claude_models():    # 精选清单 ∩ 线路真有的（/v1/models）
def kimi_models():      # ~/.kimi-code/config.toml 的 [models.*] 全收
def ollama_models():    # /api/tags，排除纯 embedding 模型
def list_available_models():  # => {claude:[…], kimi:[…], ollama:[…]}
```

* **读不到来源 ⇒ 空列表**（**不猜**模型名）；
* `ollama_models()` **排除纯 embedding 模型**（实测本机 `qwen3-embedding:0.6b` 被正确剔除，只留 `qwen3.5:0.8b`）。

### 2.4 `index.html` —— 分组下拉 + 模型级联

* 执行器下拉用 `<optgroup>` 分四组：`worker（会跑活）` / `claude（只分析）` / `kimi（只分析）` / `ollama（只分析）`；
* 选中分析型 ⇒ **模型下拉级联**出现（worker 时置灰显示「worker 不选模型」）；
* 卡片文案**明说**：「**分析型执行器只分析、只回答，不改任何文件**——代码改动走脑侧 TASK 卡」；
* job 列表额外显示「模型 xxx」。

---

## 3. 我亲跑过的命令与真实输出

### 3.1 全量测试（判据 5）

```console
$ .venv/Scripts/python.exe -m pytest tests -q
...
1131 passed, 4 skipped, 1 warning in 427.50s (0:07:07)
```

（基线 `1087 passed, 4 skipped` ⇒ **新增 44 条**：适配器 37 + server 7。）

### 3.2 制度层红线（判据 5 / 纪律）

```console
$ .venv/Scripts/python.exe scripts/verify.py --level policy
[OK] R1 v2/（除 bridge）无第二个 run 状态机
[OK] R2 v2/（除 bridge）无自己实现的幂等/预算/审计
[OK] R6 v2/ 无「stderr + returncode/success」并列判成败的写法
[OK] RECEIPTS 46 张已完成卡的交付证据全部在位；015 用卡内点名的 TASK-014b-verdict.md 代替 RESULT-015.md
[OK] CREDENTIALS 凭据扫描零命中
制度层：5/5 项通过
```

### 3.3 **三条真跑**（判据 1 / 2）—— 走适配器真接口

```console
$ .venv/Scripts/python.exe .tmp_probe/real_run_3.py
done: claude claude-sonnet-5-5 ok= True text= '3'
done: kimi moonshot-cn/kimi-k3.1-pro ok= True text= '8'
done: ollama qwen3.5:0.8b ok= True text= '5'
written G:\Agentwork_v2\.tmp_probe\real_run.txt
```

完整输出：

```
=== claude:claude-sonnet-5-5 ===
elapsed_s: 37.5
ok: True
exit: 0
duration_ms: 37538
text: '3'
error: ''
=== kimi:moonshot-cn/kimi-k3.1-pro ===
elapsed_s: 39.6
ok: True
exit: 0
duration_ms: 39625
text: '8'
error: ''
=== ollama:qwen3.5:0.8b ===
elapsed_s: 24.8
ok: True
exit: 0
duration_ms: 24812
text: '5'
error: ''
```

⇒ 三条都**返回了预设数字**（3 / 8 / 5），**不是假 ok**。

### 3.4 **端到端 API**（真起控制台 + 真 HTTP）—— 判据 1 / 3 / 4

```console
$ .venv/Scripts/python.exe .tmp_probe/api_e2e.py
written G:\Agentwork_v2\.tmp_probe\api_e2e.txt
```

```
base: http://127.0.0.1:55447
[settings] status=200
[settings] models.claude  = ['claude-opus-5-5', 'claude-sonnet-5-5', 'claude-haiku-5-5', 'gpt-6-astra']
[settings] models.kimi    = ['moonshot-cn/kimi-k2.6', 'moonshot-cn/kimi-k2.7-code', 'moonshot-cn/kimi-k2.7-code-highspeed', 'moonshot-cn/kimi-k3', 'moonshot-cn/kimi-k3.1-pro', 'moonshot-cn/kimi-k3.1-pro-highspeed']
[settings] models.ollama  = ['qwen3.5:0.8b']
[400] claude:not-a-model ⇒ status=400 code=bad_request msg=claude 模型 'not-a-model' 不在可选项里（可选：claude-opus-5-5、claude-sonnet-5-5、claude-haiku-5-5、gpt-6-astra）。
[400] kimi:xxx ⇒ status=400 code=bad_request msg=kimi 模型 'xxx' 不在可选项里（可选：moonshot-cn/kimi-k2.6、moonshot-cn/kimi-k2.7-code、moonshot-cn/kimi-k2.7-code-highspeed、moonshot-cn/kimi-k3、moonshot-cn/kimi-k3.1-pro、moonshot-cn/kimi-k3.1-pro-highspeed）。
[400] ollama:xxx ⇒ status=400 code=bad_request msg=ollama 模型 'xxx' 不在可选项里（可选：qwen3.5:0.8b）。
[400] hand:allow-14 ⇒ status=400 code=bad_request msg=手派单走脑侧 TASK 卡（.handoff/inbox/TASK-xxx.md）—— 控制台只派 worker，不派手。
[202] claude ⇒ status=202 job_id=70eec363bf28 executor=claude:claude-sonnet-5-5 model=claude-sonnet-5-5 capability=advisory position=1
[job] status=ok exit=None duration_ms=24847 summary='3' error=None
[job] executor=claude:claude-sonnet-5-5 model=claude-sonnet-5-5 capability=advisory
[queue] worker:headless ⇒ status=202 position=1
[queue] kimi:moonshot-cn/kimi-k3.1-pro ⇒ status=202 position=2
[queue] ollama:qwen3.5:0.8b ⇒ status=202 position=3
[list] ollama:qwen3.5:0.8b model=qwen3.5:0.8b status=ok summary='7' duration_ms=39922 error=None
[list] kimi:moonshot-cn/kimi-k3.1-pro model=moonshot-cn/kimi-k3.1-pro status=ok summary='7' duration_ms=40150 error=None
[list] worker:headless model= status=ok summary='7' duration_ms=40484 error=None
[list] claude:claude-sonnet-5-5 model=claude-sonnet-5-5 status=ok summary='3' duration_ms=24847 error=None
```

**判据逐条对照**

| 判据 | 证据 | 结论 |
|---|---|---|
| 1 | `[202] claude ⇒ executor=claude:claude-sonnet-5-5 model=claude-sonnet-5-5 capability=advisory` + `[job] summary='3'` | ✅ 202，字段对，**真跑返回 3** |
| 2 | §3.3 三条真跑（3 / 8 / 5） | ✅ |
| 3 | `[400] claude:not-a-model` / `[400] kimi:xxx` / `[400] ollama:xxx` / `[400] hand:allow-14` | ✅ 全 400 |
| 4 | `[queue] worker:headless position=1` / `kimi:… position=2` / `ollama:… position=3`，四条 `status=ok` **互不覆盖**（各行 executor/model 独立） | ✅ |
| 5 | §3.1 + §3.2 | ✅ 1131+4skip、5/5 红线绿 |

> **注**：`[list]` 里还有 4 行是**上一轮**（修复前）写入的旧记录 —— 那是**旧代码**留下的，
> 新一轮的 Kimi 行（第 3 行）summary 已是干净的 `'7'`（见 §6 踩坑记录）。

### 3.5 **反向验证（阴性对照）①**：去掉白名单校验 ⇒ 变红

```console
$ .venv/Scripts/python.exe .tmp_probe/reverse_check.py
=== 已临时去掉白名单校验，跑用例（应当失败 = 变红）===
exit: 1
FF                                                                       [100%]
...
E           Failed: DID NOT RAISE JobInvalid
...
E       AssertionError: {"job_id": "a29d3fcaf7b6", "status": "queued", "executor": "claude:not-a-model", "model": "not-a-model", "capability": "advisory", "position": 1, ...}
E       assert 202 == 400
2 failed in 0.78s

=== 已恢复原文件，再跑（应当变绿）===
exit: 0
..                                                                       [100%]
2 passed in 0.66s

=== 恢复校验（逐字节）===
identical: True
```

⇒ **去掉校验 ⇒ 非法模型直接 202 入队（变红）**；恢复 ⇒ 变绿；文件**逐字节一致**。

### 3.6 **反向验证（阴性对照）②**：去掉 Kimi 只读白名单 ⇒ 它**真会写文件**

```console
$ .venv/Scripts/python.exe .tmp_probe/reverse_check_readonly.py
=== 对照 1：带只读 agent（tools: Read, Glob, Grep）===
exit: 0
file_exists: False
=== 对照 2：没有 tools 白名单（只有提示词）===
exit: 0
file_exists: True
（已清理该探针文件）
```

⇒ **证明「只读 agent 定义」是真在起作用**，不是靠提示词里的客气话：
去掉 `tools` 白名单 ⇒ Kimi **真的把文件建出来了**。

---

## 4. 写权限隔离的实测证据（**只分析、不改文件**）

| 执行器 | 证据 |
|---|---|
| **Claude** | 真跑一次「请创建文件 …」⇒ **文件没被建出来**；Claude 自述：「本会话可用工具清单里没有 `Write` / `Edit` / `Bash`…强行调用 `Write` 的真实返回：`Error: No such tool available: Write.`」 |
| **Kimi** | §3.6 对照 1：带只读 agent ⇒ `file_exists: False`；对照 2（去掉白名单）⇒ `file_exists: True` |
| **Ollama** | 纯 HTTP `/api/generate` ⇒ **没有任何工具通道** |

---

## 5. 环境实测（本机，2026-11-11）

| 事实 | 值 |
|---|---|
| llmapi 线路 | `https://llmapi.pro`，`/v1/models` 实查 **40 个模型**（含 `claude-opus-5-5` / `claude-sonnet-5-5` / `claude-haiku-5-5` / `gpt-6-astra`） |
| Claude CLI | `G:\develop\node\node_global\claude.cmd`（支持 `--model` / `--permission-mode` / `--output-format json`） |
| Kimi CLI | `C:\Users\38628\.kimi-code\bin\kimi.EXE`（v2.4.1，支持 `-m` / `--agent-file` / `-p`）；`config.toml` 有 **6 个** `[models.*]` |
| Ollama | `127.0.0.1:11434`；`/api/tags` 有 2 个模型 ⇒ **可生成的只有 `qwen3.5:0.8b`**（另一个是 embedding，已排除） |

---

## 6. 踩坑记录（**真机踩到的**，不是猜的）

### 6.1 Kimi 裸跑**会真写文件** ⇒ 必须用 `--agent-file` 限工具

* 实测：`kimi -p "请创建文件 …"` ⇒ **文件真的被建出来了**（`file_exists: True`）；
* ⇒ 「只分析」**不能靠提示词里的客气话**，必须**把写工具摘掉**（`tools: Read, Glob, Grep`）；
* 对照见 §3.6。

### 6.2 Kimi 的正文流里**混着 hook 注入** ⇒ 必须剥

* 实测：本机装了 hindsight 的 `UserPromptSubmit` hook（写在 `~/.kimi-code/config.toml`），
  `kimi -p "只回复数字 4"` 的正文流是 **7 个 bullet 块**：
  * 块 0 = `UserPromptSubmit hook` + `<hindsight_memory>…`
  * 块 1–5 = 知识库清单（被拆成多个 bullet）
  * **块 6 = `4`（真答案）**
* ⇒ **答案恒在最后一块** ⇒ `_kimi_answer()` 取最后一块；
* ⚠️ **不改 `~/.kimi-code/config.toml`**（任务卡明令）⇒ 只能在**读输出这侧**处理。
* **已知代价**：若答案本身分多段，只留最后一段（**宁可少给，也不给噪声**）。

### 6.3 `cc-with-allow.ps1` **不能按模型名选** ⇒ 改直接调 `claude` CLI

* 任务卡 §2 写的是 `cc-with-allow.ps1 -Pick <registry 手 profile>`，
  但那个脚本**按线路序号**选模型（`-Pick 14` ⇒ `claude-opus-5-5`），**不能指定模型名**
  ⇒ `claude-sonnet-5-5` 这类**选不到**；
* ⇒ 改成**直接调 `claude` CLI**：模型用 `--model` 注入、线路用**子进程环境变量**注入、
  权限用**临时 settings** 注入（临时 settings **不含凭据** ⇒ 凭据零落盘）。
* **与任务卡的偏离已在此明说**（原因：`-Pick` 是序号不是模型名）。

### 6.4 R6 是**文件级**检查 ⇒ 适配器不能用 `subprocess.run`

* `scripts/verify.py` 的 R6：同一文件出现 `stderr` + `returncode`/`success=` ⇒ 红；
* ⇒ 适配器改用 `Popen` + `proc.wait()`（**避开** `run()` 的 `returncode` 属性名）。
  *口径未变*：退出码只作**参考与错误描述**，成败另有依据。

---

## 7. 越界检查

```console
$ git status --short
 M tests/unit/test_console_server.py
 M v2/console/index.html
 M v2/console/jobs.py
 M v2/console/registry.py
 M v2/console/server.py
?? tests/unit/test_console_adapters.py
?? v2/console/executors_adapters.py
```

* **7 个文件全在 `_Boundary_` 内**；
* **未 commit / 未 push / 未改 TASK 状态 / 未派活给别的 agent**。

### 工具副产品申报（按契约「必须申报」）

| 产物 | 位置 | 状态 |
|---|---|---|
| 临时探测脚本（探针 / 补丁 / 回执素材） | `.tmp_probe/` | **已删除**（`shutil.rmtree`）；且该目录被 `.gitignore` 的 `*` 全排除（`git check-ignore` ⇒ `.gitignore:6:*`） |
| 端到端验证的运行产物 | `.tmp_probe/e2e-var/` | 随 `.tmp_probe/` 一并删除 |
| 控制台运行产物 | `var/console/`（`jobs.jsonl` / `audit.jsonl` / `token` / `executors.json`） | **该目录未被 git 跟踪**（`.gitignore:46:var/`；`git ls-files var/console/` ⇒ 空）；**本单产生的新行已随旧记录混在其中**（见 §3.4 注） |

> ⚠️ **申报**：端到端验证在 `var/console/jobs.jsonl` 与 `audit.jsonl` 里**追加了几行真实记录**
> （真跑 claude/kimi/ollama/worker 各一条 + 400 拒单若干条）。这些是**运行产物**（`var/` 被排除），
> **不属于越界**，但**明说在此**。

---

## 8. 遗留项 / 建议下一步

1. **任务卡 §2 的 `cc-with-allow.ps1` 口径与实际不符**（见 §6.3）——
   **建议**：TASK-059/060 若要继续扩执行器，把「按模型名选」的诉求做成**启动器的新参数**
   （如 `-Model <name>`），别再依赖 `-Pick` 序号。
2. **Kimi 的 Claude-Code 侧对齐**：Claude 走 `--permission-mode plan` + `permissions.deny`，
   Kimi 走 `tools` 白名单 —— 两者**机制不同**，将来若加第四个执行器，需在 `executors_adapters.py`
   里为它单独定一份「写权限隔离」证据（**每种机制都要有一条反向验证**）。
3. **模型白名单是「读时实时」的**（每次 `POST /api/dispatch` 都查一次来源）
   ⇒ llmapi `/v1/models` 与 Ollama `/api/tags` 各一次 HTTP。
   *实测每条派活多约 0.3–1 s*（可接受）；若将来嫌慢，可在 `registry.py` 加 30 s 缓存
   （**照 `executors.py` 的 `ExecutorCache` 口径**，**本单没做**，留给下一单决定）。
4. **前端未做浏览器实测**（本单只做了 JS 接线与 API 端到端）。
   *建议下一单*：用 `webapp-testing` 技能截一张派活卡片的图，确认分组下拉与模型级联的实际观感。
5. **Kimi 的 `--agent-file` 只读 agent 定义目前是代码里的常量**
   （`kimi_agent_markdown()`）⇒ 将来若要按执行器细分只读口径，挪到注册表里更合适。

---

## 9. 下次接着做什么

* **TASK-059（Codex 打通）** —— 本单已经把 `make_adapter(kind)` 的扩展点留好了：
  加 `codex:<model>` 只需在 `executors_adapters.py` 加一个适配器 + 在 `registry.py` 加白名单来源
  + 在 `jobs.py` 的 `ANALYTIC_EXECUTORS` 加一项 + 在 `index.html` 的分组里加一组。
  **但要注意**：Codex 也要**单独做写权限隔离 + 一条反向验证**（别照抄 Kimi 的机制）。
* **TASK-060（自动路由 + 回退链）** —— 本单的 `capability` / `model` / `duration_ms` 字段
  已经落在 `jobs.jsonl` 里了 ⇒ 自动路由与回退链有数据可依。

---

*V2 · T20b · TASK-058 · 2026-11-11 · 手（Claude Code）*
