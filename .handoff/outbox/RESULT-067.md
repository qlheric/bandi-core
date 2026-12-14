# RESULT-067 — Portal HTTP API（手交付 + 大脑补接线）

## 结论
功能与测试通过；大脑亲跑：Portal HTTP 23 passed；旧 server + 门户内核 360 passed。

## 分工说明
- 手（Claude Opus 5.5，cc 10）完成 `v2/portal/http_api.py`、`tests/unit/test_portal_http.py`。
- 手被 Claude Code Edit 权限拦在 `v2/console/server.py` 的 3 处接线，未绕过权限。
- 大脑补接线并修 1 处 API 角色闸（`_route_cr_decide` 先校验 client_approver，再调用状态机；修掉 reviewer 提交人返回 self_approval_forbidden 的测试失败）。
- 接受手提出的 `/auth/redeem` 额外返回一次性 `csrf_token` 的偏离（CSRF Cookie Path=/api/portal，页面 JS 读不到）；前端用它带 `X-Portal-CSRF`。

## 验收真实输出
```
23 passed in 14.77s
360 passed in 105.70s
```
命令：
```
.venv/Scripts/python.exe -m pytest tests/unit/test_portal_http.py -q
.venv/Scripts/python.exe -m pytest tests/unit/test_console_server.py tests/unit/test_portal_auth.py tests/unit/test_portal_approvals.py tests/unit/test_portal_change_requests.py tests/unit/test_portal_uploads.py -q
```

## 边界
- 修改：`v2/console/server.py`（仅 3 处接线 + 末尾换行）、`v2/portal/http_api.py`、新增 `tests/unit/test_portal_http.py`、本回执、TASK-067。
- 未改旧内部 API 行为；`python -m pytest` 缓存按 `.gitignore` 忽略。

## 回滚
删除 `v2/portal/http_api.py`、`tests/unit/test_portal_http.py`、`RESULT-067.md`；`server.py` 恢复到基线 `02751a3`。

## 已知/后续
- SMTP 未配置时 Go-Live 批准 503；AC/CR 可用。
- 前端尚未建；`/portal/` 静态入口等 `fde-portal/dist`。
