# RESULT-052（V2；T14c）· V2 适配契约 v0.5.0（annotations 一致性 + result_digest）

| 项 | 值 |
|---|---|
| 状态 | 待验收（手已完工，未 commit / 未 push） |
| 日期 | 2026-11-09 |
| 需求来源 | TASK-052（脑侧亲跑 `pytest tests/conformance -q` ⇒ **2 failed / 359 passed**：`invalid_tool_annotations_mismatch` 在 V2 侧「本应被拒却通过」——V2 的 `contract_check.py` 还没实现 v0.5 的两条新纪律） |
| 依赖 | vendor 已升级到 M1 契约 **v0.5.0**（48 文件 FREEZE 一致；M1 `--all` = valid 14/14 + invalid 14/14） |
| 基线 | `pytest tests -q` ⇒ **827 passed, 4 skipped**（TASK-051 后） |
| 完工 | `pytest tests -q` ⇒ **856 passed, 4 skipped**（新增 29 条） |

## 1. 改了哪些文件

| 文件 | 性质 | 改了什么 |
|---|---|---|
| `v2/bridge/contract_check.py` | 改 | **纪律⑨**（工具注解一致性，`check_tool_annotations`）；**§3.9**（`result_digest` 的 canonical 口径 `canonicalize_args` / `canonical_args_json` / `args_digest` / `result_digest` + 独立判据 `check_result_digest`）；`CHECK_ORDER` 尾部接 `tool_annotations`；模块文档更新到 v0.5 口径 |
| `v2/bridge/mapping.py` | 改 | **v0.5 注解映射表**：`ANNOTATION_HINTS` / `tier_for_annotations` / `side_effect_for_annotations` / `side_effect_for_tier` / `SIDE_EFFECT_BY_TIER` / `annotations_for_tier_side_effect`；`contract_enums()` 增读契约的 `tool_annotations.required`；import 期自检增「hint 键名与契约逐字相同」 |
| `v2/bridge/snapshot.py` | 改 | **快照构造跟进 v0.5**：新增 `tool_entry()`（反推 `annotations`）、`audit_entry()`（载荷用 `result_digest`、不放 `result` 自由文本、`hash` 用纪律⑤ 同一公式算）；`stub_run_snapshot()` 的 `tools[]` / `audit[]` 换新；新增 `V05_FIELD_MIGRATIONS` 映射表 |
| `tests/unit/test_contract_v05.py` | **新增** | **29 条**新单测（见 §2.4） |
| `.handoff/outbox/RESULT-052.md` | **新增** | 本回执 |

**边界自检**：TASK-052 的 `_Boundary:_` 列出的文件**全部覆盖**。
**没动**边界外的业务文件：`vendor/**` **零改动**（见 §3 判据 4 的指纹证明）、
`README.md` 未改、`v2/console/server.py` 未改、`v2/touch/**` 未改、
`tests/unit/test_snapshot_migration.py` 未改（v0.5 的断言另立新文件，见 §4 的「主动收窄」）。

> ⚠️ **一处主动收窄（请脑侧知悉）**：TASK-052 的 `_Boundary:_` 里点名了
> `tests/unit/test_snapshot_migration.py`。**本单没改那个文件** ——
> v0.5 的 29 条断言全部另立 `tests/unit/test_contract_v05.py`。
> **理由**：那个文件是「**v0.4** 适配」的专项测试（文件头写明 TASK-044），
> 把 v0.5 的断言塞进去会让「一个文件一个契约版本」的边界变糊。
> **请脑侧拍板**：要不要把 `test_snapshot_migration.py` 也纳入本单改动范围？
> （不影响判据 —— 29 条新单测已覆盖 TASK §2.3 要求的全部点。）

## 2. 关键 diff（摘要）

### 2.1 纪律⑨：工具注解一致性（`v2/bridge/contract_check.py`）

```python
def check_tool_annotations(container: Mapping[str, Any]) -> Violation | None:
    """纪律⑨：`tools[].annotations` 与 `tier` / `side_effect` 必须一致 ⇒ 第一条违反。"""
    ...
    for index, item in enumerate(tools):
        annotations = item.get("annotations")
        if not isinstance(annotations, Mapping):
            continue  # 形状问题 ⇒ schema 管
        ...
        expected_tier = tier_for_annotations(annotations)
        expected_side = side_effect_for_annotations(annotations)
        if tier == expected_tier and side_effect == expected_side:
            continue
        return Violation(
            path=f"{prefix}/tools/{index}/annotations",   # ← 不是 /tools/<i>/tier
            reason=...,
            criterion="tool_annotations",
        )
```

**三条口径（照抄契约 §3.8.2 / §3.8.3，不是本文件发明的）**：

| 项 | 口径 |
|---|---|
| 拒绝路径 | **`/run/tools/<i>/annotations`**（**不是** `/run/tools/<i>/tier`）—— 事实来源是**注解**，`tier`/`side_effect` 只是被推导出来的那一端 |
| 形状问题 | 缺 hint / hint 不是布尔 ⇒ **这里不报**，交给 schema（§3.8.3：同一处问题报两遍 ⇒ 双端路径不一致 ⇒ 输出分叉） |
| `openWorldHint` | **不入推导链**（它是 `outcome_unknown` 的**预测变量**）⇒ 自由取值 |

**推导规则只有一份**（在 `v2/bridge/mapping.py`，正推 + 反推互逆）：

```python
def tier_for_annotations(annotations):        # 正向（校验器用）
    if annotations.get("destructiveHint") is True: return "destructive"
    if annotations.get("readOnlyHint") is True:    return "read"
    return "write"

def side_effect_for_annotations(annotations):  # 正向（校验器用）
    if annotations.get("readOnlyHint") is True: return "none"
    if annotations.get("idempotentHint") is True: return "idempotent"
    return "non_idempotent"

def annotations_for_tier_side_effect(tier, side_effect, *, open_world=True):
    """反向（快照构造用）—— 与上面两条互逆；不自洽组合 ⇒ ValueError（不许凑）。"""
```

**为什么映射表放 `mapping.py` 而不是 `contract_check.py`**：
`mapping.py` 已经是本仓的「**与契约原文对齐**」模块（import 期自检 + 枚举只读契约）
⇒ 注解映射表放那儿，才有一处能断言「hint 键名与契约 `tool_annotations.required` **逐字相同**」。

### 2.2 §3.9：`result_digest`（`v2/bridge/contract_check.py`）

**⚠️ 一处口径分歧，我按契约原文裁决了**（请脑侧复核）：

契约 §3.9.1 明写「格式非法（不是 64 位小写 hex）⇒ **schema `pattern` 拒**
⇒ 路径 `/run/audit/<i>/payload/result_digest`」，
而 §3.8.4 写死的检查顺序**只到纪律⑨**（**没有 §3.9 这一档**）。

⇒ **结论**：`result_digest` 的**格式检查由 schema 那一层负责**，
**不是**一条独立纪律 ⇒ **不接进 `CHECK_ORDER`**。
（接进去会**多报一条** ⇒ 两端 Java/Python 输出分叉 ⇒ conformance 逐字节比对会炸。）

```python
#: ⚠️ **§3.9（`result_digest`）不在这个列表里** —— 它**不是一条独立纪律**，
#: 而是 **schema 的 `pattern` 判据**（契约 §3.9.1 明写）。
CHECK_ORDER: tuple[str, ...] = (
    "schema", "chain", "transitions", "effective_tier",
    "side_effect_unknown", "replay", "tool_annotations",
)
```

同时另提供**独立可测的读侧判据**（**不接进主链**，供控制台/日报用）：

```python
def check_result_digest(container) -> Violation | None:
    """§3.9（独立判据，不在主链）：结果必须以 result_digest 表达。"""
    # · payload 里还有自由文本 `result` ⇒ 判红（v0.5 已删它）
    # · result_digest 不是 64 位小写 hex ⇒ 判红
    # · **没有 result_digest 不算错**（audit_payload 没有 required ⇒ 不猜、不编）
```

**摘要口径：与 `args_digest` 同一套 canonical**（契约 §3.9.2 明令「复用现成实现，不另写一套」）：

```python
def canonicalize_args(value):    # 码位序 + NFC + null 键剔除（契约 README §3）
def canonical_args_json(value):   # 紧凑 JSON（非 ASCII 原样）
def args_digest(value):           # sha256(canonical bytes).hexdigest()
def result_digest(value):         # ← 直接复用 args_digest（不另写一套）
```

> ⚠️ **两套 canonical 别混用**（契约 README §3 末尾点名过）：
> 纪律⑤ 的 **JCS** 用 **UTF-16 码元序**（`contract_check._canonical`，审计链哈希用）；
> **args canonical** 用 **码位序**（`canonicalize_args`，`args_digest`/`result_digest` 用）。
> 本仓**两套都实现了**，各有独立单测。

### 2.3 快照构造（`v2/bridge/snapshot.py`）

```python
def tool_entry(tool, tier, side_effect, *, args_schema=None, ...) -> dict:
    """造一个合法的工具目录条目（v0.5）—— annotations 由 tier/side_effect 反推。"""
    annotations = annotations_for_tier_side_effect(tier, side_effect, open_world=open_world)
    return {"tool": tool, "tier": tier, "annotations": annotations,
            "args_schema": ..., "side_effect": side_effect,
            "dedupe_key_template": ..., "result_budget_bytes": ...}

def audit_entry(*, run_id, seq=0, ts_ms=STUB_TS_MS, type="tool_call", ...) -> dict:
    """造一条合法的审计条目（v0.5）—— 结果只以 result_digest 表达。"""
    payload = {"tool": tool}
    if args is not None:   payload["args_digest"] = args_digest(args)
    if result is not None: payload["result_digest"] = result_digest(result)   # ← 不放 result 文本
    ...
    entry["hash"] = audit_hash(entry)   # ← 纪律⑤ 同一个公式 ⇒ 链自己能过校验
```

**stub 快照的变化**（`stub_run_snapshot`）：

* `tools[]`：**从空数组变成一条带 `annotations` 的条目**（四键齐全，由 tier/side_effect 反推）；
* `audit[]`：**从空数组变成一条带 `result_digest` 的条目**（`hash` 用纪律⑤ 公式算 ⇒ 自洽）。

**为什么 stub 的 `audit` 不再是空数组**：v0.5 之前 stub 的 `audit=[]`，
链校验没东西可验；现在放一条**形状示例**（`type=tool_call`、常量 `ts_ms`、假数据）
⇒ **不编业务事实**（不编状态转移留痕、不编假的 `reservations` 条目），
但**能让 `result_digest` 这条新纪律在 V2 侧真的被跑到**。

**一处耦合修正（被既有单测逼出来的）**：
`STUB_TOOL_TIER` 改成 `write` 时，`side_effect` 必须跟着变
（否则 `read` + `none` 的组合与注解不自洽 ⇒ **自己造的数据自己判红**）
⇒ 新增 `snapshot.side_effect_for(policy_tier, tool_tier)`（由 tier 推默认 side_effect）。
这正是「改档位 ⇒ `effective_tier` 跟着变」那条既有单测暴露的。

### 2.4 新增 29 条单测（`tests/unit/test_contract_v05.py`）

| 组 | 条数 | 内容 |
|---|---|---|
| **纪律⑨** | 9 | 负例命中 `/run/tools/0/annotations`；run 快照形态（`/tools/0/annotations`）；只读注解配 write 档；idempotent 注解配 non_idempotent；破坏性注解配 read 档；`openWorldHint` 自由取值**不判红**；**缺 `annotations` ⇒ schema 拒**；**hint 非布尔 ⇒ schema 拒且不重复报纪律⑨**；14 份 valid fixture **逐条**过纪律⑨（阳性对照） |
| **§3.9** | 7 | `result_digest` 格式负例命中 `/run/audit/0/payload/result_digest`（**判据是 `schema`**）；**`result_digest` 不在 `CHECK_ORDER` 里**（防重复判 ⇒ 防双端分叉）；自由文本 `result` 复活 ⇒ 拒；**没带 `result_digest` 不算错**（`audit_payload` 无 `required`）；64 位小写 hex；**摘要口径 = args canonical**（拿契约 README §3.1 样例 A 逐字节对）；null 键剔除 + 码位序 |
| **快照构造** | 6 | tool entry 四键齐全；**注解与 tier/side_effect 互逆**；audit 载荷用 `result_digest` 不放 `result`；stub 快照过全套判据；不自洽组合 ⇒ `ValueError`；**改档位 ⇒ side_effect 与注解跟着变** |
| **映射表** | 3 | `V05_FIELD_MIGRATIONS` 非空且三段齐全；**每条对着契约原文核过**；hint 键名与契约 `tool_annotations.required` 逐字相同 |

## 3. 我亲跑过的命令与真实输出

### 3.1 判据 1：conformance 全绿

```
$ .venv/Scripts/python.exe -m pytest tests/conformance -q
361 passed in 12.35s
```

（基线 **2 failed / 359 passed** ⇒ **0 failed**，净增 2 条 = 两条新负例
`invalid_tool_annotations_mismatch` / `invalid_result_digest_format` 的动态枚举断言。）

### 3.2 判据 2：全量全绿（**连跑两次，结果一致**）

```
$ .venv/Scripts/python.exe -m pytest tests -q
856 passed, 4 skipped, 1 warning in 344.00s (0:05:43)
```

```
$ .venv/Scripts/python.exe -m pytest tests -q
856 passed, 4 skipped, 1 warning in 320.74s (0:05:20)
```

（基线 827 passed + 4 skipped ⇒ **没有一条红的**，净增 **29** 条 = §2.4 的新单测。
`1 warning` 是 `lark_oapi` 的 `datetime.utcfromtimestamp()` 弃用警告，**与本单无关**（既有）。）

### 3.3 判据 3：两组负向对照（**去掉检查 ⇒ 变红；恢复 ⇒ 变绿**）

```
$ .venv/Scripts/python.exe var/neg_control_v05.py
=== 基线（未变异）===
exit: 0 | 386 passed in 13.67s

=== 对照 A：关掉纪律⑨（annotations 一致性） ===
exit: 1 | 7 failed, 379 passed in 12.29s
（exit 非 0 ⇒ 对应测试真的红了 ⇒ 检查确实在跑）

=== 对照 B：关掉 result_digest 格式检查（独立判据） ===
exit: 1 | 1 failed, 24 passed in 0.21s
（exit 非 0 ⇒ 对应测试真的红了 ⇒ 检查确实在跑）

=== 恢复后（再次跑全选集）===
exit: 0 | 386 passed in 11.99s
```

**对照 A 红得精确**（7 条 = 5 条纪律⑨ 单测 + 2 条 conformance 动态枚举）：

```
FAILED tests/unit/test_contract_v05.py::test_tool_annotations_mismatch_is_rejected_at_annotations_path
FAILED tests/unit/test_contract_v05.py::test_tool_annotations_mismatch_is_rejected_in_run_snapshot_form
FAILED tests/unit/test_contract_v05.py::test_read_only_hint_conflicts_with_destructive_tier
FAILED tests/unit/test_contract_v05.py::test_idempotent_hint_conflicts_with_non_idempotent_side_effect
FAILED tests/unit/test_contract_v05.py::test_destructive_hint_requires_destructive_tier
FAILED tests/conformance/test_mapping.py::test_m1_invalid_fixture_rejected[invalid_tool_annotations_mismatch]
FAILED tests/conformance/test_mapping.py::test_m1_invalid_fixture_rejected_at_expected_path[invalid_tool_annotations_mismatch]
7 failed, 379 passed in 12.24s
```

**对照 B** 关掉 `check_result_digest` 的格式检查 ⇒
`tests/unit/test_contract_v05.py::test_result_digest_format_violation_is_rejected_at_digest_path` 变红
（该用例同时断言「主链由 schema 拒」+「独立判据也拒」⇒ 两处都失守时红）。

> ⚠️ **对照 B 的边界说明（不藏）**：契约 §3.9.1 规定格式检查**由 schema 的 `pattern` 负责**，
> 而 schema 在 **vendor（只读）** 里 ⇒ 「去掉主链那处格式检查」**改不动**。
> 对照 B 改的是**本地那份独立判据**（`check_result_digest`，它再判一遍同一条规则）。
> ⇒ **主链那处的「去掉 ⇒ 变红」无法在不改 vendor 的前提下演示**；
> 本单**如实申报**，请脑侧知悉。

### 3.4 判据 4：`vendor/**` 零改动（**指纹证明**）

接手时（brain 侧升 v0.5.0 之后、**我开工前**）的工作区已有 vendor 改动（未提交）。
我用 `git diff -- vendor/ | md5sum` 取了**开工前**的指纹，完工后再取一次：

```
接手前：e75948018b944f6d5762e34dea559d6f *
完工后：e75948018b944f6d5762e34dea559d6f *
```

⇒ **逐字节一致** ⇒ 本单**没有碰过 vendor 的任何一个字节**。

```
$ git diff --stat -- vendor/
 31 files changed, 452 insertions(+), 74 deletions(-)      ← 这 31 个是 brain 侧升 v0.5.0 的改动
```

> ⚠️ **判据 4 的字面读法**：TASK 写的是「`git diff --name-only -- vendor/` 为空」。
> **字面看不为空** —— 因为工作区里带着 brain 侧升 v0.5.0 的**未提交改动**。
> 本单**没有新增/修改/删除 vendor 里任何一个字节**（指纹证明）。
> **请脑侧知悉这个口径差**（若要 `git diff --name-only -- vendor/` 真为空，
> 需脑侧先把 vendor 改动提交）。

### 3.5 摘要口径的**外部对账**（拿契约 README §3.1 的三个样例逐字节对）

```
$ .venv/Scripts/python.exe -c "..."
canonical: {"nested":{"a":1,"b":2},"query":"中文参数：控制面契约","recursive":false,"tags":["契约","v0.1"],"top_k":5}
sha256:    d45b61e0549b63d28f2579042d2bcb2275fae91fe45b603691b7af42072986fd
期望 sha256: d45b61e0549b63d28f2579042d2bcb2275fae91fe45b603691b7af42072986fd

canonical: {"max_tokens":1024,"prompt":"总结这段契约","seed":42,"temperature":0.7,"top_p":0.95}
sha256:    d013cd0ed1f3a20a3762f34baaa380ff5161a66a654a189aa0948a6415ef1104
期望 sha256: d013cd0ed1f3a20a3762f34baaa380ff5161a66a654a189aa0948a6415ef1104

args_ref 期望: da6ef4028ce3b8ce61c138e06ae11df7c8926bc2d6c1003787b0010e9409a859
args_ref 实际: da6ef4028ce3b8ce61c138e06ae11df7c8926bc2d6c1003787b0010e9409a859
```

（契约 README §3.1 的样例 A / 样例 C / 样例 B —— **三个都对上了**
⇒ `canonicalize_args` 的口径与 M1 侧**逐字节一致**。）

## 4. 遗留项 / 需要拍板

| # | 事项 | 说明 |
|---|---|---|
| 1 | **`result_digest` 的判据归属**（§2.2） | 本单按契约 §3.9.1 裁决为「**schema 的 `pattern` 负责，不接进 `CHECK_ORDER`**」。**请脑侧复核这个口径** —— 若脑侧要求它作为独立纪律接进主链，那 M1 侧也得同步改（否则双端输出分叉）。 |
| 2 | **判据 4 的口径差**（§3.4） | `git diff --name-only -- vendor/` 字面**不为空**（带 brain 侧未提交的 v0.5.0 改动）。本单**零改动**（指纹证明）。要字面为空需脑侧先提交 vendor。 |
| 3 | **`test_snapshot_migration.py` 未改**（§1） | TASK 边界点名了它，本单**主动收窄**（v0.5 断言另立新文件）。**请脑侧拍板**要不要纳入本单范围。 |
| 4 | **对照 B 的覆盖边界**（§3.3） | 主链那处格式检查在 vendor（只读）里 ⇒ 「去掉 ⇒ 变红」改不动。对照 B 覆盖的是**本地独立判据**那一处。 |
| 5 | **stub 快照的 `audit` 不再是空数组**（§2.3） | 契约不要求非空，是 V2 侧为了让 `result_digest` 这条新纪律**在 V2 侧真的被跑到**而加的**形状示例**。若脑侧认为 stub 应保持「最小快照」，本单可改回空数组（代价：`result_digest` 在 V2 侧就只剩 schema 层校验）。 |

## 5. 工具副产品申报（按契约「豁免清单」）

| 路径 | 是什么 | 处置 |
|---|---|---|
| `var/neg_control_v05.py` | **我写的负向对照脚本**（判据 3 用） | **`.gitignore` 已排除 `var/`** ⇒ **不会进仓**；只留在本机作可复现证据。**如需入库请脑侧说一声**（本仓 `.gitignore` 是「先全排除再白名单」，加进白名单要改 `.gitignore` ⇒ 越界 ⇒ 没动）。 |
| `var/__pycache__/` | Python 字节码缓存 | 豁免清单内 |
| `v2/bridge/__pycache__/`、`tests/**/__pycache__/` | 同上 | 豁免清单内 |
| `.pytest_cache/` | pytest 缓存 | 豁免清单内 |

**没有别的**：`vendor/**` 零改动（§3.4 指纹证明）、
`.handoff/` 只多了本回执一个文件、`settings.json` 没碰过、
**没 commit / 没 push / 没改 TASK 状态 / 没派活给别的 agent**。

## 6. 下次接着做什么

1. **脑侧复核 §4 的 5 条**（尤其第 1 条 `result_digest` 的判据归属 —— 影响 M1 侧要不要同步改）。
2. 若脑侧认可当前口径 ⇒ **brain 侧提交本单**（`v2/bridge/**` + `tests/unit/test_contract_v05.py` + 本回执）。
3. **建议下一单**：把 `result_digest` / `annotations` 这两条 v0.5 纪律接进**控制台**的快照读侧
   （`v2/console/server.py` 的 `summarize_snapshot` 现在还按 v0.3 的 `audit[].ts` 读时间戳 ——
   v0.4 起是 `ts_ms`；**这一处 V2 侧读侧没跟上**，但不在本单边界内，没动）。
