# RESULT-087　对应 TASK-087

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-16 |
| 结论 | 完成 |

## 0. 探针 / 基线

```
$ git rev-parse --show-toplevel
G:/Agentwork_v2
$ .venv/Scripts/python.exe -V
Python 3.14.7
$ git status --porcelain -uall   # 开工时
?? .handoff/inbox/TASK-087.md
?? fde-portal/review-receipts/
?? fde-ui/review-receipts/
```
HEAD `6544baf`；既有未跟踪 review-receipts 目录未读、未改、未提交。

## 1. 改了哪些文件

| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `v2/portal/change_requests.py` | `ChangeRequest` 追加 4 字段（默认空，旧 JSON 兼容）；新增 `standard_catalog_path` / `load_standard_catalog`（只读，fail-closed `corrupt`）；`assess_change_request` 加 `catalog_ref`/`catalog_version` 关键字参数并强制 standard 命中已启用目录条目（否则 `standard_not_preauthorized`），通过后 CR/entry 落 catalog_ref/version；`decide_change_request` 最终 approved 的 emergency 写 `post_review_due_at = ts + 24h`；新增 `record_post_review`、`emergency_post_review_state`；`__all__` 导出 | +227 |
| `v2/portal/readiness.py` | `client_readiness` 加 `now=None`；新增 `emergency_post_review_pending` / `emergency_post_review_overdue` / `emergency_overdue`；`ready = client_approved and not emergency_overdue`（无发布空态同步补字段） | +22 |
| `v2/portal/snapshots.py` | `publish_release` 写快照/改指针前检查 `emergency_post_review_state`，有 overdue → `SnapshotError("emergency_post_review_overdue", ...)`，不写快照/不改指针（函数内 local import 防循环依赖） | +10 |
| `v2/fde/api.py` | `_next_action` 在确认 published/ac_ready/go_live approved 之后、ready 之前补 `emergency_overdue → "补紧急变更复盘（逾期）"` | +2 |
| `v2/portal/http_api.py` | `_CR_STATUS` 增加 `standard_not_preauthorized: 409` | +1 |
| `tests/unit/test_portal_change_requests.py` | 补合法目录夹具；standard 两处用例传 catalog_ref/version 并断言落盘 | +22/-3 |
| `tests/unit/test_portal_readiness.py` | `READINESS_KEYS` 补 3 个新字段；无发布空态补断言 | +7/-1 |
| `tests/unit/test_cr_internal_routes.py` | `test_assess_standard_preauthorized` 按本单内部路由未传目录参数改为 fail-closed 断言（400 `standard_not_preauthorized`、不落盘），并用 normal 整链验证终态 `already_decided` 仍成立 | +12/-2 |
| `tests/unit/test_portal_cr_policy.py`（新增） | 38 条新测试，覆盖 §A/§B/§C（见下） | 新增 |
| `.handoff/outbox/RESULT-087.md` | 本回执 | 新增 |

未改：CLI / console server / admin / fde-ui / runbook（下一单）。

## 2. 关键 diff 摘要

### 2.1 目录 schema 与校验（`change_requests.py`）
```python
STANDARD_CATALOG_RELPATH: tuple[str, ...] = ("fde", "portal", "standard-catalog.json")

def load_standard_catalog(data_dir: Path) -> dict[str, Any] | None:
    path = standard_catalog_path(data_dir)
    if not path.exists():
        return None                      # 不存在 → None，不创建
    if not path.is_file():
        raise ChangeRequestError("corrupt", ...)
    raw = json.loads(...)                # 坏 JSON → corrupt
    if not isinstance(raw, dict): raise ChangeRequestError("corrupt", ...)
    version = raw.get("version")         # 必须非空 str
    entries_raw = raw.get("entries")     # 必须 list
    # 每条必须 dict、id 非空 str、title 非空 str、enabled 缺省 True 且必须是 bool；重复 id → corrupt
```
只读、不引外部依赖、忽略未知字段；空 entries 合法。

### 2.2 `assess_change_request` standard 分支
```python
if risk_tier == "standard":
    ref = catalog_ref.strip() if isinstance(catalog_ref, str) else ""
    ver = catalog_version.strip() if isinstance(catalog_version, str) else ""
    if not ref or not ver:
        raise ChangeRequestError("standard_not_preauthorized", ...)
    catalog = load_standard_catalog(data_dir)     # 损坏 → corrupt
    if catalog is None: raise ChangeRequestError("standard_not_preauthorized", ...)
    if catalog["version"] != ver: raise ChangeRequestError("standard_not_preauthorized", ...)
    if not any(e["id"] == ref and e.get("enabled") is not False for e in catalog["entries"]):
        raise ChangeRequestError("standard_not_preauthorized", ...)
    entry = {..., "catalog_ref": ref, "catalog_version": ver}
    cr = replace(cr, status="approved", ..., catalog_ref=ref, catalog_version=ver,
                 approvals=cr.approvals + (entry,))
```
其它档忽略目录参数（不校验、不写入）。拒绝路径都在 `_save`/`_audit` 之前，不写盘不审计。

### 2.3 due 生成点（`decide_change_request`）
```python
updates = {"status": new_status, "updated_at": stamp, "approvals": cr.approvals + (entry,)}
if new_status == "approved" and cr.risk_tier == "emergency" and not cr.post_review_due_at:
    updates["post_review_due_at"] = _iso(ts + timedelta(hours=24))
cr = replace(cr, **updates)
```
仅“最终变为 approved”且 emergency 且原 due 为空时设置；rejected / pending / normal / high 不设；已有 due 不改写。

### 2.4 `record_post_review`
- actor_role 仅 `("fde", "fde_lead")` → 否则 `forbidden`；邮箱走 `_clean_email`。
- `summary` strip 非空；`evidence_refs` 单个 str 按一条引用、list/tuple 逐项必须 str，去空去重保序、至少 1 条，否则 `invalid`。
- `load_change_request` 后必须 `emergency` + `approved` + `post_review_due_at` 非空，否则 `invalid_state`；已有 `post_review` 内容 → `invalid_state`。
- 写 `post_review = {"summary", "evidence_refs", "reviewed_by", "reviewed_at"}`；status 仍 approved；不改 `post_review_due_at` / 不改 approvals；审计 `emergency_post_review_recorded` result=ok，detail 仅 `evidence_ref_count` / `post_review_due_at` / `overdue`（不写原始证据内容/摘要）。

### 2.5 `emergency_post_review_state` / readiness / publish gate
```python
# 仅 risk_tier=="emergency" and status=="approved" and post_review_due_at 非空
# post_review 四字段齐全 → completed；未完成且 now >= due → overdue；否则 pending；各列表 sorted
# readiness: ready = client_approved and not emergency_overdue
# publish_release: overdue 非空 → raise SnapshotError("emergency_post_review_overdue",
#     f"存在逾期未复盘的紧急变更：{', '.join(ids)}；登记复盘后方可发布下一版本")
# fde_api._next_action: published && ac_ready && go_live_state=="approved" 之后：
#     if readiness.get("emergency_overdue"): return "补紧急变更复盘（逾期）"
```
旧已批准 emergency 无 due：`emergency_post_review_state` 跳过，不报 overdue，不阻止发布，也不允许登记复盘（invalid_state）。

### 2.6 新测试覆盖（`test_portal_cr_policy.py`，38 条）
- standard：无目录文件、缺/空 ref、空版本、空 entries、无匹配 ref、版本不符、enabled=false → `standard_not_preauthorized` 且 CR 仍 requested / 无审批 / 无审计；合法目录 + ref + version（含首尾空白 trim、enabled 缺省 true）→ approved 且 CR/entry 落 ref/version；14 种坏目录（坏 JSON、非对象、version 空/非 str/缺、entries 非 list/非 dict 条目、缺 id/title、enabled 非 bool、重复 id）→ `corrupt`；目录不存在时 preview / readiness / assess 不创建目录文件且全树字节不变；旧 CR JSON 缺新字段可 load 默认空；旧无 due emergency 不追溯、不可登记、不阻发布。
- emergency：pending/首签不设 due；最终批准 due == 完成时刻 now+24h；rejected（客户拒/Lead 拒）不设；normal/high 不设；due 前 1s pending、now==due overdue、多单排序稳定；overdue 时 `client_approved True`、`emergency_overdue True`、`ready False`、列表字段、CR 仍 approved/approvals 不变；`publish_release` 抛 `SnapshotError.code=="emergency_post_review_overdue"` 且全树字节/指针/快照数不变；pending 不阻止发布；登记复盘后 completed / ready 恢复 True / 发布成功；CR 仍 approved、审批历史未改；重复登记 `invalid_state`；缺 summary / 无 refs / 非 str 元素 / 非序列 `invalid`；单个 str 不拆字符；非 fde/fde_lead `forbidden`；非 emergency / 未 approved / 无 due `invalid_state`；审计 detail 不含证据原文/摘要。
- `fde_api._next_action`：用 monkeypatch 冻结 `fde_api.client_readiness` 的 now 入参（内核真实调用）验证逾期 → “补紧急变更复盘（逾期）”，补齐后 → “进入运营复查”，逾期前 → “进入运营复查”，未发布仍 → “发布客户版本”。

## 3. 我亲跑过的自测（真实输出，禁止写「应该没问题」）

### 3.1 判据 1（等价 `.venv/Scripts/python.exe -m pytest` 形式）
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_cr_policy.py tests/unit/test_portal_change_requests.py tests/unit/test_portal_readiness.py -q -p no:cacheprovider
........................................................................ [ 77%]
.....................                                                    [100%]
93 passed in 6.39s
```

### 3.2 判据 2（等价形式）
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_releases.py tests/unit/test_portal_http.py tests/unit/test_fde_api.py tests/unit/test_cr_internal_routes.py tests/unit/test_fde_portal_admin.py tests/unit/test_portal_only.py -q -p no:cacheprovider
........................................................................ [ 45%]
........................................................................ [ 90%]
...............                                                          [100%]
159 passed in 84.18s (0:01:24)
```

### 3.3 附加旧测试回归（未在判据内，顺手跑的）
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_approvals.py tests/unit/test_portal_audit_recovery.py tests/unit/test_portal_auth.py tests/unit/test_portal_static.py tests/unit/test_portal_uploads.py tests/unit/test_fde_models.py tests/unit/test_snapshot_migration.py -q -p no:cacheprovider
283 passed in 17.24s
```

### 3.4 判据 3（边界与卫生）
```
$ git status --porcelain -uall
 M tests/unit/test_cr_internal_routes.py
 M tests/unit/test_portal_change_requests.py
 M tests/unit/test_portal_readiness.py
 M v2/fde/api.py
 M v2/portal/change_requests.py
 M v2/portal/http_api.py
 M v2/portal/readiness.py
 M v2/portal/snapshots.py
?? .handoff/inbox/TASK-087.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_portal_cr_policy.py
```
（`git status --porcelain -uall` 展开既有未跟踪目录为 `receipts.jsonl`；未读、未改。回执写入后本文件 `RESULT-087.md` 亦在预期内。）

### 3.5 反向对照（去护栏 → 变红 → 恢复 → 变绿）
```
$ # 临时把护栏改为恒假后跑对应新测试（脚本 finally 恢复原文）
# 第 1 次（只去掉 change_requests.py 的 not ref or not ver 空值检查）：
v2/portal/change_requests.py -> 0 1 passed, 37 deselected in 0.45s
# 原因：同文件目录匹配仍会拒绝，单删空值检查不会变红；改删目录匹配 + 版本校验后：
1 1 failed, 1 passed, 36 deselected in 0.17s
# 另两处：
v2/portal/snapshots.py -> 1 1 failed, 37 deselected in 0.40s
v2/fde/api.py -> 1 1 failed, 37 deselected in 0.90s
RESTORED
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_cr_policy.py -q -p no:cacheprovider --no-header
38 passed in 2.96s
```

## 4. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据 |
|---|---|---|---|
| 1 | 新 CR 策略 + 旧 CR/readiness 全绿 | 93 passed | 3.1 |
| 2 | Portal/FDE/admin 回归全绿 | 159 passed | 3.2 |
| 3 | 仅 Boundary 文件 + 既有未跟踪 receipts | 符合 | 3.4 |

## 5. 遗留 / 不确定 / 需要拍板

- **内部 CR 路由的 standard 档**：本单按契约未改 `v2/console/server.py`（`_FDE_CR_HTTP_STATUS` 与 `_serve_fde_cr_action` 均未传 `catalog_ref`/`catalog_version`，也未同步 `standard_not_preauthorized: 409`）。因此现在通过内部路由 `assess(standard)` 一律 fail-closed：返回 **400** `standard_not_preauthorized`（`_FDE_CR_HTTP_STATUS` 未列出该码 → 按 400）。`test_cr_internal_routes.py::test_assess_standard_preauthorized` 已按此更新为 fail-closed 断言；下一单补路由参数 + 映射 409、CLI 参数、admin 封装与 fde-ui 操作面。
- **`record_post_review` 是否更新 `updated_at`**：任务卡只要求不更改 `post_review_due_at`/批准历史/审批状态，未明说 `updated_at`；我按 CR 审计惯例把 `updated_at` 更新为登记时间（`stamp`）。如需保持 `updated_at` 不变请拍板。
- **`evidence_refs` 单个 str 的处理**：按内核 `affected_ac_ids` 同类约定（`if isinstance(x, str): x = (x,)`）把单个字符串当作**一条**引用（不拆字符），不是判非法；若本意是“单个 str → invalid”，请拍板改一行。
- **`load_standard_catalog` 对 `enabled` 非 bool**：按类型错判 `corrupt`；`enabled` 缺省视作 `true`。
- **目录 `corrupt` 时的错误优先**：standard 且 ref/version 为空时先报 `standard_not_preauthorized`（先做入参非空校验再读目录）；有 ref/version 但目录坏则 `corrupt`。若要求“目录坏一律先 corrupt”请拍板。
- 工具副产品申报：仓外临时脚本 `C:/Users/38628/AppData/Local/Temp/task087_patch.py`、`task087_patch2.py`、`task087_fix_test.py` 已删除（fix 脚本因重定向被闸拦从未落盘）；`.pytest_cache` 未生成（用了 `-p no:cacheprovider`）；`__pycache__` 更新属豁免清单，已申报。

## 6. 建议下一步

- 下一单（操作面）：`console/server.py` 把 `catalog_ref`/`catalog_version` 透传到 `assess_change_request`（`_serve_fde_cr_action` 的 keys 列表 + 字符串校验），`_FDE_CR_HTTP_STATUS` 加 `standard_not_preauthorized: 409`；`scripts/fde_portal_admin.py cr assess` 加 `--catalog-ref/--catalog-version`；`v2/portal/admin.py::assess_change_request_as_fde` 透传这两个参数；fde-ui 表单/展示同步；runbook 写明目录文件位置与 schema。
- 同一单可补 `record_post_review` 的操作面（CLI/内部路由）与 `emergency_post_review_state` 在 FDE 列表/详情里的展示（当前 readiness 已有字段，`fde_api` 已消费 `emergency_overdue`）。

## 7. 下次接着做什么（**写给下一轮的你**）

- 做到哪了：TASK-087 内核 + 测试已完成，8 个修改文件 + 新增 `tests/unit/test_portal_cr_policy.py`，全绿（判据 1：93 passed / 判据 2：159 passed）。
- 下一步第一件事：下一单先改 `v2/console/server.py::_FDE_CR_HTTP_STATUS` 加 `standard_not_preauthorized: 409` 并在 `_serve_fde_cr_action` 透传 `catalog_ref`/`catalog_version`，同时把 `test_cr_internal_routes.py::test_assess_standard_preauthorized` 恢复为“有目录 → 200 approved”的正向链路。
- 要绕开的坑：`test_portal_change_requests.py` 有 `autouse` 的目录夹具，删了会让 standard 用例 `standard_not_preauthorized`；新测试里不要断言 `fde/portal` 目录不存在（审计文件就在该目录），只断言目录文件不存在；`_next_action` 测试用 monkeypatch 冻结 `fde_api.client_readiness` 的 now，不要改函数签名。
