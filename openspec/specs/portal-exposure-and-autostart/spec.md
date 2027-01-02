# portal-exposure-and-autostart Specification

## Purpose

定义独立于容器全局开关的 `--portal-only` 非回环安全暴露门禁、基于受信代理网段的防欺骗客户端真实 IP 限流、无管理员权限跨平台用户级自启看门狗，以及 `preflight.py` 暴露与切服前置预检扩展契约。

## Requirements

### Requirement: Dedicated Non-Loopback Portal Exposure Guard Separate From Container Bind
系统 SHALL 为 `--portal-only` 客户门户监听提供独立的非回环暴露开关（`PORTAL_ALLOW_NON_LOOPBACK=1` / `--allow-portal-non-loopback`），严禁复用或放宽内部工作台的回环绑定纪律；启用非回环门户暴露时，系统 MUST 前置强制校验四项安全前提（原生 TLS 证书或受信反代 HTTPS 基址 + 非空 `PORTAL_TRUSTED_PROXIES`、`PORTAL_COOKIE_SECURE=1`、`PORTAL_ALLOWED_HOSTS`、`PORTAL_ALLOWED_ORIGINS`），缺任一项 MUST fail-closed 拒绝启动并返回非零退出码。

#### Scenario: Internal console ignores portal non-loopback switch
- **WHEN** 操作员仅设置 `PORTAL_ALLOW_NON_LOOPBACK=1`（未设 `BANDI_ALLOW_CONTAINER_BIND=1`）并试图以 `--host 0.0.0.0` 启动非 `--portal-only` 内部工作台
- **THEN** 启动入口 MUST 拒绝绑定非回环地址并返回退出码 1

#### Scenario: Non-loopback portal without TLS or secure cookie or host allowlist fails closed
- **WHEN** 操作员以 `--portal-only --host 0.0.0.0` 且 `PORTAL_ALLOW_NON_LOOPBACK=1` 启动门户，但缺少原生 TLS 证书/受信 HTTPS 反代配置、未设 `PORTAL_COOKIE_SECURE=1` 或缺少 `PORTAL_ALLOWED_HOSTS`
- **THEN** 暴露守卫 MUST 拒绝启动并逐条返回缺失的安全前提与修复指引

#### Scenario: Runtime portal guard enforces Host and Origin allowlists
- **WHEN** 启用了门户主机/来源白名单的 `--portal-only` 服务收到伪造 `Host` 头请求或携带未授权跨站 `Origin` 头的写请求（`POST`/`PUT`/`PATCH`/`DELETE`）
- **THEN** 服务 MUST 分别以 `421`（`invalid_host`）与 `403`（`forbidden_origin`）直接拒绝，且白名单内的合法请求正常放行

### Requirement: Trusted-Proxy Real Client IP Rate Limiting
门户客户端 IP 解析（`client_ip`）与邀请兑换限流 SHALL 仅在显式开启 `PORTAL_TRUST_PROXY=1` 且直连 socket 对端地址命中 `PORTAL_TRUSTED_PROXIES` 白名单网段（IP/CIDR）时，从右向左剥离受信代理跳并提取真实客户端 IP；未开启或直连对端不在受信网段时 MUST 完全忽略 `X-Forwarded-For` 防止客户端伪造请求头绕过限流。

#### Scenario: Untrusted direct peer spoofing X-Forwarded-For cannot bypass rate limit
- **WHEN** 未开启 `PORTAL_TRUST_PROXY=1` 或直连 socket IP 不在 `PORTAL_TRUSTED_PROXIES` 中，请求伪造 `X-Forwarded-For: 203.0.113.99`
- **THEN** `client_ip` MUST 忽略 `X-Forwarded-For` 并返回直连 socket IP

#### Scenario: Trusted reverse proxy extracts rightmost untrusted client IP
- **WHEN** `PORTAL_TRUST_PROXY=1` 且 `PORTAL_TRUSTED_PROXIES=127.0.0.1/32,10.0.0.0/8`，来自 `127.0.0.1` 的请求携带 `X-Forwarded-For: 198.51.100.7, 10.1.2.3`
- **THEN** `client_ip` MUST 剥离受信代理 `10.1.2.3` 并返回真实客户端地址 `198.51.100.7` 用于限流记账

### Requirement: Admin-Free Pure Python Cross-Platform User Autostart Watchdog
顶层 CLI `bandi autostart` SHALL 提供纯 Python 标准库、全程无需管理员/root 权限的用户级开机自启与看门狗管理（支持 `install` / `status` / `uninstall` / `dry-run` 及 `--role console|portal` 隔离）：Windows 写入用户级 Startup 目录的纯 ASCII `.vbs` 触发独立脱离进程组的 Python 看门狗（避免被 Agent Shell Job Object 杀掉），Linux 写入 `~/.config/systemd/user/` unit，macOS 写入 `~/Library/LaunchAgents/` plist；`uninstall` MUST 仅移除自启入口而不删除用户数据与日志，且全过程绝不落盘明文密钥。

#### Scenario: Windows autostart installs pure-ASCII launcher and detached watchdog without admin privileges
- **WHEN** 在模拟 Windows 目标模式下执行 `bandi autostart install --role portal --startup-dir <dir> --data-dir <data>`
- **THEN** 系统 MUST 生成纯 ASCII 的 `.vbs` 启动器与具备崩溃退避重启及日志轮转能力的 Python 看门狗脚本，零非 ASCII 字符且零明文密钥；重复执行 `install` 保持幂等

#### Scenario: Uninstall removes startup entry while preserving data and logs
- **WHEN** 对已安装的用户级自启执行 `bandi autostart uninstall --role portal --startup-dir <dir> --data-dir <data>`
- **THEN** 系统 MUST 仅删除启动入口文件，`status` 报告未安装，同时完整保留数据目录、日志与既有看门狗数据

### Requirement: Extended Preflight Security Checks for Exposure and Pre-Cutover
既有 `v2/fde/preflight.py` SHALL 增量扩展两项只读确定性预检：`portal_exposure_security`（仅当检测到非回环门户暴露或公网 `PORTAL_PUBLIC_BASE_URL` 时核查 TLS、Secure Cookie、Host 与反代网段基线，默认本地回环不误报）与 `pre_cutover_checklist`（指定 `engagement_id` 且在授权范围内时核查该项目的 Pre-Cutover 必答门禁卡完整度），严格保持既有只读、零密钥泄露与 `allowed_engagements` 权限隔离契约。

#### Scenario: Misconfigured public portal exposure fails preflight
- **WHEN** 环境中设置了 `PORTAL_ALLOW_NON_LOOPBACK=1` 但未配齐 TLS 或 `PORTAL_COOKIE_SECURE=1` 并运行 `run_preflight`
- **THEN** `portal_exposure_security` 检查项 MUST 判定为 `fail` 且整份预检 `ready=false`

#### Scenario: Loopback default keeps existing preflight green while engagement pre-cutover checks honor scope
- **WHEN** 未开启公网暴露的常规本地环境下运行 `run_preflight`（或对已配齐必答门禁卡的授权项目运行 `run_preflight(..., engagement_id=eid)`）
- **THEN** `portal_exposure_security` MUST 返回 `pass`，且越权 `engagement_id` 在 `pre_cutover_checklist` 检查中 MUST 被 `allowed_engagements` 拦截不泄露项目信息

### Requirement: Actionable Public Exposure Dry-Run Checklist and Minimal HTTPS Snippets
`bandi up --portal-only --lan --dry-run` SHALL 输出逐项非回环安全前提自检清单（TLS 终止、`PORTAL_COOKIE_SECURE=1`、`PORTAL_ALLOWED_HOSTS`、`PORTAL_ALLOWED_ORIGINS`），并附带可直接复制的 `cloudflared` 隧道与 Nginx HTTPS 反向代理最小配置片段，同时明确声明物理关闭 `/fde/*` 与 `/api/fde/*`（404 隔离）以防外部老板越权访问内部工作台；缺失安全前提时 MUST 继续 fail-closed 返回退出码 2。

#### Scenario: Portal-only LAN dry-run outputs security self-check and copyable HTTPS snippets
- **WHEN** 操作员配置齐备安全前提并运行 `bandi up --portal-only --lan --dry-run --json`（或文本模式）
- **THEN** 命令 MUST 返回退出码 0 并在结果中包含 4 项安全自检通过状态、物理 `/fde/` 404 隔离声明以及可直接复制的 `cloudflared` 与 Nginx HTTPS 最小配置模板

#### Scenario: Portal-only LAN dry-run missing prerequisites still fails closed with actionable guide
- **WHEN** 操作员在缺少 TLS/Secure Cookie/Host/Origin 配置时运行 `bandi up --portal-only --lan --dry-run --json`
- **THEN** 命令 MUST 继续 fail-closed 返回退出码 2，并逐项列出缺失的安全前提与最小修复模板
