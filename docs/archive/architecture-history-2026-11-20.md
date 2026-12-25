# 班底架构演变与历史包袱审计（2026-11-20）

## 1. 历史事实

- 294 个提交，全部在 **2026-11-04 ~ 2026-11-18**；单作者 `qlheric`；**0 个 merge commit**；无 tag。
- 没有真实 PR 审查单位；实际审查单位是 **TASK 卡 + RESULT 回执 + L2/八步门**，共 37 个 TASK 提交。
- 历史是线性的：`master` 直接推进，Orca/job 分支都是任务工作树分支，验收后已合并。

按提交量看演变：

| 日期 | 提交 | 阶段 |
|---|---:|---|
| 11-04 ~ 11-05 | 37 | T0-T10：契约/翻译层/M1 真 HTTP/审批/治理/门禁 |
| 11-06 | 29 | T11：飞书长连接、接单卡、审批回调、启动常驻 |
| 11-07 ~ 11-09 | 45 | T12-T17：日报、控制台 MVP、运行账轮转 |
| 11-10 ~ 11-11 | 21 | T19-T20：控制台 Phase 1/2、执行器、队列/路由 |
| 11-12 ~ 11-14 | 64 | TASK-030~061：L2 门禁、任务账、硬化、长报告 |
| 11-15 ~ 11-17 | 94 | 前端首跑、飞书真机、长报告、Orca 接入 |
| 11-18 | 4 | P0/P1/P2 审计修复 |

结论：**这是一套 15 天内从契约骨架长到“飞书入口 + 控制台 + M1 + Orca”的纵向系统**，不是多团队长期演进的微服务；复杂度主要来自链路数量，不是历史跨度。

## 2. 哪些是有意设计（保留）

1. **vendor 五契约冻结**：`vendor/FREEZE.sha256` + 显式升级流程。防止契约漂移，保留。
2. **M1 是 run 状态唯一真源**：V2/控制台只做翻译、门禁、审计，不私藏第二个 run 状态机。R1 红线，保留。
3. **事件账 append-only + 幂等键**：任务账/事实日志/审计链的选择，不是 ORM 偷懒；删除会破坏可回放性。
4. **R6 只认 `turn_end.reason.kind`**：DSH headless 的判据；本地 CLI Agent 明确标“未覆盖”，不再假装绿。
5. **四权分离 / 终态锁**：verified→signed、done 后拒写 result/artifact；这是审计要求，不是过度设计。
6. **审批卡 `value` 用 dict**：飞书新版回调的真实契约，不能改回 JSON 字符串。
7. **Startup VBS + watchdog**：免管理员常驻；是有意选择，不是重复进程。
8. **Orca chat-only / 拒绝 terminal bypass**：安全边界，保留。
9. **控制台从只读驾驶舱变成受控写入口**（Phase 2）：这是产品方向，不是临时 UI。

## 3. 历史包袱与处置

### 已安全移除

- **`v2/store/`（含 `db.py`）**：T1 时代的 SQLite 投影骨架；全仓零调用、无测试引用；`initialize()` 只建 `schema_version`。T1 实际走事实日志/M1，已不存在需要它的路径。**删除**。
- **7 个干净且已合并的 worktree**：3 个 Orca smoke workspace + 4 个旧 job workspace，全部 clean，共约 40 MB。`git worktree remove --force` 后**删除 10 条旧分支**（Orca task 分支 + `task/job_*`）。
- **生成的 `var/console-inline-check.js`**：临时语法检查产物，不再需要。
- **`console/tauri/src-tauri/target/`**（2026-11-28）：Tauri 构建产物，已被 `console/tauri/.gitignore` 忽略、无进程占用，约 1.35 GB；只删 `target/`，`console/tauri` 源码与 `tauri.conf.json` 保留。

### 保留（不是历史包袱）

- `console/tauri/`：Tauri 壳仍是产品打包路径之一，未证明被替代；**删它需要产品拍板**。
- `v2/console/agenthub.py` / `orchestrator*.py`：仍被 server 路由与测试引用；M2 编排是现役能力，不是死代码。
- `scripts/orca_bridge.py` / `scripts/orca_watch.py`：CLI 兼容入口；现役命令仍指向它们。
- `vendor/`：冻结契约，删了等于拆掉可回放/可核验的基线。
- `doc/code-review-8877d9c-task-061.md`：TASK-061 的证据件；质量门误把它当 runbook，已用显式路径修正，不删证据。

### 需要产品拍板，不能当技术债直接删

- `console/tauri` 是否继续维护；
- `agenthub`/orchestrator 的 M2 编排是否保留；
- 历史 `docs/reports/*` 是否归档（当前是审计证据，不建议删）。

## 4. 二阶 / 三阶影响

- **无 PR/merge 历史**：审查依赖 TASK 卡与门禁；好处是快，代价是没有独立 diff 审阅面。后续若多人协作，必须补 PR 或至少独立 reviewer，否则历史无法回答“为什么改这一行”。
- **单文件控制台**：`index.html` 被改 58 次，是前端复杂度热点；继续堆功能会让状态、模板、事件处理相互污染。应拆成模板/样式/状态三块，而不是继续加 inline。
- **三套派单器**（飞书 M1 / console jobs / Orca）让同一语义修三遍；本次去重/超时/审批门已经出现重复修复。应共享“重试/超时/证据/终态”策略对象，而不是继续复制。
- **质量门误扫 `var/`**：会持续制造假红；假红多了就会真红也被忽略。已写 `docs/quality-gates.md` 固定扫描根。
- **`dep_vuln_scan` 不识别 `uv.lock`**：供应链门是“未覆盖”，不是“零漏洞”；这条不能靠绿门掩盖。

## 5. 本轮清理后的状态

- 全量 `pytest tests -q -ra`：**1419 passed / 4 skipped**。
- `verify.py`：制度 **5/5**、运行 **4/4**。
- 工作树只剩 `G:/Agentwork_v2`；本地只剩 `master`；远端只有 `origin/master`。
- 控制台已用 **VBS/wscript 分离式入口**拉起；手工 `Start-Process cmd` 会随工具会话回收，不能再作为常驻方式。
