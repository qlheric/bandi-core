# Tasks: `v4.7.0` 轨道 2 隔离外部强 Agent 适配层与跨家族真盲审

## 1. 平行隔离包 `v2/harness_track2/` 与宪法门禁 `TRACK2_CAP`
- [x] 1.1 创建 `v2/harness_track2/{__init__,registry,runner,reviewer}.py`：注册 `agy` / `claude` / `codex` / `dsh` 四大引擎规范（含模型家族、`stream_cli` 传输与预留 `acp_stdio` 标识）、自动本机探测与密级/出口策略裁决、防套娃深度闸 `BANDI_TRACK2_DEPTH <= 1`
- [x] 1.2 实现 `v2/harness_track2/runner.py`：隔离凭据剥离环境、`sanitized_clone` 物理隔离、Windows 进程树强杀防挂死哨兵、NDJSON 流式事件归一化（R6 仅看协议终态不看 stderr、R4 超时落 `outcome_unknown` 零自动重试）与全新洁净影子树零信任重验（Diff 落 `BlobStore`）
- [x] 1.3 实现 `v2/harness_track2/reviewer.py`：跨家族只读盲审 Evaluator（同家族硬拒、剥离 `builder_agent_id`/`builder_family`、只读模式审查洁净 Diff 与 ARD AC 并落 `cross_family_llm_blind` 记录）
- [x] 1.4 在 `scripts/verify.py` 架构层接入 `TRACK2_CAP`（校验 `v2/harness_track2/ <= 1,000` 行、`v2/harness/` 零反向导入、禁 `--dangerously-skip-permissions` 与 `--dangerously-bypass-approvals-and-sandbox`、禁裸 `os.environ`）

## 2. FastAPI 路由、纯 Wheel CLI 与 `fde-ui` 极简引擎选择器
- [x] 2.1 在 `v2/fde/routes/harness.py` 挂载 `GET .../harness/engines`、`POST .../harness/sessions`（支持 `engine` 参数分流至轨道 2）与 `POST .../harness/sessions/{sid}/blind-review`；版本同步升级至 `4.7.0`
- [x] 2.2 在 `v2/bandi_cli.py` 与 `v2/bandi_cli_harness.py` 增加 `bandi harness engines`、`bandi harness run --engine <builtin|agy|claude|codex|dsh>` 与 `bandi harness review` 子命令
- [x] 2.3 在 `fde-ui/src/api/harness.ts` 与懒加载 `fde-ui/src/components/HarnessStudioPanel.tsx` 接入单一引擎选择胶囊与一键异构盲审按钮（禁用项置灰示人话原因，零首包增量）

## 3. 全量单测、四大引擎本机真跑验证、全门禁与归档发布
- [x] 3.1 新增 `tests/unit/test_v47_track2_managed_agents.py`：覆盖 4 引擎命令构建（零危险跳过开关）、密级阻断、防套娃深度闸、Windows 进程树超时落 `outcome_unknown`、stderr 告警不误判（R6）、同家族自审硬拒、跨家族盲审脱敏、FastAPI 路由与 `portal_only` 404 及 CLI
- [x] 3.2 在全新隔离目录对本机全部 4 个真实引擎（`agy`、`claude`、`codex`、`dsh`）各实跑一遍 Builder 修复单测 + 洁净影子树重验，并实跑一轮跨家族只读盲审（如 `agy` 写 → `claude`/`codex` 审）
- [x] 3.3 同步更新 `README.md` 与双前端构建，跑通全部仓库门禁、全量单测/契约测试、自定义 Chrome CDP 与纯 wheel 隔离检验，归档 OpenSpec 变更并本地提交打标 `v4.7.0`
