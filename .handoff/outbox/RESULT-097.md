# RESULT-097　Discovery 契约内核

## 1. 探针 / 基线（亲跑输出）

命令（Git Bash 等价）：
```bash
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
git log --oneline -1
```

真实输出：
```
G:/Agentwork_v2
Python 3.14.7
?? .handoff/inbox/TASK-097.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
99967ee docs(handoff): 记录事件对账与索引导入续段
```
基线符合：HEAD `99967ee`；untracked 仅 TASK-097 与既有 review-receipts（未读未改）。

## 2. 新增文件

| 文件 | 说明 |
|---|---|
| `v2/fde/discovery.py`（新增） | 纯标准库 Domain 契约内核：常量、`DiscoveryError`、`validate_brief`、`evaluate_brief_gate`、`evaluate_evidence_gate` |
| `tests/unit/test_fde_discovery.py`（新增） | 120 条测试（含 parametrize 展开） |
| `docs/fde-discovery-contract.md`（新增） | 设计说明 |
| `.handoff/outbox/RESULT-097.md`（本文件） | 回执 |

未改任何旧文件（`git diff --stat` 为空）。

### 关键校验 / 门禁规则摘要

- 常量：`STAKEHOLDER_ROLES`、`REQUIRED_STAKEHOLDER_ROLES`、`DATA_LEVELS`（复用 `v2.fde.models.DATA_LEVELS`）、
  `FEASIBILITY_KEYS`、`EVIDENCE_TIERS`、`EVIDENCE_SOURCES`、`AI_FIT_VALUES`；
  `DiscoveryError.code == "invalid"`，消息只含字段路径不回显正文。
- `validate_brief`：非 dict、`format_version!=1`、`version` 非 >=1 int 或 bool、空 `engagement_id`、
  嵌套对象/列表类型错误、空白字符串、bool 当数字、重复 metric name、非法 `data_level`、
  `feasible` 缺 key/非 bool、非法 `ai_fit`、空 `ai_fit_reason` 等一律 `DiscoveryError("invalid")`；
  顶层未知键忽略（向前兼容）；stakeholders 可多人同 role、缺角色不在此报错。
- `evaluate_brief_gate`：先 validate；输出固定 7 字段；blockers 顺序固定
  （missing roles → process_steps_missing → systems_missing → authoritative_data_source_missing →
  outcome_metrics_missing → stop_conditions_missing → psf_valuable_missing →
  psf_feasibility_false:<key> → psf_ai_not_suitable）；`ready_for_ard = blocked_reasons 为空`。
- `evaluate_evidence_gate`：累积 required tiers = `EVIDENCE_TIERS[:index(target)+1]`；
  接受条件 `valid is True` 且（tier=="poc" 或 source=="real"）；
  必需层内 `valid=False` → rejected `invalid`；非 poc 且 source 非 real → rejected `source_not_real_for_tier`；
  目标外层 claim 忽略；refs 按首次出现去重保序；`accepted_by_tier` 固定含四层 key；
  `missing` 按顺序；`gate_satisfied = (missing == [])`。纯函数、不改输入、确定性。

## 3. 验收命令与真实输出

> 本机 Git Bash 环境，pytest 判据用等价 `.venv/Scripts/python.exe -m pytest`（权限白名单形式）。

### 判据 1：新 Discovery 契约测试
```bash
.venv/Scripts/python.exe -m pytest tests/unit/test_fde_discovery.py -q -p no:cacheprovider
```
输出（尾部）：
```
........................................................................ [ 60%]
................................................                         [100%]
120 passed in 0.12s
```

### 判据 2：FDE 回归
```bash
.venv/Scripts/python.exe -m pytest tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py tests/unit/test_fde_models.py tests/unit/test_fde_index_review.py tests/unit/test_fde_events.py -q -p no:cacheprovider
```
输出（尾部）：
```
........................................................................ [ 22%]
........................................................................ [ 45%]
........................................................................ [ 68%]
........................................................................ [ 91%]
..........................                                               [100%]
314 passed in 4.19s
```

### 判据 3：边界与卫生
```bash
git status --porcelain -uall
```
输出：
```
?? .handoff/inbox/TASK-097.md
?? docs/fde-discovery-contract.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_fde_discovery.py
?? v2/fde/discovery.py
```
（前两行 receipts 为既有未跟踪；Boundary 内仅新增 3 个文件 + 本回执。`git diff --stat` 为空。）

## 4. 新测试与「修复前会红」说明

- 本次为**新增内核**，无旧实现可回退：若删除 `v2/fde/discovery.py` 或移除任一校验/blocker 分支，
  对应 `test_validate_brief_rejects_invalid` / `test_gate_*` / `test_evidence_*` 会立即报错（ImportError 或断言失败）。
- 阴性对照已内置：`test_validate_error_message_has_path_not_sensitive_body`（空 statement 必红并确认路径在、正文不泄露）、
  各 blocker 测试构造「仅触发一个 blocker」并断言 `blocked_reasons == [该项]`；
  `test_evidence_mvd_rejects_non_real` 对 synthetic / desensitized_replay 双双断言拒绝且 `missing == ["mvd"]`；
  静态卫生 `test_discovery_imports_only_stdlib_and_models` 只允许 `__future__/math/typing`。
- 测试文件覆盖任务卡 §B 全部条目（合法 brief、validate invalid 全场景、逐项 blocker 及固定顺序、
  证据分层累积/real-only/rejected reason/去重顺序/非 list 与坏形状抛错、模块仅标准库）。

## 5. 未接边界 / 遗留项

- 未接 API / Portal / 前端 / 事件账 / 持久化 / CLI（按 TASK-097 范围仅内核）。
- `docs/fde-discovery-contract.md` 为说明文档，未改 README 或既有文档。
- `__pycache__/` 为 pytest 运行副产品（gitignore 未跟踪，不计越界）。
- 未 commit / 未 push / 未改 TASK 状态 / 未调其它 agent / 未联网。

## 6. 下次接着做什么（建议下一步）

1. Brief 持久化（`store.py` 侧版本化写入，不动旧对象）；
2. 给 Brief 校验接 CLI / API 路由，Portal 展示 blocker 列表；
3. 与 `v2.fde.events` 事件账对接：Brief 版本登记与证据分层门的审计事件。
