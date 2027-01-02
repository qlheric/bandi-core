# Tasks: `v4.9.0` `agy acp` 持久多轮 JSON-RPC 协议与交互式 PEP 桥接

## 1. ACP JSON-RPC 桥接核、PEP 双向闸与 `TRACK2_CAP` 同步
- [x] 1.1 新建 `v2/harness_track2/acp_bridge.py`：实现纯标准库 JSON-RPC 2.0 `stdio` 客户端（`initialize`/`session/new`/`session/prompt`/`session/close`、`session/update` 节流刷盘）、`session/request_permission` 与 `evaluate_shell_pep` + `_PENDING_ACP_PERMS` 双向 PEP 桥接（`deny` 自动 `reject_once`、`allow` 单次 `allow_once`、`prompt_user` 暂停 `awaiting_permission` 等人类现时唤醒）、有界 TTL 热会话池（上限 4、空闲 300s + `atexit` 全清）与多轮 `run_acp_followup`（每轮洁净影子树重验）（验证：`python scripts/verify.py --level policy` 通过且单测覆盖三态 PEP、超时 `outcome_unknown`、取消强杀进程树与热多轮续跑）
- [x] 1.2 更新 `v2/harness_track2/{__init__,registry,runner}.py` 与 `scripts/verify.py`：`TRACK2_CAP` 上限调整为 `1,400` 行；`run_track2_session` 支持 `transport="stream_cli" | "acp_stdio"`（仅 `agy` 支持 `acp_stdio`，其余引擎 fail-closed 报错）（验证：`TRACK2_CAP` 门禁通过且阴性对照确认禁危险开关与零反向导入仍生效）

## 2. FastAPI 路由、纯 Wheel CLI 与 `HarnessStudioPanel` 多轮交互
- [x] 2.1 更新 `v2/fde/routes/harness.py` 与 `v2/fde/asgi_app.py`：`POST .../harness/sessions` 透传 `transport`；`POST .../harness/sessions/{sid}/permission` 优先唤醒活跃 ACP PEP 挂起请求；新增 `POST .../harness/sessions/{sid}/followup`（含 `portal_only=True` 404 隔离）；版本号升至 `4.9.0` 并同步 `README.md`、`CHANGELOG.md`、`docs/README.md`（验证：FastAPI 正反单测与版本同步守卫全绿）
- [x] 2.2 更新 `v2/bandi_cli.py` 与 `v2/bandi_cli_harness.py`：新增 `bandi harness run --transport <stream_cli|acp_stdio>` 与 `bandi harness followup` 子命令（验证：CLI 单测与帮助输出检查通过）
- [x] 2.3 更新 `fde-ui/src/api/harness.ts` 与懒加载 `fde-ui/src/components/HarnessStudioPanel.tsx`：选中 `agy` 时展示轻量「ACP 交互多轮」选项，活跃 ACP 会话展示同沙箱追问输入并复用既有 PEP 审批卡，重建 `fde-ui`（验证：`npm --prefix fde-ui run build`、`check_frontend_budgets.mjs` 确认首包 gzip `<= 105,000 B` 且 `VISIBLE_COPY` 零违规）

## 3. 全量单测、真实 `agy acp` 实机验证与全仓门禁验收
- [x] 3.1 新增 `tests/unit/test_v49_agy_acp_pep.py` 覆盖 JSON-RPC 假桩全量正/阴性路径（三态 PEP 裁决、人工批准/拒绝实时唤醒、多轮 `followup` 复用同一沙箱与洁净重验、L2 密级阻断、会话池上限回收与关闭清零、`portal_only` 404）
- [x] 3.2 在全新隔离目录用纯 `bandi 4.9.0` wheel 实机跑一遍真 `agy acp --stdio --sandbox`：第 1 轮改码 + 沙箱内安全 `unittest` 经 PEP 自动单次放行 + 洁净影子树重验，第 2 轮 `followup` 同热会话追加修改并重验，并实测高危命令触发 PEP 拦截 + 最终 `promote` + `export-pack` 闭环
- [x] 3.3 跑通全部 6 项仓库硬门禁、`pytest -n 6`、`tests/conformance/` 365 项与真 Chrome CDP 校验

## Workflow follow-up
- 全部验收通过后同步主规格并归档 `v49-agy-acp-persistent-pep`，本地提交并打标 `v4.9.0`（推远端前请示确认）。
