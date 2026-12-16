# TASK-086　Console 收尾卫生与 Portal 运维 Runbook（logging / 断连噪音 / 操作说明）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：Console 卫生+读认证+portal-only 68 passed；真 Chrome E2E 1 passed，stderr 无断连堆栈） |
| **_Boundary:**（只许动） | `scripts/console.py`、`v2/console/server.py`、`tests/unit/test_console_hygiene.py`（新增）、`docs/fde-portal-runbook.md`（新增）、`.handoff/outbox/RESULT-086.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并在回执申报）；不得 commit/push、不得联网装包、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | 当前 HEAD `553c32b`（已推送）；TASK-083/084 已验收 |
| **_Commit:_**（对应提交） | 3aec7a1 |

## 1. 目标

清掉前置工程遗留的两个小毛病并固化运维步骤：
1. `scripts/console.py` 缺少 `import logging`（worker 创建失败分支会 NameError，原已有缺陷）→ 补上并有回归测试。
2. E2E/真实浏览器断开 keep-alive 时 `ThreadingHTTPServer` 往 stderr 打 `ConnectionResetError` 堆栈噪音 → 服务端静默处理客户端断连类异常，其它异常仍按原样报告。
3. 新增一份准确、可执行的 FDE/Portal 运维 Runbook（内部 Console token、portal-only 反代、FDE CLI、存量首次发布、测试/E2E 命令、已知未启用项），不写任何真实凭据/token。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `553c32b`；未跟踪 review-receipts 不读不改不提交。

## 2. 契约

只改 Boundary；不改 Portal/审批/数据库等业务逻辑。

### A. `scripts/console.py`

1. 增加标准库 `import logging`（按字母排序风格放现有 import 区域）。`main()` 默认模式建 approval worker 失败时记录 warning 不再 NameError；仍不因 worker 失败阻止控制台启动。

### B. `v2/console/server.py`

2. `ConsoleHTTPServer` 覆写 `handle_error(self, request, client_address)`：当当前异常（`sys.exc_info()[1]`）是 `ConnectionResetError` / `BrokenPipeError` / `ConnectionAbortedError`（Windows `WinError 10054/10053` 通常归入这些）时直接返回，不打印堆栈；其它异常/Error 仍调用 `super().handle_error(...)` 原样输出。不得吞掉业务异常（仅客户端连接断开类）。
3. 不改 `ConsoleApp`/handler 路由/认证/portal-only 行为。

### C. 新测试 `tests/unit/test_console_hygiene.py`

4. 测试 `scripts/console.py` 有 logging 可用且 worker 创建失败分支不会 NameError：可导入 `scripts.console`（或 importlib 加载）并静态断言 `import logging` + 在受控 fake 环境/直接调用相关分支验证 logging.warning 被调用（不真起服务器/不真联网）。至少一条测试能证明删除 import 后会红（例如清掉/检查 `cli.logging` 存在？注意不要只是查文本；可执行 worker 创建失败路径）。
5. 测试 `ConsoleHTTPServer.handle_error`：
   - 在 `try: raise ConnectionResetError(...) except ...: server.handle_error(None, ("127.0.0.1", 0))` 下 `stderr` 为空；
   - 对 `BrokenPipeError`/`ConnectionAbortedError` 同样静默；
   - 对其它异常（如 RuntimeError）确认仍委托 `super().handle_error`（可 monkeypatch base class 方法记录，或 redirect stderr 看到 traceback）。

### D. `docs/fde-portal-runbook.md`（新运维手册）

6. 面向操作员的简短、准确、可执行说明（中文，Markdown，不含臆造功能），至少覆盖：
   - **两种监听，绝不混用**：
     * 内部 Console：`python scripts/console.py --port 18086 --no-open`（默认 `require_read_auth=True`，内部 GET `/api/*` 与写接口均需 `X-Console-Token`；浏览器首次 401 提示输入；token 与 FDE 工作台共用 localStorage key `bandi.console.token`，**不写 URL/日志/回执**）。仅绑回环，不能给客户反代；SSE `/api/events` 不能带自定义头，启用读认证时实时推送退化为 15s 轮询（已知限制）。
     * 客户 Portal-only：`python scripts/console.py --portal-only --port 18087 --no-open`（只放行 `/portal/*` 与 `/api/portal/*`，内部路径/写即使带内部 token 也 404；独立 `portal.lock`；不启内部 worker/Orca watcher）。反代只允许把客户域名指向该监听，路径白名单只放行 `/portal/`、`/portal/*`、`/api/portal/*`；默认不回源内部 Console，不暴露内部 token；绑定仍限回环，外网 TLS 由反代终结（需设置 `PORTAL_COOKIE_SECURE=1` 或可信代理开关 `PORTAL_TRUST_PROXY=1`，并确认代理去掉不可信客户端伪造头）。
   - **构建**：`fde-portal` 与 `fde-ui` 分别 `npm run build`（输出 dist 忽略不提交）；Portal-only 启动前需构建 `fde-portal/dist`。
   - **FDE 操作（最小 CLI）**：`scripts/fde_portal_admin.py --data-dir <dir> [--json] ...` 常用命令示例：`release preview <eid>`、`release publish <eid>`、`invite issue <eid> --email ... --name ... --role client_reviewer|client_approver [--approval-role business|risk]`（raw token 只在输出 invite_url 一次，不落盘/不回执）、`invite list/revoke`、`evidence set-visibility <eid> <ev> --visibility client|internal`（不自动发布）、`cr list/assess/emergency-lead`、`status <eid>`。说明存量项目不自动迁移旧快照：先 preview 看白名单候选→显式 publish→旧批准自然 outdated→客户重批。
   - **验证命令**：单元全量 `.venv/Scripts/python.exe -m pytest tests/unit -q -p no:cacheprovider`；全仓 `tests/`；集成测试自动选 Java（`M1_JAVA` 可覆盖，M1 class 要求 Java21+）；真实 Chrome E2E `.venv/Scripts/python.exe -m pytest tests/e2e/test_portal_browser.py -q -p no:cacheprovider -s`（需 Chrome/Edge 与 Node，环境不满足会明确 skip）。
   - **当前已知未启用项**：SMTP 未配置时 Go-Live 批准提示“OTP 通道未配置”/503 且按钮禁用；上传未配置扫描器一律 `failed`（fail-closed，不可下载）；CR 标准预授权目录与紧急 24h 补复盘义务、生命周期统一/核心 L3 脱敏回放仍待后续；不要把这些描述成已完成。
   - **数据与备份**：数据目录默认 `<仓根>/var`；发布指针 `fde/engagements/<eid>/portal/current-release.json`、快照 `portal/snapshots/<sha>.json`、审批 `portal/approvals/`、审计 `portal/audit.jsonl` + `portal/audit-outbox/`；不要手工编辑审计/发布文件；备份时保留整个 data_dir（注意其中可能含客户数据，按数据分级保管）。
7. 示例不得含真实 token/OTP/key/客户数据；用 `<...>` 占位。不要更新 README（除非需要只改本新文档）。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新 Console 卫生测试 + 读认证/portal-only | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_console_hygiene.py tests/unit/test_console_read_auth.py tests/unit/test_portal_only.py -q -p no:cacheprovider` | 全绿 |
| 2 | 真浏览器 E2E（stderr 无断连堆栈） | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/e2e/test_portal_browser.py -q -p no:cacheprovider -s` | 1 passed，stderr 不再出现 `ConnectionResetError` traceback |
| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网装包；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不吞非连接类异常；不绕过服务认证/错误日志；不在 runbook 写真实 token 或宣称未完成能力已启用；不改旧测试断言。

## 5. 回滚

回退 Boundary 到 `553c32b` 并删除新测试/runbook/回执；无数据迁移。

## 6. 回执要求

写 `.handoff/outbox/RESULT-086.md`：探针/基线、改动文件+关键 diff、§3 命令真实完整输出（含 E2E stderr 对照）、新测试与修复前会红理由、遗留项、下次第一件事。禁止写 raw token/OTP/key。
