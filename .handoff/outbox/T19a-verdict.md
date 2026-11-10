# T19a 脑侧复核（控制台 Phase 2A+2B）

| 项 | 值 |
|---|---|
| 复核人 | DSH（脑）· 亲跑 |
| 日期 | 2026-11-11 00:30 |
| 结论 | **通过**；2A 安全底座 + 2B 控制台审批可用 |

## 我亲跑的证据
- 全量 `pytest tests -q` ⇒ **1000 passed + 4 skipped**（基线 927，净增 73）。
- 服务重启后真机：无 token 的 `POST /api/approvals/1/approve` ⇒ **401**，审计里立刻多一条
  `write.denied`（`audit_id=bd9dbb31…`，target=method/path，**不含 token**）；`GET /api/approvals` ⇒ 200。
- token 文件 `var\console\token` 存在（34 B），**内容未打印**；页面首次写操作才要求输入。
- UI（Playwright 截图，1440×1100，0 JS 报错）：副标题"写操作已加闸"；驾驶舱出现「待审批」区；
  m1_only 的卡显示"没有本地审批卡 —— 不能在这里拍板"（**不给按钮**，避免误点）；调度页 65 条只读。

## 对手报 3 条待拍的裁决
1. **控制台要不要跑 worker** ⇒ **要**，已补：`v2/console/worker.py`（与飞书同一个 `run_headless`，key 只进子进程 env）
   + `scripts/console.py` 注入；否则"通过"只推进 M1 状态、活没人干，比不批更糟。新增 4 条 worker 单测。
2. **m1_only 的卡能不能拍** ⇒ **不能**（M1 快照无 item_id，写不进双库）；UI 已禁用并说明，API 会 404。
3. **审计流水没轮转** ⇒ **已补**：`audit.append` 前按 8MB/7 天轮转（失败不拖垮写操作）。

## 仍未做（按计划留后面）
- 2C 执行器切换（注册表 + 快照 + 回滚）、2D 派活（异步 job）。
