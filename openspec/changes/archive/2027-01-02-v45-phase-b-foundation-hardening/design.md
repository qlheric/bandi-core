# Design

## Context

详见 `proposal.md` 的背景与范围：本变更面向 `bandi-core v4.4.1` 在 `stock-tool` 二期（Phase B）实盘交付中暴露的全部 17 项地基缺陷（`B-001`～`B-017`），定位为路线 X 的第一步（先清地基，再在 `v4.6` 共同设计并装入内置 BYO-API 执行引擎）。所有改动必须严守 `vendor/**` 零修改、R1–R6 红线、6 个核心文件行数预算（`ac_worker <= 700`、`patch_sandbox <= 540`、`worker_runtime <= 1350`、`fde_routes <= 760`、`http_app <= 1499`、`AcWorkerPanel.tsx <= 420`）及双前端首包 Gzip 预算（`fde-ui <= 117,760 B`、`fde-portal <= 87,040 B`）。

## Goals / Non-Goals

**Goals:**
- 根除 2 项 P1 硬伤（`B-007` 假绿洞与 `B-015` 门户 `HON` 永久假红），且修 `B-015` 时**同步封紧安全边界**，绝不因打通外部回执落盘而重新打开假绿口子；
- 清零 7 项 P2 与 8 项 P3 现场缺陷，让下一单实战在 CLI、分支门禁、SQLite 摸底、双签门户与工作台视图上零阻塞；
- 为全部 17 项缺陷补齐可复现的正/阴性回归测试与真实构建/浏览器校验。

**Non-Goals:**
- 不在本变更中引入 `v4.6` 内置 BYO-API Agent 执行引擎或外部多模型盲审调度器；
- 不改动不可变客户审批快照的 5 键白名单契约（`engagement/ard/acceptance/evidence/packet`），保持 `snapshot_sha256` 完全向后兼容；
- 不改动 `pyproject.toml` 中的 `version = "0.1.0"`（因 `uv.lock` 锁定该元数据以保障 `uv sync --locked` 确定性）。

## Decisions

1. **D1（`B-007` `--docker` 显式意图 fail-closed）**：
   - 在 `v2/fde/patch_docker_runner.py:verify_patch_tier1_docker` 新增可选参数 `force_enable: bool = False`（默认 `False` 兼容旧调用方）；`bandi_cli_harness.py` 的 `cmd_deliver` 与 `cmd_takeover` 在 `args.docker=True` 时，于调用上下文显式传入覆盖环境（或 `force_enable`）确保 `BANDI_PATCH_DOCKER_VERIFIER="1"`，同时在 `worker_spi.py` / `ac_worker.py` 明确：只要 `run_docker_tests=True`，若 Tier-1 结果为 `disabled` / `not executed` / `passed=False`，整次运行 MUST 判定失败（`status="failed"`），杜绝静默降级 `completed`。
   - *替代方案*：直接在 `ac_worker.py` 改全局 `os.environ` —— 污染进程环境且对多线程并发不安全，故改为传递局部 `env` 副本 + `force_enable` 校验。

2. **D2（`B-015` `gate-branch` 受验回执落盘 `Evidence` 与防伪三态溯源）**：
   - 在 `v2/fde/evidence_fidelity.py` 新增向后兼容可选字段 `verification_source`（允许值：`self_declared` / `bandi_docker_runner` / `external_probe_receipt`，外部人工传参一律忽略，仅由服务端调用点写入）；历史无此键的记录兼容读取，不影响旧快照或测试。
   - 在 `v2/fde/gate_branch.py:_load_trusted_receipt_json` 收紧回执防伪：
     - 强制要求回执包含 40 位小写 `head_sha` 且与当前候选提交 `head_sha` 精确一致（关闭旧版 `if bound_head` 留空放行缺口）；
     - 若回执声明 `artifact_path` + `artifact_sha256`，校验其在 `receipts_dir` 内存在（防 symlink 越界）且文件真实 64 位 SHA-256 一致；
   - 新增领域函数 `record_gate_branch_evidence(data_dir, engagement_id, report, *, ac_ids, evidence_id="", visibility="internal", actor="fde@local", ref="")`，仅当 `report["passed"] is True` 且 `report["commits"]["head_sha"]` 合法时，将 `report["fidelity"]` 结合服务端判定的 `verification_source`（命中 `full_scale_smoke`/`cold_browser_smoke`/`build_dist` 外部回执则为 `external_probe_receipt`，纯容器单测则为 `bandi_docker_runner`）经 `writer.record_evidence(..., _runner_verified=True)` 落盘，自动计算门禁回执规范 JSON 的 64 位 SHA-256 写入 `Evidence.sha256`。CLI 在 `bandi gate-branch` 暴露 `--record-evidence --engagement <eid> --ac <ac_id>`（可重复 `--ac`）及 `--data-dir`、`--visibility`、`--evidence-id`。

3. **D3（`B-017` 离线双签预签发与顶栏内联）**：
   - `v2/portal/accounts.py:issue_offline_go_live_code`：移除签发阶段对 `_check_go_live_turn` 的阻断（仍保留快照新鲜度、`step in ("business", "risk")`、防自签、`enforce_dual_custody` 与重复角色已批准拦截——即已批准的同一步不再重复签发，但允许在 `pending_business` 时为 `risk` 预签码）；真正消费核验（`verify_offline_go_live_and_approve` -> `approvals.record_go_live_decision`）继续严格调用 `_check_go_live_turn` 强制先 `business` 后 `risk`。
   - `fde-portal/src/App.tsx`：将无 SMTP 时的 `GOL` 卡片内联渲染可复用懒加载组件 `OfflineGoLiveForm`（抽自 `PortalAccountPanel.tsx` 共用，避免代码重复且严守 `fde-portal <= 87,040 B` 首包预算）；`PortalAccountPanel.tsx` 底部仅保留 `ACC` 账号激活与 TOTP 绑定面板（避免页顶页底重复两个离线 Go-Live 表单）。

4. **D4（`B-005` GB 级 SQLite 只读元数据雷达 + `B-003`/`B-009` 混编仓验证钩子）**：
   - `intake_radar.py:_collect_safe_data_targets` 对 `.db/.sqlite/.sqlite3` 豁免 `MAX_DATA_FILE_BYTES`（32 MB）；仅对 `.csv/.jsonl` 文本文件保留 32 MB 上限；SQLite 扫描函数强制 `PRAGMA query_only = ON`、只读 URI `mode=ro&immutable=1`、限定最多 256 张表且跳过整文件 SHA-256 读盘（改为输出 `file_size_bytes` 与元数据指纹），确保 3.60 GB 真库毫秒级完成零行抽样扫描。
   - `verifier_scaffold.py`：`dep_lock_check` 严格按 `chosen_runner` 选择对应生态锁文件；探测 `.git` 跟踪状态或 `.gitignore` 规则——若 `frontend/dist` 未被 Git 跟踪，生成的 `build_dist` 钩子自动改用 `receipt_path: "build_dist.json"`（外部受信构建回执模式）而非快照内目录检查；`gate_branch.py:evaluate_verify_hooks` 同步支持 `build_dist.receipt_path` 验真（校 `head_sha` + `dist_sha256` + `source_tree_sha256` 与实际快照源码树哈希对比）。

5. **D5（`B-011`/`B-012`/`B-016` 与 P3 收口）**：
   - 新增统一版本模块常量 `BANDI_DISPLAY_VERSION = "4.5.0"`（放于轻量只读处如 `v2/fde/__init__.py` 或 `v2/version.py`，零重依赖，确保 `bandi_cli.py` 顶层导入仍零 `v2.*` 额外耗时——`bandi_cli.py` 可直接定义或读纯常量模块）；
   - `AdminView.tsx` 挂载轻量 `PreCutoverCard`（直接调用既有 `GET /api/fde/engagements/{eid}/pre-cutover`），不破坏 `solo_fast` 折叠策略，常显或位于发布面板旁；
   - `exec_brief.py:build_client_honesty_disclosure` 增加 `client_valid_evidence_count`、`internal_valid_evidence_count`、`self_declared_dimensions` 与 `verification_sources` 字段（保持原有 `valid_evidence_count` 向后兼容不破坏既有单测），并对 `explicit_unverified_gaps` 执行标点/空白归一化去重；`v2/portal/admin.py:release_preview` 新增可选 `publish_warnings` 数组，扫描 `visibility=="client"` 有效证据中残留“待执行/待复跑/TODO”表述并提醒 FDE。

## Risks / Trade-offs

- **[Risk] 收紧 `_load_trusted_receipt_json` 要求 `head_sha` 非空，可能影响既有单元测试中未填 `head_sha` 的老 fixture** → Mitigation：先全局检索现有测试中的 `receipt_sha256` 用例，确认兼容或同步补齐 `head_sha`，确保全量 3,281+ 单测绿灯。
- **[Risk] `fde-portal` 与 `fde-ui` 首包 Gzip 预算余量紧张（`fde-portal` 84,238 / 87,040 B，余量 2.8 KB；`fde-ui` 111,005 / 117,760 B，余量 6.7 KB）** → Mitigation：`fde-portal` 的 `OfflineGoLiveForm` 复用 `React.lazy` 分包（`portalRequestsPanels.tsx` / `PortalAccountPanel.tsx` 所在异步 chunk），确保首包增量接近 0 B；`fde-ui` 的 `PreCutoverPanel` 精简实现或复用异步视图块，每次改完立即跑体积预算守卫脚本实测。
- **[Risk] 6 个核心文件行数预算余量极紧（`ac_worker.py` 697/700、`worker_runtime.py` 1348/1350、`http_app.py` 1493/1499）** → Mitigation：绝不往这 3 个文件塞新逻辑，全部增量放入 `patch_docker_runner.py`、`gate_branch.py`、`evidence_fidelity.py`、`bandi_cli_harness.py`、`verifier_scaffold.py` 与前端模块中。
