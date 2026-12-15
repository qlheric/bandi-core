# TASK-071　客户发布版本与字段白名单（堵未发布内容外泄，P1）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：发布白名单 18 passed；Portal 325 passed；FDE+Console 165 passed） |
| **_Boundary:**（只许动） | `v2/portal/snapshots.py`、`v2/portal/approvals.py`、`v2/portal/http_api.py`、`v2/console/server.py`、`tests/unit/test_portal_releases.py`（新增）、`tests/unit/test_portal_approvals.py`、`tests/unit/test_portal_http.py`、`tests/unit/test_portal_only.py`、`.handoff/outbox/RESULT-071.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`；**允许**用 `.venv/Scripts/python.exe` 一次性内联脚本对 Boundary 内已存在文件（含 `v2/console/server.py`）做“每处唯一命中”的精确片段替换、改完核对 diff（TASK-069/070 已验收做法）；不得 commit/push、不得联网、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | TASK-069（`7958824`）、TASK-070（`b31a30e`）已验收 |
| **_Commit:_**（对应提交） | 7e19f5d |

## 1. 目标

客户 Portal 只看 **FDE 显式发布过的客户版本**，不再把 latest ARD 草稿、internal assumption、packet signoff 备注或任意扩展字段原样发给客户。发布内容是不可变快照；未发布的内容变化不影响客户当前版本/已有批准；重新发布新版本后旧批准才变 outdated。补一个仅内部 token 可调用的 FDE 发布入口。

## 1.5 基线（开工第一件事，贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

基线 HEAD `2e2d60b`；未跟踪 `fde-portal/review-receipts/receipts.jsonl` 既有，**不读、不改、不提交**。基线 FDE+Portal 286 passed、portal-only 42 passed。

## 2. 范围与契约

只改 Boundary。不要改前端（`fde-portal/**`）、`fde-ui/**`、`v2/fde/**`、`v2/portal/{auth,models,change_requests,uploads,otp}.py`、`scripts/**`。

### A. `v2/portal/snapshots.py`：显式发布 + 严格白名单

**发布版本存储**

1. 新增当前发布指针：`<engagement>/portal/current-release.json`，内容 `{"snapshot_sha256": "<64hex>", "published_at": "<UTC ISO>", "published_by": "<str>"}`。指针不参与快照 payload/hash。
2. 新增公开函数（名称可等价，但必须有清晰 API）：
   - `publish_release(data_dir, engagement_id, *, published_by="", now=None) -> Snapshot`：按 §A 白名单从当前 FDE 数据组装 payload，算 sha，写不可变快照文件 `<engagement>/portal/snapshots/<sha>.json`（同 TASK-069：已存在且合法同内容则复用原 `captured_at`；已存在但损坏 → `SnapshotError("corrupt")`，绝不覆盖），然后原子写/更新 `current-release.json` 指针（同 sha 重复发布保留旧指针 `published_at`/`published_by`，不刷新；新 sha 才更新指针）。engagement 不存在 → `SnapshotError("engagement_missing")`；不得写指针。
   - `published_snapshot(data_dir, engagement_id) -> Snapshot | None`：读指针并校验对应快照文件哈希；无指针返回 `None`；指针格式坏/文件缺失/哈希不符 → `SnapshotError("corrupt")`（或明确错误，不得默默回退 live 数据）。必须校验 engagement 路径安全（用 `fde_store.engagement_dir`）。
   - `current_snapshot_sha(data_dir, engagement_id) -> str`：返回**已发布指针**的 sha；无发布返回 `""`（不再现场从 live 数据算）。
   - `latest_ac_ids(data_dir, engagement_id) -> list[str]`：改为取**已发布快照** payload 的 acceptance 的 `ac_id`（无发布 → `[]`），不再读 live 最新 ARD。
   - `seal_snapshot(...)`：保留为向后兼容入口，委托 `publish_release`（也就是显式发布才会更新指针）。接受既有 `now`；可加可选 `published_by=""`。
3. `build_snapshot_payload(data_dir, engagement_id)` 继续负责从 live FDE 数据**组装候选发布 payload**，但必须严格白名单（下节）。另请提供无发布时的客户安全壳（如 `unpublished_payload(data_dir, engagement_id)` 或让 `engagement_view` 直接组装）：只含 whitelisted `engagement` 基本字段，`ard=None`、`acceptance=[]`、`evidence=[]`、`packet=None`；绝不包含 live ARD/证据/包内容。

**客户字段白名单（所有对象禁止透传 raw dict）**

4. `engagement`：维持现有 whitelist `ENGAGEMENT_FIELDS`（tenant_id, engagement_id, customer, title, stage, data_level），未知字段一律不进。
5. `ard`：只在存在 `status == "locked"` 的 ARD 时出现，取**版本号最大的 locked**；`draft` / `superseded` / 未知状态一律不进（即使它版本号更新；只有 draft 时 `ard=None`、`acceptance=[]`）。输出键**恰好**：`engagement_id, version, problem, scope, non_goals, acceptance, status`。**绝不包含 `assumptions`、`created_at` 或任何未列出的扩展字段**。
6. `acceptance`（顶层与 `ard.acceptance` 同源）：每项键**恰好** `ac_id, statement, verification`；排除 `owner`（可能是内部人员）与任何额外字段。
7. `evidence`：只取 raw 文件 `visibility == "client"` 且 `invalidated_by` 为空；每项键**恰好** `evidence_id, ac_ids, kind, ref, sha256`；排除 `visibility`、`engagement_id`、`created_at`、`invalidated_by` 以及任何 internal_note/task/cost/扩展字段。`sha256` 缺失用 `""`，`ac_ids` 统一 list。排序保持 evidence_id 升序。
8. `packet`：只有存在且 `status in ("ready","signed")` 时才进；否则 `None`（draft/未知状态视为未发布）。输出键**恰好** `status, evidence_ids`，其中 `evidence_ids` 只保留本次客户可见 evidence 的 id（保持原顺序去重可选）；**绝不包含 `signoffs`、signoff 备注、handover_notes、created_at 或任何未知扩展字段**。不要因为 packet 有签名字段就把它塞回客户响应。
9. top-level payload 仍恰好五键：`engagement, ard, acceptance, evidence, packet`；`_strip_volatile` 可保留但不依赖它做保密（白名单必须自身完备）。所有 hash 估算基于白名单 payload。

### B. 批准内核与 HTTP：只认已发布版本，批准不发布

10. `v2/portal/approvals.py`：
    - `_check_current` / `_require_current` 改为以 `published_snapshot(data_dir, engagement_id)` 为唯一当前客户版本：无发布或提交 SHA 不是 64hex/不等于已发布 sha → `SnapshotStale`（409），**不写盘**；已发布但快照文件损坏 → `SnapshotError("corrupt")`。
    - **批准流程不得调用 `publish_release`/`seal_snapshot` 或改写当前发布指针**；只校验已发布版本，让 AC/Go-Live 批准不改变发布版本、不会自失效。`approve_ac` 的当前版本校验先于 `ac_id` 是否存在校验（缺失/过期先报 `snapshot_stale`；版本有效但 AC 不存在仍 `ac_not_found`）。
    - `request_go_live_otp` 也用同一 `_check_current`（只认已发布版本）；不发布。
11. `v2/portal/http_api.py`：
    - `engagement_view` 不再从 live FDE 构建客户视图（也不能调用 `build_snapshot_payload` 取 live 内容）。用 `published_snapshot`：有发布 → 用该快照 payload + 顶层 `snapshot_sha256=已发布sha`；无发布 → 安全壳（只有 whitelisted engagement 基本字段，ard None/acceptance []/evidence []/packet None），顶层 `snapshot_sha256=""`，ac_statuses 空/正常空态，不得 500、不得泄露任何 draft/assumption/signoff/扩展字段；engagement 不存在仍按原 404 语义。
    - `_ac_statuses` 以已发布 acceptance 为准（`latest_ac_ids` 已改）；`_go_live_view` 以已发布 sha 为 current；历史展示仍按 TASK-069 的 outdated 逻辑。若 `current_sha == ""` 无发布，返回空态/安全值，不炸。
    - TASK-069 的批准/OTP 路由仍只能透传客户提交的顶层 sha，绝不能调用 publish/seal；现有 409 `snapshot_stale`、OTP 绑定语义保持。

### C. 内部发布入口：`v2/console/server.py`

12. 增加仅内部身份可用的写路由（走既有 `_check_write_token` 闸，portal-only 模式下仍先被 404 拦掉）：
    - `POST /api/fde/engagements/{engagement_id}/portal/publish`，body 可为空或 `{"published_by": "fde@..."}`（缺省 `"fde"`，只作元数据截断到合理长度），调用 `portal_snapshots.publish_release(Path(self.app.data_dir), engagement_id, published_by=..., now=None)`，返回 200 `{"ok": true, "snapshot_sha256": snap.sha256, "captured_at": snap.captured_at}`（不要回内部路径/未发布内容）。`engagement_missing` → 404，`corrupt` → 409 或 500 明确错误码，不要吞异常。
    - 必须放在 `/api/portal/*` 分流之后、内部 token 闸之后；不要给客户命名空间添加发布路由；不要改变已有内部写路由。
13. `scripts/console.py` 不改（已有 portal-only 闸）。

### D. 测试更新与新增（`tests/unit/test_portal_releases.py` 必建）

14. 现有 Portal 测试的影响必须按新语义修正，不许删/弱化：
    - `test_portal_http.py` 夹具在种好数据后必须**显式发布**（调用 `snapshots.seal_snapshot`/`publish_release`）才走客户可见内容；所有“内容修改后旧 SHA 应 stale”的 TASK-069 测试必须在修改后**显式发布新版本**（否则按新语义旧版本仍是当前、旧批准仍有效；这是正确行为）。
    - 其他仍应保持通过的测试文件一并纳入回归（`test_portal_only.py` 如需可小幅适配，但禁止放宽其安全断言）。
    - 现有 `test_portal_approvals.py` 中任何依赖“approve 时会 seal 当前”的断言要按“只认已发布版本、批准不发布”改动，并新增守护。
15. 新测试至少覆盖（会变红的实质断言）：
    a. **无发布不泄漏**：seed 一份 draft ARD（含 "DRAFT-SECRET"）、client evidence raw 带 `internal_task`/`cost` 扩展、packet 带 signoffs/internal_note。未发布时 GET/engagement_view：`snapshot_sha256==""`、`ard is None`、`acceptance==[]`、`evidence==[]`、`packet is None`，响应体不含任何上述敏感串；POST AC 带空/任意 sha → 409 `snapshot_stale`，无批准文件。
    b. **白名单精确键集合**：seed locked ARD v1（assumptions 含 "INTERNAL-ASSUMPTION"）、acceptance、client evidence raw 带额外字段、internal evidence、packet `status="ready"` raw 带 `signoffs`/`signoff_note`/`handover_notes` 等。`publish_release` 后 payload：top-level 五键；engagement 原字段集；ard 键恰好七项且无 assumptions；acceptance 每项恰好三键；evidence 每项恰好五键；packet 键恰好 `status,evidence_ids` 且无 signoffs/备注；整份 canonical JSON 不含敏感串/未列键。
    c. **draft ARD 不进客户版本**：先有 locked v1 再存 draft v2（文本 "DRAFT-V2"）；publish 后快照仍是 v1，绝不含 v2；只有 draft 时 publish 后 ard=None/acceptance=[]。
    d. **显式发布语义**：发布 A 后保存新的 locked ARD v2 但不发布 → `current_snapshot_sha` 仍 A，客户 GET 仍 A 的内容，做一次 AC 批准成功且发布指针仍 A；显式 `publish_release` 得 B!=A → 旧 AC 状态为 outdated，用 A 提交 AC/OTP 均 409/被拒，用 B 才能批。批准完成（含 OTP 绑定及 Go-Live 双签）后 `current_snapshot_sha` 仍等于发布 sha、snapshot 文件与指针不变（不自失效）。
    e. **内部发布入口**：POST `/api/fde/engagements/e1/portal/publish` 无内部 token → 401 `unauthorized`；只带 Portal 会话 Cookie+CSRF → 401 且无发布；带正确内部 token → 200 并返回 64hex SHA，之后客户 GET 看到新发布内容；portal-only 服务器上即使带内部 token → 404。验证发布不会把 draft/assumption/signoff 带入客户响应。
16. 更新相关旧断言（例如现有 `test_snapshot_payload_visibility_filters` 若因 evidence 少 `visibility` 等需调整；不要依赖旧 raw 形状）。

## 3. 验收判据（PowerShell 单条可复制）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新发布/白名单测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_releases.py -q -p no:cacheprovider` | 全绿，含 §D15 a-e |
| 2 | Portal 全量定向 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_approvals.py tests/unit/test_portal_auth.py tests/unit/test_portal_change_requests.py tests/unit/test_portal_http.py tests/unit/test_portal_only.py tests/unit/test_portal_static.py tests/unit/test_portal_uploads.py -q -p no:cacheprovider` | 全绿 |
| 3 | FDE + Console 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_api.py tests/unit/test_fde_models.py tests/unit/test_console_server.py tests/unit/test_console_auth.py -q -p no:cacheprovider` | 全绿 |
| 4 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不调其它 agent；不改 settings；不读/改/提交 `fde-portal/review-receipts/receipts.jsonl`。
- 不改 `v2/fde/**`、前端、Portal auth/models/change_requests/uploads/otp、scripts；不顺手做 readiness 权威或内部 GET 鉴权（后续单）。
- 不把 raw token/OTP/key 写进代码、审计、测试失败输出或回执；测试里的内部 token 只放请求头，不进断言消息。
- 不得让 GET/批准/OTP 路由自动发布或代封；不得回退 TASK-069 的 409/OTP 绑定/损坏不覆盖保证；不得回退 TASK-070 portal-only 404 保证。

## 5. 回滚

回退 Boundary 文件到 `2e2d60b` 并删除新测试/回执；数据层无自动迁移，已有 `portal/current-release.json` 与旧快照文件可保留（新代码无指针时按未发布安全壳处理）。

## 6. 回执要求

写 `.handoff/outbox/RESULT-071.md`：探针/基线、改动文件与关键 diff（含发布指针格式/白名单键集合/批准不再发布证据）、§3 三条命令真实完整输出、§D15 a-e 对应测试名与修复前会红的理由（最好给临时回退红绿输出，不留临时改动）、遗留项、下次第一件事。不要写 raw token/OTP/key。
