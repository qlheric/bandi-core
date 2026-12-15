# FDE 交叉评审 — 双评审综合结论（2026-12-16）

## 状态与证据
- Codex：已完成（`gpt-6.1-sol`，官方线路，只读），报告 `docs/reports/fde-cross-review-codex-20261216.md`。
- Antigravity：已完成（`gemini-4-neon-high`，只读），报告 `docs/reports/fde-cross-review-antigravity-20261215.md`。
- 评审 brief：`docs/reports/fde-cross-review-brief-20261215.md`；实现基线 `8977ac4`，评审文档 HEAD `8838552`。
- 双方均未读取对方报告；Codex 未发现自己的 P0，Antigravity 列了 2 个 P0。以下按“已确认影响”合并，不按名称妥协。

## 综合判断
**可作内部演示，不可验收为客户交付闭环；当前 Portal 不应接入客户机密数据或对外暴露。**

两路共同指向：
1. **批准版本绑定在 HTTP 层失效（TOCTOU / 盲批）**：AC 和 Go-Live 路由在请求时重新 `seal_snapshot`，不读取客户回传的快照 SHA；客户看 A 后内容变 B，点批准会签在 B 上。Antigravity 定 P0，Codex 定 P1；已亲核源码，必须按阻断项修。
2. **同端口内部 GET 无鉴权**：`/api/fde/*`、`/api/runs`、`/api/artifacts/content`、`/fde/`、`/` 可被同源读到内部数据；默认绑回环不等于可安全反代。客户入口必须只暴露 `/portal/*` 与 `/api/portal/*`，或内部 GET 加认证。
3. **客户响应泄露未发布内容（Codex 新发现）**：快照直接取最新 ARD，不检查发布状态；draft、内部 assumption、packet signoff 备注可进入客户 payload。Evidence 默认 internal 的保护覆盖不到这些对象，违反 D-061；必须显式客户发布版本 + 字段白名单，默认排除 draft/内部扩展字段。
4. **v0.1 再次过重、存在假闭环**：Portal 16 条决策叠加后，核心索引顾问/L3 脱敏回放仍未推进；FDE 侧无签发邀请/评估 CR/切换可见性入口（Codex 确认 CR 评估路由缺失、紧急 Lead 首签 403），Portal 完成批准也不回写内部 `GoLivePacket`/stage；内部“已签”和客户双签各说各话。
5. **评审/实现职责分离未落成权限**：Codex 发现 reviewer 调用 `run_agent` 未传 readonly，评审角色可写工作区；candidate 的 Antigravity 已进自动回退链。必须显式只读、冻结 SHA、检查前后源码身份。
6. **OTP/审计/CSRF 仍有缺口**：OTP 未绑定快照、无申请频控、无盐哈希；未认证先读 32MB body；CSRF 仅 sessionStorage，新标签页写操作 403 且退出可能假成功；审计缺查看/下载/失败路径与 IP 脱敏；AC 幂等/改票在内部记录与最终状态可不一致；损坏快照会被重新封存覆盖。

## 两评审差异
- Antigravity 更严厉：HTTP 快照盲批、内部 GET 零鉴权列为 P0；还指出 OTP 未绑快照/无频控/无盐、32MB 未认证 body DoS、X-Forwarded-Proto 信任、OOXML/XLM/zip bomb 可加强。
- Codex 新增关键点：草稿/内部字段进入客户响应；CR 评估路由与紧急 Lead 首签不可达；证据“存在”被显示为 PASS；内部 packet 与 Portal 双签两套权威；reviewer 可写；AC 幂等/损坏快照/审计失败；25MiB 文件在 HTTP base64 实际被 413 拒绝。
- 两者都同意：**v0.1 先冻结 Portal 扩张，优先修阻断项与核心交付闭环**；OTP 在线双签、复杂 CR 档位、在线上传/扫描建议延期或先人工受控，具体取舍需老大拍板。

## 优先修复顺序（建议）
1. 修快照绑定：GET 返回 `snapshot_sha256`；POST 必须带同一 SHA；缺失/过期 409；OTP 绑定同一 SHA/步骤/邮箱；禁止自动代换。
2. 收敛客户暴露面：portal-only 监听/网关路径白名单；内部 GET 加认证；客户端发布版本字段白名单（排除 draft/内部字段）。
3. 修职责与状态权威：review readonly；candidate 不进自动链；Portal 双签事件成为内部 packet/readiness 的唯一来源，回写要避免让刚批准的快照自我失效。
4. 修 CSRF/OTP 频控/审计失败恢复/AC 幂等/上传边界；补能红的负例测试与真实浏览器 E2E。
5. 再做范围取舍：先跑通首个真实 L3 索引顾问闭环，再恢复被延期的 Portal 能力。

## 未验证
- Codex 未复跑需要落盘夹具的完整 pytest；Antigravity 亲跑 267 passed（`test_fde_* + test_portal_*`）；两者均未做真实浏览器点击 E2E、真实 SMTP 送达、真实扫描器、TLS/反代隔离与多进程并发。
- 本结论基于 2026-12-16 前仓库状态；修复后需重新验收。
