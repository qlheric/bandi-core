# 独立只读复审记录 B（Codex gpt-6.1-sol，2026-12-16）

范围：`1d5f018...63af545`（TASK-080～090）；agent-cast review 只读新会话 `codex:01a27f87-9e28-7733-a4e5-f36c56362a07`，未运行代码/测试、未改文件。

## 发现（原始结论）

1. **[高] `v2/console/server.py:1599` 非标准请求目标可绕过内部读取鉴权**
   - 触发：向内部监听发送 `GET api/fde/engagements/e1 HTTP/1.1`（路径开头没有 `/`），不带 token。`BaseHTTPRequestHandler` 接受该请求目标；分段后仍识别为内部 API，但 `startswith("/api/")` 为假，跳过鉴权并返回项目详情。
   - 影响：能连接内部监听的无凭据调用方可读 ARD/内部证据等；runs/tasks/artifacts/audit 同理；portal-only 的不受影响。
   - 建议：进入内部 API 分支后统一鉴权，并拒绝非规范请求目标。

## 大脑核实（待修复后更新）

- 已核 `v2/console/server.py`：`do_GET` 读取鉴权条件是 `parsed.path.startswith("/api/")`，而 `_serve_api` 由 `parts[:1] == ["api"]` 触发；`GET api/...` 与 `//api/...` 可在不带 token 下进入内部 API。评审属实。

处置：TASK-091 修复并加 raw socket 回归。
