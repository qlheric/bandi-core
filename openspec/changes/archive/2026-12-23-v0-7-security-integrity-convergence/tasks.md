# Tasks: v0.7.0 安全加固、交付真实性修复与架构收敛

- [x] 1. 包 A：修复 P0-1（操作员提权与 scope 子集硬门）、P0-2（`_actor_context` fail-closed）、P0-3（清零 16 处 console-token 硬编码与身份覆盖）
- [x] 2. 包 A：修复 P1-1（Windows `C:foo` 盘符逃逸 + 保留名拒绝）、P1-2（SQL 护栏白名单 + dollar-quote 脱敏 + `SELECT INTO`/侧写函数阻断）、P1-3（SSO 强制 `iss`/`aud` + 默认映射去 `tenant_admin`）、P1-10（敏感路由角色收紧）及 P2 安全细节
- [x] 3. 包 B：修复 P0-4（移除 92% 写死晋级、强制评测产物 SHA-256 与独立复核）、P0-5（Evidence 全路径绑定 ARD 版本与 AC 指纹防跨版继承与可见性剥离）、P0-6（拆分 `client_approved`/`release_ready`/`operate_ready` 三段门禁）
- [x] 4. 包 B：修复 P1-4/P1-5（统一跨进程锁与 ID 校验消双写分裂并失败回滚）、P1-6（统一 `portal.lock → .fde.lock` 锁序消 ABBA 死锁 + Portal 快照恢复演练校验）、P1-7/P1-8/P1-9（记分卡去假分、Manifest 保多扩展、Canary 必填比例及灰度/L6 消费最新记录）
- [x] 5. 包 C：拆分 `v2/console/fde_routes.py` 巨型路由（2388→956 行 + 3 子模块）、升级 `v0.7` 元素级 JSON Schema、修 `pg_readonly_intake` 三表/自连接同名列与配额耗尽口径、收敛 `OverviewView` 信息密度与 `deploy/`
- [x] 6. 补齐全部 P0/P1 红队对抗与一致性回归测试、完成双跨族轻量复审（Codex 0.179.0 `gpt-6.3-astra` high + Claude Code `cc 10` Opus 5.5 high）并闭环全部复审发现的残余缺口、归档 OpenSpec 并封版 `v0.7.0`
