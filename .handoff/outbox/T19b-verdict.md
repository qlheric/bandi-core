# T19b 脑侧复核（Phase 2C：执行器注册表 + 快照/回滚）

| 项 | 值 |
|---|---|
| 复核人 | DSH（脑）· 亲跑 |
| 日期 | 2026-11-11 01:40 |
| 结论 | **通过**；2C 可用 |

## 我亲跑的证据（真 HTTP，重启后新代码）
- `GET /api/executors/settings` ⇒ `registry=null`（未设置，不写文件）+ 选项；
  修复后 `worker_profiles` 只剩 `["headless"]`（见下"拍板"）。
- 无 token `POST /api/executors/settings` ⇒ **401**；错值（`no-such`）⇒ **400**，未生成快照。
- 正常保存两次 ⇒ 均 **200**；`/api/snapshots` 出现 **1 份**快照（172 B，与旧值逐字节一致）。
- 注册表写入正确（`default_hand_profile=allow-14`、`default_worker_profile=headless`）。
- 非法回滚 `../x` ⇒ **400**。
- Playwright（1440×1200）执行器页：三张卡（DSH 会话 / Claude 手 / 飞书 worker）+ 两个下拉 + 保存 + 快照区；
  **页面 JS 报错 0**。
- 全量：见收尾提交时的 pytest 结果（手报 1033+4skip）。

## 对手报 3 条待拍的裁决
1. **`v2/console/__init__.py` 越界** ⇒ **接受**（只改 `__all__` 导出，不接模块导不出 registry/server 常量）。
2. **worker profile 排除名单** ⇒ **收紧**：在 `node_modules/desktop/agentteam-web` 之外再排
   `web` / `agentteam` / `holguardtest`（壳/实验 profile，不是派活执行器）；本机选项现在**只剩 `headless`**，
   测试同步改为断言 `web` 被排除。
3. **默认执行器只登记、不生效** ⇒ **接受**：执行器页抬头已写明"只写登记簿、不改 DSH/Claude 原配置"；
   真正影响派活是 2D 的事（dispatch 读注册表），到时候不再"只是登记"。
4. 手 profile 下拉是否带线路 host ⇒ **暂不做**（卡片里已显示 `allow-14.json (base_url 主机 llmapi.pro)`，够用）。
