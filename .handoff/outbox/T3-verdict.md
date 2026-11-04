# T3 脑侧复核（T3a + T3b + T3c 收口）

| 项 | 值 |
|---|---|
| 复核人 | DSH（脑）· 全部亲跑 |
| 日期 | 2026-11-05 凌晨 |
| 结论 | **T3 完成**（三段；含我补的一处测试 flaky 修正） |

## 1. 三段交付与我的验证

| 段 | 提交 | 内容 | 我亲跑 |
|---|---|---|---|
| T3a | `da0b2bb` | 真 HTTP `M1Client` + `v2/chain.py` + 16 条集成（真起 M1 JVM）+ `dev_up.ps1` 真启动 | 134 passed；16 集成逐条 PASS；`dev_up -CheckOnly` ⇒ NOT READY/exit1；真启动 ⇒ `/healthz` 200；R1/R2/R6 grep 干净 |
| T3b | `670d759` | `v2/worker/headless.py`（真跑 `dsh headless --json`，R6 判成败） | 140 passed；真跑 `reason_kind=completed`/`text=OK`/`session_id` 有值；worker 内 `stderr`/`returncode` 零命中；无 key 泄漏 |
| T3c | 本批 | chain 接 worker（`worker=` 可选） | **146 passed**；端到端真跑 `run_5454ac98-…`/`created=True`/`success=True`/`reason_kind=completed`；事实日志 2 行；6 条新用例 PASS；`worker=None` 兼容性由既有断言锁住；chain 内 R6 零命中 |

## 2. 我做的两处修正（非手做，已记录）

1. **恢复被覆盖的 T1 回执**：手把 `RESULT-003.md`（T1 产物）覆盖成 T3a 回执。已从 git 恢复原文，T3a 回执改存 `RESULT-003a.md`。
2. **修一处真 flaky 测试**：`test_worker_headless.py::test_live_run_completes` 断言文本含大写 `OK`，模型偶尔回小写 `ok` ⇒ 全量跑会随机红（手已如实申报）。
   改为**大小写不敏感**（`"ok" in text.lower()`），并在 docstring 记明原因。这是测试健壮性修正、不涉及业务逻辑，脑侧直改 1 行。

## 3. 三个有价值的实测结论（写进交接件与代码注释）

1. **R6 不是教条**：`dsh` **每次成功**都会往 stderr 打一条插件版本告警 ⇒ 用 stderr 判失败会把每次成功都判成失败。worker 因此**连捕获都不捕获**，`returncode` 源码零出现。
2. **prompt 必须走 stdin**：argv 会被 `cmd /c` 把 `%PATH%` 展开（模型会复述整条 PATH）。
3. **`.cmd` 要 `cmd /c call`**：带空格路径直接 `cmd /c "<...>.cmd"` 会挂。

## 4. 端到端现状（诚实口径）

一条链已通：**dispatch → Event → 真 HTTP 起 M1 run → worker 真跑 → 结果落本地事实日志**。
**仍缺**：M1 侧的 run 完成/resume 端点（当前刻意不写回，docstring 已写明"不假装写回"）——属 T4（审批与决策）范围。

## 5. 下一单 T4 的拆分建议

- **T4a（M1）**：`POST /runs/{id}/resume`（审批结果入参）+ run 状态**唯一合法推进**（转移表来自契约 `x-status-transitions`），补测试。
- **T4b（V2）**：照 autoloop `ask`/`card` 做审批与决策（六类拦截 + 事项级双库 `context-decided`），把 worker 结果回写 M1。
