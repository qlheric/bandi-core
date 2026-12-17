# TASK-104　真实 Chrome 验收 FDE 工作台门禁展示（ready/blocked/corrupt/未开始）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-17 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-17 脑验收：真实 Chrome E2E 1 passed/2.6s，15 checks 全 true；门禁/API/CR 回归 42 passed） |
| **_Boundary:**（只许动） | `scripts/fde_gates_e2e.mjs`（新增）、`tests/e2e/test_fde_gates_browser.py`（新增）、`.handoff/outbox/RESULT-104.md`；另允许被忽略的 `fde-ui/dist/**` 构建产物 |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、`fde-ui` 下 `npm run build`、运行 Node 脚本与本地 Chrome（不联网、不装包）；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff；不得 commit/push、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | 当前 HEAD `0acb2f2`；TASK-102/103 门禁 API/UI 已验收 |
| **_Commit:_**（对应提交） | 1c79e50 |

## 1. 目标

补上 TASK-103 缺的真实浏览器运行时验收：真实 headless Chrome（零依赖 CDP）打开本地内部 FDE 工作台，验证门禁 UI 真实渲染与 API 数据一致：
- `ready` 的 Discovery/岗位能力/交接演练显示 READY（且 HANDOVER 项 is-ok）；
- `blocked` 显示 BLOCKED + blocked_reasons/缺失动作，不显示 READY；
- `corrupt` 显示损坏/CORRUPT、不显示 READY、不是 is-ok；
- 无门禁文件显示未开始/未生成，不显示 READY；
- 列表页对 blocked/corrupt 有“门禁未过”提示；页面无 JS/console error；不修改产品代码（若发现真实产品 bug 停下写回执，交大脑开单）。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
node --version
Test-Path 'C:\Program Files\Google\Chrome\Application\chrome.exe'
git status --porcelain -uall
```

HEAD `0acb2f2`；未跟踪 review-receipts 不读不改不提交。参考 `tests/e2e/test_portal_browser.py` / `scripts/portal_e2e_smoke.mjs` 的 fixture/CDP/清理骨架。

## 2. 契约

只改 Boundary；不改业务/前端代码；发现 UI/API 真 bug 写进回执（不就地修）。不联网（仅本地回环）；不打印 raw token/storage 值；不读/改 review-receipts。

### A. `scripts/fde_gates_e2e.mjs`（Node 零依赖 CDP）

1. 参考 `scripts/portal_e2e_smoke.mjs`：随机远程调试端口 + 临时 Chrome profile + headless=new，连接 `/json/list` page WebSocket；收集 JS exception/unhandled rejection/console error（以及非预期 network 错误可单列）；最后清理 Chrome 进程和临时 profile，避免挂死/遗留。
2. 输入从 stdin 读 JSON（如 `{ "base_url": "http://127.0.0.1:<port>", "token": "...", "ready_id": "...", "blocked_id": "...", "corrupt_id": "...", "none_id": "..." }`，token 可空；**token 只允许在内存/浏览器 localStorage 使用，不输出、不进 argv/日志**）。若 token 非空：通过 CDP `Page.addScriptToEvaluateOnNewDocument` 在页面加载前 `localStorage.setItem('bandi.console.token', token)`（key 与 TASK-083 一致），或等价安全方式；脚本输出/错误必须脱敏不含 token。
3. 打开 `${base_url}/fde/`（fde-ui dist 经 Console 静态路由提供），等待 UI 调用 `/api/fde/engagements` 完成（出现项目列表）：
   - 断言列表文本含四类 engagement；`blocked_id`/`corrupt_id` 行显示“门禁未过”/对应 gate 提示（或明确的列表门禁提示，按当前 App 实现断言），`ready_id`/`none_id` 不显示“门禁未过”。
   - 导航/打开 `#/${ready_id}/overview`，等 Overview 完成加载（不再 loading；显示 engagement 名/概述面板）：断言 GATE / SHADOW 面板内三项存在 READY，且没有 BLOCKED/CORRUPT/未开始；HANDOVER 面板有“交接恢复演练（READY）”/对应 `is-ok`；确认 `document.body.innerText` 中三门禁状态均为 READY；可以按 DOM/class 精确检查但不能仅查全页 READY（要定位到面板/行）。
   - 打开 `#/${blocked_id}/overview`：三项门禁均不得 READY（或三门禁均为 BLOCKED）；断言显示 `BLOCKED`、阻塞原因文本（例如 `stakeholder_missing`/`psf_`/`capability_failed`/`role_without_passing`/`missing_action` 中由 fixture 设置的至少代表项）和缺失动作；HANDOVER 演练项不是 `is-ok`（用 DOM class/文本）；页面仍显示其它概述正常。
   - 打开 `#/${corrupt_id}/overview`：出现损坏/CORRUPT 文案（如“门禁文件损坏”/`CORRUPT`），不出现 READY 于三门禁行；不是 `is-ok`；页面不白屏/无 JS 异常；显示 next_action 或 blockers。
   - 打开 `#/${none_id}/overview`：三门禁显示未开始/未生成，绝不 READY；HANDOVER 演练项不是 is-ok。
   - 末尾若无 JS/console error 则 `ok:true`，输出 JSON summary（不含 raw token/storage；只含 ids/布尔/文本摘要），任何断言失败 exit 非0 并打印失败步骤；必须真实断言可失败（如人为篡改预期/状态会红）。
4. 使用实际 ConsoleApp HTTP server（Python 测试夹具）提供 `/fde/` 静态与 `/api/fde/*` 数据；token 认证若开启需用临时测试 token；如启动时关闭 read auth 则 stdin 的 token 可省/空但脚本行为一致（选择并写清回执；最好真实 `require_read_auth=True` + 临时 token file/属性，验证 UI 带 token 正常工作；若现有 Console 启动方式不易拿 token，可读取现有 token 文件路径，但切勿打印）。
### B. `tests/e2e/test_fde_gates_browser.py`

5. pytest fixture：
   - tmp data_dir；seed 四个 Engagement（tenant/customer/title 合成；`engagement_id` 如 `e-ready`/`e-blocked`/`e-corrupt`/`e-none`；`data_level="L3"`）；
   - 通过 TASK-098/101 的 save_* 写门禁文件：
     * ready：合法 ready brief（所有必需 role/PSF/指标/stop）、合法 `passed=True` capability matrix（含 checks/negative_control_ref/reviewer）、合法 handover drill（四动作/refs/restore_verified/secrets_rotated=True）；
     * blocked：blocked brief（缺 `real_user`、psf not_suitable/feasibility false/缺 metrics 之一）、blocked matrix（某个 `passed=False` 或 role 无通过）、partial drill（缺 `restore`/`train`、evidence_refs 空等）；至少保证 blocker 文本含代表性标识；
     * corrupt：写入损坏的 `discovery/brief-1.json`、`capability/matrix-1.json`、`handover/drill-1.json`（坏 JSON 或坏形状），不通过 save_*（直接写坏文件）；
     * none：无门禁文件；
   - 启动真实 ConsoleApp + make_server（参考 test_fde_gate_api / test_console_server 夹具），`portal_only=False`；选择 `require_read_auth=True` 并用该 app 的测试 token；如 ConsoleApp 默认 token 读取机制复杂，可在 fixture 内用临时 data_dir 的 token 文件/公开属性读取（绝不打印到测试输出/回执）；确保证 `fde-ui/dist` 存在（若失效/源码比 dist 新则 `npm run build`，参照 portal E2E）。
   - 启动方式/清理：同样参考 TASK-084 的 subprocess + 临时 Chrome profile；Chrome/Edge 路径 `CHROME_PATH` 或常见路径；Node/Chrome/npm 缺失按环境 skip 明示（本机必须真跑）；运行 `node scripts/fde_gates_e2e.mjs --base-url <base>`，stdin 传 JSON（token 仅 stdin）；捕获输出/退出码；失败信息不打印 token/stdin；断言 exit0 + JSON summary `ok:true` + 无 JS/console error。
   - 可选 Python 侧直接断言 API gates 与 UI 状态一致（可调用 fde_api.engagement_detail 读 gates），确保 fixture 确实产生预期状态。
6. 测试独立运行命令：`tests/e2e/test_fde_gates_browser.py -q -p no:cacheprovider -s`；运行时间目标 <45s；本机 Chrome/Node 必有，必须实际运行 0 skip。
### C. 回执

7. 写 `.handoff/outbox/RESULT-104.md`：探针/基线、fixture 四状态/Node CDP 场景、真跑输出（含 Chrome/Node 版本、时长、summary 核心布尔，不含 token）、新测试与修复前会红理由、若发现产品 bug 的具体证据/未改代码、遗留/下次第一件事。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 真 Chrome 门禁 E2E | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/e2e/test_fde_gates_browser.py -q -p no:cacheprovider -s` | 1 passed，真实 Chrome 运行 0 skip |
| 2 | 现有门禁 UI/API 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_gates_ui.py tests/unit/test_fde_gate_api.py tests/unit/test_cr_policy_surface.py -q -p no:cacheprovider` | 全绿 |
| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网装包；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改业务/前端/API 产品代码（发现 bug 只报告，不就地修）；不改旧测试；不绕过真实浏览器断言、不把环境缺依赖当 passed；不打印/写 raw token/OTP/key/storage 值到 stdout/stderr/回执/失败输出；不读取真实客户数据；测试失败不得回显 stdin。

## 5. 回滚

删除新增 E2E 脚本/测试/回执；无生产/固定数据变化（临时目录清理即可）。

## 6. 回执要求

见 §C7；不得写 raw token/OTP/key。
