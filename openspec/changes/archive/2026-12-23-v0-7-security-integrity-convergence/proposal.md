# Change Proposal: v0.7.0 安全加固、交付真实性修复与架构收敛

## Why

经 `v0.6.0` 双路跨家族独立只读交叉审查（Claude Code `cc 10` Opus 5.5 high + Codex CLI `0.179.0` `gpt-6.3-astra` high）并逐条实证核验，确认存在 6 项 P0 阻断问题、10 项 P1 高优问题及巨型路由耦合与前端信息过载问题。本版本冻结新治理功能扩编，聚焦：
1. **包 A（安全与权限红线清零）**：修复操作员越权提权与 `engagement_scopes` 绕过、`_actor_context` fail-open 兜底、16 处 `"console-token"` 硬编码审计失真、Windows `C:foo` 盘符逃逸、只读 SQL 护栏绕过与 dollar-quote 漏脱敏、SSO 强制 `iss`/`aud` 及敏感接口角色收紧。
2. **包 B（交付真实性与数据一致性修复）**：清除前端硬编码 92% 晋级、要求真实评测工件 SHA-256 与独立复核；Evidence 绑定 ARD 版本与 AC 内容指纹防止跨版误覆盖；拆分 `client_approved` / `release_ready` / `operate_ready`；统一跨进程锁与 ID 正则消除业务 JSON 与事件账双写分裂；备份双锁并校验 Portal 发布快照；清除七维记分卡预填假分、修复 `SolutionManifest` 多扩展静默丢数据、修正 Canary 必填比例及灰度/L6 消费最新结论。
3. **包 C（架构瘦身、契约升级与首页减负）**：拆分 `v2/console/fde_routes.py` 巨型文件并抽象公共写路径框架、升级 JSON Schema 至 `v0.7` 补齐元素级约束、修复多表 JOIN 同名列与配额耗尽口径、收敛 `OverviewView` 为单任务焦点流。
