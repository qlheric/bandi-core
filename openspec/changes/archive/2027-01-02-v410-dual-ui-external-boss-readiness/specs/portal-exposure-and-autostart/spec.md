# Spec Delta

## ADDED Requirements

### Requirement: Actionable Public Exposure Dry-Run Checklist and Minimal HTTPS Snippets
`bandi up --portal-only --lan --dry-run` SHALL 输出逐项非回环安全前提自检清单（TLS 终止、`PORTAL_COOKIE_SECURE=1`、`PORTAL_ALLOWED_HOSTS`、`PORTAL_ALLOWED_ORIGINS`），并附带可直接复制的 `cloudflared` 隧道与 Nginx HTTPS 反向代理最小配置片段，同时明确声明物理关闭 `/fde/*` 与 `/api/fde/*`（404 隔离）以防外部老板越权访问内部工作台；缺失安全前提时 MUST 继续 fail-closed 返回退出码 2。

#### Scenario: Portal-only LAN dry-run outputs security self-check and copyable HTTPS snippets
- **WHEN** 操作员配置齐备安全前提并运行 `bandi up --portal-only --lan --dry-run --json`（或文本模式）
- **THEN** 命令 MUST 返回退出码 0 并在结果中包含 4 项安全自检通过状态、物理 `/fde/` 404 隔离声明以及可直接复制的 `cloudflared` 与 Nginx HTTPS 最小配置模板

#### Scenario: Portal-only LAN dry-run missing prerequisites still fails closed with actionable guide
- **WHEN** 操作员在缺少 TLS/Secure Cookie/Host/Origin 配置时运行 `bandi up --portal-only --lan --dry-run --json`
- **THEN** 命令 MUST 继续 fail-closed 返回退出码 2，并逐项列出缺失的安全前提与最小修复模板
