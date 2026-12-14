# Client Review Portal — v0.1 决策记录

日期：2026-12-15  
状态：ACCEPTED（用户逐项确认；实现前口径）

## A. 入口、身份与会话

- **D-050 ACCEPTED**：客户门户采用一次性邀请链接；v0.1 不接自动发信 SMTP，FDE 生成链接后通过既有渠道发送。
- **D-051 ACCEPTED**：邀请令牌 24h 有效、一次性、服务端仅存哈希；兑换后使用 HttpOnly 会话 Cookie，URL 不保留令牌。
- **D-052 ACCEPTED**：一人一链，绑定姓名/邮箱/角色；角色只有 `Client Reviewer`（只评论）与 `Client Approver`（可批准）；禁止共享账号。FDE 可撤销/重发邀请。
- **D-053 ACCEPTED**：邀请使用 `secrets.token_urlsafe(32)` 或同等 >=256-bit 随机性；同一 Engagement + 邮箱的新邀请自动撤销旧未使用邀请；撤销邀请同时撤销其会话。
- **D-054 ACCEPTED**：会话绝对有效期 8 小时、空闲 30 分钟；Cookie `HttpOnly; Secure; SameSite=Lax`；写操作 CSRF 校验；到期由 FDE 重发邀请。
- **D-055 ACCEPTED**：Client Portal 使用独立前端构建与 `/portal/`、独立 `/api/portal/*`、独立会话 Cookie；v0.1 与 Bandi 共用同一进程/data_dir，但权限面隔离。客户 API 永不接受内部 `/api/*` 令牌。

## B. 批准、封存与职责分离

- **D-056 ACCEPTED**：客户门户可做 AC 验收、变更单批准、Go-Live 验收；定位为商业验收/运营批准，不冒充法律电子签名。
- **D-057 ACCEPTED**：批准绑定封存快照：ARD 版本 + AC/可见证据/GoLivePacket 的规范化 SHA-256 + 批准人/时间。内容修改生成新版本，旧批准自动 `OUTDATED`，必须重批；历史快照保留。
- **D-058 ACCEPTED**：Go-Live 必须两个不同 Client Approver，串行：`Business Approver` → `Risk/Compliance Approver`；两人批准同一快照；任一拒绝终止；版本变更两人重批。FDE 内部人员不算客户批准人。
- **D-059 ACCEPTED**：Go-Live 批准前邮箱 OTP：10 分钟有效、单次、最多 5 次失败；OTP 只存哈希。SMTP 未配置时禁止 Go-Live 批准并提示，fail-closed；AC/CR 不依赖 SMTP。
- **D-060 ACCEPTED**：v0.1 不支持代批；换人只能撤销旧邀请/角色并重发新邀请。已完成步骤保留（快照不变），未完成步骤由替任人接替；每票必须本人。

## C. 可见性、变更单与审计

- **D-061 ACCEPTED**：Evidence 默认 `visibility: internal`，FDE 显式设 `visibility: client` 后才可进门户；客户不看内部任务、模型/工具 trace、成本、内部聊天、未分享草稿或原始日志。
- **D-062 ACCEPTED**：客户门户四页：Overview、Requirements、Evidence、Requests & Approvals；不复制内部 Console chrome/导航。
- **D-063 ACCEPTED**：客户提交结构化 Change Request（改什么、为什么、期望时间、影响 AC/证据），初始 `requested`；FDE 评估影响后交 Client Approver；批准前不开工；客户不能批准自己的 CR。
- **D-064 ACCEPTED**：CR 按风险批准：标准变更（预授权目录）FDE 记录；普通 1 名 Client Approver；高风险/不可逆 2 名串行（Business → Risk/Compliance）；紧急 FDE Lead + 1 名 Client Approver 先放行，24h 内补复盘与完整证据。
- **D-065 ACCEPTED**：审计为 append-only 元数据轨迹：邀请发出/兑换/过期/撤销、会话、查看、评论、CR、批准/拒绝/上传/OTP 失败/导出；含 actor 邮箱/角色、时间、对象/版本哈希、结果、IP/UA（脱敏）；不录屏、不存完整会话内容。
- **D-066 ACCEPTED**：客户上传进入隔离区：白名单 PDF/PNG/JPG/DOCX/XLSX/CSV/TXT/PPTX，单文件 ≤25MB，拒绝宏/可执行/压缩包/SVG；服务端随机文件名、webroot 外存储；状态 `received → scanning → clean | rejected | failed`，未 clean 不可预览/下载；扫描器不可用 fail-closed。

## D. 暂缓（不属 v0.1）

- 委托审批、企业 SSO、短信/TOTP、法律电子签、自动邮件邀请、全量录屏。
- 完整管理台、多租户计费、客户自助账号管理。

## E. 调研依据

- OWASP Authentication / Session Timeout / File Upload Cheat Sheets
- NIST SP 800-63B-4（OTP/带外认证）、NIST SP 800-53 AC-5/AC-6、SP 800-172（双授权）
- 21 CFR Part 11 §11.10(e)、§11.30、§11.70、§11.100
- ITIL 4 Change Enablement（标准/普通/紧急变更）
- 独立 portal 前端/会话边界案例（ADR-0007、client/admin two auth instances、objectstack issue #1294）
