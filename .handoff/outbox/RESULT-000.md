# RESULT-000　对应 TASK：V2-T0（交接件 §四）

| 项 | 值 |
|---|---|
| 执行（手） | **DSH 大脑直接执行**（T0 例外：建仓单，`.handoff` 契约当时还不存在，无法先派单；已在 `AGENTS.md` 留痕） |
| 日期 | 2026-11-04 |
| 结论 | **完成**（7/7 判据亲跑通过，含 1 个阴性对照） |
| 仓 | `G:\Agentwork_v2` |
| 基线提交 | `fcbb3b9` chore(T0)（本回执为第 2 个提交） |

---

## 1. 改了哪些文件

`git ls-files` = **55** 个文件（含本回执；基线提交 `fcbb3b9` 时 54），全部落在 `G:\Agentwork_v2\**`（新建仓）。

| 组 | 文件数 | 内容 |
|---|---|---|
| 交接契约 | 2 | `AGENTS.md`（大脑侧）/ `CLAUDE.md`（执行侧），照 M1 口径 |
| 仓配置 | 3 | `.gitattributes`（`* eol=lf` + **`vendor/** -text`**）/ `.gitignore`（先全排除再白名单）/ `pyproject.toml` |
| 说明 | 1 | `README.md`（第一行 = 两契约之间的翻译层；含 R1–R6 红线表） |
| 交接目录 | 2 | `.handoff/inbox/.gitkeep`、`.handoff/outbox/.gitkeep` |
| ① M1 契约 | 18 | 17 文件（schema + 14 fixtures + README/CONFORMANCE）+ `SOURCE.md` |
| ②③ 点将台契约 | 4 | `dispatch.schema.json` / `receipt.schema.json` / `派单规范.md` + `SOURCE.md` |
| ④⑤ autoloop 契约 | 11 | `schema.json`（21323 B/25 defs）/ `rules.ts`（8848 B）/ 两套 recipe 用例的非 `.ts` 文件 + `SOURCE.md` |
| 指纹 | 1 | `vendor/FREEZE.sha256`（33 条） |
| 脚本 | 4 | `check_contract_drift.py` / `pull_contract.ps1` / `dev_up.ps1` / `verify.py` |
| V2 包 | 7 | `v2/{__init__,bridge/{__init__,client,mapping},store/{__init__,db}}.py` |
| 测试 | 2 | `tests/__init__.py` / `tests/conformance/test_mapping.py`（20 个用例） |
| 本回执 | 1 | `.handoff/outbox/RESULT-000.md` |

**与 §4.3 目录树的两处偏差（都是判据逼出来的，请审）**

1. **多了 `vendor/autoloop-contract/`（11 文件）**：§4.3 树里只列了 `m1-contract` / `djt-contract` 两个 vendor 目录，
   但 §三 的五份契约里 ④⑤ 就在 autoloop，且**判据 5 要验 autoloop 的 `event.json`**。
   若不 vendor，判据 5 会依赖 `C:\...\Temp\autoloop`（临时目录会被系统清理），绿一次不可重现。
2. **`tests/conformance/` 只放 `test_mapping.py` 一个文件**：判据 5 的 `-k autoloop` 靠**用例名**选中
   （`test_autoloop_*` 两个），不额外建 `test_autoloop.py` —— 保持"不多不少"。

**没动**：M1 仓、点将台 vault、`G:\workagent1` 任何文件（只读）。

## 2. 关键 diff 摘要

**`scripts/check_contract_drift.py`（stdlib only，门禁不许依赖 jsonschema）**

```python
for rel in sorted(set(frozen) | set(actual)):
    if expected is None:  problems.append(("EXTRA", ...))
    elif got is None:     problems.append(("MISSING", ...))
    elif expected != got: problems.append(("CHANGED", ...))
...
return 2   # 漂移：逐个点名
```

**`v2/bridge/mapping.py`（不发明枚举：从契约读，import 期自检）**

```python
RUN_STATUS = contract_enums()["run.status"]          # 读 vendor/m1-contract/run_semantics.schema.json
DISPATCH_STATUS = contract_enums()["dispatch.status"]  # 读 vendor/djt-contract/dispatch.schema.json
...
_assert_tables_within_contract()   # 契约改枚举 ⇒ 这里 import 就炸，不会静默漂移
```

**`v2/bridge/client.py`（stub 也必须是合法契约快照）**

```python
def _stub_run(run_id, *, idempotency_key="") -> dict:   # 字段 = fixtures/valid/run_created.json 的最小合法子集
...
# 由 test_stub_run_snapshot_conforms_to_contract 对着 $defs/run 验；契约变了测试立刻红
```

**`scripts/verify.py`（防假绿：故意 exit 3）**

```python
return 3   # 未实现就 exit 3 —— 一个什么都不做却 exit 0 的 verify.py 会被当成"验过了"
```

## 3. 我亲跑过的自测（真实输出）

> 环境：`python` = `G:\develop\Python\python.exe` 3.14.7（已装 jsonschema 4.26.0）；
> 测试用**本仓自身 venv** `G:\Agentwork_v2\.venv`（pytest 9.2.0 / jsonschema 4.26.0），
> **没有**往 `stock-tool\backend\.venv` 装任何东西。

```powershell
# ── 判据 1
PS> python scripts\check_contract_drift.py
OK: 33 个文件与 FREEZE.sha256 一致（autoloop-contract 11、djt-contract 4、m1-contract 18）
[exit 0]

# ── 判据 2（阴性对照：注入再恢复）
PS> # dispatch.schema.json: frontmatter -> frontmatteR（字节变了=True）
PS> python scripts\check_contract_drift.py
DRIFT: 1 个文件与 FREEZE.sha256 不一致
  CHANGED djt-contract/dispatch.schema.json
          expected 80741783559213511768b4dbb713ff37d782a3f5bcebe2cecbd0bbdc4631ade7
          actual   afeef3a7be70b9091a5670bab2126574ec2768a2e1ffd4fc5d4d3ed1ebf4ef46
[exit 2]
PS> Copy-Item $backup $target -Force
恢复后 sha256 = 80741783559213511768B4DDB713FF37D782A3F5BCEBE2CECBD0BBDC4631ADE7  与原始一致=True
恢复后与源仓字节一致=True
PS> python scripts\check_contract_drift.py
OK: 33 个文件与 FREEZE.sha256 一致（autoloop-contract 11、djt-contract 4、m1-contract 18）
[exit 0]

# ── 判据 3
PS> python -c "import json,glob;fs=glob.glob('vendor/**/*.json',recursive=True);[json.load(open(f,encoding='utf-8-sig')) for f in fs];print('ok', len(fs), 'json files')"
ok 22 json files
[exit 0]

# ── 判据 4（判据只点名 3 个负样本；实际 5 个负样本全拒）
PS> .\.venv\Scripts\python.exe -m pytest tests/conformance -q
....................                                                     [100%]
20 passed in 0.13s
[exit 0]

# ── 判据 5
PS> .\.venv\Scripts\python.exe -m pytest tests/conformance -q -k autoloop
..                                                                       [100%]
2 passed, 18 deselected in 0.08s
[exit 0]

# ── 判据 6
PS> python -c "from v2.bridge.client import M1Client; print(M1Client().get_run('x'))"
{'run_id': 'x', 'status': 'created', 'clock': 'wall', 'idempotency_key': 'stub-x', 'policy': {'capability_tier': 'read', 'max_attempts': 1, 'retry_profile': {'name': 'model_only', 'max_attempts': 1, 'backoff_ms': 0, 'retryable_tools': []}}, 'budget': {'max_steps': 0, 'max_tool_calls': 0, 'max_tokens': 0, 'max_cost_usd': 0, 'currency': 'USD', 'price_snapshot_id': 'stub/not-connected'}, 'termination': {'reason': 'completed'}, 'error': {'code': 'none'}, 'audit': [], 'tools': []}
[exit 0]

# ── 判据 7
PS> git status --porcelain
<clean>
PS> git log --oneline
fcbb3b9 chore(T0): 仓库骨架 + 五契约 vendor（含 FREEZE 指纹）+ M1Client stub + conformance 测试
```

**两个骨架脚本的"不会假绿"自证**

```powershell
PS> python scripts\verify.py 2>$null | Out-Null ; $LASTEXITCODE
3
PS> pwsh -NoProfile -File scripts\dev_up.ps1 -CheckOnly
1) Python / venv
  [OK]   python = G:\develop\Python\python.exe (Python 3.14.7)
  [OK]   本仓 venv = G:\Agentwork_v2\.venv\Scripts\python.exe
2) 契约漂移检查
OK: 33 个文件与 FREEZE.sha256 一致（...）
  [OK]   vendor/ 与 FREEZE.sha256 一致
3) M1 健康（http://127.0.0.1:8080）
  [MISS] M1 未响应（T2 完成前属预期）
4) V2 服务入口（:8765）
  [MISS] v2/server.py 还没有（T3 落地）
NOT READY（缺：m1、v2-server）
[exit 1]
```

## 4. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据 |
|---|---|---|---|
| 1 | 契约指纹一致 | **PASS** exit 0，33 文件 | 上文判据 1 |
| 2 | 阴性对照：改一字节必须 exit 2 且点名 | **PASS** 红=exit 2，点名 `djt-contract/dispatch.schema.json`；恢复后字节与源仓一致、exit 0 | 上文判据 2 |
| 3 | 五份契约 JSON 都可解析（utf-8-sig） | **PASS** `ok 22 json files` exit 0 | 上文判据 3 |
| 4 | M1 负样本被拒（点名 3 个） | **PASS** 5 个负样本全拒 + 9 个正样本全过 = 20 passed | 上文判据 4 |
| 5 | autoloop 示例过校验 + 删 `id` 必拒 | **PASS** 2 passed, 18 deselected（阴性对照在 `test_autoloop_feedback_event_missing_id_rejected`） | 上文判据 5 |
| 6 | stub 可用（返回 dict） | **PASS** 且额外验了「stub 快照符合契约 `$defs/run`」 | 上文判据 6 |
| 7 | 基线提交 | **PASS** `git status --porcelain` 为空；`git log` 有提交 | 上文判据 7 |

**判据命令与原件的差异（必须申报）**：原件写 `pytest tests/conformance -q`。
本机**全局 python 没装 pytest**（实测 `ModuleNotFoundError: No module named 'pytest'`），
所以实际命令是 `.\.venv\Scripts\python.exe -m pytest tests/conformance -q`。
两者跑的是同一套用例；装进本仓 `.venv` 是"依赖只进本仓 venv"的纪律要求。

**边界自检（AGENTS v1.3 第七条）**

| 对象 | 结果 |
|---|---|
| `G:\Agentwork_v2\**` 改动 | 54 文件 = 全部交付面 |
| M1 仓 | `git status --porcelain` → `<clean>`（只读） |
| 点将台 `03-派单总线` 源文件 | 3 个文件 mtime 仍是 2026-09/10，**未被我写**（vault 另有 59 条别人的脏改动，不归因本单） |
| `G:\workagent1` | 只读；本文任何数字都不来自它 |

## 5. 遗留 / 不确定 / 需要拍板

1. **M1 契约验收 sha 口径与交接件不一致（已按实际修正，属知情项）**
   交接件 §三 写「已验收（`8c1d607`）」，但 M1 仓里 **`88cd530`（TASK-000b）之后才改过契约**：
   `git diff --stat 8c1d607..HEAD -- contract/` = 17 个文件有改动（schema + 全部 fixtures）。
   若按 `8c1d607` 的旧字节 vendor，**fixtures 与 schema 不配套**，conformance 会假红/假绿。
   ⇒ 本单 vendor 的是 `6bf11ea` 工作树内容（`contract/` 与 `88cd530` 一致），已写进
   `vendor/m1-contract/SOURCE.md`，并已刷新交接件 §三。**建议以 88cd530+ 为验收基线**，不建议回退。
2. **T1 的扩展键落点**：`dispatch.schema.json` 是 `additionalProperties: true`，
   所以 `dedup_key` / `group_key` / `m1_run_id` 可以带在派单上而**不改点将台契约**（P7）。
   正式收编进点将台 schema 是点将台侧的事，V2 不替它改。若老大认为应由点将台统一收编，需点将台侧排单。
   **→ 已被取代（2026-11-04 稍后）**：老大拍「点将台收编进来」，三键已进契约
   （`派单规范 v0.5.0` · schema v0.2 · vault `c9c75d4`）。见本目录 `RESULT-001.md`。
3. **编号不一致（已登记交接件 §十一）**：§五 是 10 单（T0–T10），但 §六 与 §4.3 里出现 `T12` 旧编号。
   本单按 §五 的 10 单口径，`verify.py` 里写「T10（旧编号 T12）」。
4. **`dev_up.ps1` 与 `verify.py` 是骨架**：故意非零退出（1 / 3），不作为验收证据；T3 / T10 填实现。
5. `.gitignore` 白名单踩到一个真坑并已修：`!tests/**` 会把 `__pycache__/*.pyc` 一起放进来，
   必须把 `__pycache__/` 等硬排除写在白名单**之后**（实测曾暂存 6 个 `.pyc`，修后 54 文件干净）。

## 6. 建议下一步

- **T1**（交接件 §五）：照 autoloop `event` 实现事件层（含 `hops`）+ 三键扩展 + 验签 +
  移植 `rules.ts`（`window`/`precheck`/`mix`）+ 调度 + 死信。依赖：T0（已完成）。
- T1 开工前把 `vendor/autoloop-contract/rules.ts` 读完再动笔（8.6 KB，规则校验逻辑是独立契约）。
- T2（M1 Java 最小三件）可与 T1 并行争资源，但按「一次只开一单」纪律，先把 T1 做完验收再开。

## 7. 下次接着做什么（写给下一轮的你）

- **做到哪了**：`G:\Agentwork_v2` 已建仓并提交（`fcbb3b9`），五份契约进 `vendor/` 且有 33 条 sha256 指纹，
  `M1Client` stub、`mapping` 骨架、20 个 conformance 用例全绿。T0 = **完成**，交接件已刷新。
- **下一步第一件事**：读交接件 §五 的 T1 行 → 读 `vendor/autoloop-contract/rules.ts` →
  写 `.handoff/inbox/TASK-001.md`（T1 简报，五要素 + `_Boundary:_`）。
- **要绕开的坑**：
  ① `vendor/**` 是 `-text`，**别对它跑格式化/换行转换**，否则 FREEZE 立刻红（这是设计，不是 bug）；
  ② 校验 JSON 一律 `encoding='utf-8-sig'`（autoloop/点将台的 JSON 可能带 BOM）；
  ③ PowerShell `-eq` 是**大小写不敏感**比较 —— 做"改一字节"的阴性对照时会骗你（本单已踩，改用序数比较）；
  ④ 判 Agent 成败只看 `turn_end.reason.kind`，**禁止**用「stderr 非空」判失败（R6）。
