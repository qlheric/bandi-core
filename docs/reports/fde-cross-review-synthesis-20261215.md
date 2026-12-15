# FDE 交叉评审 — 结果合成（2026-12-15）

> **已被 `docs/reports/fde-cross-review-synthesis-20261216.md` 取代**：Codex 评审已于 2026-12-16 补跑完成；本文件仅保留当时 Antigravity 单评审的历史记录。

## 状态
- **Antigravity：已完成**，完整原始报告见 `docs/reports/fde-cross-review-antigravity-20261215.md`。只读评审；亲跑 `test_fde_* + test_portal_*` = 267 passed。
- **Codex：未完成**。官方订阅在评审中途触发 usage limit（`try again at 6:09 AM`），无最终报告；不得把它的工具输出当评审结论。
- 评审 brief：`docs/reports/fde-cross-review-brief-20261215.md`；基线 `8977ac4`。

## 高信号结论
Antigravity 结论：FDE 方向/安全意识扎实，但 v0.1 被 Portal 16 条决策重新拉重，且出现“假闭环”；**当前 Portal 不可直接对外暴露**。

### 大脑已亲核的关键代码问题
1. **P0：HTTP 批准绕过快照绑定（TOCTOU 盲批）** — `v2/portal/http_api.py:650-659, 678-688` 在请求时现场 `seal_snapshot`，客户端没有回传已审阅快照哈希；快照在客户审阅期间变化时，会把批准签在未审阅的新版本上；`SnapshotStale` 在 HTTP 路径不可触发。
2. **P0：同端口内部只读 API 零鉴权** — `v2/console/server.py:1490-1534` 的 `/api/fde/*`、`/api/runs`、`/api/artifacts/content`、`/fde/`、`/` 无鉴权；一旦反代 Portal 端口，客户可读内部数据/其他 Engagement。必须 portal-only 监听或给内部读接口加认证。
3. **P1：内容修改后 Go-Live 视图永不 `outdated`** — `http_api.py:356-360` 把 current_sha 同时当 snapshot_sha 和 current_sha；旧批准丢失后不显示过期提示。
4. **P1：未认证读取 32MB 上传请求体** — `http_api.py:550-558` 先 `_read_json_body` 再 `_authenticate`/CSRF；未认证并发大包可耗尽内存。

### 其余问题（待新会话修复/拍板）
- OTP 未绑定 snapshot 指纹、无申请频控、无盐 SHA-256 6 位数字；
- 无条件信任 `X-Forwarded-Proto`；`Secure` Cookie 依赖配置；
- 审计缺查看/下载/失败路径与 IP 脱敏/UA/角色；
- CR：标准变更无预授权目录校验、未校验 engagement 存在、客户视图泄露内部邮箱；
- 上传：OOXML 宏/XLM/ActiveX/zip bomb 检查可加强；
- 前端 CR 按钮未按步骤禁用；CSRF 仅 sessionStorage，新标签页写操作 403；
- 设计层：数据分级闸可被 body 降级/Orca 旁路；FDE 工作台与 Portal 无审批回写/无 FDE 签发 UI/CLI；D-050/D-059 形成 Go-Live 自锁；生命周期/变更分类/模型路由口径漂移；
- 范围问题：Antigravity 建议 v0.1 冻结 Portal 扩张，优先修 P0/P1 + 核心索引顾问 L3 闭环；OTP 通道、ITIL 四档 CR、上传扫描三选延期（需老大拍板）。

## 建议
1. 新会话先修 P0-1/P0-2；再修 P1-1..P1-5；每项补能红的阴性测试。
2. Codex 评审待额度恢复（6:09 AM）或换可用通路后补跑；当前只有单评审员，不算完成双独立评审。
3. 不把“Antigravity 已完成”说成“Codex + Antigravity 双评审完成”。

## 关键核实说明
- 本合成中 P0-1/P0-2/P1-1/P1-3 由大脑读源码亲自核对；其余为 Antigravity 报告原文，修复前需逐条复验。
- Codex 原始输出仅用于排障，不是评审报告。
