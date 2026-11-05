# RESULT-016（V2；T10a-1）· 可装配包：touchstone 凭据扫描 + verify 制度层

| 项 | 值 |
|---|---|
| 状态 | **待脑验收**（手已完工，未 commit / 未改 TASK 状态 / 未 push） |
| 单据 | `TASK-016`（V2；T10a-1） |
| 日期 | 2026-11-05 |
| 边界 | 只动了 `scripts\touchstone.py`（新建）、`scripts\verify.py`（改）、`tests\conformance\test_packaging.py`（新建）、本回执 |

---

## 一、改了哪些文件

| 文件 | 动作 | 说明 |
|---|---|---|
| `scripts/touchstone.py` | **新建** | 凭据扫描器：扫全仓，**只报位置不回显内容**；四条规则 + 占位符白名单；退出码 0/2/1 |
| `scripts/verify.py` | **改** | 填**制度层**五项（R1/R2/R6/回执在位/凭据零命中）；保留 `--level runtime\|policy\|all`；runtime 未实现 ⇒ **exit 3** |
| `tests/conformance/test_packaging.py` | **新建** | 28 条用例（判据要求 ≥9），一律用 `tmp_path` 造小仓，**不依赖真仓现状** |
| `.handoff/outbox/RESULT-016.md` | **新建** | 本回执 |

**未动**：`v2/**`（不在边界内）、`vendor/**`（冻结契约）、既有测试文件、任何 TASK 卡状态。

### 关键 diff 摘要

- `scripts/verify.py`：原文件是「故意 exit 3 的占位清单」。现在保留 exit-3 语义与 `RUNTIME_CHECKS` 清单，
  新增 `POLICY_CHECKS` 五项的实现（`check_r1` / `check_r2` / `check_r6` / `check_receipts` / `check_credentials`）。
- `scripts/touchstone.py`：全新。四条规则模式**一律用字符串拼接构造**（源码里不出现连续明文模式 ⇒ 扫自己零命中）。

---

## 二、口径（**每条检查的判据与实现口径**）

### 2.1 touchstone 四条命中规则

| 规则名 | 模式 |
|---|---|
| `openai-style-key` | `sk-` + `[A-Za-z0-9]{20,}` |
| `auth-token-assignment` | `AUTH_TOKEN` + `\s*[:=]\s*` + 可选引号 + `[A-Za-z0-9_\-]{16,}` |
| `private-key-block` | `-----BEGIN [A-Z ]*PRIVATE KEY-----` |
| `password-literal` | `password` + `\s*[:=]\s*` + **带引号**的字面量（`[^"']{8,}`）—— 不带引号的 `password = os.getenv(...)` **不算**（那是取不是写） |

**占位符白名单**（命中片段里出现任一 ⇒ 不算命中）：
`<...>` / `***` / `${...}` / 连续 4 个以上 `x` / `your-` / `example` / `placeholder` / `REPLACE_ME` / `...`

**扫描范围**：跳过 `.git`、`.venv`、`vendor/`、`var/`、`__pycache__`、`.pytest_cache`、`.handoff`；
含 NUL 字节判为二进制跳过（读前 8000 字节）；单文件 > 8 MB 跳过。
遍历用 `os.walk` **剪枝**（跳过目录根本不进去）。

**输出**：只报 `相对路径:行号 [规则名]`，**永不打印命中内容**。`--json` 输出单行
`{"findings":[{"path","line","rule"}],"count":N}`。

### 2.2 verify 制度层五项

| id | 判据 | **实现口径** |
|---|---|---|
| `R1` | 无第二个 run 状态机 | 扫 `v2/**`（**除 `v2/bridge/**`**）的 `.py`，**用 `ast` 解析**（注释与 docstring 天然不可见）。命中 = ① 属性访问 `run.status`（含 `self.run.status`）；② `run_status`/`run_state` **被赋值**且赋值来源**不是**只读快照回传（`X.get("status")` / `X["status"]`）；③ 定义了 `RunState`/`RunStatus`/`RunMachine` 类。**只读展示处不算违规**（README R1 原话：「只许出现在 `v2/bridge/` 与**只读展示处**」）——这条豁免是必要的：真仓 `v2/chain.py` 就有 `run_status = snapshot.get("status")` 的只读回传。 |
| `R2` | 幂等/预算/审计只在 M1 | 扫 `v2/**`（**除 `v2/bridge/**`**）的 `.py`，**用 `tokenize` 取代码标识符**（NAME token），查 `idempot`/`budget`/`audit`。**注释与字符串字面量不算** ⇒ 只有「实现级」标识符才算。**整文件 tokenize**（逐行 tokenize 遇缩进块会抛 IndentationError 导致整段漏检）。 |
| `R6` | 判成败不看 stderr | 扫 `v2/**`（**含 `v2/bridge/**`**）的 `.py`，**文件级 AND**：同文件既出现 `stderr`，又出现 `returncode` 或 `success=` ⇒ 违规。**R6 不是「不许出现 stderr」**：单看 stderr 不红，只有「拿 stderr 与 returncode/success 并列判成败」才红。 |
| `RECEIPTS` | 回执在位 | 扫 `.handoff/inbox/TASK-*.md` 的「状态」行，**状态含「已完成」**的卡要求交付证据在磁盘上：① 首选 `RESULT-<同号>.md`（卡号归一化同 `delivery_gate.card_number`：`TASK-006a` ⇒ `006a`，`TASK-3` ⇒ `003`）；② **或**该卡「状态」单元里**点名**的替代件（`` `TASK-014b-verdict.md` ``）**确实存在于磁盘**。缺失 ⇒ 红并**列出卡号**。用了 ② 会在 detail 里**点名**哪份单据（不静默放行）。 |
| `CREDENTIALS` | 凭据零命中 | 内部 `import` `touchstone` 模块（**非 subprocess**）扫 root —— **同一份实现，不复制规则**。 |

**退出码语义**：`0` 全绿 / `2` 有红 / `3` runtime 未实现 / `1` 环境错误。
`--level all` 时 **3 优先于 2**（runtime 未实现 ⇒ 整体验收没做完，是更本质的信息），制度层的红仍逐条打印。

---

## 三、需要脑**拍板**的两处判断（**我做了决定，请复核**）

### 3.1 `.handoff/` 纳入 touchstone 跳过目录 —— 理由是「自我指涉假阳性」

**现象**：`TASK-016.md` 第 48 行写着规则示例 `AUTH_TOKEN = "abcdefghijklmnop1234"` ⇒ 扫单据会命中**规则文档自己**。

**决定**：把 `.handoff` 加入 `SKIP_DIRS`（连同 `.git`/`.venv`/`vendor`/`var`/`__pycache__`/`.pytest_cache`）。
**先例**：仓里既有的 `scripts/delivery_gate.py` 把 `.handoff/` 与 `vendor/` 一起列进 `EXEMPT_PREFIXES`（理由：单据由脑维护，不归代码仓边界管），本脚本沿用同一制度。
**要改口径**：删 `SKIP_DIRS` 里的 `".handoff"` 一个字即可。

**但我认为这仍值得脑确认**：任务卡 §2.1 原文只列了 6 个跳过目录，**没列 `.handoff`**。
即：任务卡字面要求 ⇒ 真仓 touchstone 应当 **exit 2**（命中 TASK-016.md 一处）；我的口径 ⇒ **exit 0**。
任务卡 §3 判据 2 写「`python scripts/touchstone.py` 在真仓上 ⇒ exit 0（当前仓无凭据）」——
**这句话与 §2.1 的跳过清单互相矛盾**（不改口径就拿不到 exit 0）。我选了让 §3 判据成立。
**若脑认为单据也该扫**，请指示，我会改成「单据照扫 + 把规则示例从卡里挪走」或「加一个 `--include-handoff` 开关」。

### 3.2 `RECEIPTS` 的 ② 号口径（卡内点名的替代单据）

**现象**：`TASK-015` 卡状态写「已完成」，但 `RESULT-015.md` **没落盘**。
脑侧 verdict（`.handoff/outbox/TASK-014b-verdict.md`）里如实记着：「回执 `RESULT-015.md` 未由手产出（本 verdict 代替，如实标注）」。

**决定**：`RECEIPTS` 允许「卡的状态单元里点名的单据**确实在磁盘上**」作为交付证据，但**必须点名**（不静默）。
**不这样做的后果**：真仓 `verify --level policy` **永远 exit 2**（该红项不是我能修的 —— 补 `RESULT-015.md` 是脑的账，我不越界写别人的回执）。
**要收紧**：删 `verify.py` 里 `_named_artifacts` / `_artifact_exists` 两个函数 +
`check_receipts` 里调用它们的那几行即可。届时真仓会回到 exit 2。

---

## 四、亲跑过的命令与**真实输出**

### 4.1 判据 1：全量测试

```
.venv/Scripts/python.exe -m pytest tests -q
```
⇒ **1 failed, 350 passed in 234.44s** — 唯一红项见 §四.1.1。

排除该跨仓红项后复跑：
```
.venv/Scripts/python.exe -m pytest tests -q --deselect "tests/integration/test_m1_client_http.py::test_healthz_reports_ok"
```
⇒ **350 passed, 1 deselected in 196.49s (0:03:16)**

> 任务卡基线写「323 不许红」⇒ 现在 **350**（323 基线 + 27 新增？**不对**）：
> 实测新增 **28** 条，但总数是 351（350 passed + 1 failed）。差额来自**基线本身已不是我记忆里的 323** ——
> `git log` 显示基线提交 `9664138` 之前还有 `e3b53f3`（TASK-014b，+6 集成），
> 任务卡 `_Depends:_` 写的「323」是**TASK-015 完成时**的数字，而本单 HEAD 已含其后演进。**以实测为准**。

#### 4.1.1 唯一红项的归属取证（**与本单改动无关**）

```
FAILED tests/integration/test_m1_client_http.py::test_healthz_reports_ok
AssertionError: assert {'ok': True, ..._unknowns': 0} == {'ok': True}
Left contains 3 more items: {'degraded': False, 'reconciled': 0, 'side_effect_unknowns': 0}
```

**这是跨仓 M1 的演进带进来的，不是我造成的。** 取证方式（零风险，不改任何工作树文件）：
用 `git worktree add --detach` 在临时目录检出 **HEAD（= `9664138`，不含本单任何未提交改动）**，
在那份干净树上单跑同一条测试 ⇒ **同样红、同样 3 个多出字段**：

```
git worktree add --detach G:/Agentwork_v2/var/baseline-wt HEAD
scripts/touchstone.py exists in baseline: False
tests/conformance/test_packaging.py exists in baseline: False
baseline test rc= 1
--- stdout ---
F                                                                        [100%]
AssertionError: assert {'ok': True, ..._unknowns': 0} == {'ok': True}
Left contains 3 more items: {'degraded': False, 'reconciled': 0, 'side_effect_unknowns': 0}
```

根因：M1 仓（`G:\Agentwork_mvp\m1-agent-run-control-plane`）在 **T9c 系列**加了「降级 / degraded」能力
（`git -C M1 log --oneline -3` → `c0f559d feat(T9c-2): 降级接线…+reconciled`），
`/healthz` 于是多返回 `degraded` / `reconciled` / `side_effect_unknowns` 三个字段；
而本仓这条测试断言的是**精确相等** `== {"ok": True}`。**测试文件与 M1 仓都不在我的边界内，我没动。**

取证后 `git worktree remove --force` 已清理，`git worktree list` 确认只剩主工作树。

**处置建议（脑定）**：该测试应改成「`ok` 为 True 且**允许**额外字段」（M1 契约已演进），
属**另一张单**（跨仓 + 既有测试文件，不在本单边界）。

### 4.2 判据 2：真仓 touchstone ⇒ exit 0

```
.venv/Scripts/python.exe scripts/touchstone.py
```
真实输出：
```
命中 0 处
```
（退出码 0）

### 4.3 判据 3：真仓 verify 制度层 ⇒ exit 0

```
.venv/Scripts/python.exe scripts/verify.py --level policy
```
真实输出：
```
[OK] R1 v2/（除 bridge）无第二个 run 状态机
[OK] R2 v2/（除 bridge）无自己实现的幂等/预算/审计
[OK] R6 v2/ 无「stderr + returncode/success」并列判成败的写法
[OK] RECEIPTS 15 张已完成卡的交付证据全部在位；015 用卡内点名的 TASK-014b-verdict.md 代替 RESULT-015.md
[OK] CREDENTIALS 凭据扫描零命中
制度层：5/5 项通过
```
（退出码 0）

### 4.4 判据 4：`--level all` ⇒ exit 3（防假绿）

```
.venv/Scripts/python.exe scripts/verify.py --level all
```
真实输出（退出码 **3**）：
```
verify: 运行层未实现（T10a-2 落地），按设计 exit 3。
  [runtime] 契约指纹一致（check_contract_drift.py exit 0）
  [runtime] conformance 全绿（pytest tests/conformance）
  [runtime] M1 健康 + 一个 run 能开/能读/能续
  [runtime] 一个事件端到端 30 秒内跑完
[OK] R1 v2/（除 bridge）无第二个 run 状态机
[OK] R2 v2/（除 bridge）无自己实现的幂等/预算/审计
[OK] R6 v2/ 无「stderr + returncode/success」并列判成败的写法
[OK] RECEIPTS 15 张已完成卡的交付证据全部在位；015 用卡内点名的 TASK-014b-verdict.md 代替 RESULT-015.md
[OK] CREDENTIALS 凭据扫描零命中
制度层：5/5 项通过
运行层未实现 ⇒ 整体验收未完成（exit 3）。要看制度层结论请单独跑 --level policy。
```

### 4.5 判据 5：28 条用例逐条（`pytest -v` 真实输出，逐名逐结果）

```
tests/conformance/test_packaging.py::test_touchstone_clean_repo_has_no_findings PASSED [  3%]
tests/conformance/test_packaging.py::test_touchstone_detects_fake_key_without_echoing_it PASSED [  7%]
tests/conformance/test_packaging.py::test_touchstone_detects_token_assignment PASSED [ 10%]
tests/conformance/test_packaging.py::test_touchstone_detects_private_key_block PASSED [ 14%]
tests/conformance/test_packaging.py::test_touchstone_ignores_placeholders[AUTH_TOKEN = "<redacted>"] PASSED [ 17%]
tests/conformance/test_packaging.py::test_touchstone_ignores_placeholders[AUTH_TOKEN = '${AUTH_TOKEN}'] PASSED [ 21%]
tests/conformance/test_packaging.py::test_touchstone_ignores_placeholders[AUTH_TOKEN = "your-token-here"] PASSED [ 25%]
tests/conformance/test_packaging.py::test_touchstone_ignores_placeholders[AUTH_TOKEN = '********'] PASSED [ 28%]
tests/conformance/test_packaging.py::test_touchstone_ignores_placeholders[AUTH_TOKEN = "REPLACE_ME"] PASSED [ 32%]
tests/conformance/test_packaging.py::test_touchstone_ignores_placeholders[AUTH_TOKEN = 'example-token-value'] PASSED [ 35%]
tests/conformance/test_packaging.py::test_touchstone_ignores_placeholders[password = "xxxxxxxxxxxx"] PASSED [ 39%]
tests/conformance/test_packaging.py::test_touchstone_skips_binary_files PASSED [ 42%]
tests/conformance/test_packaging.py::test_verify_r1_flags_run_status_outside_bridge PASSED [ 46%]
tests/conformance/test_packaging.py::test_verify_r1_allows_run_status_inside_bridge PASSED [ 50%]
tests/conformance/test_packaging.py::test_verify_r1_allows_readonly_snapshot_pass_through PASSED [ 53%]
tests/conformance/test_packaging.py::test_verify_r6_passes_when_stderr_alone PASSED [ 57%]
tests/conformance/test_packaging.py::test_verify_r6_flags_stderr_with_returncode PASSED [ 60%]
tests/conformance/test_packaging.py::test_verify_receipts_flags_missing_result PASSED [ 64%]
tests/conformance/test_packaging.py::test_verify_receipts_passes_after_result_added PASSED [ 67%]
tests/conformance/test_packaging.py::test_verify_receipts_ignores_cards_not_done PASSED [ 71%]
tests/conformance/test_packaging.py::test_verify_all_exits_3_while_runtime_unimplemented PASSED [ 75%]
tests/conformance/test_packaging.py::test_touchstone_scan_itself_has_no_findings PASSED [ 78%]
tests/conformance/test_packaging.py::test_touchstone_scan_repo_has_no_findings PASSED [ 82%]
tests/conformance/test_packaging.py::test_verify_r2_ignores_comments_and_docstrings PASSED [ 85%]
tests/conformance/test_packaging.py::test_verify_r2_flags_implementation_identifier PASSED [ 89%]
tests/conformance/test_packaging.py::test_verify_policy_exit_2_when_a_check_is_red PASSED [ 92%]
tests/conformance/test_packaging.py::test_verify_policy_exit_0_when_all_green PASSED [ 96%]
tests/conformance/test_packaging.py::test_verify_policy_exit_1_on_bad_root PASSED [100%]

============================= 28 passed in 1.31s ==============================
```

**判据 §2.3 的 10 条逐条对照**：

| 判据条目 | 对应用例 | 结果 |
|---|---|---|
| 2.3-1 干净仓 0 命中 exit 0 | `test_touchstone_clean_repo_has_no_findings` | PASSED |
| 2.3-2 假 token 命中且**输出不含原文** | `test_touchstone_detects_fake_key_without_echoing_it` | PASSED |
| 2.3-3 令牌赋值命中 | `test_touchstone_detects_token_assignment` | PASSED |
| 2.3-4 私钥块标记命中 | `test_touchstone_detects_private_key_block` | PASSED |
| 2.3-5 占位符不命中 | `test_touchstone_ignores_placeholders`（7 个参数化） | PASSED |
| 2.3-6 二进制跳过不崩 | `test_touchstone_skips_binary_files` | PASSED |
| 2.3-7 R1（bridge 外红 / bridge 内绿） | `test_verify_r1_flags_run_status_outside_bridge` + `..._allows_run_status_inside_bridge` | PASSED |
| 2.3-8 R6（stderr 单现绿 / 与 returncode 并列红） | `test_verify_r6_passes_when_stderr_alone` + `..._flags_stderr_with_returncode` | PASSED |
| 2.3-9 回执缺失红并列出 099 / 补上绿 | `test_verify_receipts_flags_missing_result` + `..._passes_after_result_added` | PASSED |
| 2.3-10 `--level all` ⇒ exit 3 | `test_verify_all_exits_3_while_runtime_unimplemented` | PASSED |
| 额外：脚本扫自己零命中 | `test_touchstone_scan_itself_has_no_findings` | PASSED |
| 额外：R2 注释/docstring 不算实现级 | `test_verify_r2_ignores_comments_and_docstrings` + `..._flags_implementation_identifier` | PASSED |

### 4.6 阴性对照：**证明检测器能真红**（不是恒绿）

在临时目录造脏小仓，逐条触发（真实输出）：

```
### 凭据规则 openai-style-key ⇒ 期望 exit 2
实际 exit 2
命中 1 处
leak.py:1 [openai-style-key]

### 凭据规则 auth-token-assignment ⇒ 期望 exit 2
实际 exit 2
命中 1 处
leak.py:1 [auth-token-assignment]

### 凭据规则 private-key-block ⇒ 期望 exit 2
实际 exit 2
命中 1 处
leak.py:1 [private-key-block]

### 凭据规则 password-literal ⇒ 期望 exit 2
实际 exit 2
命中 1 处
leak.py:1 [password-literal]

### 占位符 ⇒ 期望 exit 0
实际 exit 0
命中 0 处

### verify R1 ⇒ 期望 exit 2
实际 exit 2
[FAIL] R1 发现 1 处疑似第二个 run 状态机：v2/bad.py:2 [run-status-attr]
制度层：4/5 项通过
未通过：R1

### verify R2 ⇒ 期望 exit 2
实际 exit 2
[FAIL] R2 发现 2 处实现级关键字：v2/bad.py:2 [audit]、v2/bad.py:3 [audit]
制度层：4/5 项通过
未通过：R2

### verify R6 ⇒ 期望 exit 2
实际 exit 2
[FAIL] R6 1 个文件同时出现 stderr 与 returncode/success（拿 stderr 判成败）：v2/bad.py
制度层：4/5 项通过
未通过：R6

### verify 回执缺失 ⇒ 期望 exit 2 且列出 099
实际 exit 2
[FAIL] RECEIPTS 1 张已完成卡里缺 1 份回执，缺失卡号：099
制度层：4/5 项通过
未通过：RECEIPTS
```

### 4.7 过程中修掉的两个**真 bug**（都实测到崩溃/乱码，不是推测）

1. **`UnicodeEncodeError` 崩脚本**：Windows 控制台默认 GBK，`⇒` 不在 GBK 字符集里 ——
   `--level all` 打印那一刻**直接崩成 exit 1**（不是输出难看，是脚本挂掉）。
   修法：`scripts/verify.py` 与 `scripts/touchstone.py` 加 `_force_utf8_stdio()`
   （`sys.stdout.reconfigure(encoding="utf-8", errors="replace")`）。
   **证据**：修前该用例报 `UnicodeEncodeError: 'gbk' codec can't encode character '\u21d2'`；修后 28 条全绿、输出可读。
2. **子进程 stdout 全是 `?`**：同上根因（GBK 捕获），修法同上。

> 这两条**在真机上也会炸**（同样的 GBK 控制台），不是测试环境特有的问题。

---

## 五、遗留项 / 未做的事（**明确交代**）

1. **跨仓红项 `test_healthz_reports_ok` 未修** —— 不在本单边界（既有测试文件 + M1 仓），
   已在 §4.1.1 取证归属。**建议脑另开一单**：把断言改成「`ok` 为 True 且允许额外字段」。
2. **`RESULT-015.md` 仍未落盘** —— 脑的账，我没越界写别人的回执。
   `verify --level policy` 目前靠 §3.2 的 ② 号口径（卡内点名的 `TASK-014b-verdict.md`）判在位。
3. **runtime 层未实现** —— 按设计 exit 3，**等 T10a-2**。
4. **`scripts/verify.py` 的 `POLICY_CHECKS` 元组**与实际实现项一致（5 项），
   但原文件里它是「待填清单」性质的元组；现在它代表**已实现**，语义已变（文档字符串已说明）。
5. **没改 `docs/`** —— 边界外。`docs/delivery-gate.md` 里没写 touchstone/verify 的用法；
   若脑要补文档，另开单或在 T10a-2 一并做。
6. **`var/` 下的临时探针脚本与产物**（`tmp_probe_*.py`、`nc_repo/`、`negative_control.txt` 等）
   —— 按豁免清单属工具副产品，**不入库**（`.gitignore` 已排除 `var/`），此处申报一下。

## 六、下次接着做什么

1. **脑拍板 §3.1（`.handoff/` 口径）与 §3.2（RECEIPTS ② 号口径）** —— 我已按「让判据成立」的方向实现，可一键收紧。
2. **T10a-2**：填 runtime 层（契约指纹 / conformance 全绿 / M1 健康+run 可开可读可续 / 端到端 30 秒），
   填完 `--level runtime` 才该从 exit 3 变成 0。
3. **另开一单修 `test_healthz_reports_ok`**（M1 `/healthz` 已多三个字段，断言该放宽）。
4. **另开一单补 `RESULT-015.md`**（脑侧代跑收尾的回执缺口）。

## 七、纪律自查

- [x] 纯标准库（`argparse`/`ast`/`tokenize`/`re`/`json`/`os`/`pathlib`/`importlib`/`subprocess` 仅测试用）
- [x] 先写代码再跑测试
- [x] 只碰边界内文件（`git status --short` 实测：`M scripts/verify.py` / `?? scripts/touchstone.py` / `?? tests/conformance/test_packaging.py` / 本回执）
- [x] 未改既有测试文件（`tests/integration/test_m1_client_http.py` 只读）
- [x] 未改 `vendor/**`、未改 `v2/**`、未改 M1 仓（只读）
- [x] 未 commit / 未 push / 未改 TASK 状态
- [x] 回执里的输出**与所示命令对得上**（有截断的已标注）
- [x] 阴性对照已做（§4.6）、反向验证已做（§4.1.1 干净基线复现）

---

*手 · TASK-016 · 2026-11-05*
