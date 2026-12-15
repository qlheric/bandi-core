# RESULT-073　对应 TASK-073（Portal 双签成为内部 Go-LiveReadiness 唯一权威）

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-16 |
| 结论 | 完成。§3 判据 1、2、3 全部通过。判据 4 的输出里除了 Boundary 文件和原有 receipts，**还多了一个未跟踪文件 `fde-ui/review-receipts/receipts.jsonl`**。这个文件不是我写的，详见 §6，**需要拍板**。我做了 9 处定点变异：8 处让测试变红；1 处是等价变异，没变红，原因见 §5 |

## 0. 探针 / 基线（开工第一件事）

```
$ git rev-parse --show-toplevel && .venv/Scripts/python.exe -V
G:/Agentwork_v2
Python 3.14.7

$ git status --porcelain -uall; git log --oneline -1
?? .handoff/inbox/TASK-073.md
?? fde-portal/review-receipts/receipts.jsonl
69916c8 docs(handoff): 验收 TASK-072
```
> 命令用的是 Git Bash 等价形式（cwd 已经是仓根），没用 PowerShell 的 `Set-Location`。`fde-portal/review-receipts/receipts.jsonl` **没读、没改**。

## 1. 改了哪些文件

| 文件 | 改了什么 |
|---|---|
| `v2/portal/readiness.py`（新增） | `client_readiness(data_dir, engagement_id) -> dict`：只读派生投影（契约 A） |
| `v2/fde/api.py` | 列表和详情都加了 `readiness`；新增 `_packet_status` 派生有效状态；`_next_action` 改为消费 readiness |
| `fde-ui/src/types.ts` | 新增 `GoLiveState`、`Readiness`；`EngagementSummary` 和 `EngagementDetail` 加了 `readiness: Readiness` |
| `fde-ui/src/App.tsx` | SIGN-OFF、客户 owner 签字、GO-LIVE PACKET 区改为只看 readiness；EVAL/SHADOW 不再显示 PASS；HANDOVER 里只有关联、没验证的项不再标 ok |
| `tests/unit/test_portal_readiness.py`（新增） | 7 个用例（契约 D.10） |
| `tests/unit/test_fde_api.py` | 原 2 个用例保留，第一个补了 readiness 断言；新增 3 个用例（契约 D.11 / D.12） |
| `.handoff/outbox/RESULT-073.md` | 本回执 |

**豁免申报**
- 跑 pytest 产生了 `__pycache__/` 和 `*.pyc`（已被 gitignore）。所有命令都带 `-p no:cacheprovider`。
- `npm run build` 产生了 `fde-ui/dist/**`。它被 `fde-ui/.gitignore:2:dist/` 忽略，不提交。
- 修改已有文件时，用 `.venv/Scripts/python.exe` 内联脚本或仓外临时脚本做逐处唯一命中的精确替换，每处都 `assert count==1`。所有文件原本都是 LF（`git ls-files --eol` 显示 i/lf w/lf），改完仍是 LF。
- 仓外临时脚本有两个：`C:/Users/38628/AppData/Local/Temp/t073_app.py`（替换 App.tsx）和 `.../t073_mut.py`（变异）。两个都已经用 Python `unlink` 删除，删除后检查输出为 `deleted, exists= False`。仓库内没有残留临时文件。
- **未申报来源的产物**：`fde-ui/review-receipts/receipts.jsonl`，见 §6。

## 2. 关键 diff

### 2.1 readiness 字段与唯一权威判定（`v2/portal/readiness.py`）
- 读取当前发布：调用 `snapshots.published_snapshot`。坏指针或坏快照时，`SnapshotError("corrupt")` 原样上抛。无发布时返回安全空态：`published=False, snapshot_sha256="", go_live_state="unpublished", ac_total=0, ready=False`。
- AC 列表只取**已发布 payload** 的 `acceptance`。审批记录用 `list_approvals(kind="ac")`。每个 AC 的状态按 `_ac_state` 判定，语义和 `http_api._ac_status` 一致：
  - 当前 SHA 上有记录 → 取最后一条决定（approved / rejected）
  - 只有旧 SHA 的记录 → `outdated`
  - 没有记录 → `pending`
- `ac_ready = ac_total > 0 and ac_approved == ac_total`（另外前提是已发布：未发布时直接走空态分支）。
- `go_live_state = go_live_status(snapshot_sha256=current, current_sha256=current)["state"]`。
- `client_approved = ac_ready and go_live_state == "approved"`，并且 `ready = client_approved`。
- 返回的键恰好是卡上要求的 11 个（测试 `set(r) == READINESS_KEYS`）。**全程只读**：测试对整个 data_dir 比对调用前后的字节。

### 2.2 `_next_action` 前后对照（`v2/fde/api.py`）
```diff
     if packet is None:
         return "生成 GoLivePacket"
-    if str(packet.get("status") or "") != "signed":
-        return "等待上线签字"
-    return "进入运营复查"
+    if not readiness.get("published"):
+        return "发布客户版本"
+    if not readiness.get("ac_ready") or readiness.get("go_live_state") != "approved":
+        return "等待客户验收签字"
+    if readiness.get("ready"):
+        return "进入运营复查"
+    return "等待客户验收签字"   # 兜底：理论不可达（ready ⇔ ac_ready ∧ approved）
```
`packet_status` 现在由 `_packet_status(packet, readiness)` 派生，规则如下：
- 没有 packet → `missing`
- `readiness.ready` 为真 → `signed`
- raw 状态是 `signed`，但客户没完成双签 → 降级为 `ready`
- 其余情况保留 raw 状态

详情里的 `packet` 仍原样返回 raw（FDE 准备材料），客户签认结论只看 `readiness`。

### 2.3 fde-ui 原来的误标点 → 修复
| 位置 | 原来 | 现在 |
|---|---|---|
| Overview Gate strip EVAL / SHADOW | 有 `kind=='eval'/'shadow'` 的证据就显示 `'PASS'` | `'已关联'` / `'未验证'` |
| Overview SIGN-OFF | `detail.packet?.status === 'signed'` | `detail.readiness.ready` |
| Overview HANDOVER「Runbook / 回滚」 | 有 runbook 证据就标 is-ok | 不标 ok，后缀写「（已关联，未验证）」 |
| Overview HANDOVER「客户 owner 签字」 | `packet?.status === 'signed'` | `readiness.ready`，后面附 go_live_state 的中文标签 |
| Evidence GO-LIVE PACKET 大字 | raw `packet.status`（手工 signed 也显示 SIGNED） | `effectivePacketStatus`（和后端同一口径，手工 signed 降级为 READY） |
| Evidence GO-LIVE PACKET 列表 | `Signoffs = packet.signoffs.length`、`Status = packet.status` | 改为客户 AC 批准 `x/y`、客户 Go-Live 双签（派生状态）、FDE 准备状态（draft/ready） |
| HANDOVER TRIAD「Runbook 实测」 | **只要 packet 存在**就标 is-ok | 不标 ok：有 runbook 证据显示「（已关联，未验证）」，否则显示「（未验证）」 |
| HANDOVER TRIAD「客户 owner 签字」 | `packet?.status === 'signed'` | `readiness.ready` |
| HANDOVER TRIAD「培训 / 独立操作」 | 有 training 证据就标 is-ok | 不标 ok，写「已关联，未验证」 |

页面结构和样式类都没动，也没引入新依赖。

## 3. §3 判据：命令与真实输出

> 本机权限闸会拦 PowerShell 形式，所以用等价的 Git Bash 形式。cwd 都是 `G:\Agentwork_v2`，判据 3 先 `cd fde-ui`。

**判据 1**（最终复跑，在变异全部恢复之后）
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_readiness.py tests/unit/test_fde_api.py -q -p no:cacheprovider
............                                                             [100%]
12 passed in 0.60s
```

**判据 2**
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_releases.py tests/unit/test_portal_approvals.py tests/unit/test_portal_http.py -q -p no:cacheprovider
........................................................................ [ 71%]
.............................                                            [100%]
101 passed in 27.60s
```

**判据 3**
```
$ cd fde-ui && npm run build

> bandi-fde-workspace@0.1.0 build
> tsc --noEmit && vite build

vite v7.3.8 building client environment for production...
transforming...
✓ 30 modules transformed.
rendering chunks...
computing gzip size...
dist/index.html                   0.47 kB │ gzip:  0.31 kB
dist/assets/index-DL61dtr4.css   22.17 kB │ gzip:  5.42 kB
dist/assets/index-ynGfcV8L.js   241.02 kB │ gzip: 75.33 kB
✓ built in 597ms
```
（exit 0。dist 被 `fde-ui/.gitignore:2:dist/` 忽略。）

**判据 4**
```
$ git status --porcelain -uall
 M fde-ui/src/App.tsx
 M fde-ui/src/types.ts
 M tests/unit/test_fde_api.py
 M v2/fde/api.py
?? .handoff/inbox/TASK-073.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_portal_readiness.py
?? v2/portal/readiness.py
```
（这次输出时本回执还没写，所以没有它。写完后会多一行 `?? .handoff/outbox/RESULT-073.md`。`fde-ui/review-receipts/receipts.jsonl` 见 §6。）

**补充回归**（卡上没要求，我自己加跑的）
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_only.py tests/unit/test_fde_models.py tests/unit/test_portal_static.py tests/unit/test_console_server.py -q -p no:cacheprovider
........................................................................ [ 34%]
........................................................................ [ 68%]
.................................................................        [100%]
209 passed in 118.91s (0:01:58)
```

## 4. 新测试覆盖

`tests/unit/test_portal_readiness.py`
- `test_unpublished_is_safe_empty_state`：未发布时的空态，且返回的键恰好 11 个。
- `test_progressive_flow_and_no_self_invalidation`：
  - AC 批准逐步推进 0/2 → 1/2 → 2/2，此时 `ac_ready=True`，但还没双签，所以 `ready=False`；
  - business 签完 → `pending_risk`；risk（不同邮箱）签完 → `approved`，`ready=True`；
  - 全流程前后，当前 SHA、快照文件字节、指针文件字节、packet 文件字节都没变。
- `test_ac_rejected_is_not_ready`：Go-Live 已双签，但有 1 个 AC 被拒，结果 not ready。
- `test_go_live_rejected_is_not_ready`：AC 全批，但 risk 拒绝，`go_live_state=rejected`，结果 not ready。
- `test_new_release_does_not_inherit_old_approvals`：在 A 上全部批准后，改 ARD 并发布 B：
  - B 上 `ac_outdated=2`、`ac_ready=False`、`go_live_state=pending_business`、`ready=False`；
  - 拿旧 SHA 调 `go_live_status` 只返回 `outdated`，`current=False`。
- `test_readiness_is_read_only`：调用 3 次，整个 data_dir 的字节完全不变。
- `test_corrupt_release_raises`：发布快照损坏时抛 `SnapshotError("corrupt")`，没有静默吞掉。

`tests/unit/test_fde_api.py`
- `test_list_and_detail_cover_acceptance`：原有 coverage 断言保留，另外加了 readiness 列表与详情一致、`packet_status=missing`、`next_action` 的断言。
- `test_manual_signed_packet_is_not_client_signed`：packet 是 signed 并带 signoffs，但没有任何 Portal 批准：
  - 未发布：`ready=False`、`next_action="发布客户版本"`、`packet_status="ready"`；
  - 已发布、未批准：`next_action="等待客户验收签字"`，且 `packet_status != "signed"`。
- `test_portal_dual_signoff_is_the_only_authority`：packet 文件保持 `ready`，在当前发布上走真实的 approve_ac 和 OTP 双签（OTP 用 monkeypatch 固定假码，绑定当前 SHA）：
  - 结果：`ready=True`、`next_action="进入运营复查"`、`packet_status="signed"`；
  - packet 文件字节和发布 SHA 都没变，coverage 仍是 1/1。
- `test_fde_ui_consumes_readiness_static_guard`：App.tsx 不再出现 `packet?.status === 'signed'`、`packet.status === 'signed'`、`signoffs.length`、`'PASS'`，并且出现了 `readiness.ready`；types.ts 里有 `interface Readiness` 和 `readiness: Readiness`。

## 5. 修复前为什么会红：定点变异实测

脚本每做一处变异，就跑对应测试，然后恢复原字节，并核对 sha256 一致。下面是完整输出：
```
== 变异[M1 api.py 回退到 69916c8] exit=1
    FAILED tests/unit/test_fde_api.py::test_list_and_detail_cover_acceptance - Ke...
    FAILED tests/unit/test_fde_api.py::test_manual_signed_packet_is_not_client_signed
    FAILED tests/unit/test_fde_api.py::test_portal_dual_signoff_is_the_only_authority
    3 failed, 2 passed in 0.14s
   已恢复，sha256 一致：7f388fb46e48
== 变异[M2 next_action 不看 readiness.ready] exit=0
    5 passed in 0.44s
   已恢复，sha256 一致：7f388fb46e48
== 变异[M3 next_action 用 raw packet.status] exit=1
    FAILED tests/unit/test_fde_api.py::test_portal_dual_signoff_is_the_only_authority
    1 failed, 4 passed in 0.53s
   已恢复，sha256 一致：7f388fb46e48
== 变异[M4 手工 signed 不降级] exit=1
    FAILED tests/unit/test_fde_api.py::test_manual_signed_packet_is_not_client_signed
    1 failed, 4 passed in 0.15s
   已恢复，sha256 一致：7f388fb46e48
== 变异[M5 ac_ready 部分批准即 ready] exit=1
    FAILED tests/unit/test_portal_readiness.py::test_progressive_flow_and_no_self_invalidation
    FAILED tests/unit/test_portal_readiness.py::test_ac_rejected_is_not_ready - a...
    2 failed, 5 passed in 0.45s
   已恢复，sha256 一致：d5e192147e4a
== 变异[M6 旧快照记录计入当前] exit=1
    FAILED tests/unit/test_portal_readiness.py::test_new_release_does_not_inherit_old_approvals
    1 failed, 6 passed in 0.48s
   已恢复，sha256 一致：d5e192147e4a
== 变异[M7 ready 不看 Go-Live] exit=1
    FAILED tests/unit/test_portal_readiness.py::test_progressive_flow_and_no_self_invalidation
    FAILED tests/unit/test_portal_readiness.py::test_go_live_rejected_is_not_ready
    2 failed, 5 passed in 0.42s
   已恢复，sha256 一致：d5e192147e4a
== 变异[M8 App.tsx 恢复 eval PASS] exit=1
    FAILED tests/unit/test_fde_api.py::test_fde_ui_consumes_readiness_static_guard
    1 failed, 4 passed in 0.16s
   已恢复，sha256 一致：009a271966da
== 变异[M9 App.tsx SIGN-OFF 回看 raw packet] exit=1
    FAILED tests/unit/test_fde_api.py::test_fde_ui_consumes_readiness_static_guard
    1 failed, 4 passed in 0.17s
   已恢复，sha256 一致：009a271966da
ALL RESTORED
```
- **M1** 直接回退到修复前的 api.py：3 个用例变红。这证明修复前就会红。
- **M2 没变红，属于等价变异**：前一个分支已经拦下了 `not ac_ready or go_live_state != "approved"`。而 `ready ⇔ ac_ready ∧ approved`，所以最后的 `if readiness["ready"]` 分支和兜底在行为上等价。真正的唯一权威由 **M3** 守护：把判定改回 raw `packet.status` 就会变红。

## 6. 需要拍板：`fde-ui/review-receipts/receipts.jsonl`

- 判据 4 里出现了未跟踪文件 `fde-ui/review-receipts/receipts.jsonl`（196 字节）。**我没写过它，也没读它的内容。**
- 时间线：
  - `fde-ui/dist/index.html` 的 mtime 是 03:46:43；
  - `fde-ui/review-receipts/` 目录是 03:46:44 创建的，文件 mtime 是 03:47:08；
  - 都在我执行 `cd fde-ui && npm run build` 之后。
- `fde-ui/package.json` 的 build 脚本只有 `tsc --noEmit && vite build`，里面没有写这个文件的逻辑。
- 推测：和原有的 `fde-portal/review-receipts/receipts.jsonl` 一样，是外部 review hook 按 Bash 的 cwd 写出来的。这只是推测，没有证据。
- 处理：我**没有删除也没有修改**它，等大脑决定是删除还是忽略。

## 7. 遗留项
1. **Portal 已发布 payload 仍可能带 `packet.status="signed"`**：`snapshots._packet_view` 会把 raw `signed` 原样投影给客户。这一层在本单禁区内（不动发布白名单），我没改。也就是说，内部已不再把手工 signed 当客户已签，但客户门户里的 packet 区仍可能看到 "signed" 字样。建议另开一单，统一成只发 ready 或派生状态。
2. **发布损坏时 FDE 列表会 500**：`client_readiness` 按契约原样上抛 `SnapshotError`（`PortalError`，不是 `ValueError`）。`v2/console/server.py` 的 `_serve_fde_engagements` 只捕获 `OSError/ValueError`，所以一个 engagement 的发布损坏会让整个列表请求失败（走通用 500）。server.py 不在 Boundary 内，我没改。是否要按 engagement 降级显示，需要拍板。
3. 「独立操作演练」「回滚演练」仍然没有数据源，一直是未验证态。eval/shadow 证据只能显示「已关联」，还没接入真实判定结果。
4. `fde-ui` 的 `ListView` 里 NEEDS HUMAN / 需处理的计数仍然靠 `next_action.includes('签')` 字符串匹配，新文案「等待客户验收签字」能命中，但这种写法比较脆弱。

## 8. 下次接着做什么
- 大脑先就 §6 的 `fde-ui/review-receipts/receipts.jsonl` 拍板，再按 `git diff --name-only` 验收越界。
- 然后建议按顺序处理：遗留 1（Portal packet 区去掉 raw signed）→ 遗留 2（FDE 列表对单个 engagement 的发布损坏做降级）。
