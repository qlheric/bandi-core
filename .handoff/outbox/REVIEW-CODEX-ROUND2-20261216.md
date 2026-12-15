# 独立只读复审第 2 轮记录（Codex gpt-6.1-sol，2026-12-16）

范围：`9613ad2...1d5f018`（TASK-079 修复）；agent-cast review --resume，只读、不运行代码/测试。会话 `codex:01a27b9c-5308-7f42-9b6c-86797df3acf4`；评审场景已达 2 轮上限。

## 复核结论

- 原 1（执行时/回退前密级复核）：**已修**。执行前重读权威密级，回退子任务同样过闸；阻断/异常直接收尾，不建工作区、不调 worker、不回退。
- 原 2（跨进程审计去重）：**已修**。追加与补写全程持跨进程锁。
- 原 3（半行尾恢复）：**已修**。追加前隔离无换行尾，确认事件可读后才删 pending。
- 原 4（多标签 CSRF）：**未修好，引入 [高] 跨项目误提交**。位置 `fde-portal/src/api.ts:126`。
  - 标签页 A 打开项目甲；标签页 B 兑换项目乙邀请，共享 Cookie 变为乙的会话；A 仍显示甲，提交甲 CR 时先 403 `csrf_failed`，恢复逻辑取得乙的 CSRF 后自动重放甲的请求正文（CR 提交不带 engagement_id，`http_api.py` 以当前会话 engagement 落盘），甲的正文保存到乙，乙参与者可见；上传同样可能落入错误项目。
  - 相关位置：`api.ts:194`、`api.ts:228`、`http_api.py:804`、`http_api.py:916`。
  - 建议：恢复时核对页面绑定的会话身份与 Engagement；身份变化立即停止重放，并让写请求携带服务端校验的预期归属；现有测试只覆盖同一会话轮换 token。
- 原 5（未知路径/错误方法不读 body）：**已修**。

评审结论原话：仍存在阻止客户数据接入或外部暴露的高风险：原 4 修法可能把旧页面中的客户内容提交到另一个项目。本轮未确认其它新增高、中风险。

## 大脑核实

- 已核 `fde-portal/src/api.ts`：`recoverCsrf()` 只取 `csrf_token`、未核对 `session.session_id/engagement_id`；`request()` 对 `submitChangeRequest` 等写入不自动带 `engagement_id`，服务端 `_route_cr_submit/_route_upload` 以 Cookie 会话为准 → 属实。
- 处置：TASK-080 修复（会话/项目绑定核对 + 写请求携带预期 engagement_id + 回归）。
