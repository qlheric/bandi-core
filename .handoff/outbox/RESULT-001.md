# RESULT-001　对应：老大口头单「点将台收编进来」（T0 之后的收编单）

| 项 | 值 |
|---|---|
| 执行（手） | **DSH 大脑直接执行**（改的是点将台**制度件**——按分工制度由脑写，不是派给手的业务代码单） |
| 日期 | 2026-11-04 |
| 结论 | **完成**（制度侧 3 把量具全过 + 1 个镜像阴性对照；V2 侧 23 用例全绿、契约指纹一致） |
| 触发 | 老大原话：「**点将台收编进来**」 |
| 点将台提交 | `c9c75d4`（`rule: 派单规范 v0.5.0：收编 V2 三键…（DSH 动手）`） |
| V2 提交 | 见本回执同一提交（`chore(contract): 收编三键…`） |

---

## 1. 改了哪些文件

### 1.1 点将台（制度件 · 7 文件，同一提交 `c9c75d4`）

| 文件 | 改了什么 |
|---|---|
| `产品/制度包/template/03-派单总线/dispatch.schema.json` | 新增三个**可选**属性 `dedup_key`(string,1–200) / `group_key`(string,1–100) / `m1_run_id`(string,patten)；根加 `$comment` 记版本；**`$id` 故意不动**（仍 `dispatch-v0.1.json`） |
| `产品/制度包/template/03-派单总线/派单规范.md` | frontmatter `v0.4.1 → v0.5.0`、`updated: 2026-11-04`；§2 字段表 +3 行；**新增 §2.1「V2 接入三键」**（谁写/语义/缺省行为/三条纪律）；尾部留痕 |
| `产品/制度包/template/03-派单总线/模板/派单模板.md` | `v0.1 → v0.2`；frontmatter 示例内加三键注释块（插在 `approver` 后、`---` 前） |
| `产品/制度包/CHANGELOG.md` | 顶部新增 2026-11-04 条（改动/依据/兼容性/版本判定/镜像/净增长 0） |
| `团队/03-派单总线/{dispatch.schema.json,派单规范.md,模板/派单模板.md}` | **镜像**，与包内逐字节一致 |

> **日志分工**（按 `产品/版本规范.md` §A 轨规矩 2）：制度包内变更 ⇒ 只记 `产品/制度包/CHANGELOG.md`；
> **没有**写 `产品/CHANGELOG.md`（那本是产品级 + 包外件）。**包版本仍 v0.1.0** ——
> `制度包/README.md` §版本与升级：非破坏性子文档改动只记 CHANGELOG，不动包版本。

### 1.2 V2（`G:\Agentwork_v2` · 5 文件）

| 文件 | 改了什么 |
|---|---|
| `vendor/djt-contract/{dispatch.schema.json, 派单规范.md}` | `pull_contract.ps1 -Which djt` 拉新版（**未手改**） |
| `vendor/djt-contract/SOURCE.md` | 源仓 commit `dd2bc7a → c9c75d4`；「扩展纪律」改写为「三键已收编」；记明 `$id` 为何不动 |
| `vendor/FREEZE.sha256` | 重生成（33 文件） |
| `v2/bridge/mapping.py` | `EXTENSION_KEYS` 注释改「已收编」；新增 `_dispatch_schema()`；`_assert_tables_within_contract()` **硬校验三键仍在契约 properties 里**（被删则 import 失败） |
| `tests/conformance/test_mapping.py` | 新增第 5 组 3 个用例：契约声明三键（含「不得进 required」）／带三键正样本过／坏类型+坏 pattern 必须被拒（阴性对照） |

## 2. 关键 diff 摘要

**契约（点将台侧，`dispatch.schema.json`）**

```json
"dedup_key": { "type": "string", "minLength": 1, "maxLength": 200, "description": "【去重键】…" },
"group_key": { "type": "string", "minLength": 1, "maxLength": 100, "description": "【分组键】…" },
"m1_run_id": { "type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$", "description": "【M1 run 回填】…" }
```

**V2 侧硬校验（`v2/bridge/mapping.py`）**

```python
declared = set(_dispatch_schema().get("properties", {}))
if missing := [key for key in EXTENSION_KEYS if key not in declared]:
    bad.append(f"契约 dispatch.schema.json 未声明扩展键 {missing}（…被删就说明契约回退了）")
```

## 3. 我亲跑过的自测（真实输出）

### 3.1 制度侧：改前 / 漂移 / 改后（三把量具）

```powershell
# 基线（改前）
PS> & doc-lint.ps1            # exit 0 · 检查 196 项 / 发现问题 0 条 · 1 个既有 WARN（子轨黄 A0/B3）
PS> & djt-touchstone.ps1      # exit 0 · FAIL=0 WARN=34
PS> & djt-vault-lint.ps1      # exit 1 · 既有 2 条红（快照 41 天未更新 / 库根游离条目 6 个）

# 改完、尚未同步镜像（阴性对照：量具必须报）
PS> & djt-vault-lint.ps1
[5] 镜像一致性（包内 template\ → 团队根）
  ✗ 镜像漂移 3 处
      · 内容不一致: 03-派单总线\派单规范.md
      · 内容不一致: 03-派单总线\dispatch.schema.json
      · 内容不一致: 03-派单总线\模板\派单模板.md
exit=1  ← 该红能红

# 同步镜像后
PS> & djt-vault-lint.ps1
[5] 镜像一致性（包内 template\ → 团队根）
  ✓ 包内每个制度文档在团队根都存在且逐字节一致
汇总: 检查 7 项 / 发现问题 2 条   ← 回到基线那 2 条，非本单引入

PS> & doc-lint.ps1            # exit 0 · 196 项 / 0 问题；与基线 diff 只有「全包行数 6606 → 6632」
PS> & djt-touchstone.ps1      # exit 0 · FAIL=0 WARN=34（与基线一致）
```

### 3.2 点将台提交（走 `djt-commit`，密钥闸门 + 只提交指定路径）

```powershell
PS> & djt-commit.ps1 -Repo G:\Obsidian\点将台 -Type rule -Paths <7 个路径> -By 'DSH 动手'
  待提交：7 个文件（新增 0 / 修改 7 / 删除 0）
  密钥扫描：未命中任何高置信度模式 ✅
  ✅ 已提交：dd2bc7a → c9c75d4
  ⚠️ 还有 59 项未提交（本次未纳入…）      ← 库里别人的脏改动，未被我碰
  ⚠️ 本仓库配了远端（origin）：本次**只提交、没推送**。
```

### 3.3 V2 侧（重新 vendor 后全判据）

```powershell
PS> python scripts\check_contract_drift.py
OK: 33 个文件与 FREEZE.sha256 一致（autoloop-contract 11、djt-contract 4、m1-contract 18）   [exit 0]

PS> .\.venv\Scripts\python.exe -m pytest tests/conformance -q
23 passed in 0.14s                                                                        [exit 0]

PS> .\.venv\Scripts\python.exe -m pytest tests/conformance -q -k autoloop
2 passed, 21 deselected in 0.09s                                                          [exit 0]

PS> python -c "from v2.bridge.mapping import EXTENSION_KEYS, _dispatch_schema; print(...)"
EXTENSION_KEYS ('dedup_key', 'group_key', 'm1_run_id')
declared ['dedup_key', 'group_key', 'm1_run_id']                                          [exit 0]
```

**vendor 字节 = 制度件源字节**（不是"看起来一样"）：

```
SAME   3B50C756D1E3E6D8  dispatch.schema.json
SAME   1DBE485F9D6B96EF  派单规范.md
SAME   B7FB7959D960B527  receipt.schema.json
```

## 4. 逐条对照判据（本单判据由脑自定，因为老大只给了一句「收编进来」）

| # | 判据 | 结果 | 证据 |
|---|---|---|---|
| 1 | 三键**由点将台契约自己声明**（不再靠 additionalProperties 放行） | **PASS** | schema `properties` 21 个，含三键；测试 `test_dispatch_contract_declares_v2_extension_keys` |
| 2 | **向后兼容**：旧派单不写三键仍合法；三键不得进 `required` | **PASS** | 测试断言 `EXTENSION_KEYS ∩ required = ∅`；旧单照旧过 schema |
| 3 | 约束**真生效**（不是文档话术） | **PASS** | 阴性对照：`dedup_key: 123` 被拒、`m1_run_id: "run 001"` 被拒 |
| 4 | 规范/模板/CHANGELOG **同步**且版本判定按 `版本规范` | **PASS** | 派单规范 v0.5.0（MINOR）、模板 v0.2、包日志 1 条；包版本按规则不动 |
| 5 | 团队镜像**逐字节一致**，且漂移能被量具抓到 | **PASS** | 改后先红 3 处（点名到文件）→ 同步 → 检查 5 转绿 |
| 6 | V2 重新 vendor 后**指纹一致 + 全用例绿** | **PASS** | 判据 1/4/5 复跑输出见上 |
| 7 | 不动别人的改动 | **PASS** | 提交 7 文件=我的范围；库里 59 条脏改动数量未变；V2 `git status` 干净（提交后） |

## 5. 遗留 / 不确定 / 需要拍板

1. **点将台仓库有 origin，本次只提交未推送**（`djt-commit` 明确提示）。要不要 `git push` 由老大定——
   我没推，避免把别人那 59 条脏改动之外的仓库状态推进远端。
2. **`$id` 没升级**（仍 `dispatch-v0.1.json`）。理由：`$id` 是引用身份，改它会破坏已有消费者；
   版本改记在 `$comment` + 规范 frontmatter。若老大要求 `$id` 跟版本走（`dispatch-v0.2.json`），
   说一句我改（目前全库只有两个 schema 文件自己提到这个 id，改动面很小）。
3. **派单规范 §4「幂等键」与新三键的关系**：§4 讲的是**动作级**幂等键（`单id|员工id|动作|版本号`），
   `dedup_key` 讲的是**事项级**跨投递去重 —— 两者不冲突但容易混。§2.1 已写明分工；
   若 T1 发现还不够清楚，再补一句交叉引用。
4. **点将台侧没有任何自动化校验 dispatch 文件的字段**（`djt-validate.ps1` 只在运行件里、且由人跑）。
   V2 的 conformance 用例目前替它兜着；要不要在点将台侧也加一条「三键约束」校验，属产品能力，另单。

## 6. 建议下一步

- **T1**（交接件 §五）：事件层照 autoloop `event` 实现（含 `hops`）+ 三键**直接用契约字段**（不再自己造）+ 验签 +
  移植 `rules.ts` + 调度 + 死信。
- T1 里 `dedup_key` 的语义直接引用 `派单规范 §2.1`，**不要在 V2 再定义一遍**（单一真相源）。

## 7. 下次接着做什么（写给下一轮的你）

- **做到哪了**：三键已进点将台契约并发版（vault `c9c75d4`、派单规范 v0.5.0），V2 已重新 vendor 且 23 用例全绿；
  交接件 §三 ② 与 §十一 已刷新。
- **下一步第一件事**：开 T1 前先读 `vendor/autoloop-contract/rules.ts`（8.6 KB）与 `vendor/djt-contract/派单规范.md` §2.1；
  然后写 `.handoff/inbox/TASK-001.md`。
- **要绕开的坑**：
  ① 改点将台制度件**必须**「按字节读 → 单点替换（断言命中 1 次）→ 按字节写」：派单规范有 2 行 CRLF、CHANGELOG 有 14 行，
     用编辑工具整份重写会把它们洗成 LF，制造假 diff（本单实测规避）；
  ② 改完制度件**先跑 vault-lint 看镜像红** → 再 Copy-Item 同步 → 再看转绿。反过来（先同步）就没有阴性对照了；
  ③ `djt-commit` 不带 `-Paths` 会 `git add -A`：本库常年有别人的脏改动，**必带 `-Paths`**；
  ④ `.md` 无 BOM、`.ps1` 带 BOM —— 改完验首 3 字节。
