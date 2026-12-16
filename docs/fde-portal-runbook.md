# FDE / Client Portal 运维 Runbook

面向操作员的简短操作手册：两种监听、构建、FDE 最小 CLI、存量首次发布、验证命令、已知未启用项与数据备份。
命令均在仓库根 `G:\Agentwork_v2` 下执行。文中 `<...>` 均为占位符，**不要**把真实 token / OTP / key / 客户数据写进文档、日志、回执或 URL。

---

## 1. 两种监听，绝不混用

| 用途 | 启动命令 | 默认端口 | 暴露面 |
|---|---|---|---|
| 内部 Console | `python scripts/console.py --port 18086 --no-open` | 18086 | 内部 `/api/*` 与全部控制台页面 |
| 客户 Portal-only | `python scripts/console.py --portal-only --port 18087 --no-open` | 18087 | 仅 `/portal/*` 与 `/api/portal/*` |

两个监听都**只绑回环 `127.0.0.1`**（`--host` 只接受 `127.0.0.1` / `localhost` / `::1`；18080 / 18085 是 M1 端口，禁止占用）。
同一 `data_dir` 下二者可共存：内部 Console 用 `var/console/console.lock`，portal-only 用独立的 `var/console/portal.lock`。

### 1.1 内部 Console（内部人员用，不能给客户反代）

- 默认 `require_read_auth=True`：内部 GET `/api/*` 与所有写接口都要求请求头 `X-Console-Token`；浏览器首次 401 会弹窗提示输入 token。
- token 与 FDE 工作台共用浏览器 `localStorage` key `bandi.console.token`；**不要写进 URL、日志或回执**。
- **已知限制**：SSE `/api/events` 是浏览器 `EventSource`，不能带自定义请求头。启用内部读认证后 `/api/events` 会 401，实时推送退化为前端 15 秒轮询。这是已知行为，不是故障。
- 只能绑定回环，**绝不能**把客户域名反代到本监听。

### 1.2 客户 Portal-only（客户反向代理唯一应指向的监听）

- 只放行 `/portal/*`（静态页）与 `/api/portal/*`（门户 API）；其余路径（含内部 GET 与写接口）一律 404，**即使请求带着正确的内部 `X-Console-Token`**。
- 不启动内部审批 worker，也不启动 Orca watcher。
- 反向代理规则：
  - 客户域名只允许指向 portal-only 监听（18087）；
  - 路径白名单只放行 `/portal/`、`/portal/*`、`/api/portal/*`；
  - 默认**不回源**内部 Console（18086），不暴露、不转发内部 token；
  - 绑定仍限回环；外网 TLS 由反向代理终结。
- 反代在 TLS 终结时需设置环境变量：
  - `PORTAL_COOKIE_SECURE=1`：强制会话 Cookie 带 `Secure`；
  - 或 `PORTAL_TRUST_PROXY=1`：允许信任 `X-Forwarded-Proto: https` 判断 HTTPS。
  - 启用可信代理开关前，必须确认反向代理会**去掉客户端伪造的 `X-Forwarded-Proto`**（否则可被伪造）。

---

## 2. 构建

前端构建产物不入库（`fde-portal/dist`、`fde-ui/dist` 已被各自的 `.gitignore` 忽略）：

```powershell
cd G:\Agentwork_v2\fde-portal
npm run build
```

```powershell
cd G:\Agentwork_v2\fde-ui
npm run build
```

- `fde-portal/dist` 由 Portal 静态路由提供（`/portal/`）；**启动 portal-only 监听前必须先构建 `fde-portal/dist`**。
- `fde-ui/dist` 由内部 Console 的 `/fde/` 提供，修改 FDE 工作台后重新构建。

---

## 3. FDE 操作（最小 CLI）

入口：`python scripts/fde_portal_admin.py [--data-dir <dir>] [--json] <命令>`。
默认 `data_dir` 为 `<仓库根>/var`（与 Console 一致）。以下命令均可直接复制，尖括号内替换为真实值：

```powershell
# 发布：先只读预览白名单候选，再显式发布
python scripts/fde_portal_admin.py --data-dir <数据目录> release preview <engagement_id>
python scripts/fde_portal_admin.py --data-dir <数据目录> release publish <engagement_id> --published-by <操作员邮箱>

# 邀请：签发 / 列表 / 撤销（raw token 只在 invite_url 中输出一次，不落盘、不进回执）
python scripts/fde_portal_admin.py --data-dir <数据目录> invite issue <engagement_id> --email <客户邮箱> --name <客户姓名> --role client_reviewer
python scripts/fde_portal_admin.py --data-dir <数据目录> invite issue <engagement_id> --email <客户邮箱> --name <客户姓名> --role client_approver --approval-role business
python scripts/fde_portal_admin.py --data-dir <数据目录> invite list <engagement_id>
python scripts/fde_portal_admin.py --data-dir <数据目录> invite revoke <invite_id> --reason <原因>

# 证据可见性：client | internal（只改候选，不自动发布）
python scripts/fde_portal_admin.py --data-dir <数据目录> evidence set-visibility <engagement_id> <evidence_id> --visibility client

# Change Request：列表 / FDE 评估 / 紧急 CR 的 FDE Lead 首签
python scripts/fde_portal_admin.py --data-dir <数据目录> cr list <engagement_id>
python scripts/fde_portal_admin.py --data-dir <数据目录> cr assess <engagement_id> <cr_id> --risk-tier high --impact-analysis "<影响分析>"
python scripts/fde_portal_admin.py --data-dir <数据目录> cr emergency-lead <engagement_id> <cr_id> --decision approved --comment "<备注>"

# 状态：已发布 sha 与 readiness
python scripts/fde_portal_admin.py --data-dir <数据目录> status <engagement_id>
```

要点：
- `invite issue` 的 raw token **只出现在本次输出的 `invite_url` 中**，请直接发给客户，不要落盘、不要贴进日志或回执；`invite list` 不会返回 token。
- `evidence set-visibility` 只改候选内容，**不会自动发布**；客户看到的仍是上一次 `release publish` 的快照，需再显式 `release publish` 才生效。
- **存量项目不自动迁移旧快照**：首次对存量 engagement 执行 `release preview` 查看白名单候选 → 确认后显式 `release publish` → 旧批准自然变为 `outdated` → 通知客户重新批准。
- `--json` 可放在子命令前或后，输出机器可读 JSON。

---

## 4. 验证命令

```powershell
# 单元全量
.venv/Scripts/python.exe -m pytest tests/unit -q -p no:cacheprovider

# 全仓测试
.venv/Scripts/python.exe -m pytest tests/ -q -p no:cacheprovider
```

- 集成测试会自动挑选可用的 Java（可用环境变量 `M1_JAVA` 覆盖为 java.exe 绝对路径）；M1 class 要求 **Java 21+**，版本不满足会直接报错而不是静默回落。
- 真实 Chrome / Edge E2E：

```powershell
.venv/Scripts/python.exe -m pytest tests/e2e/test_portal_browser.py -q -p no:cacheprovider -s
```

需要本机有 Chrome/Edge 与 Node；环境不满足时会明确 skip（并给出原因），不会假绿。

---

## 5. 当前已知未启用项（不要描述成已完成）

- **SMTP 未配置**：前端一律按未配置处理，Go-Live 批准按钮禁用并提示“OTP 通道未配置”；后端在 SMTP 未就绪时返回 `503 smtp_not_configured`（OTP 申请与批准均如此）。
- **上传扫描器未配置**：上传记录一律标为 `failed`（fail-closed），不可下载（`not_clean`）；未接入扫描器前不要向客户宣称上传可用。
- **CR 标准预授权目录与紧急 24h 补复盘义务**：仍待后续实现。
- **生命周期统一 / 核心 L3 脱敏回放**：仍待后续实现。

以上能力尚未启用，遇到对应提示按现状处理，不要绕过或手工放宽。

---

## 6. 数据与备份

默认数据目录：`<仓库根>/var`（可用 `--data-dir` 指定）。与 Portal 相关的关键文件：

| 路径（相对 `data_dir`） | 说明 |
|---|---|
| `fde/engagements/<eid>/portal/current-release.json` | 当前发布指针（已发布快照 sha、发布时间、发布人） |
| `fde/engagements/<eid>/portal/snapshots/<sha>.json` | 已发布快照（不可变，已存在不覆盖） |
| `fde/engagements/<eid>/portal/approvals/` | 客户审批记录（每条决定一份，不改旧记录） |
| `fde/portal/audit.jsonl` | Portal 审计（append-only） |
| `fde/portal/audit-outbox/` | 待补写审计事件（原子写，成功后删除） |

- **不要手工编辑**审计文件、发布指针或快照文件；发布与可见性变更一律走 `fde_portal_admin.py`。
- 备份时保留**整个 `data_dir`**；其中可能含客户数据与证据文件，按数据分级要求保管与传输。
- 恢复时整体还原 `data_dir`，不要只挑单个 JSON 文件拼接。
