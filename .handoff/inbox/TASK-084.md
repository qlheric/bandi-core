# TASK-084　真实浏览器 Portal E2E（Chrome CDP；多标签跨项目不误提交 + 上传 fail-closed）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：真实 Chrome E2E 1 passed/9.2s，11 checks 全 true；Portal 回归 93 passed） |
| **_Boundary:**（只许动） | `scripts/portal_e2e_smoke.mjs`（新增）、`tests/e2e/test_portal_browser.py`（新增）、`.handoff/outbox/RESULT-084.md`；另允许被忽略的 `fde-portal/dist/**` 构建产物 |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、`fde-portal` 下 `npm run build`、运行 Node 脚本与本地 Chrome（不联网、不装包）；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换；不得 commit/push、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | 当前 HEAD `f225290`；`scripts/console_smoke.mjs` 可作零依赖 CDP 参考；本机 Chrome/Edge 与 Node 22 已存在 |
| **_Commit:_**（对应提交） | 5db5186 |

## 1. 目标

用真实 headless Chrome（零新增依赖，CDP WebSocket）跑通 Client Portal 客户路径，证明 UI 不是只靠静态字符串测试：
1. 邀请兑换后 URL 去掉 token，localStorage/sessionStorage 不含 raw token；四页可达；
2. Reviewer 只读（无 AC 批准按钮/只读提示）、Evidence 页面不显示 internal 证据；
3. 真实表单提交 CR 成功；未配置扫描器的上传经 UI 后状态 `failed`（未假装 clean）；
4. **两个标签页共享 Cookie 的跨项目场景**：Tab A 项目 e1 → Tab B 兑换 e2 邀请后，Tab A 仍显示 e1；Tab A 提交 CR 时不能把 e1 内容写进 e2（应看到 `session_changed` 错误，不出现成功提示），服务端 e1/e2 均无该跨项目 CR。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
.venv/Scripts/python.exe -m pytest tests/integration/test_m1_client_http.py -q -p no:cacheprovider
```

HEAD `f225290`；未跟踪 review-receipts 不读不改不提交。本机 Chrome `C:\Program Files\Google\Chrome\Application\chrome.exe` 或 Edge 存在；Node 22 自带全局 WebSocket。浏览器路径可 `CHROME_PATH` 覆盖。

## 2. 契约

只改 Boundary；不改 Portal 生产代码；若 E2E 发现真实产品 bug，停在回执报告（不要顺手改业务代码），由大脑开修复单。

### A. `scripts/portal_e2e_smoke.mjs`（零依赖 Node + CDP）

1. 复用 `scripts/console_smoke.mjs` 的 CDP 思路：启动 Chrome headless（`--headless=new --disable-gpu --no-first-run --no-default-browser-check --user-data-dir=<临时> --remote-debugging-port=<随机>`），连 `/json/list` 的 page WebSocket，启用 Page/Runtime/Log/DOM 等；JS 异常/unhandledrejection/console error 收集，末尾任何 error 判失败（退出码非 0）。临时 profile 跑完清理；有界超时避免挂死。
2. 输入：`--base-url http://127.0.0.1:<port>`；**从 stdin 读 JSON**（如 `{ "token_a": "...", "token_b": "...", "upload_path": "..." }`），**不得要求把 raw token 放命令行参数/stdout/stderr/日志**。支持可选 `--shots-dir` 可免。
3. Page A 场景：
   - 打开 `${base}/portal/?token=<urlencoded token_a>`，等待应用完成兑换/加载（出现项目 e1 客户名/title 而不是仅 loading）；
   - 断言 `location.href` 不含 `token=`；`localStorage` 与 `sessionStorage` 值均不含 raw token（可遍历键值，只比较布尔，不输出值）；
   - 四页导航（Overview/Requirements/Evidence/Requests & Approvals）可点击并渲染：Overview 有客户名；Requirements 含 `只读（Reviewer）`（且该页无 AC `批准`/`驳回` 操作按钮/或断言当前角色徽标 Reviewer 且审批按钮不存在/disabled）；Evidence 含 `ev-client`、不含 internal 证据 id/ref；不出现 GoLive 可点击批准按钮（Reviewer 无批准权限或按钮禁用，页面含 `OTP 通道未配置`/`Reviewer` 相关文本）；
   - 上传：在 Requests 页通过 CDP `DOM.setFileInputFiles` 给 `input[type=file]` 选临时小 `.txt`（内容任意如 `hello e2e`；scanner 默认 None → 后端标 failed），等待出现上传结果/记录且状态为 `扫描失败 · 未放行`/`failed`（不能出现“扫描通过/clean”），并确认页面/记录展示原始文件名。
   - CR 正常提交：在 Requests 页填标题 `E2E-OK-E1`、描述 `portal browser e2e ok`（受控 React 输入要触发 input/change 事件，可用原生 value setter+dispatch input，或 CDP Input.insertText 后校验 DOM 值），点击提交按钮；等待成功提示/CR 列表出现 `E2E-OK-E1`。等待 flash 消失（如 6.2s）以免干扰下一条错误断言。
4. 跨项目两标签：
   - 用同一浏览器 profile 打开第二个 page target（共享 Cookie；可用 CDP Target.createTarget / `/json/list` 新 websocket；不复用 Tab A 页面）到 `${base}/portal/?token=<urlencoded token_b>`；等待 Tab B 显示 e2 的客户名/title；断言 Tab A 仍显示 e1 客户名（页面自身不自动换项目）。
   - Tab A 回到 Requests 页，填标题 `E2E-CROSS-E1`、描述 `must not land in e2`，点击提交 CR；等待错误出现（页面应显示 `当前登录会话已切换，请重新打开本项目邀请链接` 或 `session_changed` 对应 errorText），**不得出现新的成功提交**；若 UI 没有任何错误/出现成功，脚本判失败。
   - 记录最终证据（不含 raw token，可含 CR 标题/客户名/布尔）。
5. 输出最后一行/一段 JSON summary（脚本可 print JSON；内容只含布尔/标题/状态，不输出 token/storage 值），全部通过 exit 0；断言失败 exit 非 0 并打印失败步骤（不含 token）。清理 Chrome 进程/临时 profile；Windows 用 taskkill /T /F（参考 console_smoke）。

### B. `tests/e2e/test_portal_browser.py`（pytest 编排）

6. fixtures：
   - tmp data_dir：seed e1、e2 两个 Engagement（不同 customer/title），各自 locked ARD（AC-1/AC-2）、client 可见证据 `ev-client-e1`/`ev-client-e2`、internal 证据（id 含 `ev-secret-internal-e1`）、packet ready；用 `snapshots.publish_release` 发布 e1/e2；
   - 用 `auth.issue_invite`（或 admin）签发 e1 Reviewer、e2 Reviewer 邀请，仅内存持有 raw token；临时上传文件 `.txt`（小内容，无敏感内容）；
   - 启动真 ConsoleApp + `make_server(app, host="127.0.0.1", port=0, portal_only=True)` 线程（参考 test_portal_only 夹具）；`PORTAL_DIST` 指向仓库 `fde-portal/dist`。测试开始若 `dist/index.html` 不存在或前端源码比 dist 新：用 `npm run build` 在 `fde-portal` 构建（subprocess 检查 exit 0；Node/npm 缺失→明确 `pytest.skip` 原因，不算通过；源码缺失 fail）；需在 `fde-portal` 目录跑，不连网。
   - 定位 Chrome/Edge：CHROME_PATH 或常见 Windows 路径/`shutil.which("google-chrome"/"chromium"/"chrome")`；找不到浏览器→ `pytest.skip("需要 Chrome/Edge 运行真实浏览器 E2E")`；node 缺失同样 skip。环境满足必须真跑，不得假绿。
   - subprocess 运行 `node scripts/portal_e2e_smoke.mjs --base-url <url>`，stdin 传 JSON（tokens/upload path），捕获 stdout/stderr/exit；失败断言信息只含 exit/摘要/脱敏后 stderr，**绝不回显 stdin 或 token**（可截断且不含 raw token；谨慎：stderr 不应有 token，若脚本遵守契约就没有）。
   - 浏览器流程结束后在 Python 侧直接读数据层断言：
     * e1 的 `change_requests.list_change_requests` 有且仅有 1 条 title `E2E-OK-E1`（来自 Tab A 正常提交），不含 `E2E-CROSS-E1`；
     * e2 的 CR 列表为空（`E2E-CROSS-E1` 未落入 e2）；
     * e1 uploads 至少有 1 条 original_filename 匹配临时文件名且 status=="failed"（扫描器未配 fail-closed）；e2 uploads 为空；
     * e1/e2 均无额外成功跨项目对象。
7. 测试可单跑，命令：`tests/e2e/test_portal_browser.py -q -p no:cacheprovider`；运行时间目标 <45s。测试标记/跳过仅在 node/浏览器/构建工具缺失时允许，并注明原因；本机三者都有，必须实际执行通过。
8. `.gitignore` 已含 `!tests/**`/`scripts/**`；新文件需可被 git 看到（无需改 .gitignore）。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 真浏览器 E2E | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/e2e/test_portal_browser.py -q -p no:cacheprovider -s` | 1 passed，真实 Chrome 运行（0 skip） |
| 2 | Portal 关键回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_static.py -q -p no:cacheprovider` | 全绿 |
| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网装包；不改 settings；不调其它 agent；不读/改/提交任何 review-receipts。
- 不改 Portal 产品代码/前端（除测试允许的构建产物外）；若 E2E 暴露真实 bug，写进回执让大脑开单，不就地修生产代码。
- 不把 raw token/OTP/key 写入 stdout/stderr/日志/临时 JSON 文件/回执/测试失败输出；token 只在内存与 stdin 传递；浏览器内部 sessionStorage 的 CSRF 不打印。不得为过测试削弱真实浏览器断言或把环境缺依赖当 passed。
- 不依赖外部 CDN/外网；只用本机 Chrome 与本地服务器。

## 5. 回滚

删除新增的 Node 脚本、E2E pytest 测试与回执；无数据/生产代码影响。

## 6. 回执要求

写 `.handoff/outbox/RESULT-084.md`：探针/基线、新增文件+关键 CDP/场景说明、§3 两条命令真实完整输出（含 E2E 运行时长、Chrome/Node 版本，不打印 token）、修复前/缺口说明、遗留项、下次第一件事。禁止写 raw token/OTP/key。
