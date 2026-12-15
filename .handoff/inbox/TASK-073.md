# TASK-073　Portal 双签成为内部 Go-LiveReadiness 唯一权威（P1）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：readiness+FDE API 12 passed；Portal 101 passed；fde-ui 构建成功） |
| **_Boundary:**（只许动） | `v2/portal/readiness.py`（新增）、`v2/fde/api.py`、`fde-ui/src/types.ts`、`fde-ui/src/App.tsx`、`tests/unit/test_fde_api.py`、`tests/unit/test_portal_readiness.py`（新增）、`.handoff/outbox/RESULT-073.md`；另允许 `.gitignore` 已忽略的 `fde-ui/dist/**` 构建产物（不提交） |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、`fde-ui` 下 `npm run build`；允许 `.venv/Scripts/python.exe` 一次性内联脚本对 Boundary 已存在文件做每处唯一命中的精确替换并核对 diff（长脚本可放仓外临时目录、跑完自删并在回执申报）；不得 commit/push、不得联网装包、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | TASK-071（`7e19f5d`）、TASK-072（`8c99d21`）已验收 |
| **_Commit:_**（对应提交） | cacecc5 |

## 1. 目标

明确并落实唯一权威：**客户 AC 批准 + Go-Live 双签状态只以 Portal 的 append-only 审批记录（锚定当前已发布快照）为准**。内部 `GoLivePacket.status/signoffs` 只是 FDE 准备材料，不得再单独让 readiness 显示“已签/可进运营”；Portal 批准也不得回写 packet 或重新发布导致快照自失效。内部 FDE API 与 FDE Workspace 消费派生的同一 readiness；顺手修掉“证据存在= PASS”的误导展示。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `69916c8`；未跟踪 `fde-portal/review-receipts/receipts.jsonl` 既有，**不读、不改、不提交**。

## 2. 契约

只改 Boundary；不动 Portal 发布/审批内核（`snapshots/approvals/http_api/otp`）、Console、其它前端。

### A. 新模块 `v2/portal/readiness.py`：只读派生投影（不写盘）

1. 提供 `client_readiness(data_dir: Path, engagement_id: str) -> dict`（名称可等价，供 `v2/fde/api.py` 调用）：
   - 当前发布：取 `portal_snapshots.current_snapshot_sha(data_dir, engagement_id)` + `published_snapshot(...)`（不得算 live；发布损坏按 `SnapshotError` 上抛，不静默）。
   - AC：以已发布版本 payload 的 acceptance 为准；按 `approvals.list_approvals(kind="ac")` 针对**当前发布 SHA** 的记录，取每个 AC 最后一条决定（按 `(created_at, approval_id)` 列表序），与现有 `http_api._ac_status` 语义一致：approved / rejected / pending；旧快照记录不计入当前状态（可统计 outdated）。
   - Go-Live：用 `approvals.go_live_status(data_dir, engagement_id=..., snapshot_sha256=current_sha, current_sha256=current_sha)`；当前发布 SHA 的 business→risk 双签 approved 才算 `go_live_state == "approved"`。没有发布时 `go_live_state="unpublished"`（TASK-071 已接受该安全状态）。
   - 返回 JSON 可序列化 dict，至少含：
     `{"published": bool, "snapshot_sha256": str, "ac_total": int, "ac_approved": int, "ac_rejected": int, "ac_pending": int, "ac_outdated": int, "ac_ready": bool, "go_live_state": str, "client_approved": bool, "ready": bool}`
     * `ac_ready` = published 且 `ac_total > 0` 且所有当前 AC 都是 approved（不能把 rejected/pending/outdated 算 ready）；
     * `client_approved` = `ac_ready` 且 `go_live_state == "approved"`；
     * `ready` = `client_approved`（本投影的唯一“可进运营”客户批准结论）。
   - **本模块只读**：绝不写任何文件，不修改 approvals、不发布、不改指针、不改 GoLivePacket。

### B. `v2/fde/api.py`：内部唯一事实消费

3. `list_engagements` / `engagement_detail` 每个对象新增 `"readiness": <client_readiness>`（列表和详情都加）。
4. `list_engagements` 的 `packet_status` 改为**派生有效状态**：无 packet → `"missing"`；`readiness.ready` 为真 → `"signed"`；否则若 raw packet 状态是 `"signed"` 但客户尚未双签完成 → 降级为 `"ready"`（手工签不冒充已签）；其余 raw 状态照旧（`draft`/`ready`）。不得让仅 `packet.status == "signed"` 的旧数据在列表/摘要显示已签。
5. `_next_action` 改为消费 `readiness`：
   - 仍依次：ARD 缺失 → `"补 ARD 与 AC"`；ARD 未 locked → `"锁定 AC/DoD"`；有有效证据覆盖不足 → `"补证据（covered/total AC）"`；`packet is None` → `"生成 GoLivePacket"`；
   - 之后：`not readiness["published"]` → `"发布客户版本"`；`not readiness["ac_ready"]` 或 `go_live_state != "approved"` → `"等待客户验收签字"`；`readiness["ready"]` → `"进入运营复查"`。
   - **禁止**再用 `packet.status == "signed"` 判定进入运营。手工把 packet 写 signed 但无 Portal 双签 → 不能是“进入运营复查”。反过来 packet 文件仍 `"ready"` 但当前发布上 AC 全批 + Go-Live 双签 approved → `readiness.ready` 真、next_action 为 `"进入运营复查"`，且 `GoLivePacket` 文件与发布快照 SHA 都未被改动（由测试守护）。
6. `engagement_detail` 保留内部 raw `packet`（FDE 自己的准备材料），但 signoff 判定不得由 raw packet 单独决定；ready 结果只在 `readiness`。

### C. `fde-ui`（内部 FDE Workspace）只消费 readiness，不再把存在/手工状态当权威

7. `types.ts` 增加 `Readiness` 类型，`EngagementSummary`/`EngagementDetail` 增加 `readiness: Readiness`。
8. `App.tsx`：
   - Overview 的 `SIGN-OFF` 与 Handover 的“客户 owner 签字”必须用 `detail.readiness.ready` / `go_live_state === "approved"`（或 client_approved）决定，不得再用 `detail.packet?.status === 'signed'` 或 `packet.signoffs.length` 当客户签认依据；
   - Evidence 页 GO-LIVE PACKET 区不得把 raw `packet.status`/`signoffs` 展示成客户已签；显示客户双签派生状态（`readiness.go_live_state` 或有效状态）并把手工 `signed` 当未双签/准备状态处理；
   - 修“存在即 PASS”：稳定阅 Gate strip 的 EVAL/SHADOW 不得因存在 `kind=="eval"/"shadow"` 证据就显示 `PASS`；改为 `"已关联"`/`"未验证"`（或等价的非通过措辞）。`HANDOVER` 中不把仅 packet 存在/未验证 evidence 当“实测通过”；可用“已关联”并保持未验证项不标 ok。
   - 其余视觉/页面结构不要重做；不引入依赖。
9. `fde-ui` 构建必须成功（`npm run build`，dist 忽略不提交）。

### D. 测试（`tests/unit/test_portal_readiness.py` 新建 + `tests/unit/test_fde_api.py` 扩展）

10. 内核 readiness：
    - 无发布 → published False、snapshot_sha256 ""、go_live_state "unpublished"、ac_total 0、ready False；
    - 发布后逐条 AC 批准：0/2 not ready → 1/2 not ready → 2/2 `ac_ready True` 但 Go-Live 未双签 `ready False`；business 单签后 pending_risk not ready；第二不同邮箱 risk 签后 `go_live_state=="approved"`、`ready True`；
    - 整个 AC/OTP/Go-Live 批准流程前后：当前发布 SHA 不变、已发布快照文件字节不变、指针文件字节不变（Portal 批准不自失效/不回写）；
    - 任一 AC rejected 或 Go-Live rejected → not ready；
    - 发布新版本 B 后旧版本上的全量批准不再计入 B：B 的 ac_ready False/ready False（旧记录 outdated）；旧快照上 ready 等投影若指定旧 SHA 不可冒充当前。
11. FDE API：
    - seed engagement + locked ARD + 有效证据 + packet 文件 `status="signed"`/signoffs（但无 Portal 批准）→ detail.readiness.ready False、next_action 不是“进入运营复查”（应为“发布客户版本”或“等待客户验收签字”，未发布时前者），list.packet_status != "signed"；
    - 发布当前版本并完成所有 AC 批准 + Go-Live 双签（用 approvals/otp 内核真实调用，OTP 绑定当前 SHA）但 raw packet 仍保持 `status="ready"` → detail.readiness.ready True、next_action == "进入运营复查"、list.packet_status == "signed"；raw packet 文件未被改、发布 SHA 未变；
    - 列表/详情的 readiness 字段存在且一致；原有 coverage 断言不放松。
12. 前端静态守护：`fde-ui/src/App.tsx` 不再以 `packet?.status === 'signed'`（或 `packet.status === 'signed'`）作为 sign-off 判定，不出现把 eval/shadow 证据存在直接显示 `PASS` 的旧三元式；`types.ts` 有 `Readiness`/`readiness`；`npm run build` 成功。

## 3. 验收判据（PowerShell 单条可复制；若本机权限闸拦 PowerShell 形式，可用等价 `.venv/Scripts/python.exe -m pytest ...` 并在回执说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | readiness + FDE API 测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_readiness.py tests/unit/test_fde_api.py -q -p no:cacheprovider` | 全绿 |
| 2 | Portal 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_releases.py tests/unit/test_portal_approvals.py tests/unit/test_portal_http.py -q -p no:cacheprovider` | 全绿 |
| 3 | FDE UI 构建 | `Set-Location 'G:\Agentwork_v2\fde-ui'; npm run build` | exit 0，dist 生成（不提交） |
| 4 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不改 Boundary 外业务文件；不 commit/push；不联网装包；不调其它 agent；不读/改/提交 `fde-portal/review-receipts/receipts.jsonl`；不改 settings。
- 不把 Portal 批准回写 GoLivePacket/signoffs、不改发布指针/快照；不新增第二套状态机或持久化新状态。
- 不放松既有测试；不改变 Portal HTTP 合同、candidate/只读规则、发布白名单（前几单成果保持）。
- 不动 `fde-portal`（客户门户）前端；touched `fde-ui` 仅限 types.ts/App.tsx。
- 不写 raw token/OTP/key 到代码、日志、测试失败输出或回执。OTP 测试用 monkeypatch 固定假码而不是真发信。

## 5. 回滚

回退 Boundary 源码到 `69916c8` 并删除新测试/回执；无数据迁移、无持久化变更。

## 6. 回执要求

写 `.handoff/outbox/RESULT-073.md`：探针/基线、改动文件+关键 diff（readiness 字段/唯一权威判定/`_next_action` 前后对照/fde-ui 旧误标点）、§3 三条命令真实完整输出、新测试与修复前会红理由（可做临时回退/单点变异，不留临时改动）、遗留项（如独立操作演练仍未验证等）、下次第一件事。禁止写 raw token/OTP/key。
