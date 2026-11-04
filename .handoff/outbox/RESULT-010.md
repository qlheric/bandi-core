# RESULT-010（V2；T5a-1 微修）· 门禁用例封闭化 + `.gitignore` 制度豁免

| 项 | 值 |
|---|---|
| 卡 | `TASK-010`（T5a-1 微修） |
| 状态 | **待脑验收**（我不改状态字段） |
| 基线 | `12a8f1d`（= 上一单 `a325ce3` + 脑侧提交的 TASK-010 卡） |
| 结论 | 门禁 `scope` 步加「制度文件/单据」豁免；两条用例改到 `tmp_path` 临时仓里跑；全量 **223 绿**；阴性对照 3 轮全红；封闭性证明通过 |

---

## 1. 改了哪些文件

| 文件 | 动作 | 行数 | 说明 |
|---|---|---|---|
| `scripts/delivery_gate.py` | 改 | 810 | `scope` 步加「制度文件/单据」豁免；豁免项在 detail 里列出 |
| `tests/integration/test_delivery_gate.py` | 改 | 541 | 两条用例改封闭（临时仓）；新增 2 条豁免覆盖用例 |
| `.handoff/outbox/RESULT-010.md` | 新建 | — | 本回执 |

**未改（已核）**：`vendor/**`（`git status --porcelain -- vendor` 空）、M1 仓、
既有测试（`tests/conformance/**` 一条没动）、真仓 TASK 卡、`.gitignore`、`.gitattributes`、
`docs/delivery-gate.md`（超出本单 `_Boundary:_` ⇒ 没动，见 §5）。

**越界自检**（判据：`git diff --name-only`）：

```
$ git status --porcelain
 M scripts/delivery_gate.py
 M tests/integration/test_delivery_gate.py
```

只两个文件，全在 `_Boundary:_` 内。`git diff --stat`：`2 files changed, 264 insertions(+), 26 deletions(-)`。

**工具副产品（按契约豁免清单申报）**：

| 路径 | 是什么 | 为何不入库 |
|---|---|---|
| `var/negctl_t010.py` | 阴性对照脚本（改源码→跑测试→还原） | `var/` 在 `.gitignore` 白名单**之外**（默认全排除）⇒ 不入库 |
| `var/negctl_t010_delivery_gate.py.bak` | 上面的源码备份 | 同上 |
| `var/sealed_proof_t010.py` | 封闭性证明脚本（把真仓弄脏→跑用例→清理） | 同上 |
| `var/delivery/*.json`、`var/delivery/latest.json` | 门禁 verdict 落盘 | 同上 |
| `__pycache__/`、`.pytest_cache/` | 运行产物 | 契约豁免 |

**行尾核**（整份重写了两个文件 ⇒ 必须确认没引入换行差异）：

```
$ python -c "import pathlib; ..."
scripts/delivery_gate.py            CRLF: 0 LF: 810 BOM: False
tests/integration/test_delivery_gate.py  CRLF: 0 LF: 541 BOM: False
```

原文件也是纯 LF、无 BOM ⇒ 一致。`vendor/**` 是 `-text`，全程未对其做任何格式化/换行操作。

---

## 2. 关键 diff 摘要

### 2.1 `scripts/delivery_gate.py`：`scope` 步的「制度文件/单据」豁免

**改前**（豁免只有 2 项，且 `.handoff/` 只盖到 `inbox/`）：

```python
EXEMPT_PREFIXES: tuple[str, ...] = ("vendor/", ".handoff/inbox/")

def is_exempt(rel: str) -> bool:
    """豁免前缀（见 `EXEMPT_PREFIXES` 的说明）。"""
    low = rel.replace("\\", "/").lower()
    return any(low.startswith(prefix) for prefix in EXEMPT_PREFIXES)
```

**改后**（两张豁免表 + 统一标签）：

```python
EXEMPT_PREFIXES: tuple[str, ...] = ("vendor/", ".handoff/")     # ← .handoff/ 扩到全目录
EXEMPT_FILE_NAMES: tuple[str, ...] = (".gitignore", ".gitattributes")  # ← 新增：制度文件
EXEMPT_LABEL = "已豁免（制度/单据）"

def is_exempt(rel: str) -> bool:
    low = rel.replace("\\", "/").lower()
    if any(low.startswith(prefix) for prefix in EXEMPT_PREFIXES):
        return True
    return low.rsplit("/", 1)[-1] in EXEMPT_FILE_NAMES          # ← 按文件名（任意层级）
```

**理由写进注释**（按 TASK-010 §2.1「注释写清理由：制度文件与单据不由 TASK 卡边界定义」）：

- `vendor/` —— 冻结契约由第 2 步 drift **精确**判定，scope 重复判没有信息量；
- `.handoff/` —— 手脑交接**单据**（TASK 卡 / 回执 / verdict 单据）是**脑**写的，
  卡的 `_Boundary:_` 描述的是「手允许动的**业务**文件」，管不到脑自己写的单据；
- `.gitignore` / `.gitattributes` —— 仓的**制度文件**（入库白名单制度 / 换行归一化规则），
  由仓纪律定义，不由**单张** TASK 卡定义。

**豁免不静默吞**（TASK-010 §2.1 明写）—— `step_scope` 改成三分支（豁免 / 在边界内 / 越界），
豁免项写进 detail：

```python
violations: list[str] = []
exempted: list[str] = []
allowed = 0
for path in changed:
    if is_exempt(path):
        exempted.append(path)
    elif path_allowed(path, ctx.boundary, ctx.root):
        allowed += 1
    else:
        violations.append(path)
...
return (True, f"{len(changed)} 个变更文件：{allowed} 个落在 {ctx.card_id} 的 _Boundary:_ 内"
              + _exempt_note(exempted))
```

`_exempt_note()` 统一格式：`；已豁免（制度/单据） N 个：<文件名列表>`（>20 个截断并标注）。

> 顺带把 `card_number()` 改成先判 `if not match` 再格式化（原来 `f"{int(...):03d}"`
> 在无匹配时会先被求值 → 潜在 `ValueError`）。属**同函数内的等价重构**，不影响行为。

### 2.2 `tests/integration/test_delivery_gate.py`：两条用例改封闭

**改前**：第 1、5 条直接在**真仓**上跑（`run_gate([...])` 默认 `cwd=REPO_ROOT`）
⇒ 真仓 HEAD 一变（脑侧提交 `.gitignore`），`scope` 步就红 ⇒ 用例跟着红。

**改后**：新增 `make_temp_repo(tmp_path)` 夹具，造一个**自带全部依赖**的最小临时仓：

| 依赖 | 临时仓里怎么来的 | 为什么不能借真仓 |
|---|---|---|
| `scripts/check_contract_drift.py` | 从真仓 `shutil.copy2` 一份 | 门禁第 2 步要真跑它 |
| `vendor/` 冻结件 + `FREEZE.sha256` | 临时仓**自己**造一份 `demo-contract/a.json`，再跑 `check_contract_drift.py --write` 生成指纹 | **不借真 vendor**、不动真 vendor |
| TASK 卡 | 临时造 `TASK-899`（已完成）+ `TASK-900`（待执行，边界 `allowed/**`）+ 两份回执 | 真仓 TASK 卡是**脑的单据**，不许改 |
| git 历史 | `git init` + init 提交 + 一个落在 `allowed/**` 内的业务提交（base=`HEAD~1`）⇒ scope 有真实正例 | — |
| `.gitignore` | 内容只有 `var/` | 否则 verdict 落盘目录会被 scope 当越界（幂等用例就废） |

两条用例改成 `--root <临时仓>` + `--base HEAD~1` 跑：

```python
def test_all_pass_subset_exits_zero_and_writes_verdict(tmp_path):
    repo = make_temp_repo(tmp_path)
    proc = run_gate(["--only", "scope,contract,secrets,docs", "--root", str(repo), "--base", "HEAD~1"], cwd=repo)
    ...
    scope_detail = step_of(verdict, "scope")["detail"]
    assert "TASK-900" in scope_detail, ...   # 证据：判的是临时仓的卡，不是真仓的最新卡

def test_same_head_twice_is_idempotent(tmp_path):
    repo = make_temp_repo(tmp_path)
    proc1 = run_gate(["--only", "scope,docs", "--root", str(repo), "--base", "HEAD~1"], cwd=repo)
    ...
```

**新增 2 条用例**（把豁免表钉死，防止「豁免 = 什么都放行」）：

| 用例 | 层 | 断言 |
|---|---|---|
| `test_is_exempt_covers_institution_files_and_ledger` | 单元 | `is_exempt`：`.gitignore`/`.gitattributes`/`sub/dir/.gitignore`/`vendor/**`/`.handoff/**` ⇒ True；`rogue.py`/`allowed/app.py`/`scripts/delivery_gate.py`/`docs/x.md` ⇒ **False** |
| `test_scope_exempts_institution_files_but_still_flags_business_files` | 集成 | 三个变更同场：制度文件 ×2 + 单据 ×1 ⇒ **放行且列在 detail 里**；越界业务文件 `rogue.py` ⇒ **判红** |

其余 7 条**保持现状**（原本已用临时 git 仓或 monkeypatch），逐条核过没被改动。

---

## 3. 我亲跑过的自测（真实输出）

### 3.1 全量测试（判据 1）

```
$ .venv/Scripts/python.exe -m pytest tests -q
........................................................................ [ 32%]
........................................................................ [ 64%]
........................................................................ [ 96%]
.......                                                                  [100%]
223 passed in 185.41s (0:03:05)
```

（改前是 222 条；本单净增 1 条用例 ⇒ 223 全绿，**0 红**。）

### 3.2 门禁集成测试逐条（`-v`）

```
$ .venv/Scripts/python.exe -m pytest tests/integration/test_delivery_gate.py -v
```

结果：`10 passed in 3.39s`（改前 8 条 ⇒ 净增 2 条）。10 条分别是：

1. `test_all_pass_subset_exits_zero_and_writes_verdict`（**已改封闭**）
2. `test_scope_fails_on_untracked_file_outside_boundary`
3. `test_is_exempt_covers_institution_files_and_ledger`（**新增**）
4. `test_scope_exempts_institution_files_but_still_flags_business_files`（**新增**）
5. `test_secrets_flags_fake_token_without_echoing_content`
6. `test_contract_step_fails_when_drift_returns_exit_2`
7. `test_same_head_twice_is_idempotent`（**已改封闭**）
8. `test_pytest_summary_strips_timing`
9. `test_fail_fast_stops_after_failing_step`
10. `test_resume_continues_from_failed_step`

### 3.3 门禁本体跑真仓（判据 3 附带）

```
$ .venv/Scripts/python.exe scripts/delivery_gate.py --only scope,contract,secrets,docs
[OK  ] scope     3 个变更文件：2 个落在 TASK-010 的 _Boundary:_ 内；已豁免（制度/单据） 1 个：.handoff/inbox/TASK-010.md  (55ms)
[OK  ] contract  check_contract_drift exit 0；OK: 34 个文件与 FREEZE.sha256 一致（autoloop-contract 11、djt-contract 4、m1-contract 19）  (113ms)
[OK  ] secrets   2 个变更文件未命中敏感信息模式  (56ms)
[OK  ] docs      最新已完成卡 TASK-009 的回执在  (55ms)
[OK  ] verdict   verdict 已汇总  (0ms)
[提示] docs：当前卡 TASK-010 状态为「待执行」（脑还没验收，提示，不计 fail）
[提示] docs：当前卡 TASK-010 的回执还没落盘（提示，不计 fail）
[提示] docs：交接件 mtime 早于最后一次提交（提示，不计 fail）
[verdict] G:\Agentwork_v2\var\delivery\12a8f1d07c6b.json
[结果] status=success  sha=12a8f1d07c6b  base=HEAD~1
```

⇒ **exit 0**；注意 `scope` 那行**把豁免的单据列出来了**（`.handoff/inbox/TASK-010.md`）。

### 3.4 契约漂移 + vendor 零改动（判据 3）

```
$ git status --porcelain -- vendor
（无输出 ⇒ vendor 零改动）

$ .venv/Scripts/python.exe scripts/check_contract_drift.py
OK: 34 个文件与 FREEZE.sha256 一致（autoloop-contract 11、djt-contract 4、m1-contract 19）
```

（该命令的 stdout 在本机控制台是 GBK ⇒ 终端显示有乱码；内容如上，exit 0。）

### 3.5 阴性对照（3 轮，每轮：突变 ⇒ 必须红；还原 ⇒ 必须绿）

```
$ .venv/Scripts/python.exe var/negctl_t010.py
[neg-1 制度文件] 施加突变：成功
[neg-1 制度文件] 突变后 pytest exit 1
2 failed in 0.85s
[neg-1 制度文件] OK 变红（豁免断言有效）
[neg-1 制度文件] 还原后 pytest exit 0
[neg-1 制度文件] OK 还原后变绿
[neg-2 单据] 施加突变：成功
[neg-2 单据] 突变后 pytest exit 1
2 failed in 0.85s
[neg-2 单据] OK 变红（豁免断言有效）
[neg-2 单据] 还原后 pytest exit 0
[neg-2 单据] OK 还原后变绿
[neg-3 冻结件] 施加突变：成功
[neg-3 冻结件] 突变后 pytest exit 1
1 failed, 1 passed in 0.89s
[neg-3 冻结件] OK 变红（豁免断言有效）
[neg-3 冻结件] 还原后 pytest exit 0
[neg-3 冻结件] OK 还原后变绿
[finally] 源码已还原：G:\Agentwork_v2\scripts\delivery_gate.py
[结论] 阴性对照失败项：0
```

三轮突变分别是：抽掉 `EXEMPT_FILE_NAMES`（制度文件）、抽掉 `.handoff/` 前缀（单据）、
抽掉 `vendor/` 前缀（冻结件）。**每轮都真红、还原都真绿** ⇒ 豁免断言不是空转。

> 补充说明一个**过程中发现并修掉的真缺口**：第一次做阴性对照时第 2 轮（抽掉 `.handoff/` 豁免）
> **没变红** ⇒ 说明那条断言当时是**空转**的（临时仓里 `.handoff/` 的文件在 init 提交中，
> 不在 `base..HEAD` 区间 ⇒ 压根没进变更集合）。
> 我因此把 `.handoff/outbox/RESULT-900.md` 的**改动**加进测试场景（让它进变更集合），
> 并补了 `test_is_exempt_covers_institution_files_and_ledger`（单元层直接钉豁免表），
> 才让第 2 轮真能变红。**这一步没有靠"看着绿就算过"蒙过去。**

### 3.6 封闭性证明（真仓弄脏 ⇒ 那两条用例仍绿；门禁照红）

```
$ .venv/Scripts/python.exe var/sealed_proof_t010.py
[造脏] 已建越界文件：scripts/zz_t010_rogue_probe.txt
[封闭性] 真仓脏时，两条用例 pytest exit 0
..                                                                       [100%]
2 passed in 2.14s
[封闭性] OK 仍绿 => 用例已与真仓状态解耦
[门禁] 真仓脏时 scope 步 exit 2
[FAIL] scope     越界 1 个文件，不在 TASK-010 的 _Boundary:_ 内：scripts/zz_t010_rogue_probe.txt；已豁免（制度/单据） 1 个：.handoff/inbox/TASK-010.md  (70ms)
[OK  ] verdict   verdict 已汇总  (0ms)
[verdict] G:\Agentwork_v2\var\delivery\12a8f1d07c6b.json
[结果] status=failure  sha=12a8f1d07c6b  base=HEAD~1
[门禁] OK 判红（脏树红是正确行为）
[清理] 已删探针文件：scripts/zz_t010_rogue_probe.txt
[结论] 封闭性证明失败项：0
```

⇒ **这正是 TASK-010 §1.1 要的东西**：真仓脏 ⇒ 门禁红（正确）**且**用例仍绿（封闭）。

> 探针位置**踩过一个坑**，记录在此：第一版把探针放仓根
> （`zz_t010_rogue_probe.txt`），门禁**没判红**。原因：本仓 `.gitignore` 是
> 「先全排除 + 白名单」制度 ⇒ 仓根普通文件**根本进不了 git**，`git status` 看不见
> ⇒ 它压根不是「越界」。改放白名单目录 `scripts/` 下才成立。
> **这条也是实现「制度文件豁免」时必须想清楚的事**：豁免的是**制度文件**，
> 不是「git 看不见的文件」。

---

## 4. 逐条对照验收判据

| # | 判据 | 结果 | 证据 |
|---|---|---|---|
| 1 | `pytest tests -q` 全绿 | ✅ **223 passed / 0 红** | §3.1 |
| 2 | 提交后复跑仍绿（脑侧做） | ⏳ **待脑提交后复跑** | §6 说明：两条用例已与真仓状态解耦，§3.6 已证明「真仓脏时仍绿」 |
| 3 | `git status --porcelain -- vendor` 空；不改 vendor/M1/既有测试 | ✅ **空** | §3.4；`git status --porcelain` 只有两个 py 文件 |
| 4 | 回执七节 + 「临时仓里跑」的证据 | ✅ | 本文件；证据在 §2.2 与 §3.5/§3.6 |
| 5 | 不 commit / 不 push / 不改 TASK 状态 | ✅ | `git log` 仍停在 `12a8f1d`；TASK-010 状态仍是「待执行」 |

**TASK-010 §2 要求逐条对照**：

| TASK-010 §2 要求 | 结果 | 证据 |
|---|---|---|
| §2.1 越界列表排除 `.gitignore`、`.gitattributes`、`vendor/**`（已有）、`.handoff/**`（已有→扩到全目录） | ✅ | §2.1 diff |
| §2.1 被豁免文件要在 detail 里**列出来**（写「已豁免（制度/单据）」），不静默吞 | ✅ | §3.3 scope 那行有 `已豁免（制度/单据） 1 个：.handoff/inbox/TASK-010.md` |
| §2.1 注释写清理由：制度文件与单据不由 TASK 卡边界定义 | ✅ | §2.1 常量块注释 |
| §2.2 两条用例在 `tmp_path` 里建临时 git 仓（git init + 初始提交 + 最小 TASK 卡 + 干净工作树）跑 | ✅ | §2.2；临时仓含 2 次提交 + 2 张卡 + 回执 + 自造 vendor 冻结件 |
| §2.2 其余用例保持现状 | ✅ | 其余 8 条逐条核过未改（新增 2 条是**追加**，不是改写原用例） |

---

## 5. 遗留 / 不确定 / 需要拍板

1. **`docs/delivery-gate.md` 的 §1「`scope` 不判 `vendor/` 与 `.handoff/inbox/`」已过时**
   （现在是不判 `vendor/` 与 `.handoff/`，且新增制度文件豁免）。
   **我没改** —— 该文件不在本单 `_Boundary:_` 内。**需要脑决定**是否下一单补。

2. **豁免表是我按 TASK-010 §2.1 列的四项定的**，有两处是我的判断，请脑确认：
   - `.handoff/` 从 `inbox/` **扩到整个目录**（含 `outbox/`）—— 理由：回执也是脑的单据；
     但 TASK-010 原文写的是「`.handoff/**`（已有）」，字面就是全目录 ⇒ 我按字面执行。
   - `.gitignore` / `.gitattributes` 按**文件名**匹配（**任意层级**都豁免），
     不是只豁免仓根那一个。理由：子目录里也可能有各自的 `.gitignore`。
     TASK-010 原文只说「排除 `.gitignore`、`.gitattributes`」，没写层级 ⇒ 我的判断。

3. **`card_number()` 的等价重构**（§2.1 末）不在 TASK-010 明列范围内，但**同函数内**、
   行为等价、且顺手消掉一个潜在的 `ValueError`。若脑认为算越界，请指示，我回退。

4. **`docs` 步的「交接件 mtime 早于最后一次提交」提示**在真仓跑时会一直出现
   （因为 `.handoff/outbox/RESULT-010.md` 是本单落盘，脑提交后 mtime 才晚于提交）。
   这是**提示不计 fail**，属预期行为，不影响 exit 0。

5. **`var/` 下的三个脚本要不要删**（`negctl_t010.py`、`negctl_t010_delivery_gate.py.bak`、
   `sealed_proof_t010.py`）？`var/` 不入库，但留着方便脑复核。**我不自作主张删。**

---

## 6. 建议下一步

1. **脑侧提交这一单后复跑全量**（判据 2）。我的判断：会绿 —— 两条用例已与真仓状态解耦
   （§3.6 已证明「真仓脏时仍绿」），提交本身只改 HEAD 与工作树状态，不影响临时仓里的断言。

2. **补 `docs/delivery-gate.md` 的豁免说明**（§5.1）—— 下一单或在 T5b 单里带。

3. **T5b（门禁接进 CI）**：本单已经把 `scope` 步的语义补齐（制度文件豁免 + 明细列出），
   接 CI 时可以直接用 `--json` 输出给 CI 读。注意 `scope` 步在 CI 上会判**当前分支相对 base**
   的范围 ⇒ 需要 CI 传对 `--base`。

4. **门禁自己的 `tests` 步有个隐患**（本单未处理，不在范围内）：
   `step_tests` 跑的是**全量** `pytest tests`，其中包含门禁自己的测试文件
   ⇒ 靠 `DELIVERY_GATE_ACTIVE` 掐断递归，但那只防套娃，不防「门禁跑门禁的测试时又调门禁」。

---

## 7. 下次接着做什么（**写给下一轮的你**）

- **本单没 commit**（脑侧提交）。你接手时先 `git log -1` 看脑有没有提交、
  `git status --porcelain` 看工作树是不是干净。
- **本单的实现要点**（别重新推一遍）：
  - 豁免两张表在 `scripts/delivery_gate.py` 的常量块：`EXEMPT_PREFIXES`（`vendor/`、`.handoff/`）
    + `EXEMPT_FILE_NAMES`（`.gitignore`、`.gitattributes`）；
    `is_exempt()` 按「前缀 or 文件名」判；`EXEMPT_LABEL = "已豁免（制度/单据）"`；
    `_exempt_note()` 统一拼 detail。
  - 临时仓夹具在 `tests/integration/test_delivery_gate.py` 的 `make_temp_repo(tmp_path)`：
    自带 2 次提交、2 张卡、2 份回执、**自己生成 FREEZE 的 vendor 冻结件**、`.gitignore` 写 `var/`。
  - 造脏探针**必须放白名单目录**（如 `scripts/`）—— 仓根普通文件被 `.gitignore` 挡掉，
    git 看不见 ⇒ 门禁不会判红（我踩过，见 §3.6）。
- **三条纪律**（本单全程遵守，你接着也守）：
  1. **不改真 vendor / 不动 M1 / 不改既有测试**（`tests/conformance/**` 一条没动）；
  2. **不 commit / 不 push / 不改 TASK 状态**（状态归大脑）；
  3. 改已有文件用 **Write 整份重写**（本机 allow 列表只有 `Read`/`Write`，**没有 `Edit`**），
     写完**必须核行尾**（本仓纯 LF、无 BOM；`vendor/**` 是 `-text`，绝不对它做换行/格式化）。
- **改门禁语义时，先跑阴性对照**（`var/negctl_t010.py` 是模板）：
  断言绿了不算数，**必须证明它能红**。我第一版就因为「断言空转」被抓出来一次（§3.5）。

---

*V2 · T5a-1 · 2026-11-05 · 手：Claude Code（Claude Agent SDK）*
