# TASK-055（V2；T19b）· Phase 2C：执行器注册表 + 快照/回滚

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-11 01:40 脑验收：1033+4skip；真机 401/400/快照/回滚；worker 选项收敛到 headless） |
| _Boundary:_ | 改：`v2\console\server.py`、`v2\console\index.html`、`v2\console\executors.py`；新增 `v2\console\registry.py`（或并入 executors）、测试 `tests\unit\test_console_registry.py`（新）、`test_console_server.py`；`.handoff\outbox\RESULT-055.md` |
| _Depends:_ | TASK-054（token/审计/审批）；设计见 `docs/console-ui-plan-v0.2-phase2.md` §五 |
| 依据 | 老大 2026-11-10 批准 Phase 2；2A/2B 已上线（V2 `3897557`） |

## 1. 目标（只做 2C，不做 2D 派活）

让老大在控制台**选择派活默认执行器**（Claude 手 profile / 飞书 worker profile / 会话模型展示），
写前快照、写后审计、可一键回滚；**不直接改 DSH / Claude 的原配置**（防"改坏了没人修"）。

## 2. 数据

`var\console\executors.json`（console 自己的注册表，**不是** DSH/Claude 配置）：

```json
{"default_hand_profile": "allow-14",
 "default_worker_profile": "headless",
 "default_session_model": "deepseek-flash",
 "updated_at": "2026-11-11T00:40:00+08:00"}
```

- 可选项来源（只读扫描）：
  - hand profiles：`G:\CodexData\claude-profiles\allow-*.json` 的文件名（去 `.json`）；
  - worker profiles：`~/.dsh/profiles/*/` 的目录名（排除 `node_modules`、`agentteam-web` 之类非 worker 目录？**排除规则写死并注释**：只保留含 `cordis.patch.yml` 或 `cordis.yml` 的目录）；
  - session model：**只展示**（来自 `/api/executors` 的 dsh-session.model），**不可在 2C 修改**（改会话模型属于 DSH 运行时，UI 置灰并说明）。
- 默认值：注册表不存在 ⇒ 不自动写文件，GET 返回 `"（未设置，用系统默认）"` 与可选项。

## 3. 接口（全部过 `X-Console-Token`，GET 除外）

| 方法 | 路径 | 行为 |
|---|---|---|
| GET | `/api/executors/settings` | 返回注册表 + 可选项列表 + 当前解析值 |
| POST | `/api/executors/settings` | body `{default_hand_profile?, default_worker_profile?}`；校验值在可选项里（否则 400）；**写前**把旧文件复制到 `var\console\snapshots\<ts>-executors.json`；写新文件；审计 start/end |
| GET | `/api/snapshots` | 列出快照（文件名/时间/大小），只读 |
| POST | `/api/rollback` | body `{snapshot: "<文件名>"}`；只允许 `var\console\snapshots` 内的文件名（防逃逸）；恢复后审计；返回恢复后的内容 |

- 审计：`action` 用 `executors.update` / `executors.rollback`；`before`/`after` 写注册表内容（**不含任何凭据**）。
- 所有写操作失败也要审计；无 token ⇒ 401 + denied（复用 2A 闸门）。

## 4. 前端（执行器页）

- 每张执行器卡旁边加"默认执行器"选择：
  - Claude 手：`<select>`（allow-* 列表）+「保存为默认」按钮；
  - 飞书 worker：`<select>`（headless 等）+「保存为默认」按钮；
  - DSH 会话模型：只读展示，旁注"由 DSH 运行时决定，控制台不改"；
- 保存前 `confirm()`（"把默认执行器从 X 改为 Y？会写快照"）；保存后刷新；
- 页面底部「快照与回滚」：快照列表 + 「回滚到此版本」按钮（二次确认）；
- 所有失败显示真实错误（含 400/401 code）。

## 5. 判据（贴真实输出）

1. `GET /api/executors/settings` 无注册表 ⇒ 返回当选值与可选项（不写文件）；有 ⇒ 返回注册表内容。
2. 无 token POST ⇒ 401 + 审计 denied；错值 POST（不在列表）⇒ 400，**不产生快照、不改文件**。
3. 正常 POST ⇒ 文件写入正确 + 快照存在（内容=旧值）+ 审计 started/ok 同一 audit_id。
4. 回滚 ⇒ 文件逐字节等于快照；审计有 rollback 记录；非法 snapshot 名（`../x`）⇒ 400。
5. 全量 `pytest tests -q` 全绿（基线 1000+4skip）；新增测试 ≥15 条。

## 6. 纪律
只做 2C；2D 的 `POST /api/dispatch` 继续 501；不改 DSH/Claude 原配置；不 commit/push/改 TASK 状态；回执贴 token 闸、快照、回滚的证据。
