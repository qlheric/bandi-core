# TASK-091　修复内部只读 GET 鉴权路径绕过（Codex 复审高）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：读认证+portal-only 73 passed；server 142 passed） |
| **_Boundary:**（只许动） | `v2/console/server.py`、`tests/unit/test_console_read_auth.py`、`.handoff/outbox/RESULT-091.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff；不得 commit/push、不得联网、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | 当前 HEAD `63af545`；Codex 只读复审 B 记录 `.handoff/outbox/REVIEW-CODEX-B-20261216.md` |
| **_Commit:_**（对应提交） | 0ac403d |

## 1. 目标

修复 Codex 复审高险：内部 Console 的 read auth 只检查 `parsed.path.startswith("/api/")`，但路由由分段 `parts[:1]==["api"]` 决定；`GET api/fde/engagements/e1`、`GET //api/fde/...` 等非规范目标可绕过鉴权。要求所有最终进入内部 `/api/*` 的 GET 一律经过 token 校验，并拒绝非规范请求目标；Portal 客户面/portal-only 行为不变。

## 1.5 基线

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `63af545`；未跟踪 review-receipts 不读不改不提交。

## 2. 契约

- `v2/console/server.py`：
  1. 在 `do_GET` 与 `_handle_write` 解析请求目标后，**拒绝非规范路径**：`urllib.parse.urlsplit(self.path).path` 必须非空且以单个 `/` 开头（拒绝相对目标如 `api/...`、以及 `//...` 多斜杠开头、含反斜杠等明显非规范路径）；返回 400/404（建议 400 `bad_request`）并 `close_connection=True`，不得进入任何路由/数据；不得影响正常 `/portal/...`、`/api/portal/...`、`/api/...`、`/...` 路径。
  2. 内部读取鉴权不再依赖 raw path `startswith("/api/")` 单点判断：在 `_serve_api` 入口（或 `do_GET` 确认走内部 API 的同一分支）按 `parts[:1]==["api"]`/已解析路径统一检查 `self.app.require_read_auth` 与 token；任何最终落到内部 API 的 GET 都必须 401 unauthorized 或通过 token；portal API/portal-only 先分流的既有顺序保持。
  3. 写请求既有 token 闸/Portal API 逻辑不变；若非规范目标一律先拒绝，不读 body/不认证后路由。
- 测试 `tests/unit/test_console_read_auth.py`：
  - 用真实 socket/raw HTTP（类似现有测试）发送无前导 slash 的 `GET api/fde/engagements HTTP/1.1`、`GET api/health HTTP/1.1`、`GET //api/fde/engagements HTTP/1.1`（无 token）→ 必须 400/404 或 401，**绝不能 200 或含 seeded 内部数据**；带正确 token 也不得绕过非规范拒绝（400/404）或至少不返回 200 数据；正常带 token `/api/fde/engagements` 200，无 token 401 保持。
  - 保留既有 read auth/portal-only/portal API 断言；验证正常 `/portal/`、`/api/portal/...` 不受影响。
  - 写请求非规范目标（如 `POST api/tasks`）也不得执行内部动作（可补一条在现有写 token 流程下返回 400/404 且不写）。
- 不改变任何业务/Portal 认证语义，不改其它文件。

## 3. 验收判据

1. `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_console_read_auth.py tests/unit/test_portal_only.py -q -p no:cacheprovider`
2. `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_console_server.py -q -p no:cacheprovider`
3. `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` 仅 Boundary + 既有未跟踪 receipts。

## 4. 禁区

- 不 commit/push；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不把非规范请求当成合法路径规范化后放行；不跳过 portal 分流；不删除/弱化既有测试；不写 raw token/OTP/key。

## 5. 回滚

回退 `v2/console/server.py` 到 `63af545`，恢复测试，删除回执。

## 6. 回执要求

写 `.handoff/outbox/RESULT-091.md`：探针/基线、diff（非规范目标拒绝位置 + `_serve_api` 统一鉴权）、§3 真实完整输出、新测试与修复前会红理由、遗留项、下次第一件事。禁止写 raw token/OTP/key。
