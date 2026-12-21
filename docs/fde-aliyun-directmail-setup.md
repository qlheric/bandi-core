# 阿里云邮件推送（DirectMail）SMTP 接入准备

更新：2026-12-21。本机 Portal 已接入真实 SMTP 适配器（TASK-109）与 ClamAV 上传扫描（TASK-110）；未配置时 `smtp_ready=false` 且 fail-closed。**真实阿里云账号、实名认证、付款/开通、域名验证与 SMTP 密码必须由账号持有人本人完成**，不得通过本仓库或聊天传递密码。

## 本机完成状态（2026-12-21）

- 阿里云账号已实名并开通 DirectMail（华东1），域名 `qinlihang.com` 已注册并实名正常。
- 发信域名 `mail.qinlihang.com` 验证通过；已配置 DKIM/SPF/DMARC/MX 四条 DNS 记录。
- 触发邮件发信地址：`no-reply@mail.qinlihang.com`，SMTP 密码已在本机随机生成并只保存在 gitignored 的 `var\secrets\aliyun-directmail.json`。
- 已用 Portal 的 `send_go_live_otp` 真实经 `smtpdm.aliyun.com:465` 发出测试邮件且账号持有人确认收到；临时隔离 Portal HTTP 的 `/api/portal/otp/go-live` 真实调用返回 200、`smtp_ready=true`、响应只含 `challenge_id`。
- 本机 18086 控制台/watchdog 已用本地 helper 重新启动，环境含 SMTP 与 ClamAV 配置；如机器重启/控制台停止，运行 `var\secrets\start_console_with_aliyun.ps1` 重新加载（或按上表手工设置 env），不要把密文复制进仓库或聊天。

## 注册与开通步骤

1. 打开 [阿里云邮件推送产品页](https://www.aliyun.com/product/directmail) 或 [DirectMail 控制台](https://dm.console.aliyun.com/)。
2. 使用本人/企业阿里云账号登录；没有账号则在登录页选择“前往注册”，按页面完成手机/验证码与实名认证（购买/开通邮件推送要求账号已完成实名认证）。
3. 开通邮件推送服务：可在产品页选择按量付费开通或购买资源包；发信程序部署在境内、收信人主要在境内时，区域建议选 **华东1（杭州）**。
4. **发信域名**：在控制台添加用于发信的子域名（例如 `mail.yourdomain.com`，不要与已有企业邮箱主域冲突），按控制台列出的记录到域名 DNS 服务商添加并等待验证（通常需配置域名所有权 TXT、SPF、DKIM、DMARC 等；以控制台实际给出的值为准，生效约 1–10 分钟）。
5. **发信地址**：创建发信地址（例如 `no-reply@mail.yourdomain.com`）；在“发信地址”页设置 **SMTP 密码**（这是单独的发信密码，不是阿里云登录密码）；若需要回信，再按页面验证回信地址。
6. 在发信地址页确认 SMTP 发信已开启；阿里云文档：[使用 SMTP 发送邮件](https://help.aliyun.com/zh/direct-mail/user-guide/send-emails-using-smtp)、[快速使用 API 和 SMTP 发信的流程](https://help.aliyun.com/zh/direct-mail/getting-started/simplified-procedure-of-sending-by-api-and-smtp)。

## 本机 Portal 环境变量（只在启动进程/本机密钥库设置，不提交）

华东1 区域按官方文档使用 SMTPS 465 端口；主机/端口如控制台显示不同，以控制台为准。

| 变量 | 值 |
|---|---|
| `PORTAL_SMTP_HOST` | `smtpdm.aliyun.com`（华东1；其它区域用控制台对应 SMTP 地址） |
| `PORTAL_SMTP_PORT` | `465` |
| `PORTAL_SMTP_SECURITY` | `ssl` |
| `PORTAL_SMTP_USERNAME` | 完整发信地址（必须与发件人一致） |
| `PORTAL_SMTP_PASSWORD` | 控制台设置的 SMTP 密码（本地密钥，不进仓库/聊天/日志） |
| `PORTAL_SMTP_FROM` | 同一完整发信地址 |
| `PORTAL_SMTP_REPLY_TO` | 可选，需先在控制台验证 |
| `PORTAL_SMTP_TIMEOUT_SECONDS` | 可省略，默认 10 |

设置后重新启动 Portal 进程，`/api/portal/engagement` 顶层 `smtp_ready` 应为 `true`；Go-Live OTP 申请才会实际通过 SMTP 发信。发送失败会返回 `503 smtp_send_failed`，并作废刚签发的 challenge（不会回传验证码）。旧 `PORTAL_SMTP_READY=1` 已废弃且不再生效。

## 真实外部 smoke 记录（2026-12-21 已完成）

- 已用本机环境变量（不写进仓库/聊天）配置上述变量，经 Portal 的 `send_go_live_otp` 真实发信到 `smtpdm.aliyun.com:465` 成功，账号持有人确认收到；
- 临时隔离 Portal HTTP 调用 `/api/portal/otp/go-live` 返回 200、`smtp_ready=true`、响应只含 `challenge_id`（不回传验证码）；真实验证码未贴入回执/日志/文档；
- 凭据只保存在本机 gitignored 密钥文件，不进仓库/聊天/日志；后续真实部署前需按安全操作要求重设/轮换该本地生成的 SMTP 密码；
- 日常回归仍使用本地假 SMTP（TASK-106/109 已覆盖），自动测试不连真实 SMTP。
