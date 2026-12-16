# TASK-087　CR 标准预授权目录 + 紧急 24h 复盘内核/readiness/发布闸（用户已拍板）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：CR 策略+旧 CR/readiness 93 passed；Portal/FDE/admin 回归 159 passed） |
| **_Boundary:**（只许动） | `v2/portal/change_requests.py`、`v2/portal/readiness.py`、`v2/portal/snapshots.py`、`v2/portal/http_api.py`、`v2/fde/api.py`、`tests/unit/test_portal_cr_policy.py`（新增）、`tests/unit/test_portal_change_requests.py`、`tests/unit/test_portal_readiness.py`、`tests/unit/test_portal_releases.py`、`tests/unit/test_portal_http.py`、`tests/unit/test_fde_api.py`、`tests/unit/test_cr_internal_routes.py`、`tests/unit/test_fde_portal_admin.py`、`.handoff/outbox/RESULT-087.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并在回执申报）；不得 commit/push、不得联网装包、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | 用户已批准推荐口径；当前 HEAD `6544baf` |
| **_Commit:_**（对应提交） | f66ea94 |

## 1. 目标

按用户拍板的推荐方案落内核（本单不改 CLI/HTTP 内部参数/fde-ui；下一单补操作面）：
- **标准 CR**：必须带非空 `catalog_ref` + `catalog_version`，匹配合法版本化预授权目录条目才可 `standard` 评估通过；目录文件缺失/空/无匹配/条目 disabled → 拒绝 `standard_not_preauthorized`；目录损坏 → `corrupt`。
- **紧急 CR**：最终批准（客户票完成）时记录 `post_review_due_at = 放行时间 + 24h`；`record_post_review` 登记复盘结论/证据引用/复盘人/时间；到期未登记 → readiness 暴露 `emergency_overdue=True`（列表 cr ids），`client_approved` 保持 True、**不撤销已放行**，但 `ready=False`，阻止进入 Operate；`publish_release` 拒绝下一次发布直到复盘补齐。
- 不推翻旧 CR：旧 JSON 缺新字段按默认空读入；旧已批准 standard/emergency 不追溯补目录/due、不追溯 overdue。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `6544baf`；未跟踪 review-receipts 不读不改不提交。

## 2. 契约

只改 Boundary；不改 CLI/server 路由/admin/fde-ui/runbook（下一单）。保留现有 normal/high/emergency 顺序、自批、不同邮箱、终态规则不变。

### A. `v2/portal/change_requests.py`

1. `ChangeRequest` 追加向后兼容字段（默认值，旧 JSON 可读）：
   - `catalog_ref: str = ""`、`catalog_version: str = ""`；
   - `post_review_due_at: str = ""`、`post_review: dict[str, Any] = field(default_factory=dict)`（asdict/from_dict 正确处理；缺失键默认）。
2. 新增 `load_standard_catalog(data_dir) -> dict` 或等价：
   - 文件 `<data_dir>/fde/portal/standard-catalog.json`，schema：
     `{"version": "<非空字符串>", "entries": [{"id": "<非空字符串>", "title": "<非空字符串>", "enabled": true|false(缺省 true 可)}]}`；
   - 文件不存在 → 返回 None/空（由 assess 按未预授权处理，不写文件）；
   - 文件存在但非法 JSON / version 空或非 str / entries 非 list / 条目缺 id/title 或类型错 / 重复 id → `ChangeRequestError("corrupt", ...)`（fail-closed）；
   - 允许忽略未知字段；空 entries 合法但表示没有预授权条目；
   - 纯只读，不自动创建目录/文件；不引外部依赖。
3. `assess_change_request(...)` 签名追加关键字参数 `catalog_ref: str = ""`, `catalog_version: str = ""`（放在 risk_tier/impact_analysis 之后、now 之前或合适位置；调用方旧签名仍可运行，仅 standard 会因缺 ref 被拒）：
   - `risk_tier == "standard"`：strip 后两者都必须非空并匹配目录：目录 version == catalog_version，存在 entry.id == catalog_ref 且 enabled 不为 False；否则 `ChangeRequestError("standard_not_preauthorized", ...)`，不写 CR/审计/不改状态；
   - 通过后 CR 保存 `catalog_ref/catalog_version`，approval entry 里记录 `catalog_ref/catalog_version`（保留现有 standard preauthorized 行为/字段）；
   - 其它档忽略目录参数（不校验，不写入或存空）；普通/高风险/紧急行为不变。
4. 紧急期限：
   - `decide_change_request` 在**最终变为 approved** 的更新中：若 `risk_tier == "emergency"` 且 `post_review_due_at` 为空，则设 `post_review_due_at = _iso(ts + timedelta(hours=24))`（放行时间+24h；ts 为本次决定 now，同 `updated_at`）；rejected/未完成的 pending 不设；normal/high 不设；保留原审批/状态/邮箱规则；
   - 已批准旧 emergency 无 due 不补；已有 due 不被改写。
5. 新增 `record_post_review(data_dir, *, engagement_id, cr_id, actor_email, actor_role, summary, evidence_refs, now=None) -> ChangeRequest`：
   - actor_role 只许 `"fde"`/`"fde_lead"`（否则 forbidden）；actor_email 用现有 `_clean_email`/清洗规则；
   - summary strip 非空；evidence_refs 必须是字符串序列（不能把单个 str 拆字符），去空/去重保序，至少 1 条非空；非法 → `ChangeRequestError("invalid", ...)`；
   - 加载 CR（存在性/损坏沿用内核错误）；必须 `risk_tier=="emergency"`、`status=="approved"`、`post_review_due_at` 非空；否则 `invalid_state`；
   - 若 `post_review` 已有内容 → `invalid_state`（不重复覆盖）；
   - 写 `post_review = {"summary": summary, "evidence_refs": list, "reviewed_by": email, "reviewed_at": iso(ts)}`；CR status 仍 `approved`；保存+审计 action `emergency_post_review_recorded` result="ok"（detail 只记 refs 数/期限/是否逾期等，不写敏感内容或原始证据内容；reviewed_by/时间已落 CR）；返回更新 CR；
   - **不更改** post_review_due_at、不改变批准历史/审批状态。
6. 新增 `emergency_post_review_state(data_dir, engagement_id, *, now=None) -> dict`（只读）：
   - 取该 engagement 的 CR（不要求 Engagement 文件？用 list_change_requests 需处理不存在→空）；
   - 仅统计 `risk_tier=="emergency"` 且 `status=="approved"` 且 `post_review_due_at` 非空、已完整 release 的记录（旧无 due 忽略，不报 overdue）；
   - 按 `post_review` 是否有完整字段（summary/evidence_refs/reviewed_by/reviewed_at）分类：`completed`；未完成且 `now < due` → `pending`；`now >= due` → `overdue`；返回 `{"pending":[...],"overdue":[...],"completed":[...]}`，每个列表按 cr_id 排序稳定。
7. `__all__` 导出 `record_post_review`、`emergency_post_review_state`（可加 `load_standard_catalog` 视需要）。

### B. `v2/portal/readiness.py` + `v2/portal/snapshots.py` + `v2/fde/api.py` + status mappings

8. `client_readiness(data_dir, engagement_id, now=None)` 保持现有字段与 `client_approved` 语义不变，另新增：
   - `emergency_post_review_pending`（ids list）、`emergency_post_review_overdue`（ids list）、`emergency_overdue`（bool = overdue 非空）；
   - `ready = client_approved and not emergency_overdue`（**不撤销 client_approved/不改变发布/审批记录**）；旧无 CR 场景结果不变（新字段空/false，ready 同旧）。
9. `snapshots.publish_release(...)`：在写快照/更新指针前检查 `emergency_post_review_state(data_dir, engagement_id, now=...)`（用传入 now 或当前 UTC）：若 overdue 非空 → 抛 `SnapshotError("emergency_post_review_overdue", "存在逾期未复盘的紧急变更：<ids>；登记复盘后方可发布下一版本")`，**不写快照/不更新指针**；pending（未到24h）或 completed 不阻止发布。旧 emergency 无 due 不阻止。避免循环 import（必要时函数内 local import）。
10. `v2/fde/api.py::_next_action`：在确认 published、ac_ready、go_live_state=="approved" 之后：若 `readiness.get("emergency_overdue")` → 返回 `"补紧急变更复盘（逾期）"`（不再“进入运营复查”）；否则 ready → `"进入运营复查"`。其它前置步骤文案不变。
11. `v2/portal/http_api.py::_CR_STATUS` 增加 `standard_not_preauthorized: 409`（其它 error 映射保持）；console server 的 `_FDE_CR_HTTP_STATUS` 可由下一单同步（本单若测试 internal CR server 用 standard 可能先 400；请在回执说明）。

### C. 测试

12. 更新既有测试（不得删/放宽业务规则）：
   - `test_portal_change_requests.py`：原 standard 用例需在夹具提供合法目录文件并传 catalog_ref/version；其它风险档测试保持；冻结 now 等。
   - `test_portal_readiness.py` / `test_portal_releases.py` / `test_portal_http.py` / `test_fde_api.py` / `test_cr_internal_routes.py` / `test_fde_portal_admin.py`：按新字段/默认行为检查，若测试字典键精确比较补新字段，不得放松；若某测试调用 standard 无目录则补合法目录（下一单再改 CLI 参数）。
13. 新增 `tests/unit/test_portal_cr_policy.py`（冻结 now；覆盖 §A/§B，含真实内核调用，不直接改 JSON 模拟结果）：
   - standard：无目录文件/空 entries/无匹配 ref/version 不符/entry enabled=false → `standard_not_preauthorized`，CR 仍 requested、无审批记录/审计；合法目录+ref+version → approved 且 catalog_ref/version 落 CR/entry；目录坏 JSON/缺 version/entries 错/重复 id → `corrupt`；目录不存在时 preview/assess 不创建目录文件；旧 CR JSON 缺新字段可 load 且默认空。
   - emergency：评估 pending 时 due 为空；Lead + 客户票完成后 due_at == 完成时刻 now+24h；rejected 不设 due；now=due 前 1s state pending/overdue false；now==due（或之后）overdue 包含该 CR；`client_readiness` 此时 `client_approved is True`、`emergency_overdue True`、`ready False`、列表字段；`publish_release` 抛 `SnapshotError.code=="emergency_post_review_overdue"` 且 current sha/指针/快照文件不变；record_post_review 后 state completed/overdue false/ready 恢复 True/publish 成功；CR 仍 approved、审批历史未改；重复 record invalid_state；缺 summary/无 refs/字符串 refs 处理、非 fde/fde_lead forbidden、非 emergency/未 approved invalid_state。
   - `fde_api._next_action`：上述 overdue 时返回“补紧急变更复盘（逾期）”；补齐后回“进入运营复查”（需完整 AC/GoLive 审批/发布 fixture；可参考 test_portal_readiness/test_fde_api）。
14. 所有旧测试最终全绿；若新代码使旧测试的精确键集合断言变化，只按新增字段更新，不能删断言。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新 CR 策略 + 旧 CR/readiness | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_cr_policy.py tests/unit/test_portal_change_requests.py tests/unit/test_portal_readiness.py -q -p no:cacheprovider` | 全绿 |
| 2 | Portal/FDE/admin 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_releases.py tests/unit/test_portal_http.py tests/unit/test_fde_api.py tests/unit/test_cr_internal_routes.py tests/unit/test_fde_portal_admin.py tests/unit/test_portal_only.py -q -p no:cacheprovider` | 全绿 |
| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网装源；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改变 normal/high/emergency 串行/邮箱/自批/终态规则；不把标准档做成“无目录可口头通过”；不因 overdue 撤销已批准 CR/GoLive 或改 approval 记录；不自动补旧 CR。
- 不动 CLI/server 路由/admin/fde-ui/runbook（下一单）与前端；不写 raw token/OTP/key；证据引用只存标识/描述，不存文件内容。

## 5. 回滚

回退 Boundary 源码到 `6544baf` 并删除新测试/回执；无数据迁移（新字段有默认值；旧 CR 不受影响）。

## 6. 回执要求

写 `.handoff/outbox/RESULT-087.md`：探针/基线、改动文件+关键 diff（目录 schema/校验、due 生成点、record_post_review、readiness/publish gate）、§3 命令真实完整输出、新测试与修复前会红理由、遗留项、下次第一件事。禁止写 raw token/OTP/key。
