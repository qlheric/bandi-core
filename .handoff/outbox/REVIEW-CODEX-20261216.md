# 独立只读复审记录（Codex gpt-6.1-sol，2026-12-16）

范围：`8977ac4..9613ad2`；通过 agent-cast review（只读、不运行项目代码/测试、不改文件）。会话 ID：`codex:01a27b9c-5308-7f42-9b6c-86797df3acf4`。

## 原始发现（未改写的结论）

1. **[高] `v2/console/server.py:2949` 密级只在入队时校验，执行时不再核对权威等级**
   - L1 Engagement 任务通过 `/api/dispatch` 入队后，等待期间 `save_engagement` 改为 L2/L3，后台 `JobRunner._run_one` 仍直接调云执行器；自动回退同样直接排队执行。
   - 相关位置：`server.py:1171`、`jobs.py:899`、`jobs.py:950`、`jobs.py:1032`。
2. **[中] `v2/portal/auth.py:249` 两监听共用数据目录时，审计补写会重复记录同一事件**
   - 内部 Console 与 portal-only 同时运行，Process A 写 outbox 后，Process B 的 `append_audit` flush 并追加；A 恢复后再次直接追加。`threading.RLock` 无法跨进程互斥。
   - 相关位置：`scripts/console.py:157`、`portal/store.py:29`、`portal/auth.py:174`。
3. **[中] `v2/portal/auth.py:184` 审计出现半行写入后，恢复会永久丢失待补事件**
   - `audit.jsonl` 留下没有换行的 JSON 半行，恢复时直接追加完整事件拼成非法 JSON，随后删除 pending；`read_event_ids`/`read_audit` 都跳过坏行。
   - 同类位置：`auth.py:251`。
4. **[中] `fde-portal/src/api.ts:104` CSRF 恢复缺少多标签页衔接**
   - 标签页 B 调用 `GET /session` 轮换 CSRF 后，标签页 A 仍持旧值，后续批准/CR/上传/退出都 403；客户端只抛错，不恢复凭证。
   - 相关位置：`http_api.py:615`、`App.tsx:126`。
5. **[中] `v2/portal/http_api.py:678` 非法路径和非 POST 写请求仍在认证前读取 body**
   - 未登录者 `PUT /api/portal/uploads` 声明合法 Content-Length 但不发完 body，服务端先 `_drain_body` 阻塞读后才回 405；未知 Portal 写路径同样。
   - 同类位置：`http_api.py:683`。

结论（评审原话）：阻止客户数据接入的已确认高风险是第 1 项；外部暴露还受第 5 项影响；未确认新增的错误批准、假签认或客户跨面越权路径，但不构成运行验证或放行结论。

## 大脑核实

- 第 1 项：已核 `server.py` 的 `/api/dispatch` 只设 `engagement_id/data_level` 到 `gate_task`，提交 `fields` 未携带 engagement_id；`JobRunner._run_one` 无执行前/回退前复核 → 属实。
- 第 2/3 项：已核 `store.LOCK` 仅进程内 `RLock`；`append_audit_line` 直接追加，无半行尾修复 → 属实。
- 第 4 项：已核 `api.ts::request` 对 `403 csrf_failed` 不取新 token 也不重试；`GET /session` 会轮换 → 属实。
- 第 5 项：已核 `_dispatch_write` 的未知路径/非 POST 分支先 `_drain_body` → 属实。

处置：TASK-079 逐项修复并补回归。
