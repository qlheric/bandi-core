# Phase A 实战试炼台账（`stock-tool` · `bandi-core v4.3.0`）

> **目标仓**：`G:\workagent1\stock-tool`（只读摸底已完成；后续**必须**在独立隔离副本操作，严禁写原仓、原 `.venv`、`data/stock_tool.db`、`.env` 与 `quant-lens` 依赖。）
> **当前阶段**：**Phase A 试炼 + Claude/DSH 双盲交叉审查完成（29 条缺陷总账 + 9 张实屏 + 一期真交付排雷闭环）**
> **更新时间**：2026-12-30

---

## 一、老大指定的 4 条全程纪律

1. **实时记录当前班底缺陷**（能力空白、文档与实际不符、架构硬伤）
2. **实时记录班底解决问题时遇见的问题**（报错、卡点、误判、误拦、返工）
3. **实时跟进状态并记录班底运行过程整理成人话**（让非技术视角看得懂每一步在干嘛）
4. **真实启动前后端服务操控电脑，使用班底完成，并截屏记录关键节点供复盘**（截图目录：`docs/reports/phase-a-screenshots/`，开工时建立）

---

## 二、班底缺陷台账（实时追加）

| 编号 | 发现时间 | 阶段 | 缺陷描述（人话 + 证据） | 严重度 | 状态 |
|---|---|---|---|---|---|
| **D-001** | 2026-12-29 | 阶段 0（接需求） | **无法独立接住非技术老板的口语想法做需求分析、现状对照、矛盾排雷与分期**。`bandi-core v4.3.0` 的 `field_discovery.py` 只扫代码/文档/表结构，`discovery.py` 只校验**已结构化**的 Brief，`context_ledger.py` 只是手工容器，`copilot_engine.py` 是无 LLM 的纯关键词路由，`ac_worker.py` 只接已锁进 ARD 的单条 AC。最前面“口语想法 → 可执行 Brief/AC”一公里目前完全靠人或外部对话 AI 扛着。 | 高 | 已记录（待 Phase A 结束后评估是做极薄引导模板还是保持人+外部 AI） |
| **D-002** | 2026-12-29 | 阶段 0（商务与前置契约） | **缺乏面向非技术甲方的“开工前置四件套”生成能力**（针对具体仓的人天工期/报价拆解、白话版《一期验收清单》（含“我会怎么试”）、针对上下游真实耦合如 `quant-lens` 的一页《切换与回滚方案》、以及外部通道/成本封顶表）。`bandi-core` 虽有通用标书模板，但不能结合具体业务仓现状生成可直接签字开工的契约件。 | 中高 | 已记录 |
| **D-003** | 2026-12-30 | 阶段 1（`bandi doctor`） | **人类可读输出打印 `status=None` 且隐藏失败项详情**。`v2/bandi_cli.py:165` 读取 `report.get('status')`，但 Rust `bandi-edge` 返回的是 `ok`（无 `status` 字段），导致直接输出 `[bandi doctor] ... status=None ... checks=5` 并以非 0 退出，用户根本不知道 5 项里哪一项挂了、为什么挂。 | 中 | 已复现并留证 |
| **D-004** | 2026-12-30 | 阶段 1（`bandi doctor` / `bandi-edge`） | **文案与实现矛盾 + Windows `data_dir_rw` 误报失败**。CLI 帮助写“零写入跨平台边缘宿主机与气隙环境体检”，但 `rust/bandi-edge/src/doctor.rs:212` 实际写入 `.bandi-doctor-probe-<pid>.tmp` 探针文件；且在本机 PowerShell 可正常创建/删除文件的目录（`G:\tmp\bandi-phase-a\bandi-data` 与 worktree `var\phase-a-bandi-data`）上，`bandi-edge.exe doctor` 均报 `data_dir_rw: fail`（`EDGE_EXIT=2`）。 | 高 | 已复现并留证 |
| **D-005** | 2026-12-30 | 阶段 2（`bandi up` 启动） | **非 TTY/后台重定向下 stdout 未 flush 导致启动提示与一次性 `?bootstrap=` 登录链接完全不可见**。`v2/bandi_cli.py` 启动子进程未设 `PYTHONUNBUFFERED=1` 且 `v2/fde/server_entry.py:224-228` `print()` 未加 `flush=True`，导致服务虽已监听、日志文件却为 0 字节，运维/脚本完全拿不到本机一键登录链接。 | 中 | 已复现并留证 |
| **D-006** | 2026-12-30 | 阶段 2（工作台 UI 截屏巡检） | **顶部栏按钮竖向折行 + 详情页两排重复快捷入口 + 命名漂移 + 建项抽屉缺仓库路径与目标**。实测截图 [01-project-overview.png](reports/phase-a-screenshots/01-project-overview.png) 显示：`极简引导` 按钮无 `white-space: nowrap` 被面包屑挤成竖排 4 行撑坏顶栏；同一屏上下并排两组高度重复按钮（`3 步极速向导`/`3 步向导`、`问离线副驾`/`离线 FDE 副驾`、`只读体检工具`/`只读工具沙箱`，首页还叫 `3 步开干向导`）；按钮 `aria-pressed="false"` 与视觉激活态矛盾；立项抽屉没有“代码仓路径”和“项目目标”字段；提交建项时前端发了两次 `POST /api/fde/engagements`（均 201）。 | 中高 | 已截屏实锤 |
| **D-007** | 2026-12-30 | 阶段 3（`bandi discover` 摸底） | **真实大仓摸底存在 3 处盲区**：① 757ms 扫完 1,222 文件速度极快，但 Rust 符号表硬上限 1,000 且按目录顺序全被 `backend/*.py` 吃光（`by_extension: {".py": 1000}`），**前端 React/TS 代码 0 符号进入图谱**；② `raw_sources_draft` 只收集了 2 份 `README.md`，漏扫 `AGENTS.md`、`HANDOFF-*.md`、`briefs/*.md`、`knowledge/decisions/*.md`，导致明明存在端口 8000 vs 8765 等口径冲突却报 `sop_conflicts: 0`；③ 35 个 FastAPI 路由文件提取出 `system_interface_candidates: 0`。 | 中高 | 已实跑留证 |
| **D-008** | 2026-12-30 | 阶段 4（Docker 沙箱单测前置） | **真实第三方依赖仓库与断网裸镜像脱节**：`BANDI_PATCH_DOCKER_VERIFIER` 在 `solo` 模式下默认关闭；且开启后默认裸 `python:3.14-slim` 不含 `pytest`/`fastapi`/`sqlalchemy` 等业务依赖，而班底 CLI 缺少一键从 `pyproject.toml`/`requirements.txt` 预制 `bandi-verifier:<project>` 镜像的引导命令，导致真实 Python 业务仓开箱即撞 `ModuleNotFoundError`。 | 高 | 已核查代码确认（暂手工预制 `bandi-verifier:stock-tool` 继续试炼） |
| **D-009** | 2026-12-30 | 阶段 4（Docker Monorepo 验证） | **断网只读容器不支持 `backend/` 子目录（monorepo）与项目级只读路径重定向 env**：`patch_docker_runner.py:269` 使用 `python -I`（屏蔽 `PYTHONPATH`）且只把仓根 `/workspace` 加进 `sys.path`，不支持设置 `subdir=backend` 或透传 `STOCKTOOL_LOG_DIR=/tmp/logs` 这类非敏感临时目录环境变量；真实业务仓模块顶层 `LOG_DIR.mkdir()` 立刻报 `OSError: [Errno 30] Read-only file system: '/logs'`。 | 高 | 已实跑复现（暂靠在自定义镜像里打 `.pth` + `ENV` 绕过继续试炼） |
| **D-010** | 2026-12-30 | 阶段 4（CLI 减法体检） | **`bandi fde --help` 堆叠 74 个扁平无分组子命令**（从 `create` 到 `ac-job-cancel`），缺乏二级命名空间分组与高频/低频分层，学习与排查成本过高，属典型“该做减法/折叠”的冗余面。 | 中 | 已留证（列入减法清单） |
| **D-011** | 2026-12-30 | 阶段 4（`02 资料与需求` UI 体验） | **信息架构割裂与资料不可读**：① `02 资料与需求` 里找不到 `Discovery Brief` 录入表单；② `Data Opportunity Map` 被藏在 `01 态势总览` 底部的折叠 `进阶治理面板` 中；③ `bandi discover` 写入的 `原始资料 (2)` 被塞在最后一个 Tab `交互原型 (0) & 资料 (2)` 里、上方盖着 `+ 登记原型` 表单，且**只能看文件名和 12 位 sha，无法点击查看正文**。 | 中高 | 已截屏实锤 |
| **D-012** | 2026-12-30 | 阶段 4（“3 分钟开箱”实测） | **真实仓开跑需手工凑齐 6 组隐式环境变量（源码级门槛）**：`bandi up --profile solo` 没有 `--workspace` / `--llm-url` / `--enable-docker` 快捷参数，想跑通本地仓沙箱补丁必须靠翻代码手动设 `BANDI_ALLOWED_INTAKE_ROOTS`、`BANDI_LOCAL_LLM_BASE_URL/MODEL/ENDPOINTS_JSON`、`BANDI_PATCH_DOCKER_VERIFIER=1`、`BANDI_PATCH_DOCKER_IMAGE_PYTHON`、`PYTHONUNBUFFERED=1`，并清空代理变量、手动把 Docker 加进 PATH。离对外宣称的“3 分钟开箱”有明显体验断层。 | 高 | 已实测记录 |
| **D-013** | 2026-12-30 | 阶段 4（ARD 锁版与派单 UI） | **Toast 遮挡核心按钮 + 派单关键选项藏得太深 + 全局复选框错位**：右下角 Toast 多次挡住 `锁定 ARD v1`、`展开全部模块` 等操作按钮；进入 `03 AI 工位与证据` 后，工作区白名单、补丁模式与 Docker 单测全被折叠在「高级执行选项」下，切完模式后上方文案仍写“已自动选用”；整页所有 `checkbox` 孤零零居中悬浮在文字正上方；此外项目未填 Discovery Brief 就允许直接锁 ARD v1。 | 中 | 已截屏实锤 |
| **D-014** | 2026-12-30 | 阶段 5（AC-1 本地 8B 沙箱实跑） | **Ollama `qwen3:8b` 长推理吃爆输出上限致补丁 JSON 腰斩（耗时 8m57s 失败）**：实跑 `acrun_a698cba58f25` 时，`local-qwen-airgap` 配 `reasoning_effort: "low"` 仍吐出极长思考链，两轮均在输出补丁 JSON 半途截断报 `invalid_patch_format`，且单次耗时近 9 分钟。 | 高 | 已截屏实锤（[04-ac1-failed-invalid-patch-format.png](reports/phase-a-screenshots/04-ac1-failed-invalid-patch-format.png)） |
| **D-015** | 2026-12-30 | 阶段 5（TDRL Red 阶段日志） | **Red 阶段 `pytest` 失败条数解析错成 `0 条`**：`patch_docker_runner.py:372` 只正则匹配 `\b(\d+)\s+passed\b` 未匹配 `failed`，导致 4/4 真红的基线单测在 UI Transcript `#3` 打印出矛盾文案「`TDRL 基线隔离单测(Red 阶段): 0 条测试发现真实失败`」。 | 中 | 已截屏实锤 |
| **D-016** | 2026-12-30 | 阶段 5（失败后人工接管入口断层） | **补丁解析失败不落盘 `ac_run`，导致“人工接管 / 升级强模型”按钮彻底不可达**：`acrun_a698cba58f25` 连续 2 轮 `invalid_patch_format` 终态失败后，只留 `.job.json` 而不写 `acrun_*.json`，下方执行记录保持为空，用户看不到「人工接管」或「升级强模型」入口，只剩大概率继续超时的「一键重试」。 | 高 | 已截屏实锤 |
| **D-017** | 2026-12-30 | 阶段 5（前端实时 SSE 进度条） | **运行 9 分钟期间徽章卡死在 `排队中` / `步骤 0 / 4`**，直到终态失败才瞬间跳成 `执行失败 / 步骤 2 / 4`；且实时 SSE 流式框缺少折叠按钮，严重挤压下方 Transcript 视野。 | 中 | 已实测记录 |
| **D-018** | 2026-12-30 | 阶段 5（TDRL 轮次早停） | 配置 `最多 2 轮自修（共 3 次尝试）`，实跑仅完成第 1 轮 + 第 2 轮 `patch_anchor_repair` 后即直接 `invalid_patch_format` 失败，未进入第 3 次尝试。 | 中低 | 已实测记录 |
| **D-019** | 2026-12-30 | 阶段 5（补丁审阅器 UI Bug） | **`查看 Tier-1 隔离 Docker 单测脱敏输出` 按钮点击完全无效**：多次点击仍停留在 `▶` 折叠态无法展开真实 `pytest` 输出（需进后端 JSON 才看到真正的 `KeyError: 'data_quality_status'`）。 | 高 | 已截屏实锤（[05-ac1-diff-reviewer-and-hitl-buttons.png](reports/phase-a-screenshots/05-ac1-diff-reviewer-and-hitl-buttons.png)） |
| **D-020** | 2026-12-30 | 阶段 5（TDRL 轮次展示矛盾） | 实时 Transcript `#5` 显示启动了第 2/3 轮自修，但审阅器「TDRL 有界自修时间轴」与落盘 JSON 仅显示 `tdrl_attempts: 1`、`共 1 轮尝试` 且 `tdrl_stopped_reason` 为空。 | 中 | 已核验 JSON 实锤 |
| **D-021** | 2026-12-30 | 阶段 5（补丁审阅器窄屏溢出） | 在 `1123×805` 视口下，补丁审阅器右上角 `下载 .diff`、`导出离线交接包 ZIP` 及 Docker 单测徽章向右溢出裁剪，需拉宽至 `1366×860` 才显示完整。 | 中 | 已实测记录 |
| **D-022** | 2026-12-30 | 阶段 5（TDRL 报错摘要截断失焦） | 失败摘要只截取了输出前部/中部（全是 `conftest.py` 刷出的 `sqlalchemy` stderr 警告），**把真正决定成败的尾部 `KeyError: 'data_quality_status'` 截丢了**，导致 TDRL 自修与人工排查都被误导成“数据库连不上”；同时 `tests_executed: 2` 再次实锤 D-015（只数了 `2 passed`，没数 `2 failed`）。 | 高 | 已核验 JSON 实锤 |
| **D-023** | 2026-12-30 | 阶段 6（HITL 人工接管 · **P0 阻断**） | **HITL 接管表单缺 `test_targets` 输入框且后端未继承父 run 的 `test_targets`**：在 `stock-tool` 前后端混编仓里点击「人工接管微调」提交正确 `+22/-0` 补丁后，子 run `acrun_5d2b595b4fd2` 因 `test_targets: []` 触发 `pytest` 全仓扫描，误扫 `frontend/e2e/mock_state_test.py` 报缺 `playwright`（`exit_code=2, 0 用例`），导致完全正确的接管补丁在 UI 里永久卡死、无法进入复核放行！ | **P0 阻断** | 已截屏实锤（[06-hitl-takeover-blocked-missing-test-targets.png](reports/phase-a-screenshots/06-hitl-takeover-blocked-missing-test-targets.png)） |
| **D-024** | 2026-12-30 | 阶段 6（HITL 人工接管 UX） | **“人工接管微调”表单不预填父补丁也不继承父 Docker 配置**：点开接管后 `SEARCH/REPLACE 补丁块` 完全空白（名曰微调却要盲手重写），`启用 Tier-1 Docker 单测` 默认取消勾选、`runner` 重置回 `unittest`，且文本框被左侧长标签挤成窄条。 | 中高 | 已实测记录 |
| **D-025** | 2026-12-30 | 阶段 6（四眼复核报错定位） | **复核弹窗遇 409 SoD 拦截直接关闭并只在页顶渲染红条**：当用户在列表下方操作复核时，关闭弹窗后容易看不到顶部的红牌错误提示（宜在弹窗内保留报错或弹 Toast）。 | 低 | 已截屏实锤（[07-hitl-green-and-sod-block.png](reports/phase-a-screenshots/07-hitl-green-and-sod-block.png)） |
| **D-026** | 2026-12-30 | 阶段 7（`04 发布与签收` 布局冗余） | **项目发布页下半部塞满 6 个全局治理/运维重卡片**（`复用模板目录`、`团队与操作员管理`、`法务保全与模式沉淀`、`安全态势与灾备演练`、`AI 员工卡与路由总览`、`模板版本演进与升格`），路由还是 `#/eng-2026-01/admin`，且菜单写的“导出最终交接包”不在本页而在 `03` 页。 | 中 | 已实测记录（列入减法清单） |
| **D-027** | 2026-12-30 | 阶段 7（甲方门户 `/portal/` 文案） | **面向非技术老板的验收门户仍残留技术黑话**：裸入口弹窗出现 `BANDI // INVITE ACCESS`、`FDE`、`?token=`、`纯邀请令牌`、`隔离验收会话`、`本地存储` 等研发术语，违背对老板“零术语说人话”的定位。 | 低中 | 已截屏实锤（[08-client-portal-gate.png](reports/phase-a-screenshots/08-client-portal-gate.png)） |
| **D-028** | 2026-12-30 | 阶段 8（`AC-2` 实时 SSE 流破版） | **实时 SSE 流单行长 JSON 撑爆 1366px 布局**：`fde-ui/src/styles.css:851-854` 的 `.code-preview` 缺 `overflow-wrap: anywhere`，派发 `acrun_32b5ea98bb43`（`AC-2`）时超长单行 JSON 直接横向撑爆视口并裁掉右侧按钮；同轮复现 D-015 与 D-020。 | 中高 | 已截屏实锤（[09-ac2-privacy-gateway-4of6.png](reports/phase-a-screenshots/09-ac2-privacy-gateway-4of6.png)） |
| **D-029** | 2026-12-30 | 阶段 8（DSH 独立交叉审查新发现） | **班底缺乏前端 React/TSX 的 Tier-1 编译验真通道，且 `max_tokens=1200` 锁死本地 8B 全栈输出能力**：`worker_spi.py:828,1089` 硬编码 `max_tokens=1200`；`stock-tool/frontend/package.json` 仅有 `tsc -b && vite build` 无 `test` 脚本，班底 `npm_test` 走 `--offline` 且影子树排除 `node_modules`，无法验证前端 TSX 可构建性。 | 高 | DSH 源码实锤（一期应拆解为“后端小补丁走 8B + 前端走强模型/HITL 接管 + `tsc/vite` 留证 + 班底四眼/打包”） |

---

## 三、班底解决问题时遇见的问题（实时追加）

| 编号 | 发现时间 | 环节 | 遇见的问题与处理过程 | 影响 |
|---|---|---|---|---|
| **P-001** | 2026-12-29 | 环境定位 | 当前 worktree `bandi_kernel_freeze_handover` 下沙箱内执行 `git status` 报 `fatal: not a git repository: (NULL)`（`.git` 文件指向工作区外）。开工涉及隔离克隆/worktree/git 校验时需留意执行边界。 | 需在开工前验证 git/Docker/Ollama 环境 |
| **P-002** | 2026-12-29 | 只读扫描权限 | 沙箱内 `Select-String` 读取 `G:\workagent1\stock-tool\backend\app\services\push_service.py` 及部分子目录偶发 `Access is denied`（而 `read_file` 工具可正常读前 80 行）。 | 已在独立克隆副本 `G:\tmp\bandi-phase-a\stock-tool-trial` 顺利绕开 |
| **P-003** | 2026-12-30 | 本机环境体检 | `bandi.exe` 与预构建前端 `fde-ui/dist`、`fde-portal/dist` 均在主仓 `G:\Agentwork_v2` 下，不在当前 worktree 也不在全局 PATH；`docker.exe` 在 `C:\Program Files\Docker\Docker\resources\bin\docker.exe`（不在默认 PATH）；`G:\Agentwork_v2\.venv\Scripts\python.exe` 拒绝访问，但 `bandi.exe` 可直接运行。 | 调用 `bandi` 需显式注入 Docker PATH、`BANDI_DATA_DIR`、`BANDI_REPO_ROOT` |

---

## 四、人话版运行流水账

- **2026-12-29 · 阶段 0-1**：读完 `v4.3.0` 内核封版交接卡，与老大锁定试炼对象为 `G:\workagent1\stock-tool`。
- **2026-12-29 · 阶段 0-2**：收到真实使用该项目的非技术老板发来的 14 条原始想法 + 验收三句话 + 五条红线。
- **2026-12-29 · 阶段 0-3**：只读核查 `bandi-core v4.3.0` 代码，确认班底当前**做不到**“分析非技术老板原始想法”，记缺陷 **D-001**。
- **2026-12-29 · 阶段 0-4**：只读摸底 `G:\workagent1\stock-tool` 代码（零写入、未读 `.env` 值、未碰 `.venv` 与数据库），梳理出 14 条想法中哪些已有底座、哪些是真空白（最要命的是 `main.py` 只有单口令 `access_token`）、以及 6 个必须在开工前老实交代的坑与替代方案。
- **2026-12-29 · 阶段 0-5**：给老大输出“可直接发给老板的人话版开工前交底回复稿”。
- **2026-12-29 · 阶段 0-6**：收到甲方硬核回复——认“敢说做不到”和“查数型人话助手”，要求补齐**四样开工前置件（报价、工期、一期验收清单、切换与回滚方案）**，并拍板：隐私选 **A（持仓交易绝不出内网）**、10 人起 3 角色 + 唯一超管、加做**一页「队伍页」**、早间推送含现成「今日动不动/动哪只/动多少/错了咋办」一句摘要、一期先用免费微信/企微并附升级告警价目。已只读确认 `quant-lens` 为独立进程、通过**每日 SHA256 只读物理快照**消费 `stock_tool.db`（故可侧挂独立 `team_portal.db` 隔离风险）。记缺陷 **D-002** 与 **P-002**。
- **2026-12-29 · 阶段 0-7**：甲方二次审校并开出 9 笔硬修订（¥24,000 包干/逾期违约、9:15 昨夜结论与 9:26 早盘宝拆两条推、旧口令全部 401 作废、完整自然交易周试用、`team_portal.db` 备份恢复演练、21 项关键数字一项一数且停更红标上首页/推荐页、隐私 A 默认拒绝+白名单+自验脚本交付、3 个月质保与知识产权归属、停用会话口径统一）。已用 PowerShell 精算 `2027-01-04` 起工作日历（把演示验收前移至 `2027-01-22 周五` 以无缝承接 `2027-01-25~31` 完整自然交易周），产出终稿合同附件待老大复核商业条款后发给甲方签字。
- **2026-12-30 · 阶段 0-8（签字锁版）**：读取 `E:\微信数据\甲方确认-乙方第三封-20261229.md`，甲方确认同意 **2027-01-04 开工**，锁定最终版 **20 条验收清单（≥16/20 + 5 红线零踩 + 完整自然交易周 2027-01-25～01-31）**、切换双门禁（演示验收签字 + `quant-lens` 快照校验），并提醒旧口令作废前先拉「谁还在用旧口令」清单。
- **2026-12-30 · 阶段 1-1（隔离副本 + 工具链验真 + 旧口令盘点）**：
  - 在 `G:\tmp\bandi-phase-a\stock-tool-trial` 用 `git clone --no-hardlinks` 建好纯净隔离副本（提交 `09cfe5e`，0 碰原仓、0 碰 `.venv`、0 复制 2.3GB 生产库；含 126 个后端 pytest 文件）；
  - 核实 Docker `29.10.2`（含 `python:3.14-slim` 镜像）、Ollama（含 `qwen3:8b`、`qwen3.5:0.8b`）、Rust `bandi-edge v3.1.0`（587 KiB）全部就绪；
  - 跑 `bandi doctor` **当场抓出 2 个真实缺陷**：`D-003`（不加 `--json` 打印 `status=None` 且隐藏失败原因）与 `D-004`（帮助说“零写入”实际写探针，且在 Windows 可写目录误报 `data_dir_rw: fail`）；
  - 扫清甲方提醒的 **「谁还在用旧口令 `access_token`」清单**：① 后端 `main.py:151,207`（鉴权中间件 + 本机回环首页注入 `localStorage['stockpulse_token']`）、② 前端 `App.tsx` `AuthGate` 与 `api/client.ts:1309`（`localStorage.stockpulse_token` → `Authorization: Bearer`）、③ 三个大屏静态页 `frontend/public/redcon/2026-09-21-bigscreen-L0-stock-v7-dsh.html` / `2026-09-23-bigscreen-today-ops-doubao.html`（用 `ds_token`）/ `2026-10-12-bigscreen-risk-heartbeat-dsh.html`（三档读取 `stockpulse_token` / `?token=` / `ds_token`）、④ 运维脚本 `backend/scripts/dsh_preflight_online.py` 与归档脚本 `scripts/archive/*`、⑤ 测试 `backend/tests/conftest.py` 与 `test_auth_token_inject.py`；⑥ 已核实 `qr.py` 二维码只编码局域网 `http://<LAN-IP>:8765`，**不带旧口令**。
- **2026-12-30 · 阶段 2-1（真实启动班底前后端服务 + 浏览器建项截屏）**：
  - 拉起 `bandi up --profile solo --port 18086 --no-open`，首次踩到 stdout 缓冲看不到 bootstrap 链接（记 **D-005**），加 `PYTHONUNBUFFERED=1` 重启后拿到一次性登录链接；
  - 用真实浏览器打开工作台完成登录，在 UI 里新建了本项目 **`eng-2026-01`**（`stock-tool 团队版一期改造`，L2 客户机密），全程 0 JS 报错、0 HTTP 4xx/5xx，截屏落盘 `01-project-overview.png`；同时亲眼实锤顶部栏按钮竖折 4 行、两排重复快捷按钮、向导三种叫法等 UI 瑕疵（记 **D-006**）。
- **2026-12-30 · 阶段 3-1（Step 1 · Day-1 现场摸底实跑）**：
  - 对隔离副本运行 `bandi discover --engagement eng-2026-01 --workspace G:\tmp\bandi-phase-a\stock-tool-trial --apply --json`；
  - 实测耗时 **757 ms**，扫 1,222 文件，跳过 1 个敏感文件，Rust `bandi-edge` 提取 1,000 符号，0 误报 PII、0 误报注入，发现 1 份 CSV 质量项（115 行 16 空值），写入台账 2 条原始资料与 1 条数据源记录；
  - 暴露真实大仓盲区（记 **D-007**）：1,000 符号截断全被 Python 吃光导致前端 0 符号、漏扫 `AGENTS.md`/`HANDOFF`/`briefs` 导致端口 8000 vs 8765 口径冲突未检出、35 个 FastAPI 路由未抽出 1 个 API 候选；另排查 Docker 沙箱发现默认关闭且裸镜像缺业务第三方依赖（记 **D-008**），已后台构建隔离专用测试镜像 `bandi-verifier:stock-tool`。
- **2026-12-30 · 阶段 4-1（Phase 0 激活 + 事实/ARD 锁版 + 隔离考卷红灯验真）**：
  - 在浏览器 UI 补齐 4 项准入材料激活 `eng-2026-01` 进入 `P1 · 需求/边界`，截屏 `02-ard-and-context-ledger.png`；暴露 `02 资料与需求` 无 Discovery Brief 表单、机会地图错位、原始资料不可点开正文（记 **D-011**）；
  - 实测断网只读 Docker 时暴露 monorepo `backend/` 被 `python -I` 拦截且顶层 `LOG_DIR.mkdir()` 报只读错误（记 **D-009**）；翻出 6 组隐式环境变量才让 UI 识别到白名单工作区 `stock-tool-trial`（记 **D-012**）；
  - 在隔离副本写入甲方一期 B2（停更红标）与 A7（隐私 A 出站网关）共 10 条 TDD 考卷，断网 Docker 实跑确认 **10/10 纯红基线**；在 UI 录入 2 条硬约束事实并锁定首版 ARD v1（`AC-1` / `AC-2`），切到 `03 AI 工位与证据` 截屏 `03-ac-worker-dispatch-ready.png`（记 **D-013**）。
- **2026-12-30 · 阶段 5-1（Step 2 · 本地 8B 沙箱补丁两次真机实跑）**：
  - **首轮 (`acrun_a698cba58f25`)**：`qwen3:8b` 配 `reasoning_effort="low"` 超长思考跑了 **8 分 57 秒**，两轮 JSON 半途腰斩报 `invalid_patch_format`，且不落 `ac_run` 导致接管按钮彻底消失；顺带抓出 Red 阶段报「0 条测试发现真实失败」、徽章卡死 `排队中`、只跑 2 轮早停（记 **D-014 ~ D-018**），截屏 `04-ac1-failed-invalid-patch-format.png`；
  - **次轮 (`acrun_793347bd1768`)**：改配 `reasoning_effort="none"`（单次验证 386 ms 直出正文）重启后重跑，~2 分 20 秒内精准修改 `backend/app/services/daily_brief_service.py`（`+15/-0`），通过 Tier-0 AST/Rust/反作弊锁，断网 Docker `pytest` 实跑 **2/4 通过**（`else:` 分支漏 2 字段报 `KeyError`），截屏 `05-ac1-diff-reviewer-and-hitl-buttons.png`；同时抓出「查看 Docker 输出」按钮点不开、TDRL 轮次矛盾、窄屏按钮溢出、报错摘要把尾部 `KeyError` 截丢（记 **D-019 ~ D-022**）。
- **2026-12-30 · 阶段 6-1（Step 3 · HITL 人工接管 + 铁血四眼 SoD 防自批）**：
  - **UI 接管遇 P0 阻断 (`acrun_5d2b595b4fd2`)**：在 UI 点「人工接管微调」提交正确 `+22/-0` 补丁，但前端缺 `test_targets` 输入框且后端未继承父 `test_targets`，`pytest` 误扫 `frontend/e2e/mock_state_test.py` 报缺 `playwright` 退出（`exit=2, 0 用例`），截屏 `06-hitl-takeover-blocked-missing-test-targets.png`（记 **D-023、D-024**）；
  - **官方 SDK 补传 `docker_test_targets` 一次全绿 (`acrun_d8d0d13ac7b9`)**：11 秒内派生不可变子 run（`parent_run_id=acrun_793347bd1768`、`patch_author_actor=local-lead@bandi.local`），Tier-0 通过，断网 Docker `pytest` **4/4 用例全绿（5,421 ms）**；
  - **UI 实测四眼 SoD 防自批**：刷新 UI 后以同一身份 `local-lead@bandi.local` 点「独立复核通过」，后端当场 **`HTTP 409 Conflict` (`self_review_forbidden`)** 红牌拦截，`导出离线交接包 ZIP` 牢牢锁死禁用，截屏 `07-hitl-green-and-sod-block.png`（记 **D-025**）。
- **2026-12-30 · 阶段 7-1（Step 4 · 独立复核放行 + `apply-pack --worktree` + 甲方门户）**：
  - 独立复核员 `reviewer@stocktool.local` 批准通过并晋升正式 Evidence（`ev-acrun_d8d0d13ac7b9`，AC 覆盖率升至 `1/2 = 50%`）；UI 上 `导出离线交接包 ZIP` 亮起解锁并零报错下载 8,230 B 补丁包；
  - `bandi verify`（`rust_bandi_edge`）5/5 离线验签通过；`bandi apply-pack --git-branch bandi/real-trial --worktree G:\tmp\bandi-phase-a\wt-real-trial` 返回 `exit 0`（`auto_pushed=false`）；
  - **最终铁证**：原隔离副本 `stock-tool-trial` 经 `git status` 核验 **0 字节改动**（`main` 分支未动），`G:\workagent1\stock-tool` 原生产仓零碰；worktree 内精准 `1 file changed, 22 insertions(+)`，断网 Docker `pytest` **4/4 全绿（3.67s）**；
  - 巡检 `04 发布与签收` 与甲方门户 `http://127.0.0.1:18086/portal/`，截屏 `08-client-portal-gate.png`（记 **D-026、D-027**）。

---

## 五、关键节点截图清单（9 张主机实证截屏全部落盘）

| 序号 | 节点 | 截图路径 | 核心见证 |
|---:|---|---|---|
| 01 | 首次登录建项与项目态势总览 | [01-project-overview.png](reports/phase-a-screenshots/01-project-overview.png) | `eng-2026-01` 建项成功；实锤顶栏 `极简引导` 竖折 4 行与底部两排重复按钮（D-006） |
| 02 | Phase 0 激活后 `02 资料与需求` | [02-ard-and-context-ledger.png](reports/phase-a-screenshots/02-ard-and-context-ledger.png) | 激活进 P1；实锤无 Discovery Brief 表单、原始资料藏第 4 Tab 点不开正文（D-011） |
| 03 | ARD 锁版后 `03 AI 工位与证据` | [03-ac-worker-dispatch-ready.png](reports/phase-a-screenshots/03-ac-worker-dispatch-ready.png) | AC-1/AC-2 与白名单仓就绪、L2 正确禁选外部云端；实锤全局复选框错位（D-013） |
| 04 | 首轮 AC-1 `qwen3:8b` 8m57s 失败 | [04-ac1-failed-invalid-patch-format.png](reports/phase-a-screenshots/04-ac1-failed-invalid-patch-format.png) | 实锤长思考腰斩（D-014）、Red 阶段报「0 条测试」（D-015）、失败不落 `ac_run` 致接管消失（D-016） |
| 05 | 次轮 AC-1 审阅器与 HITL 按钮 | [05-ac1-diff-reviewer-and-hitl-buttons.png](reports/phase-a-screenshots/05-ac1-diff-reviewer-and-hitl-buttons.png) | `reasoning_effort=none` 成功产 `+15/-0` 补丁、过 Tier-0、2/4 Docker 通过；实锤报错截断失焦与按钮点不开（D-019~022） |
| 06 | UI 人工接管撞 P0 阻断 Bug | [06-hitl-takeover-blocked-missing-test-targets.png](reports/phase-a-screenshots/06-hitl-takeover-blocked-missing-test-targets.png) | 不可变父子谱系生效；实锤 UI 缺 `test_targets` 误扫 `frontend/e2e/` 阻断接管（D-023） |
| 07 | 4/4 全绿子 run + 四眼 SoD 拦截 | [07-hitl-green-and-sod-block.png](reports/phase-a-screenshots/07-hitl-green-and-sod-block.png) | `acrun_d8d0d13ac7b9` 4/4 Docker 全绿；同人自批被当场 `409 self_review_forbidden` 红牌拦停、ZIP 锁死 |
| 08 | 甲方客户验收门户 `/portal/` | [08-client-portal-gate.png](reports/phase-a-screenshots/08-client-portal-gate.png) | 极简零侧栏隔离门禁生效；实锤弹窗残留 `FDE` / `?token=` / `纯邀请令牌` 研发黑话（D-027） |
| 09 | `AC-2` 隐私 A 网关 4/6 实跑 | [09-ac2-privacy-gateway-4of6.png](reports/phase-a-screenshots/09-ac2-privacy-gateway-4of6.png) | 实锤 D-022 报错头部截断导致 1 行小错未被 TDRL 修掉、D-015 计数漏 `failed`、D-028 SSE 单行 JSON 撑爆页面 |

---

## 六、Step 5 复盘结论：Phase A 真实战场摩擦与减法清单

### 1. 最顺手的 3 个点（内核真硬货，绝不能退化）
1. **铁血四眼 SoD + 离线验签 + `apply-pack --worktree` 全链路丝滑可靠**：同人自批当场 `409` 拦截、未批准前 ZIP 按钮物理禁用；独立复核批准后 1 秒导出 ZIP、`rust_bandi_edge` 5/5 离线验真、`apply-pack --worktree` 一次 `exit 0` 落地到独立分支且原隔离仓 **0 字节改动**、worktree 测试 4/4 全绿。
2. **密级硬门禁与反作弊测试禁改锁真能兜底**：L2 项目在 UI 底层自动灰掉外部云端执行器；无论 AI 跑飞 9 分钟还是补丁测试失败，原工作区始终保持 **0 字节写入**、测试考卷 0 改动。
3. **Rust `bandi-edge` 扫描与离线验签性能极佳**：`bandi discover` 扫 1,222 文件仅 **757 ms**、0 误报 PII/注入；离线 ZIP 验签毫秒级完成。

### 2. 最卡手的 3 个点（`v4.3.1` 最高优先级必修）
1. **HITL 人工接管在真实混编仓直接卡死（D-023 / D-024 / D-016）**：UI 接管表单缺 `test_targets` 输入框且后端不从父 run 继承 `test_targets` 和 Docker runner、不预填父补丁；而且当模型报 `invalid_patch_format` 时连 `ac_run` 都不落盘，接管按钮根本出不来。
2. **真实业务仓开箱门槛极高（D-008 / D-009 / D-012 / D-014）**：`bandi up --profile solo` 没有 `--workspace` / `--enable-docker`，必须翻源码配齐 6 组环境变量；裸 `python:3.14-slim` 跑不动真实 FastAPI/pytest 仓，且 `python -I` + `--read-only` 阻断 `backend/` 子目录与顶层日志目录；Ollama `qwen3` 默认长思考跑 9 分钟腰斩。
3. **排障信息半盲（D-019 / D-022 / D-015 / D-003 / D-004 / D-005）**：「查看 Tier-1 Docker 单测输出」按钮点不开、TDRL 报错摘要把尾部真正 `KeyError` 截丢、Red 阶段把 4 条失败错印成「0 条测试」、`bandi doctor` 人读模式印 `status=None` 且 Windows `data_dir_rw` 误报、`bandi up` 后台不 flush 吞掉 bootstrap 登录链接。

### 3. 应该删掉或简化的 3 处冗余（Phase A 做减法主攻方向）
1. **合并工作台重复入口与重型杂物（D-006 / D-026）**：
   - 删掉 `01 态势总览` 里上下两排重复的快捷按钮（统一「3 步向导 / 离线副驾 / 只读工具」命名与单一入口）；
   - 把 `04 发布与签收` 下半部塞着的 6 个全局治理/运维卡片彻底移出单项目页（归回左侧 `治理 全局治理`），让项目发布页只留「发布快照 / 客户邀请 / 可见性白名单 / 交付包导出」。
2. **大幅折叠 `bandi fde` 74 个扁平 CLI 子命令（D-010）**：按高频交付主干（`init/discover/ard/run/review/pack/apply`）与低频治理子组（`admin`/`ops`/`template`）做二级分组，把默认 `--help` 压到 10 条以内。
3. **精简并理顺「02 资料与需求」与甲方门户文案（D-011 / D-027 / D-001）**：
   - 取消把「原始资料」藏在「交互原型」Tab 下的混排，做成独立可预览正文的资料卡，并明确 `Discovery Brief` 与 `Data Opportunity Map` 的去留（要么并进 `02`，要么在 `solo` 模式直接隐藏减少割裂）；
   - 清理 `/portal/` 面向非技术老板的 `FDE` / `?token=` / `纯邀请令牌` 研发术语，全部换成纯大白话；
   - 明确**不往内核硬塞重型需求聊天引擎**（守住内核简洁），针对 **D-001 / D-002**（非技术老板口语想法分析与开工前置四件套）仅提供极薄的标准 Markdown 导入模板，由外部强对话模型 + 人类顾问完成前置拆解后一键导入台账。


---

## 七、`agent-cast` 跨模型协作复核纪要（2026-12-30）

> 经老大指示，已清除原 `.handoff` 手脑交接契约（更新 `AGENTS.md` 与 `CLAUDE.md`），改用 `agent-cast` 直接联动本机其他 AI 员工协同。

### 1. 调用状态
- **Claude（`claude:07f8a9fc-cbeb-4deb-a7b8-daab4582f95f`，`check` 深度 `high`，耗时 3m30s）**：✅ 完成只读核对，给出 16 条代码事实出入、7 条高危排雷与 27 条班底缺陷三分级。
- **Codex（`task-362`）**：❌ 触发 ChatGPT 账号额度上限（至 03:41 AM 恢复），按 `agent-cast` 纪律不连着重试，待老大决定是否改由 `dsh`（DeepSeek-V4-Pro）或 `grok` 补充复核。

### 2. Claude 揪出的一期真实交付 7 大高危雷（必须写进一期 ARD / AC，绝不能踩红线）
1. **RBAC 必须改「角色 → 路径白名单（默认拒绝）」**：仅锁 `/risk/capital*` 会漏掉 `/risk/dashboard`、`/risk/drawdown`、`/risk/concentration`、`/risk/position-signals`、`/risk/plans*`、`/reports/forecast`（`forecast_service.py:739-742` 读老板真实持仓）与 `/journal` 等私密读写面。
2. **隐私 A 与微信持仓推送冲突**：除 LLM 外，`realtime_alert_service.py:325-332` 与 `position_signal_service.py:269-280` 会把持仓代码/止损价推给第三方微信渠道，需一并脱敏或书面确认老板本人微信例外与字段清单。
3. **新人假钱模拟盘必须独立建在 `team_portal.db`（带 `user_id`）**：老库 `sim_position`/`sim_trade` 无 `user_id` 且在 `stock_tool.db` 内，绝不可复用老表或改老库表结构。
4. **09:26 早盘宝补发推送必须挂 `job_morning_screen` 完成回调**：不可另挂同分钟 09:26 cron，防止并发读到空结果误推「0 入选」。
5. **B2 数据停更红标分两层**：分钟级只读新鲜度巡检（5 类表 `max(date)`/行数，毫秒级落侧挂库）+ 21:00 重健康尺（仓外脚本 `dsh_data_health_check.py` 路径参数化，避免隔离副本天天误红）。
6. **审计哈希链必须 `BEGIN IMMEDIATE` 串行写防并发分叉**；补齐唯一超管保护（禁建第二超管、禁停用自己、登录限速锁定）；`last_seen_at` 节流防 SQLite 写锁拖慢 3 秒响应。
7. **旧口令全废迁移闭环**：同步更新 `App.tsx` 旧 `stockpulse_token` 盲放行逻辑、3 张 `redcon` 静态大屏、`dsh_preflight_online.py` 与 `conftest.py`（改测试会话夹具，不靠 `access_token=""` 绕鉴权）。

### 3. 27 条班底缺陷 `v4.3.1` 处置三分级（Claude 共识）
- **立刻修（13 条阻断/误导）**：`D-023`、`D-024`、`D-016`、`D-019`、`D-022`+`D-015`、`D-003`+`D-004`+`D-005`、`D-008`+`D-009`+`D-012`、`D-014`。
- **排后修（7 条）**：`D-007`、`D-017`、`D-018`、`D-020`、`D-021`、`D-025`、`D-006`（重复 POST & `aria-pressed`）。
- **做减法删/折叠（7 条）**：`D-001`、`D-002`、`D-006`（重复按钮/命名）、`D-010`（74 扁平 CLI 折叠）、`D-011`、`D-013`、`D-026`、`D-027`。


### 4. DSH（DeepSeek-V4-Pro，`dsh:7b0a3d95-6eea-4202-af2d-2b83b8a5a149`，6m44s）独立交叉审查增补结论
- **与 Claude 100% 独立收敛的 7 大共识**：RBAC 改默认拒绝白名单、隐私 A 须堵微信/企微持仓推送（并补值层审计）、新人模拟盘独立落 `team_portal.db`、09:26 推送挂 `job_morning_screen` 回调且统一旧 `push_dedup.json`、B2 拆轻量新鲜度巡检+重健康尺、审计哈希链 `BEGIN IMMEDIATE` 串行写、旧口令迁移覆盖 `App.tsx`/3 张 `redcon` 大屏/`e2e`/`dsh_preflight_online.py`/`conftest.py`。
- **DSH 额外深挖的 4 个独到硬核点**：
  1. **直接进 `bandi-core` 源码钉死了 `v4.3.1` 必改行号**：`PatchDiffViewer.tsx:58-62,386-424`（D-023/D-024）、`worker_runtime.py:891-896` 缺 `persist_ac_run_record`（D-016）、`worker_spi.py:828,1089` 硬编码 `max_tokens=1200`（D-014）、`worker_spi.py:976-991` 头部截 400 字符（D-022）、`patch_docker_runner.py:71,369-371` 漏数 `failed`（D-015）、`styles.css:851-854` 缺 `overflow-wrap: anywhere`（D-028）；
  2. **揪出全新盲区 D-029**：`stock-tool/frontend/package.json` 只有 `tsc -b && vite build` 无 `test` 脚本，且班底影子树排除 `node_modules`、`max_tokens=1200` 锁死本地 8B 输出，班底目前缺乏前端 TSX 编译验真通道；
  3. **月度 AI ¥100 硬上限计量隐患**：`llm_service.py` 目前只返回文本不解析 token usage，且有多次重试/多供应商回落，须在每次 HTTP 出站前 fail-closed 拦截并覆盖重试；
  4. **旧 watchdog 与端口清理**：`scripts/watchdog.py:26` 硬编码生产根，应直接参数化改现有 watchdog，不要另起第二套并行 watchdog 抢锁；另提醒 `morning_screen` 在零入选时直接 return 不推，需补「闸门拦截，早盘宝 0 入选」分支（对应甲方 C2）。


### 5. 老大拍板与 `v4.3.1` 实战止血包启动（2026-12-30 01:53）
1. **隐私 A 微信例外口径锁定**：允许**老板本人微信（`boss_only` 通道）接收持仓预警**；员工通道严禁透出老板持仓；外部云端 AI/LLM 严格执行默认拒绝 + 公开白名单。
2. **先修 `bandi-core v4.3.1` 实战止血包**：修清卡脖子缺陷（`D-023/D-024`、`D-016`、`D-014`、`D-015/D-022`、`D-003/D-004/D-005`、`D-006/D-013/D-028`、`D-027`）并严守全部 7 个核心文件行数预算，重编前端与 Rust `bandi-edge`、重启班底复验 `AC-2`，随后全流程走 `v4.3.1` 班底真实交付 `stock-tool` 一期 20 条验收清单。


---

## 八、`bandi-core v4.3.1` 实战止血包交付与真机复验战果（2026-12-30）

### 1. 本轮 `agent-cast` 双员施工与我亲跑复核总账
- **Wave 1（后端 7 项 · 出自 Claude `claude:b852dc7c-1ced-449d-9903-4fed945b8ea0` · 已亲跑验真）**：
  - `D-023/D-024`（`patch_takeover.py` 自动继承父 `runner` 与 `test_targets`）、`D-015`（`patch_docker_runner.py` 计数含 `failed`/`error`）、`D-022/D-020`（`worker_spi.py` 报错摘要取尾部 360 字符 + TDRL 每轮轨迹不丢）、`D-014`（`max_tokens=3072` + `qwen3` 默认 `reasoning_effort=none`）、`D-016`（`ac_worker.py` `persist_failed_patch_run` + `worker_runtime.py` +1 行落盘失败 `ac_run`）、`D-003/D-005`（`bandi_cli.py`/`server_entry.py` doctor 状态与明细 + `PYTHONUNBUFFERED=1`/flush）、`D-009`（monorepo 顶层子目录自动进 `sys.path`）。
  - 亲跑证据：`pytest tests/unit/test_v431_phase_a_field_fixes.py` **9/9 全绿**（Claude 反向验证回退 9/9 红）；制度层 `verify.py --level policy` **5/5 通过**；契约 `check_contract_drift.py` **48/48 一致**；`audit_legacy_retirement.py` **`ok: true`**。
- **Wave 2（前端 UI 减法 + 甲方门户白话化 + Rust Doctor · 出自 DSH `dsh:1413225d-49bc-4517-83e9-82ef5661353e` · 已亲跑验真）**：
  - `PatchDiffViewer.tsx` 补齐接管/升级抽屉 `docker_test_targets` 输入框 + 自动继承父 Docker 配置 + 父补丁草稿自动预填；
  - `styles.css` / `App.tsx` / `OverviewView.tsx` / `ListView.tsx`：顶栏 `极简引导` 横排单行 + `aria-pressed="true"`、全局复选框左对齐横排、`.code-preview` 自动折行防 SSE 撑爆、删重复快捷按钮统一「3 步向导」、复核失败同步弹 Toast；
  - `PortalAuthGate.tsx`：甲方门户去研发黑话改为纯中文大白话；
  - `rust/bandi-edge/src/doctor.rs`：强化路径元数据与探针清理并输出精确 `io::ErrorKind`，30/30 `cargo test` 通过，575 KiB `< 650 KiB`；真跑 `bandi doctor` 与 `bandi-edge.exe doctor` 均 **`[PASS] data_dir_rw`、`status=PASS`、`exit 0`**。
  - 亲跑证据：前端体积 `fde-ui 110,090 / 117,760 B`、`fde-portal 84,213 / 87,040 B`（`check_frontend_budgets.mjs ok: true`）；全部 7 个核心文件行数预算严格达标（`patch_sandbox 648/650`、`ac_worker 697/700`、`worker_runtime 1348/1350`、`fde_routes 915/920`、`http_api 910/950`、`AcWorkerPanel 543/550`、`fde-portal/App 596/600`）；57 项定向回归全绿（1.58s）。

### 2. 真机浏览器复验（第 10 张截屏）与新暴露 2 条尾部缺陷（D-030 / D-031）
- **截屏 10**：[10-v431-verified-ac2-hitl-6of6-green.png](reports/phase-a-screenshots/10-v431-verified-ac2-hitl-6of6-green.png) —— `v4.3.1` 无需手动设 `PYTHONUNBUFFERED=1` 即吐出 bootstrap 链接；顶栏单行不折行、复选框左对齐横排、重复按钮已清理、`/portal/` 纯中文大白话生效；并在 UI 接管抽屉自动继承 `pytest` + `test_a7_privacy_gateway.py` + 预填父补丁，**纯 UI 一次跑出 `AC-2`（`acrun_b43fa0a2a26b`）6/6 Docker 全绿（12,469ms）**，随后经独立复核员 `reviewer@stocktool.local` 批准并晋升正式 Evidence（`ev-acrun_b43fa0a2a26b`，首版 ARD 覆盖率达成 **2/2 = 100%**）且 `bandi verify` 5/5 离线验签通过！
- **新抓到 2 条实战尾坑（记入台账）**：
  - **D-030（UI 体验）**：HITL 接管抽屉的 `只读工作区` 默认填 `.`（当前项目受管目录）而非自动带出父 run 使用的白名单工作区（如 `allowed:1:08839d80`），不手动改会报 `search_not_found`。
  - **D-031（P1 · Windows `autocrlf` 假 `base_drift` Bug）**：在 Windows 下工作树文件若为 CRLF（`\r\n`）而 Git 索引内为 LF（`\n`），`bandi apply-pack --worktree` 因强制 `-c core.autocrlf=false` 检出 LF 文件，导致与沙箱阶段对 CRLF 工作树计算的 `base_sha256` 不一致，误报 `base_drift` 并回滚（对 `privacy_gateway.py` 实锤复现）。
  - **D-030 & D-031 已于同日补清闭环（出自 Claude `claude:b3c6aab1...` + 我补全 Windows 混合行尾适配并亲跑验真）**：`PatchDiffViewer` 接管/升级抽屉已优先默认选中首个外部白名单代码仓并改为下拉选择（`fde-ui 110,094 / 117,760 B`）；`patch_git_apply.py` 已兼容纯 CRLF↔LF 与 Windows 混合行尾（同时保持 1 字节内容篡改必报 `base_drift` 阴性对照通过）；实测重跑 `AC-2` 补丁包 `bandi apply-pack --worktree` 返回 **`exit 0`**（`eol_adapted_files: {"backend/app/services/privacy_gateway.py": "lf"}`），worktree 断网 Docker `pytest` **6/6 全绿（2.58s）**！


---

## 五、Phase 1 全量真实交付（AC-3～AC-8 + 盲审双加固）与新增班底缺陷台账（2026-12-30）

### 5.1 新增发现的班底缺陷与外部环境坑

| 编号 | 类别 | 发现环节 | 现象与根因 | 处置与产品改进建议 |
|---|---|---|---|---|
| **D-032** | 班底 CLI 能力缺口 | 推进 `AC-3` 自动化派单时 | `bandi fde ac-dispatch` / `ac-job-start` 的 CLI `--mode` 仅含 `{deterministic_workspace_check, local_readonly_loop, external_cli_receipt}`，**缺失 `local_patch_proposal`、`--docker-runner`、`--docker-test-targets`**，且无 CLI `ac-takeover` / `pack-export` 子命令（仅 HTTP API / Web UI 可用） | 本次通过班底官方 Python 内核（`ac_worker` / `patch_takeover` / `patch_handoff_pack`）+ Web UI 实跑走完；后续 v4.4 应在 CLI 对齐暴露 `local_patch_proposal` 与 `ac-takeover` |
| **D-033** | 本地 8B 模型 + Monorepo 提示词缺口 | `AC-3`（`acrun_d2289504bf10`）实跑 `qwen3:8b` | ① 面对 `backend/app/...` monorepo，本地 8B 首轮漏写 `backend/` 前缀报 `search_not_found`；② 第 2 轮尝试一次创建 3 个全新服务文件时触发 4 步只读工具循环硬熔断（`retry_local_error`）。**同时实测验证 `D-016` 与 `D-030` 已修好**：0 文件失败 run 完整落盘且 HITL 接管抽屉自动选中 `stock-tool-trial` | 通过班底官方 HITL 接管（`takeover_ac_run_patch`）闭环；后续应把 monorepo 路径提示注入 prompt 并支持按任务复杂度放宽 `max_steps` |
| **D-034** | 沙箱单补丁行数上限 | `AC-3` 首次 HITL 接管 | `patch_sandbox.py` 硬上限 `MAX_DIFF_CHANGED_LINES = 800`（首次 3 个新建模块共 1,021 行被拦）；新建多模块或前端整页升级极易触发 | 本次拆清精简并分片为多个单补丁（每片 ≤8 文件、≤800 行）逐片过沙箱与四眼复核；后续可支持同一 AC 下多子补丁串联或配置 L2 弹性阈值 |
| **D-035** | 沙箱单文件 512 KiB 静默跳过与误导报错 | `AC-8` 修改 `2026-09-21-bigscreen-L0-stock-v7-dsh.html`（1.07 MB） | `create_clean_shadow_copy` 静默跳过超过 `MAX_SINGLE_FILE_BYTES = 512 KiB` 的文件（计入 `skipped_large`），但 `apply_edits_to_shadow` 不知该文件因过大被跳过，直接抛**误导报错**「未找到精确匹配的 search 锚定块」而非「文件超过 512 KiB 沙箱上限」 | 严守不绕过班底原则，未手工修改 1.07 MB 旧 L0 大屏 HTML（在甲方诚实清单如实注明，心跳大屏 31 KiB 已通过班底迁移）；后续 `apply_edits_to_shadow` 应检查 `skipped_large` 并给出精确提示 |
| **P-004** | 目标项目依赖声明不全 | `AC-4` 导入 `app.main` 跑断网 Docker 单测 | 客户仓库 `backend/pyproject.toml` 未声明历史上直接装进生产 venv 的 `akshare`/`pandas`/`numpy`/`scipy`/`tushare`/`pandas-ta-classic`/`optuna`，导致初始 `bandi-verifier:stock-tool` 镜像报 `ModuleNotFoundError` | 扫描 `backend/app` 全部三方 import 后，在隔离 `stock-tool-venv` 与 `bandi-verifier:stock-tool` 补齐全部运行依赖并配置只读容器内 `/tmp/data/stock_tool_test.db` 环境变量，零污染宿主机与生产 venv |

### 5.2 一期真实交付全链路台账（8/8 = 100% AC 覆盖）

- **交付分支**：`G:\tmp\bandi-phase-a\stock-tool-trial` 分支 `phase1-delivery`（`main` 与生产 `G:\workagent1\stock-tool` 零改动；`backend/app/models/` `git diff` 为空，`quant-lens` 零损伤）。
- **班底 10 条四眼核准证据（8/8 = 100% AC 覆盖）**：
  1. `AC-1`：`ev-acrun_d8d0d13ac7b9`（B2 `apply_dq_gate`，4/4 PASS）
  2. `AC-2`：`ev-acrun_b43fa0a2a26b`（A7 `privacy_gateway` 递归白名单，6/6 PASS）
  3. `AC-3`：`ev-acrun_bb126d8414f1`（W1+W2-A 侧挂库 `team_portal.db`、鉴权、并发哈希链、模拟盘、14 份在线备份与恢复演练，7/7 PASS）
  4. `AC-4`：`ev-acrun_27cddbd80b83`（W2-B+W3 默认拒绝 RBAC、旧口令全废 401 与首页零注入、老板队伍页与秒踢，6/6 PASS）
  5. `AC-5`：`ev-acrun_a9e8ea757b27`（W4 21 项单数五要素溯源 + B3 下钻 + 5 类核心源轻量只读新鲜度红标 + 健康尺参数化，7/7 PASS）
  6. `AC-6`：`ev-acrun_edb45511450e`（W6 隐私 A 值层防夹带 + `llm_service`/`daily_model_judgment` 收口 + 老板微信 `boss_only` 例外 + 甲方自验脚本 `scripts/verify_privacy_a_egress.py`，10/10 PASS）
  7. `AC-7`：`ev-acrun_e8ea0fd79559` + 盲审加固 `ev-acrun_9174fbb6d294`（W5 早间双推 + 断网去重补推 + `push_service` 阻断企微推持仓 + `scheduler` 09:15/15m 接线 + ¥50/¥100/¥150 `BEGIN IMMEDIATE` 原子封顶 + `ask_claude`/正文层隐私加固 + DQ 5 分钟 TTL + `pct_5d` 真列读取 + `watchdog.py` 参数化）
  8. `AC-8`：`ev-acrun_dd68696068a7` + E2E 加固 `ev-acrun_169152cb58d4`（W3+前端登录页、角色隔离顶栏、老板队伍页、新人隔离练手页、21 项溯源与 B3 下钻弹窗、首页/推荐页停更红标、`daily_brief` fail-closed、真实公开导出、`scripts/bootstrap_boss_account.py`、修复 `.topbar` 遮挡与登出复位视图与老板持仓独立秒载，`tsc -b && vite build` 1.17s 零报错）
- **双模型盲审归因**：
  - `agent-cast` **Claude**（`claude:710e5afd-4494-4c1b-9d1e-788401d88086`）与 **DSH**（`dsh:1db5a8f7-0b77-4fa3-97b2-5efb407c51b1`）独立只读审查全部 32 个文件，均确认默认拒绝 RBAC、老库零改动、无硬编码密钥与 `quant-lens` 零损伤，并揪出 8 项真实接线/并发/隐私/引导缺口——全部由我逐行核实并补写 8 条先红后绿回归单测，经班底沙箱双补丁 100% 收口闭环。
- **总验证结果**：
  - 全量 9 个 Phase 1 后端测试文件断网 Docker 联跑：**`42 passed in 22.32s`**；
  - 独立客户端隐私 A 脚本 `scripts/verify_privacy_a_egress.py`：**`6/6 PASS`**；
  - 班底 `GoLivePacket (status=ready)` 已保存，离线单文件交接报告 `G:\tmp\bandi-phase-a\deliverables\bandi-eng-2026-01-handover-report.html` 离线验签 **`verified: true`**；
  - 7 样甲方交付物已落盘于 `G:\tmp\bandi-phase-a\deliverables\`，20 张真实关键节点截屏归档于 `docs/reports/phase-a-screenshots/`（`01`～`20`）。

- **D-036（04 发布与签收页就绪度假绿提示）**：在 `04 发布与签收` 页面，当全部 10 条证据仍处于默认 `internal`（`客户可见有效证据 0 条`）且尚未发布客户版本时，顶部进度条却已显示 **`100% 验收就绪`** 与 **`✓ 上线交付包就绪`**，容易误导操作员直接把空客户门户发给客户。后续应在 `ready` / 顶部就绪度检查中增加「至少 1 条（或全部 AC 对应）客户可见证据 + 已发布客户门户快照」强提示。
- **D-037（客户邀请链接端口硬编码错位 `18087` vs 实际端口 `18086`）**：在 `bandi up --port 18086` 下签发客户一次性邀请（`inv_abe3153305df3edb`）时，后端生成的链接默认端口写死为 `18087`（`http://127.0.0.1:18087/portal/?token=...`），而非当前实际监听端口 `18086`（或 `request.base_url`）。操作员直接复制发给客户会打不开（需手动把 `18087` 改成 `18086` 或 `BANDI_PORTAL_PUBLIC_URL` 显式配置）。
- **D-038（Solo 本地演示态未配置 OTP 通道时，客户门户 Go-Live 在线签字受阻）**：客户端门户登录成功后，8 条 AC 的逐条「批准/驳回」与 10 条证据查看均正常可用，但最终 Go-Live 双签区域提示「`OTP 通道未配置，暂不能在线完成 Go-Live 批准，请联系 FDE`」。安全上属合理 fail-closed，但在 `solo` 演示配置下应提供清晰引导（说明如何配置本地/邮件 OTP 通道，或明确区分「阶段演示验收逐条签认」与「最终 Go-Live 双签」）。

### 5.3 真实「客户门户打回」闭环压测新暴露的班底缺陷（2026-12-30 · 甲方实机打回 B2）

> 场景：甲方演示实测后在客户门户正式批准 `AC-2/3/4/6`，并明确**驳回 `AC-1`、`AC-5`、`AC-8`**（因 B2 在 `stale` 态下首页今日决策/当天决策台/daily-brief conclusion 仍残留候选与建议仓位）。

| 编号 | 严重度 | 现象与根因 | 处置与产品改进建议 |
|---|---|---|---|
| **D-039** | **严重（P0）** | **客户打回 3 条 AC 后，FDE 控制台完全失明且继续亮「100% 验收就绪 / 上线包已就绪」假绿灯**。客户门户 `POST /api/portal/approvals/ac` 成功写入审批账与 `signoff.recorded` 事件，但 FDE 侧 `01 态势总览`、`03 AI 工位与证据`、`04 发布与签收` 与 `待我处理` 刷新后完全不展示客户驳回记录与意见原文，顶部依然显示 `100% 验收就绪`、`✓ 验收证据全覆盖`、`✓ 上线交付包就绪` | 必须把客户门户 AC 驳回事件反向投影到 FDE `bootstrap`/`readiness`/`trace`：任一 AC 最新客户结论为 `rejected` 时，`readiness` 自动降级阻塞、待办顶置红标并展示客户驳回原文 |
| **D-040** | **高（P1）** | **缺少「客户打回 → 作废关联旧证据 → 一键带驳回上下文重修」闭环**。顾问无法在 FDE 控制台查看客户打回原因并一键触发整改，只能靠线下读客户反馈后手工执行 `bandi fde evidence-invalidate` 逐条作废旧证据，再手动派单重修 | 在 FDE 控制台为被客户驳回的 AC 提供「一键作废旧证据并带客户驳回原因派生重修 AC Run」按钮，自动把客户打回原文注入 `context_prompt` |
| **D-041** | **中（P2）** | **客户门户 AC 卡片不回显驳回原因原文，且确认弹窗截断长备注**。客户点驳回并归档后，卡片只显示 `已驳回 · 签署人 · 时间 · 含义`，看不到刚写的具体整改意见 | 在客户门户 AC 卡片展开/折叠展示完整审批备注，弹窗预览区支持滚动换行而非截断 |
| **D-042** | **低（P3）** | **客户门户已决 AC 按钮未禁用 & 概览 KPI 未突出「已驳回 N 项」**。弹窗声明不可撤销，但已决卡片的批准/驳回按钮仍可点击；`01 项目概览` 只统计 `待我批准 1`，未以红标突出 `已驳回 3 项` | 对已决 AC 置灰或改标「重新审议（需新快照）」，在 `01 项目概览` 增加「已驳回 N 项」醒目红标卡片 |
| **D-043** | **高（P1）** | **重发布新快照后，全局 `snapshot_sha256` 粗粒度重审误伤未改动的已批准 AC**。本次仅重修 `AC-1/5/8` 并发布新快照 `72369a3c57613968...`，客户此前已批准且条文与证据均未作任何变动的 `AC-2`、`AC-3`、`AC-4`、`AC-6` 却全部被降级为 `内容已更新 · 需重审`，概览 KPI `待我批准的验收标准` 从 `1` 暴涨回 `8`，迫使甲方老板重复逐条重签（注：旧驳回 `AC-1/5/8` 自动解锁重审且保留历史审计留痕属于正确设计） | 重审失效判定应从全局 `snapshot_sha256` 细化为**单条 AC 内容指纹 + 该 AC 关联的有效证据哈希集合**；未发生变化的已批准 AC 应保持 `已批准` 状态，仅将被驳回或证据/条文实际变更的 AC 标为 `内容已更新 · 需重审` |
| **D-044** | **低（P3）** | **客户门户与离线 HTML 交接报告的证据总数口径不一致（`9` vs `13`）**。4 条旧证据作废并发布新快照后，客户门户 `03 交付证据` 显示 `9 有效 / 9 总计`（完全隐藏作废项），但 `bandi fde handover-report` 导出 JSON 返回 `client_evidence_count: 13`、HTML 第 4 节标题写「共 13 条」（表内混排 9 条绿色 `有效` + 4 条红色 `已作废`） | 保留审计透明度的同时统一两处口径：JSON 与标题显式拆为 `有效 9 条 / 历史已作废 4 条（总计 13 条）`，客户门户可选折叠查看历史作废留痕 |

#### B2 客户打回 → 班底全流程整改重修 → 再发布闭环记录

1. **旧证据显式作废**：通过 `bandi fde evidence-invalidate --by local-lead@bandi.local` 逐条作废 4 条旧证据（`ev-acrun_d8d0d13ac7b9`、`ev-acrun_a9e8ea757b27`、`ev-acrun_dd68696068a7`、`ev-acrun_169152cb58d4`），`bandi fde trace` 真实跌落至 `5/8`（`AC-1/5/8` 未覆盖）。
2. **先红后绿回归基线**：新增 `backend/tests/test_b2_deep_recommendation_block.py` 并冻结于 `phase1-delivery`（`5e10a0d`），断网 Docker 首跑确认 2/2 变红（`B2_DEEP_RED_EXIT=1`）。
3. **3 轮班底标准整改闭环（全过 Tier-0 + 断网 Docker + 四眼复核 + `ac-promote` + `verify` + `apply-pack`）**：
   - `AC-1` → **`ev-acrun_59b222ed16a1`**：`daily_brief_service.apply_dq_gate` 彻底覆盖 `conclusion` 清除 `建议仓位40%（较重仓位）` 残留并清空 `directions`；同步修复 `trade_calendar.py` 兼容新版 `ak.calendar_trade_date_hist_sina` 与工作日兜底，消除复盘页 5s 报错与卡骨架屏。
   - `AC-5` → **`ev-acrun_88c291f27c6e`**：全站推荐接口（`dashboard.py` 5 路由 + `morning.py` + `tail.py` + `reports.py`）接入 B2 深度停推阻断，`stale` 态返回空候选与 `recommendation_blocked=true`，`ok` 态自动恢复。
   - `AC-8` → **`ev-acrun_c5b035a661d7`**：前端 `DecisionCard`、`DashboardToday`、`ReportPage`、`MarketOverview`、`TeamPortalPanels` 在 `stale` 态整块替换为 `🚨 数据缺失/停更，今日不算数，已暂停推荐`，不再渲染候选/仓位/止损文案；`tsc -b && vite build` 1.32s 零报错。
4. **全量验证与新快照重发布**：
   - 断网 Docker 全量 10 套 Phase 1 后端单测：**`44 passed in 26.27s`**（0 failed）；
   - `bandi fde trace` 恢复 **`8/8 = 100%`**；Go-Live 包更新为 9 条最新有效证据；
   - 班底 `04 发布与签收` 切 3 条新证据为 `client` 并发布新不可变快照 **`72369a3c57613968d59c9ca834d531bf21b9f8fc21e6f266d893e6b5116f007d`**；
   - 离线交接报告重新导出并通过验签（`verified: true`，`report_sha256=d91b4a4c93df86f80a9eaca0b2c176afc8e6b03fe93321d0ed70a6028130b672`）；
   - 真机 `http://127.0.0.1:18765` 浏览器双态实测通过（`stale` 三页深度阻断 `25`～`27` + 切回 `ok` 复盘无骨架屏 & 首页恢复 `29`～`30`），30 张全流程实机截图已归档于 `docs/reports/phase-a-screenshots/`（`01`～`30`）。

### 5.4 `v4.3.2` 当场闭环修复 8 项客户打回与门户缺陷（2026-12-30）

> 经老大同意，在等待甲方演示复验期间已一次性完成 `D-036`、`D-037`、`D-039`、`D-040`、`D-041`、`D-042`、`D-043`、`D-044` 全部 8 项热修复，并通过全部门禁与 `eng-2026-01` 真机复验（零破坏既有单测、零新增 PG 表、零触碰 `vendor/**`）：

| 编号 | 修复落点 | 验证证据 |
|---|---|---|
| **D-043** | `v2/portal/snapshots.py` 新增 `ac_content_fingerprint` + `load_snapshot_for_engagement`；`v2/portal/readiness.py` `resolve_ac_decision` 与 `v2/portal/http_api.py` 共享单源：同版 ARD 局部重修其他 AC 证据时，未变动的已批 AC 保持 `approved (inherited=True)`、未解决驳回绝不被洗白；ARD 升版或该 AC 条文/证据变化必触发 `outdated` | `test_v432_client_rejection_loop.py` + `eng-2026-01` 真机 [31_v432_portal_per_ac_fixed.png](reports/phase-a-screenshots/31_v432_portal_per_ac_fixed.png)（`AC-2/3/4/6` 恢复绿色 `已批准·内容未变沿用`，概览待批从 `8` 降回准确的 `4`） |
| **D-039** | `v2/portal/readiness.py` 新增只读 `client_ac_feedback`（保持 `client_readiness` 精确键集不变）；`v2/fde/api.py` 加入 `client_ac_rejected` 放行阻塞项与每条 AC 客户状态/驳回原文；`v2/fde/portfolio.py` 发射 P0 告警；`fde-ui` `NextActionBar` / `OverviewView` / `ReleasePanel` / `AttentionInboxView` 全面取消假绿灯并置顶展示客户驳回原因 | `test_v432_client_rejection_loop.py` + `eng-2026-01` 真机 [32_v432_fde_overview_fixed.png](reports/phase-a-screenshots/32_v432_fde_overview_fixed.png)（验收标准列表实时显示 `待客户重审` / `客户已批`） |
| **D-040** | `v2/console/fde_routes_delivery.py` 新增 `POST /api/fde/engagements/{eid}/ac/{ac_id}/prepare-rework`；`fde-ui` `OverviewView` → `App` → `EvidenceView` → `AcWorkerPanel` → `AcBatchLauncher` 打通「一键作废旧证据并带客户驳回原因跳转 AI 工位重修」 | `test_d040_and_d037_http_prepare_rework_and_solo_portal_base_url` PASS（仅作废目标 AC 旧证据、幂等复调不报错、自动生成含驳回原文的重修指令） |
| **D-041 / D-042** | `v2/portal/http_api.py` `_approval_view` 回传客户 `comment`；`fde-portal` 卡片回显 `驳回原因 / 审阅备注`、弹窗移除 `.slice(0, 80)` 截断并可滚动换行、已决 AC 禁用按钮、概览新增红标 `已驳回验收标准` KPI 卡；同步将 `AcRow` 抽至 `portalPages.tsx` 保住 `App.tsx < 600 行` 模块化门禁 | `test_portal_static.py` + `test_fde_v15_metallic_ui_workflow_portal.py` + 真机 [31_v432_portal_per_ac_fixed.png](reports/phase-a-screenshots/31_v432_portal_per_ac_fixed.png) |
| **D-044** | `v2/fde/handover_report.py` 拆分 `client_valid_evidence_count` 与 `client_invalidated_evidence_count`，HTML 第 4 节标题对齐为「当前有效 9 条 · 历史已作废 4 条 · 合计 13 条」 | `test_d044_handover_report_splits_valid_and_invalidated_client_evidence` PASS + 重新导出验签 `verified: true`（`8f501695025729df...`） |
| **D-036 / D-037** | `NextActionBar.tsx` 在未发布/0 客户可见证据时改标「内部覆盖·待发」；`ReleasePanel.tsx` 增加 0 客户可见证据强警告；`v2/bandi_cli.py` `solo` 同端口自动注入 `BANDI_PORTAL_BASE_URL=http://{host}:{port}` 且 `fde_routes.py` 优先读取该环境变量（无变量时保底 `18087` 兼容双端口） | `test_console_fde_admin.py` 16/16 + `test_v432_client_rejection_loop.py` 5/5 + `check_frontend_budgets.mjs` (`fde-ui` 110,634 B / `fde-portal` 84,602 B) + `check_contract_drift.py` 48/48 + `verify.py --level policy` 5/5 + `audit_legacy_retirement.py` ok 全绿 |

### 5.5 演示验收正式签字（40% 里程碑）与新暴露的产品模型缺口（2026-12-30）

- **甲方演示验收复验全票通过**：`s5_banner` 8/8、`s5b` 通过、深查 15/15、旧口令 12/12、张三 18/18、老板 29/29、交付物 04 对账通过；甲方正式签字并按合同释放 40%（¥9,600）里程碑款项。
- **班底归档状态**：客户门户已正式归档 `AC-1`、`AC-5`、`AC-8` 批准（加上沿用的 `AC-2/3/4/6`，共 **`7/8` 已批准**），**诚实保留 `AC-7` 为 `待批准`**（早间双推/补推、自愈、完整交易周试用、`quant-lens` 校验、切换/回滚、老功能回归、恢复演练、收盘后带数据复盘正文全部留待下一阶段实测）。截屏归档：[33_demo_signed_portal_7of8.png](reports/phase-a-screenshots/33_demo_signed_portal_7of8.png) · [34_demo_signed_fde_overview.png](reports/phase-a-screenshots/34_demo_signed_fde_overview.png)；离线交接报告重导验签 `verified: true`（`1dbcbbadebd12dbf...`）。
- **新发现的班底产品模型与体验缺口**：
  - **`D-045`（P2 · 缺少「分期里程碑签收」对象）**：真实 B2B FDE 项目普遍按合同分期签收（如「演示验收 40%」→「试用周终验 30%」），但班底目前只有「逐条 AC 批准」和「最终 Go-Live 双签」两层，缺少一等的 `MilestoneSignoff`（阶段里程碑签收单，可绑定 AC 子集与回款节点），导致演示验收签字后只能借 AC 审阅备注与外部文档记账。
  - **`D-046`（P3 · 轻度样式瑕疵）**：① FDE `01 态势总览` 窄于 ~1000px 视口时，AC 文案里的长连续英文标识（如 `recommendation_blocked=True`）需加 `overflow-wrap: anywhere` 避免与右侧状态标轻度拥挤；② 门户提交批准后的右上角 Toast 持续时间可略缩短或避开操作区。
  - **`D-047`（P1 · 老大点出核心产品缺口：缺少 FDE ↔ Client Portal 内置结构化双端通信/自动信件机制）**：当前所有阶段沟通、打回说明、规则变更与验收汇报仍靠老大在微信里「人肉传话」转发给双方，极大削弱了给甲方部署客户验收 Portal 的价值。后续（阶段二终验后专题设计）应在班底 FDE 端与客户门户间建立原生双端收发信/消息盒，支持按项目进展与门禁事实自动草拟人话信件并由 FDE/客户在门户内直发留痕、自动关联到 CR/AC/快照。

### 5.6 甲方变更单（CR）实战压测与阶段二终验前置全量闭环（2026-12-30）

#### 1. 班底变更请求（CR）真实流程压测新暴露的 2 项缺陷（`D-048`～`D-049`）
> 场景：甲方要求取消单独一周试用（删 C5，20→19 条，集中单交易日真实时点终验）。我们在客户门户正式提交 `cr_478b66db62d6d89476088617`（HTTP 201），在 FDE 控制台完成 `normal` 风险评估（HTTP 200 → `pending_approval`，截屏 [35_cr_fde_assessed.png](reports/phase-a-screenshots/35_cr_fde_assessed.png)），回门户准备批准时撞出真实流程死锁（截屏 [36_cr_portal_sod_deadlock.png](reports/phase-a-screenshots/36_cr_portal_sod_deadlock.png)）：

| 编号 | 级别 | 现象与根因 | 改进建议 |
|---|---|---|---|
| **D-048** | **P1 高** | **单老板客户场景下 CR 四眼自审拦截造成流程死锁**。小微客户只有 1 位业务老板（`boss@stocktool.local`）时，老板自己在门户提 CR → FDE 评估完 → 门户强拦「`本人提交的 CR 不能由本人批准`」且无批准按钮；而 FDE 控制台**没有「FDE 代客发起/起草 CR 提案交老板门户审批」的入口**，提单前也未提前警告老板，导致 CR 卡死在 `pending_approval` | 与 `D-047` 双端收发信联动：在 FDE 控制台增加「由 FDE 起草 CR 提案（`submitted_by=fde@local`）推送给客户门户批准」入口，既守住“提单人 ≠ 批准人”四眼 SoD，又彻底解开单老板客户死锁；门户提单表单应提前提示自审限制 |
| **D-049** | **P2 中** | **门户概览仍把本人无权批准的 CR 列入「TODO 待办：CR 待决定」**。`cr_478b66db62d6d89476088617` 已被系统判定 `本人提交不能由本人批准`，但 `#overview` 依然提醒老板去决定，且 FDE 卡片状态混用中英文 `pending_approval（待批准）` | `computeTodos` 排除当前会话用户自己提交的 CR（改为提示「等待另一位批准人决定」）；统一 FDE 侧 CR 状态为纯中文「待客户批准」 |

#### 2. 阶段二终验前置 4 项真实暗雷清零（全走班底沙箱 + 7 大演练全绿）
- **班底新增两笔四眼核准证据**（覆盖 `AC-7` / `AC-8`，零绕过）：
  - **`ev-acrun_e480a4c877bd`（AC-7 HITL 接管）**：① `09:15` 读真实 `winning_pick` 并必推老板个人微信（`boss_wechat` / `pushplus_token`）+ 附昨夜运维一句话交代，未配企微时干净跳过不污染 `pending_retry`；② `09:26` 早盘宝回调必推老板微信 + 已配企微；③ `scripts/watchdog.py` 全日志路径参数化隔离、`STOCKTOOL_PYTHON` 注入、隔离端口精确按端口停服绝不误杀生产 `8765`、拉起自愈自动写入 `selfheal_events`；④ `jobs.py` 上游停更/断网补推自动落账；⑤ 修复 `trade_calendar.py:_load_full()` 改用新版兼容接口；⑥ `/api/v1/team/dashboard` 返回 `selfheal_brief` / `recent_pushes` / `monthly_cost`。
  - **`ev-acrun_6805841a8857`（AC-8）**：老板队伍页新增「🛡️ 系统自愈与运维交代」「💰 本月按量费用明白账（¥150 硬上限）」「📨 近期推送账本」三联面板，`tsc -b && vite build` 零报错。
- **全量实测硬证据**：
  - 断网 Docker 全量 11 套后端单测：**`48 passed in 21.71s`**；
  - 隐私 A 甲方独立脚本 `scripts/verify_privacy_a_egress.py`：**`6/6 PASS`**；
  - 7 大终验前置演练总脚本 `G:\tmp\bandi-phase-a\deliverables\run_stage2_full_rehearsal.py`：**`ALL_STAGE2_DRILLS_PASS: true`**（含真杀隔离服务 `18766` → `watchdog.py` **`6.47s`** 自动自愈并落账、真实 `quant-lens` `sync_stock_tool_snapshot` 产出 81 表 `quick_check=ok` 快照、`team_portal.db` 恢复 339 条审计链完整、18 接口全 200 最大 `795ms`、历史复盘 `2026-12-29` `53ms` 带数据正文、沙箱切换 `3.51s` / 回滚 `0.28s` 老库逐字节一致）；
  - 真机截屏归档：[37_boss_dashboard_ops_trio.png](reports/phase-a-screenshots/37_boss_dashboard_ops_trio.png) · [38_populated_daily_report_2026_12_29.png](reports/phase-a-screenshots/38_populated_daily_report_2026_12_29.png)（总计 38 张实机截图 `01`～`38`）；
  - 交付物 8 已生成：[08-终验完整证据包与单交易日终验方案.md](file:///G:/tmp/bandi-phase-a/deliverables/08-终验完整证据包与单交易日终验方案.md)。

---

## 六、残酷真相拆解：到底是谁干的？（班底原生能力 vs 外脑/脚本代工账 · 2026-12-30 老大追问留档）

> **老大原话点破核心问题**：「记录好哪些是你驱动班底完成、哪些是你自己给完成了，因为我没看到你操作班底，这也是缺陷之一——我的同事或者助理若没有你，他电脑里只有班底，很多问题就无法解决了。」
>
> **总判断（绝不美颜）**：当前班底已经是一个**非常硬核的「验真、留痕、沙箱拦截与客户签收治理底座」**（真正替我们拦住了多颗回归 Bug、守住了四眼与防篡改红线），但它**还远不是一个能让普通同事/助理不靠顶级 Coding Agent 就能独立端到端交付项目的完整 FDE 工作台**。本次真实交付中，**约 25% 由班底 Web UI 原生完成、约 25% 由我写脚本调班底内核完成、约 50% 由我（Antigravity + Claude/DSH）在班底外部代工完成**。

### 6.1 三分法诚实对账表

- **A 类（班底 Web UI 原生完成）**：普通同事/助理只靠鼠标操作班底就能独立完成；
- **B 类（脚本调班底内核完成）**：班底底层内核真干了活，但因为 Web UI / CLI 缺入口或繁琐，我写了临时 Python 脚本（如 `bandi_deliver_ac.py`）直接调内核函数，导致**在班底界面上看不到操作过程**，普通同事也根本不会自己写脚本；
- **C 类（完全由我/外部 Agent 在班底之外完成）**：班底目前完全不具备该能力，**如果同事/助理电脑里只有班底，会在这一步直接彻底卡死**。

| # | 交付环节 | 归类 | 真相：到底是谁干的？ | 同事/助理只靠班底会卡死在哪？ | 新记缺陷 |
|---|---|---|---|---|---|
| 1 | **售前盘底、需求翻译、商务谈判（3 封信、拆一期/二期、把老板 14 条大白话翻成 8 条精确可机测 AC）** | **C 类（完全我干）** | 我亲读 `stock-tool` 代码底子、核实半成品、算报价工期并手写 `ARD v2` | 班底没有「面对非技术客户的需求访谈/盘底/大白话转可机测 ARD」向导，同事对着空白 ARD 框写不出精确 AC | **D-050 (P1)** |
| 2 | **目标项目隔离运行环境 & Docker 验证镜像搭建** | **C 类（完全我干）** | 我手工建隔离克隆、扫 7 个缺失运行包、自建 `bandi-verifier:stock-tool` 镜像、设 `TEST_DATABASE_URL` 绕开只读容器写库 | 同事一跑班底 Docker 单测就会撞 `ModuleNotFoundError` 和 `/workspace:ro` 报错直接卡死 | **D-051 (P1)**（连 `P-004`） |
| 3 | **编写 11 套共 48 条先红后绿验收回归单测** | **C 类（完全我干）** | 全部 11 个 `test_*.py` 由我手写并提交到 `phase1-delivery` | 班底沙箱正确禁止补丁改测试，但缺少「先生成/审核验收测试基线」工位，没有先验红测，沙箱单测就空转 | **D-052 (P1)** |
| 4 | **编写业务代码实现补丁（`AC-1`～`AC-8` + 盲审加固 + B2 整改 + 阶段二加固）** | **C 类生成 + B 类投递** | **最核心真相**：本地 `qwen3:8b` 撞格式错与 4 步循环熔断写不出多文件全栈代码；**全部落地的 `*_edits.json` 代码补丁都是我手写后，靠临时脚本 `bandi_deliver_ac.py` 直调班底内核 `dispatch_ac_run` / `takeover_ac_run_patch` 灌进沙箱的**（因此您在浏览器里看不到我操作班底） | ① 本地 8B 模型写不动真实工程，又缺「可控接入强模型/本地编程助手（如 Claude/Codex/DSH）作为班底受管 Builder」的规范工位；② Web UI 没有「可视化编辑/导入补丁并一键走完四眼→打包→验签→应用→合并」向导，同事根本不会手写 JSON `search/replace` | **D-053 (P0)**（连 `D-032/033/034/035`） |
| 5 | **沙箱隔离验真（去 `.git` 影子副本、Tier-0 AST/反作弊、Tier-1 断网 Docker 单测、四眼隔离、防篡改 ZIP、Rust `bandi verify`、`bandi apply-pack`）** | **A/B 类（班底内核真扛大梁）** | **班底内核真立了大功**：真拦住 `AC-3` 异常吞错与 `AC-7` 回调回归，强制四眼与防篡改验签；但 `apply-pack` 后的 `git commit + merge` 及阶段二发布仍是我用脚本驱动的 | 班底内核很稳，但缺「Web UI 一键走完 打包→验签→应用→合并」与「后台任务实时可视化投影」，导致操作黑盒化 | **D-054 (P2)** |
| 6 | **整分支跨文件双模型盲审（Claude + DSH 揪出 8 颗生产雷）** | **C 类（完全我干）** | 我手动调 `agent-cast` 派 Claude/DSH 只读盲审 32 个文件并逐条核验 | 班底内置 AI 实审仅看单次补丁且受限于本地 8B，抓不到跨文件接线漏挂/企微泄露持仓这类系统级隐患 | **D-055 (P1)** |
| 7 | **起目标前后端服务（`18765`）、真机浏览器 E2E、7 大实战演练（真杀进程看门狗、真实 `quant-lens` 快照、沙箱切换回滚）** | **C 类（完全我干）** | 全由我启停进程、派浏览器代理点测、手写 `run_stage2_full_rehearsal.py` 与 `toggle_demo_dq_banner.ps1` | 班底只管代码级单测，没有「目标项目预览启动 + 浏览器冒烟/截图取证 + 运维/切换演练剧本 Runner」，同事测不出页面白屏或 B2 文案残留 | **D-056 (P1)** |
| 8 | **客户门户发布快照、Part 11 逐条批准/驳回、`D-043` 细粒度沿用、CR 提交与评估、离线 HTML 交接报告导出验签** | **A 类（班底 Web UI 原生完成）** | 全程可在班底 Web UI 鼠标点通（阶段二第 3 次发布为提速调了 Python API，属可鼠标替代的 B 类） | 断点已暴露清楚：缺双端收发信（`D-047`）、缺分期里程碑签收（`D-045`）、单老板提 CR 撞死锁（`D-048`） | `D-045/047/048/049` |
| 9 | **8 份人话交付物编写、给老板的每封人话信、实时热修班底自身 26 项 Bug（`v4.3.1` + `v4.3.2`）** | **C 类（完全我干）** | 8 份文档、全部对外沟通草稿与班底自身修复均由我完成 | 班底目前只出偏工程的 HTML 验收报告，不会自动把项目事实汇总成人话说明书、差异清单与发给客户的信件 | **D-057 (P2)**（连 `D-047`） |

### 6.2 给后续班底产品演进的「一句话诊断」

- **现在班底已经做成的**：一流的**「交付治理与验真内核」**（沙箱、四眼、防篡改、门户签认、事件链）。
- **现在班底最缺的（决定同事/助理能不能不靠我独立交付的 4 根柱子）**：
  1. **看得见、点得动的受管编码执行层（`D-053` + `D-032/033`）**：把「强模型/本机编程助手编码 + 先红后绿单测生成（`D-052`）+ 跨文件盲审（`D-055`）」纳入班底可见工位，而不是靠人写临时脚本绕开 UI 灌 JSON；
  2. **项目验证环境一键托管（`D-051` + `D-056`）**：一键自动配依赖建镜像、起目标系统预览、跑真机浏览器截图与运维演练；
  3. **FDE ↔ 客户门户内置收发信与提案/CR 闭环（`D-047` + `D-048` + `D-045`）**：告别微信人肉传话、解开单老板 CR 死锁、支持分期里程碑签收；
  4. **售前翻译与人话交付生成（`D-050` + `D-057`）**：帮普通顾问把老板大白话翻译成 ARD/AC，并一键把技术证据翻译成人话说明书与客户信件。

### 6.3 Plan B（2026-12-31 真实时点终验 + 当晚切生产）启动前深度巡检与新暴露缺陷（2026-12-30 05:15）

> 甲方已确认 **方案 B**：今晚（12/30）`21:30` 后只读同步生产库并开启隔离副本 `18765` 调度器与老板微信真推 → 明日（12/31）按真实时点完成 09:15/09:26 双推、盘中演练、3 位员工 10 分钟上手、15:05 复盘正文与 `quant-lens` 校验 → 过关后当晚 `17:00` 后（避开 `21:20`）切生产。

- **上线前实查揪出 6 颗「生产并跑/真实时点」真雷（全部走班底 `AC-7` `ev-acrun_c55302fb6bb6` 修复，Rust 验签 `84a0d88b...`，全量 12 套 Docker 单测 **`77 passed, 2 skipped`**）**：
  1. `jobs.py:_run_morning()` 仍调用旧 `_push_morning_notify(result)`，而 `job_morning_screen()` 紧接着调 `on_morning_screen_complete(res)` ⇒ **09:26 会给老板发两条重复早盘宝微信**（切生产后也会重复！）；已收口到统一编排通道。
  2. `scripts/watchdog.py:_rotate_logs_quietly()` 每轮调用 `scripts/rotate_logs.py`，后者硬编码 `LOGS = r"G:\workagent1\stock-tool\logs"` ⇒ **隔离看门狗会动生产日志目录**；已限制仅 `8765` 生产端口调用。
  3. `refine_shadow_service.py` 硬编码写 `G:\Obsidian\AI_Project_Memory\...` 与 `G:\workagent1\shadow_pool\shadow_pool.db` ⇒ **隔离副本跑早盘宝会污染生产影子库**；已加 `STOCKTOOL_DISABLE_SHADOW_IO=1` 隔离闸门。
  4. `scheduler.py:_maybe_schedule_backup_catchup` 在 `21:35` 启动隔离 `18765` 后 60 秒即因空 `backups/` 触发 **2.5GB 补备份并给老板手机发「⚠ 数据库备份补跑」告警**；已加 `STOCKTOOL_SKIP_BACKUP_CATCHUP=1` 与 `STOCKTOOL_BACKUP_DIR` 参数化。
  5. 明日隔离 `18765` 与生产 `8765` 并跑期间，旧 `push_service.push_message()` 通道会与生产 `8765` 重复发旧告警；已加 `STOCKTOOL_SUPPRESS_LEGACY_PUSH=1`（隔离演练仅放行编排通道 `09:15`/`09:26`/断网补推/源故障 L1，生产默认不设、零影响）并参数化 `job_heartbeat` 端口检查。
  6. `team_push_orchestrator.py` 将 09:15 异常文案显式对齐甲方原话「`昨夜数据异常，今日先观望`」，并为 09:26 `source_failure` 补全 `upstream_source_outage` 运维落账与老板微信 L1 告警。
- **就绪脚本已双双 Dry-Run 通过**：
  - 今晚 `21:30+` 准备脚本：[prepare_20261231_final_acceptance.ps1](file:///G:/tmp/bandi-phase-a/deliverables/prepare_20261231_final_acceptance.ps1)（`DRY_RUN_PASS=true`，正确拦截 05:18 未到 21:30 半截数据，内存白名单读 `pushplus_token`/`tushare_token` 零密钥输出）；
  - 明晚切换/回滚脚本：[cutover_and_rollback_production.ps1](file:///G:/tmp/bandi-phase-a/deliverables/cutover_and_rollback_production.ps1)（`CUTOVER_DRYRUN_PASS=true`，确认生产 `.venv` 零新依赖兼容 `PROD_VENV_COMPAT_OK`，默认 DryRun，强制避开交易时段与 `21:10-21:35` 窗口）。
- **甲方 05:57 补充 4 项硬规则二次加固（全走班底 `AC-7` `ev-acrun_f12a33e6d91d`，Rust 验签 `35476285...`，全量 12 套 Docker 单测 `80 passed, 2 skipped`）**：
  1. 新增 `STOCKTOOL_PUSH_TITLE_PREFIX=【团队版·终验】`（隔离终验启用，切生产自动清零），新版 09:15/09:26 标题与正文第一行均带 `【团队版·终验】`，与老生产「`早盘宝 2026-12-31` / `☀️ 早盘宝 ...`」一眼区分；
  2. 新增编排层硬白名单 `STOCKTOOL_ORCHESTRATED_PUSH_ALLOW_CATEGORIES=morning_0915_overnight,morning_0926_auction` 与 `STOCKTOOL_ORCHESTRATED_PUSH_ALLOW_CHANNELS=boss_wechat`，加封 `alert_service._send_wecom/_send_email` 隔离拦截——隔离副本全天除 09:15/09:26 发老板手机外，所有其余定时任务、预警、复盘及员工通道全部物理静音转本地 `muted_trial_sink` 测试出口；
  3. 切换脚本 `cutover_and_rollback_production.ps1` 强制停掉隔离 `18765` 与隔离看门狗 + 整体替换老生产 `8765`，并在切后快检新增「单系统唯一进程 + 推送账本 `push_ledger` 与去重验证 + 确认无旧 `_push_morning_notify` 双推」，兜底 2027-01-04 首日各只发一条；
  4. 就绪脚本 `prepare_20261231_final_acceptance.ps1` 自动输出甲方要求的「昨夜数据拷贝时间与四表落库明细 + 新老推送对照表」。
- **新记班底能力缺口（`D-058`～`D-061`）**：
  - **`D-058`（P2 中 · 缺少「生产并跑副作用扫描 + 窗口化切换 Runbook 门禁」能力）**：本次 6 颗「隔离副本与生产并行运行会互相污染/双推」的暗雷，全靠外脑人工 `grep` 生产绝对路径与逐行读调度代码揪出；班底的 Tier-0 静态闸门只扫单次补丁的语法/反作弊，**没有针对既有代码库的「硬编码生产路径 / 副作用外溢 / 切换窗口约束」预检清单**。若普通同事直接把隔离副本开了调度器，今晚 21:35 就会立刻给客户手机发错告警并改写生产日志目录。
  - **`D-059`（P1 高 · 缺少「前瞻性 Pre-Mortem 风险反问 / 客户隐性关切预检」能力）**：整个项目一路上，几乎所有关键运维与边界规矩（09:15 与 09:26 口径拆开、旧口令全废、新库备份演练、B2 红标必须“闭嘴”而不止挂横幅、并跑双推标题辨识、测试期其余推送全静音、切后停旧系统+单推去重快检、节后首日质保复核）**都是被这位懂业务的老板反向提醒/打回才补齐的**。如果遇到没经验的客户或普通 FDE，班底完全不会主动前置提示这些“原计划没写但上线必炸、客户必在意”的盲区。后续班底应在立项、并行试跑、切换上线三个节点内置按场景触发的 **Pre-Mortem 风险反问清单**，主动替 FDE 提前想到客户没说出口的规矩。
  - **`D-060`（P0 阻塞 · 缺少「非技术老板白话层」，对外消息与验收文档满屏工程黑话）**：老板当面反馈「本来就不懂开发，你们发的消息和验收指南，我得找自家技术人员研究半天才能看懂怎么用」。回头审视，无论是班底导出件还是我们发出的消息，随处都是 `AC-7`、`C1/C2`、`DQ`、`401/403`、`push_ledger`、`kline_daily`、`winning_pick`、`model_judgment`、`ev-acrun_xxx`、`Snapshot SHA` 等工程行话，直接违背非技术客户「说人话」的底线。班底必须建立**强制双视角输出**：① **老板白话视角**（零英文代码名/表名/状态码，只写「几点看哪、点什么、见到什么算过、没见到就喊停」）；② **技术审计视角**（给对方技术与 FDE 查哈希、表名、脚本与接口）。
  - **`D-061`（P0 阻塞 · 班底客户验收端缺少「首屏上手向导 + 合同条目映射 + 被测系统直达」，连甲方技术都看不懂拿到指南怎么下手）**：甲方技术人员看完 `http://127.0.0.1:18086/portal/` 后仍不清楚「拿到验收指南后第一步干嘛、怎么把指南里的 19 条和页面上 8 条 AC 对上、去哪打开被测系统、测完去哪点按钮」。根因是当前客户门户仍停留在“工程师视角的证据与哈希展示板”，缺少：① 首次进入的 **3 步引导条**（第 1 步去被测系统按白话步骤试 → 第 2 步回这里逐条点批准/驳回 → 第 3 步全绿后点终验签字）；② **被测系统直达链接与角色体验卡**；③ **合同业务条目 ↔ 工程 AC 一对一映射**；④ 每条 AC 卡片内嵌**人话版「怎么试 / 看到什么算过」**，而非只列冷冰冰的证据 ID 与摘要。
  - **临时兜底（针对明日 12/31 真实终验）**：已连夜补写两份面向真人的极简一页纸，绝不让明日终验再让老板和技术猜来猜去：[09-给老板的明天终验一页纸（纯人话·零术语版）.md](file:///G:/tmp/bandi-phase-a/deliverables/09-给老板的明天终验一页纸（纯人话·零术语版）.md)（给老板看，零术语）与 [10-给甲方技术同事的验收端操作速查（5分钟上手）.md](file:///G:/tmp/bandi-phase-a/deliverables/10-给甲方技术同事的验收端操作速查（5分钟上手）.md)（给甲方技术看，5 分钟上手门户并理清 19 条 ↔ 8 条 AC 对应关系）。
  - **`D-062`（P0 阻塞 · 班底 FDE 工作台与客户验收端完全未封装，无桌面安装包/系统服务/自启动自愈，离开技术人员服务根本起不来）**：
    - **真实场景暴露**：本次之所以能跑通，完全沾了“老大与老板是邻居、可半夜来本机验收 + 外脑在终端手工拉起服务”的巧合。在真实 B2B 场景中，客户在自己公司、技术人员不在场时，**班底验收端既不会随开机自启动，也没有桌面托盘/一键启动器，更没有看门狗自愈**；目前拉起班底甚至要配 10+ 个环境变量并跑 Python CLI，终端一关或电脑一重启服务就彻底失联。
    - **改进方向（核心产品形态重构）**：
      1. **FDE 工作台封装**：打包成独立桌面端/托盘应用（如 Tauri/Electron + 内置运行时 + 后台守护服务），同事双击安装即开机自启、托盘显示绿灯状态/一键打开/一键诊断，零命令行、零手工配 `venv`/环境变量；
      2. **客户验收端（Portal）零安装化**：真实客户**根本不应该在自己电脑上装或启动“验收端服务”**！应当分为两种交付形态：① **云端/中继托管门户（默认）**：FDE 端一键发布快照到受控 HTTPS 门户，客户在公司电脑或手机点开链接+短信/邮箱验证直接验收签字，全程零部署；② **内网私有化一体包（涉密/离线客户）**：提供一键安装 Windows 服务/Docker 一体包（开机自启 + 守护自愈 + 自动开局域网端口与二维码入口），绝不让客户老板去敲命令拉服务。
  - **`D-063`（P0 阻塞 · 默认死绑 `127.0.0.1` 回环地址，同局域网/远程公司无法访问，强迫物理坐到同一台电脑前）**：
    - `bandi up --profile solo` 与当前演练脚本默认绑定 `127.0.0.1`，即使客户在同办公室另一台电脑或用手机扫码都连不上，只能凑到本机屏幕前。后续必须原生支持「局域网访问模式（`0.0.0.0` + 本机 IP 二维码 + 防火墙引导）」与「安全公网预览/穿透门户（TLS + 客户登录鉴权）」。
  - **`D-064`（P1 高 · 缺少“客户异机部署预检与环境打包”能力，开发机能跑 ≠ 客户公司电脑能跑）**：
    - 本次目标系统（`stock-tool`）与班底都在本机熟环境由 Agent 手工拉起；一旦搬到客户公司裸机（不同 Windows 账号、无 Docker/Ollama、杀软拦截、防火墙拦端口、机器夜间休眠、多人跨机访问），会集中爆发环境差异问题。班底交付流水线必须补齐 **Client-Machine Preflight & Deploy Pack（目标机环境体检 + 一键服务化安装 + 离线自检报告）**。
  - **`D-065`（P1 高 · 合同业务条款编号与班底工程 `AC` 编号缺乏「唯一真源注册表 + 机械防漂移校验」，导致对外速查/证据包串号却无人察觉）**：
    - **真实事故（2026-12-31 00:51 老大亲查发现）**：在补写交付物 `10`（给甲方技术同事的 5 分钟操作速查）时，因班底内没有把签字版合同附件《一期验收清单（`A1`～`A7`、`B1`～`B3`、`C1`～`C4`、`D1`～`D5` 共 19 条）》结构化入库，速查表误混入了老板早期第一封意向稿里的旧编号（出现合同里根本不存在的 `E2/E4/B4/F1-F3`，且把 `A4/A5`、`C4/D1/D2` 错配）；同时交付物 `08` 中也出现了 `D2`/`D3` 互换笔误。**更隐蔽的风险在于：非技术老板收到后看不懂编号也没提，若不是老大复核，对方技术拿着合同逐条对表会直接一头雾水甚至质疑专业度。**
    - **根因与整改落点**：合同条款清单（`contract_clauses[]`）必须作为班底 `ARD` 的一等唯一真源结构化存储，任何 `AC` 映射、门户卡片与导出交付物一律由该注册表机械生成，并设硬校验门禁：**每个引用的合同编号必须存在于签字版 `contract_clauses[]`、100% 覆盖生效条款、严禁出现已废弃/编造的孤儿编号**。（已立即修正交付物 `08` 与 `10`，使 19/19 条与签字版合同逐号对齐。）
  - **`D-066`（P2 中 · 非交互脚本用 `Start-Process` 启动后台服务在 Agent Shell 退出时会被 Windows Job Object 回收）**：
    - **真实事故（2026-12-30 22:05 实测拦截）**：执行 `prepare_20261231_final_acceptance.ps1` 完成后，脚本内自检通过并退出，但 Windows 作业对象随即把脚本内 `Start-Process` 拉起的隔离 `18765` 与隔离看门狗一并杀掉；靠紧接着的独立二次进程探活才当场拦住，改由常驻守护任务拉起。班底未来的服务封装（`REM-05` WinSW / Windows Service）与运维脚本必须脱离调用 Shell 的作业对象，并强制包含「独立进程二次探活」验收步骤。
  - **`D-067`（P1 高 · 客户门户默认邀请链接 24h 过期且单次兑换、会话同步过期，缺乏续期/自助重发与过期前预警，终验当天把甲方技术直接挡在门外）**：
    - **真实事故（2026-12-31 11:08 甲方技术实测阻塞）**：唯一旧邀请 `inv_abe3153305df3edb`（默认 `ttl_hours=24`）已于终验当日凌晨 `03:46` 过期且先前已兑换过一次，会话同步失效，甲方技术同事完全进不去 `18086/portal/` 无法审批 `AC-7`；门户既没有「一键向 FDE 请求补发邀请」按钮，FDE 端也没有「客户邀请即将过期/已无有效邀请」预警。当场补签 7 天有效期（`168h`）双人邀请（`inv_5487d66985168ae6` 给 `tech@stocktool.local` [`risk`]、`inv_96c318af44f52cc8` 给 `boss@stocktool.local` [`business`]）解除阻塞。
    - **同日 11:17 连续复现（跨午休会话中断 + `D-038` Go-Live OTP 硬锁死）**：甲方技术成功进门户批准了 `AC-7`（进度 `7/8`）及变更单 `cr_478b66db62d6d89476088617`（正式解开此前老板单人 CR 死锁），但立刻撞出两处真实阻塞：① `SESSION_IDLE_DELTA = 30min` 叠加单次邀请不可复用，导致“上午验盘中 → 下午 15:05 验复盘”跨午休必然掉线、被迫午后再次手工重发邀请；② 因 `solo` 模式未配 `PORTAL_SMTP_*` 且账号使用 `@stocktool.local` 占位邮箱，Go-Live 风险席按钮禁用并提示「OTP 通道未配置」，直接阻断线下/私有部署客户的线上终验签字闭环（`D-038` 实证升级为 P0/P1 必解项）。
  - **`D-068`（P2 中 · 验收指南误将门户「邀请链接/邀请码兑换」写成「客户账号登录」，与真实入口形态不一致）**：
    - 交付物 `10` 第 3 节原写“用客户账号登录”，实际 `fde-portal/src/App.tsx:54` 仅认 `?token=<邀请码>` 自动兑换或页面输入邀请码，误导甲方技术；已修正交付物 `10`，后续 `REM-04`/`REM-12` 应由班底自动生成带真实入口说明（非静态手写）的邀请指引。
  - **`D-069`（P1 高 · 演练与性能基线在小样本演示库上测出“53ms 假快”，换入 3.6GB 全量生产库后未强制复跑演练脚本，导致甲方现场跑出 20s 超时失败）**：
    - **真实事故（2026-12-31 11:24 甲方技术复跑抓现行）**：阶段二演练（12/30 04:58）是在轻量演示库上跑的，`/api/v1/reports/daily?date=2026-12-29&refresh=1` 仅 53ms（产出 4,978 B）；12/30 22:05 切入真实 3.60 GB（439 万行日K）生产全量快照后，该强制冷重算接口实际耗时 **26.98s**（产出完整 13,799 B，与生产每日 20:45 耗 45–60s 产出 11–17 KB 一致），击穿了演练脚本 `run_stage2_full_rehearsal.py` 默认 20s 超时，且 `reports.py:daily()` 缺少按日期 `single-flight` 防并发击穿锁（并发下 >45s）。
    - **根因与班底改进落点**：交付数据切换至“全量生产规模快照”后，班底应强制要求复跑一次性能/超时回归门禁（禁止拿小样本演示库的 53ms 数据充当全量库成绩），并在 `REM-09`/`REM-06` 纳入「样本库 vs 全量生产体量」口径标注。
  - **`D-070`（P1 高 · 班底仅有后端 API 耗时探针而缺少“真实浏览器首屏渲染 + 关键业务卡片 DOM 可见时长”预算门禁，导致 API 全 <200ms 但首页首屏卡 68.59s 漏网）**：
    - **真实事故（2026-12-31 15:16 甲方技术实测 D3 抓现行）**：虽然后端 19 个常规 API 全部实测 `<200ms`，但甲方技术在真机浏览器登录后实测首页：顶栏 `2.6s`、今日决策 `3.62s`、**「今日结论/建议仓位」整整等了 `68.59s` 才出现**（`overview` `62.8s` 才发出、`daily-brief` `67.6s` 才返回，单次 `4.7s`）。深查暴露三层叠加盲区：① `MarketOverview.tsx` 的 `load()` 根本没在挂载时调用，仅在 `setInterval` 里跑（15:00 盘后每 60s 才触发第 1 次）；② `api.dailyBrief()` 串行挂在 `overview/emotion/watchlist` 之后且缺少 SWR 缓存 + `index_service` 在新版 `akshare` 下重试 3 次耗 3–5s；③ `base.css` 第 4 行 `@import url('https://fonts.googleapis.com/...')` 在国内阻塞 CSSOM 首屏绘制约 `2.5s`（且初次解耦后仍靠自建无头 Edge 探针二次揪出 `Promise.all` 里 `emotion` 拖慢 `overview` 温度计至 `4.57s` 的队头阻塞）。
    - **根因与班底改进落点**：仅测后端 HTTP 耗时与静态功能存在性，完全测不出前端挂载漏调、请求瀑布与外部字体阻塞。班底后续验收编排（`REM-09`）必须把 **「真机清缓存冷登录 → 关键业务文案 DOM 可见耗时 ≤ SLA（如 3s）+ 零阻塞外链资源」** 纳入自动化验收探针。
  - **`D-071`（P1 高 · 隔离演练环境与生产环境第三方依赖版本漂移，缺少「锁版本一致性检查」导致隔离库踩坑 `akshare` 改名重试 3–5s）**：
    - **真实事故（2026-12-31 12:06 / 15:16）**：生产 `.venv` 为 `akshare 1.18.94`（仅有 `stock_zh_index_daily` / `stock_zh_index_spot_sina` / `stock_fund_flow_big_deal`），隔离演练 `.venv` 装了最新 `akshare 1.21.1`（接口全部改名并直接抛 `AttributeError`），引发隔离 `18765` 在访问 `/api/v1/market/daily-brief` 时触发 `index_service` 3 次重试空等 `3–5s`（直接放大了甲方测出的 `daily-brief 4.7s`），盘中大单任务亦反复报 `AttributeError`。
    - **根因与班底改进落点**：班底建隔离演练/验证环境（`D-051` / `REM-06`）必须默认从客户生产环境的 `pip freeze` / lockfile 精确复刻版本，并输出“依赖版本漂移 diff 报告”，严禁随手装最新版导致演练与生产行为分叉。
  - **`D-072`（P1 高 · 客户门户“单次邀请 + 30 分钟空闲超时 + 多轮复验重发快照”叠加摩擦极大，单日终验被迫人工补发 3 次技术邀请）**：
    - **真实事故（2026-12-31 11:10 / 14:53 / 15:22）**：今日正常终验节奏（上午盘中 → 午休 → 15:05 复盘与 D3 → 15:16 打回 → 15:27 复验）里，甲方技术同事同一天验证同一个项目，因单次邀请不可复进 + `SESSION_IDLE_DELTA = 30min` 空闲掉线，被迫 3 次向乙方索要全新技术邀请链接（另叠加一次直调内部 Python API 错写 `issued.raw_token` 导致的一条内部作废记录，单日共产生 5 条技术/老板邀请记录）。
    - **根因与班底改进落点**：在 `REM-04` / `REM-08` 中将客户门户鉴权拆为「首次邀请激活账号 → 已激活客户凭口令/一次性邮件码/短码自助续登」，不再依赖 FDE 人工反复补发单次邀请，并支持按项目配置验收期空闲超时（如 2h–4h）与过期前续期提醒。
  - **`D-073`（P1 高 · 切换脚本 `Dry-Run` 提前退出跳过切后只读快检，直到切前 1.5 小时人工通读才拦住 `quant-lens` 路径与参数签名写错）**：
    - **真实事故（2026-12-31 15:26 人工复读拦截）**：[cutover_and_rollback_production.ps1](file:///G:/tmp/bandi-phase-a/deliverables/cutover_and_rollback_production.ps1) 的 Dry-Run 模式虽然早先返回 `CUTOVER_DRYRUN_PASS=true`，但脚本在第 65 行提前 `exit 0` 跳过了第 207–214 行切后快检块；直到下午人工复读才发现其中把 `quant-lens` 路径误写为 `quant-lens\backend`（实际为 `src`）且参数误写为 `src_path/dst_path`（实际为 `source_db/snapshots_dir/snapshot_date`）。若未提前修正，今晚 `17:00` 切生产会在最后一步误炸 `ModuleNotFoundError`。
    - **根因与班底改进落点**：班底切换 Runbook 门禁（`D-058` / `REM-09`）必须强制「Dry-Run 必须真实跑通全部只读校验与切后只读探针（对生产库只读/临时目录落盘）」，禁止只检前半段、后半段留到生产上线当晚开盲盒。
  - **`D-074`（P2 中 · 前端静态产物构建未接入班底 `apply-pack` 交付流水线，存在“源码已合但线上仍跑旧 `dist/`”的隐形脱节风险）**：
    - **真实事故（2026-12-31 15:22 & 15:26 两轮前端整改）**：`stock-tool` 由后端直接托管 gitignored 的 `frontend/dist`。班底 `bandi apply-pack` 合并完 `MarketOverview.tsx` / `base.css` 源码后不会自动执行 `npm run build` 或校验 `dist` 新鲜度，全靠人工记得补跑构建；普通同事一旦漏跑，重启服务后客户复验看到的仍是旧产物。
    - **根因与班底改进落点**：班底项目画像与 `apply-pack` 后置钩子（`REM-06` / `REM-09`）需声明构建命令与产物新鲜度检查（`dist` mtime ≥ `src` mtime + `tsc` 零报错）。
  - **`D-075`（P1 高 · 生产切换脚本遗漏 Day-0 侧挂库 `team_portal.db` 初始化与唯一老板超管账号 bootstrap，且未在切后校验老板真实登录，由甲方技术切前审脚本当场拦下）**：
    - **真实事故（2026-12-31 15:40 甲方切前把关拦截）**：隔离副本 `18765` 早先手工预置了老板与员工账号，但生产目录 `G:\workagent1\stock-tool\data\` 下尚无 `team_portal.db`；原切换脚本只切代码/前端与重启 `8765`，又因旧 `ACCESS_TOKEN` 全废 401，切完后生产库 0 用户、老板根本登不进去！同时发现生产旧 `8765` 运行在提权/计划任务会话，非管理员 Shell 无法终止旧 PID，必须显式做管理员权限门禁并调整为「先合码/拷 dist/初始化并 bootstrap 超管 → 再杀旧服拉新服」的零竞态顺序。
    - **根因与班底改进落点**：班底 Cutover / Go-Live Runbook 模板（`D-058` / `REM-09`）必须强制内置 **「Day-0 首启引导检查项（新库建表 + 初始超管幂等 bootstrap + 切后真登录验证 + 提权权限前置校验）」**，绝不能把演练环境里早先手工造好的数据状态误当成生产已存在状态。
  - **客观双面注记（今日班底真立功的正向实证，复盘时一并纳入）**：
    1. **Tier-1 断网 Docker 沙箱真拦出单测外网依赖**：`acrun_34410afaf358` 时 `--network=none` 当场揪出新建 SWR 单测未 mock `trade_calendar` 触发访问新浪外网并重试 12s 的隐蔽问题；
    2. **`D-043` 按 AC 细粒度指纹沿用实战零事故**：今日连续发布 **Snapshot #6 → #7 → #8 → #9**（4 次快照演进，全部针对 `AC-8`），已批的 **`AC-1`～`AC-7` 100% 自动保持 `approved`**，彻底避免整包失效让客户重审 7 条的返工灾难。

### 6.4 12/31 终验实战日诚实归因账：哪些是班底干的，哪些是我（外脑）在班底外代工的

> **复盘聚焦（老大提醒）**：本次实战的真正复盘对象是**班底本身**。下面按 12/30 22:05 ～ 12/31 15:30 的每一段真实操作逐条拆账——**不把外脑（我）的能力混算成班底的能力**。

| 时段与真实事件 | 班底实际干了什么（A=UI原生 / B=内核API或CLI） | 我（外脑）在班底外部代工了什么（C类：同事只有班底会直接卡死） | 暴露的班底能力空洞 |
|---|---|---|---|
| **12/30 22:05**<br>3.60 GB 生产库拷贝 + 拉起隔离 `18765` 与看门狗 | **0%**（未参与） | 写 `prepare_20261231_final_acceptance.ps1`、查四表落库、发现 `Start-Process` 被 Job Object 杀掉后改拉常驻守护进程、核验推送白名单 | `D-051/056/058/066`（无目标系统托管运行与守护面板） |
| **12/31 09:15 / 09:26**<br>真实时点双推监控 | **0%**（未参与） | 手动查 `team_portal.db` `push_ledger`、核对标题前缀与零串推 | `D-056`（无被测系统运行态巡检） |
| **12/31 11:08 / 14:53 / 15:22**<br>门户卡壳、三次补发邀请、审批 `AC-7` 与 `CR` | **A/B 类扛主责**：门户鉴权、甲方在 Web UI 点批 `AC-7` 与 `CR`、邀请签发与自动废旧、`D-043` 4 连发快照保住 `7/8` 留绿、HTML 报告验签 | 靠我手工敲 CLI 补发 3 次技术邀请（还因直调内部 API 错写 `raw_token` 踩坑）；发现 Go-Live OTP 锁死后协定线下签字方案；人工在微信传话与转译人话 | `D-038/047/060/067/068/072`（缺客户自助续登、离线签字、双端收发信与人话出口） |
| **12/31 11:24**<br>甲方抓出 `reports/daily?refresh=1` 26.98s 超时 | **B 类安检真立功**：`acrun_c8fe22408cb0` 的 Tier-0 **真拦住 `except: pass`**；随后 `acrun_6d70ac576139` 完成断网 Docker 校验、四眼、Rust 验签、`apply-pack`、Snapshot #6 | 查日志定位 3.6GB 全量库冷重算根因；设计并手写 `single-flight` + `15:01` 预热补丁 JSON 与单测；修主演练脚本（超时 + 流式哈希防 OOM）；跑脚本灌班底；手停看门狗并热重启 `18765` 复跑 | `D-052/053/054/056/069`（排障、编码、写测、换全量库重跑、启停服务全靠外脑） |
| **12/31 11:58**<br>排查 `6,584ms` 常规接口抖动（SWR 缓存修复） | **B 类安检真立功**：`acrun_b9bc7f4dfb3b` / `acrun_34410afaf358` 的断网 Docker **真拦出测试 TTL 竞态与 `trade_calendar` 外网依赖**；`acrun_e8bd5599a29d` 走完四眼/验签/合并/Snapshot #7 | 逐个压测 18 接口锁定 `market/overview 7.17s`；读源码查出 `cache.py` 删旧值 + `_prewarm` 漏写缓存 + `fund_overview` 同款 bug；手写补丁 JSON 与单测；灌班底；热重启 `18765` 并手写跨 16s TTL 过期实测脚本 | `D-053/056/071`（性能画像、代码诊断与实现、跨 TTL 真机压测全靠外脑） |
| **12/31 15:16**<br>甲方实测首页首屏 `68.59s` 打回 D3 | **B 类安检与留痕**：3 笔补丁（`acrun_81d4b5c5` / `4b3945cf` / `b2c3d987`）过 Tier-0/1、四眼、Rust 验签、`apply-pack` 合并、Snapshot #8/#9（`7/8` 全保绿）与 HTML 验签 | **几乎全链代工**：① 读前后端源码挖出 4 层根因（挂载漏 `load()`、`daily-brief` 串行+`akshare` 改名重试、`base.css` Google Fonts 阻塞 2.5s、`emotion` 拖慢 `overview` 4.57s）；② 手写 3 份补丁 JSON + 单测灌班底；③ **手工跑 2 次 `npm run build`**；④ 热重启 `18765`；⑤ **临时手写 `probe_d3_edge.mjs` 调本机无头 Edge CDP 真机测首屏**（并靠它二次揪出 `4.57s` 队头阻塞） | `D-053/056/070/071/074`（无前端构建钩子、无真机首屏 DOM 预算门禁、无受管强编码执行层） |
| **12/31 15:26**<br>生产切服脚本前瞻复核 | **0%**（未参与） | 人工通读 `cutover_and_rollback_production.ps1`，提前拦住 Dry-Run 跳过块里 `quant-lens\backend` 路径与参数签名笔误 | `D-058/073`（无 Runbook 全段只读预演门禁） |
| **12/31 15:40～16:07**<br>正式切生产、Day-0 超管引导、7 项切后快检与老板终验签字 | **A/B 类仅负责门户终验留档**：甲方技术在门户批准 `AC-8` 达 `8/8`（`ac_ready=true`），离线 HTML 报告重导验真（`21,697` 字节）；**线上 Go-Live 按钮仍因无 SMTP 被锁死（`D-038`），最终走老板微信书面签字归档**；生产切服过程 **0% 参与** | 补齐生产 `team_portal.db` 初始化 + 老板超管幂等 bootstrap + 密码隐藏采集防子进程继承 + 切后老板真登录与今日复盘预热 + 管理员提权门禁 + 零竞态切服顺序；实测踩平 PS 5.1 花引号 / `-c` 吞双引号 / 只读临时快照 7.2GB 清理三坑；老大以管理员执行切换后，由我做切后只读复核并归档老板签字件 `11-甲方终验签字确认归档-20261231.md` | `D-038/058/073/075`（无离线合规 Go-Live 签字、无 Day-0 切服引导与生产切后快检编排） |

**12/31 一句话定性（给总复盘的冷峻锚点）**：
- **班底今天真正交付的价值** = **「硬核安检门 + 防篡改电子签收台」**（真拦住 3 颗代码/测试真雷、4 连发快照 `AC-1～7` 零返工留绿、8/8 批准留档、每笔改码均留四眼与 Rust 验签铁证）。
- **今天被我（外脑）掩盖掉的班底短板** = **一线交付工作循环里约 80% 的实质动作**（真机排障定位、多文件前后端编码、写回归测试、前端 `npm run build`、无头浏览器首屏 SLA 实测、目标服务与看门狗启停运维、生产切服与 Day-0 超管引导、以及反复人工补发邀请+人话传话），**目前全部发生在班底之外**，仅在最后一步靠临时脚本 `bandi_deliver_ac.py` 送进班底过审。若把外脑抽走，只留班底与普通 FDE 同事，今天上午 `11:24`、下午 `15:16` 两次打回与 `15:40` 生产切服都会在原地彻底卡死。

---

## 七、Phase A 真实交付收官总复盘（2026-12-29 → 2026-12-31 · 归档版）

> **交付结果**：`stock-tool` 团队版一期于 **2026-12-31 16:07** 完成隔离终验 + 正式切生产（`8765` PID `89292`，旧口令全 `401`，`quant-lens` 87 表零损，19/19 通过，5 条红线零触碰，门户 `8/8` 批准，老板李亚壮正式签字放尾款 30%）。
> **复盘结论（聚焦班底产品本身）**：本次用真金白银、真老板、真技术团队、3.60 GB 真实生产库跑完了一整个 B2B FDE 交付生命周期，共记录 **75 项真实问题（`D-001`～`D-075`）+ 4 项打包阻塞（`P-001`～`P-004`）**，前 26 项已于试跑期间热修入 `v4.3.1/v4.3.2`，其余全部结构化沉淀至 [phase-a-remediation-dispatch-plan.md](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/docs/phase-a-remediation-dispatch-plan.md)（`REM-01`～`REM-15` + §6 增补 13 条硬约束），供后续独立整改会话直接按波次开干。

### 7.1 班底「真的能打」的 5 项硬资产（整改时必须死守、严禁弱化）
1. **断网 Docker + Tier-0 AST 反作弊沙箱**：实战真拦出 5 次真问题（`AC-3` 吞错、`AC-7` 回调回归、`reports.py:55` 吞错、`test_market_overview_swr` TTL 竞态与 `trade_calendar` 隐形外网依赖）。
2. **`D-043` 按 AC 细粒度指纹沿用**：Snapshot #1 → #9 共 9 轮快照迭代，仅变更涉及的 AC 标为 `outdated`，已签 AC 100% 留绿，把多轮打回的客户重审摩擦压到最低。
3. **四眼隔离 + Rust `bandi verify` + `bandi apply-pack --worktree`**：全程 15+ 个补丁包零篡改、零污染主分支、零跳过审查。
4. **结构化白名单快照 + 防篡改离线 HTML 交接报告**：客户只看白名单事实，离线单文件可独立验签留档。
5. **可审计事件链与 CR 治理底座**：客户技术在门户原生完成 `AC-7`/`AC-8` 批准与 `CR` 审批，全链可追溯。

### 7.2 班底「离真实独立交付还差的 5 道大坎」（全部对应整改派单计划的 P0/P1 主线）
1. **缺“受管强执行层 + 可视化流水线”**（`D-032/033/052/053/054/055/074` → **`REM-07` / `REM-08`**）：本地 8B 写不动真实全栈补丁，且缺前端 `npm run build` 钩子；本次所有代码、单测、双模型盲审全靠外脑写完再用临时脚本灌进班底，同事只看 UI 根本无从下手。
2. **缺“老板白话层 + 门户零障碍体验 + 离线合规签字”**（`D-038/045/047/048/060/061/065/067/068/072` → **`REM-02` / `REM-03` / `REM-04` / `REM-12`**）：满屏工程黑话、缺合同条款唯一真源防串号、缺双端收发信、单次邀请+30 分钟超时单日被迫补发 3 次、无 SMTP 时 Go-Live 被硬锁死。
3. **缺“一键桌面封装 + 客户零安装远程访问”**（`D-062/063/064/066` → **`REM-05`**）：死绑 `127.0.0.1`、无服务自启自愈、无客户端托管门户，离开技术人员连服务都拉不起来。
4. **缺“真机全量验证 + 浏览器首屏 SLA + Day-0 切服 Runbook 门禁”**（`D-051/056/058/069/070/071/073/075` → **`REM-06` / `REM-09`**）：依赖版本漂移（`akshare`）、小库 53ms 假快、仅测 API 漏掉 68.59s 首页挂载与 Google Fonts 阻塞、Dry-Run 跳过切后快检、切生产漏 Day-0 建库与老板超管 bootstrap。
5. **缺“非 IT 老板售前翻译 Harness（追问话术 + 假界面原型 + Pre-Mortem）”**（`D-050/057/059` → **`REM-10` / `REM-11`**）：面向不懂技术的国内真实老板（原画/硬件 ERP/传统 Java/个人工具团队化），班底目前没有编码前对齐范围与边界的前置抓手。

### 7.3 给下一阶段整改会话的开干顺序（一页决策）
- **Wave 0（必先清路障）**：`REM-01`（解耦超长 `http_api.py` 961 行与 `portalRequestsPanels` 截断）。
- **Wave 1（三路并行、最高杠杆）**：
  - 泳道 A：`REM-02 → REM-03 → REM-04`（双端收发信 + 离线/免 SMTP 合规 Go-Live + 老板白话门户 + 已激活自助续登 + 合同条款防串号）；
  - 泳道 C：`REM-05`（桌面/托盘服务封装 + 局域网/公网预览门户 + 脱离 Job Object 守护）；
  - 泳道 F：`REM-06`（按生产 lockfile 锁版本一键建隔离环境与构建产物新鲜度检查）。
- **Wave 2（把“我代工的 80%”收进班底受管工位）**：`REM-07`（Builder SPI 接入 Claude/Codex/DSH 等强模型）+ `REM-08`（UI 一键走完审核→验签→应用→构建→合并）+ `REM-09`（全量体量压测 + 无头浏览器首屏 `<3s` 门禁 + Day-0 切服全段只读预演）。
- **Wave 3（非 IT 行业规模化复制）**：`REM-10`（追问话术 + 编码前假界面原型 + Pre-Mortem 风险反问）+ `REM-11`～`REM-15`（多栈摸底、人话交付生成器、UI 减法与旧脚本退役）。

---

## 八、甲方三方（老板 / 员工 / 技术）终验真实评价与新暴露缺陷（`D-076`～`D-079` · 2026-12-31 16:16）

> 老大在终验完成后向甲方三方收集了不美颜的一手评价。对方一针见血地指出了班底与交付纪律里最隐蔽的 4 颗深层病灶（已全部逐条核实并补充入账；完整 8 大域汇总包见 [phase-a-all-problems-summary-for-discussion.md](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/docs/phase-a-all-problems-summary-for-discussion.md)）。

### 8.1 甲方三方原话留档
- **老板（效率 A / 需求解答 A- / 完成情况 A-）**：「扣分在满话：说“已全部自测通过、53ms、48/48”，结果拿轻量演示库的结论当全量真数据；**像是“证明自己过”，不是“找自己死”**……B2 首版只挂横幅没真停推；切生产脚本漏了“初始化老板账号”，不是我先查，切完您会被锁在登录页外；邀请过期、文档口径对不上也反复出现。结论：会再用，但下次合同里我会加一句——**“乙方自测通过”只是证据，不是结论**。」
- **员工（上手 A / 好用 A-）**：「首屏那个“今日结论要等 68 秒”的毛病，没修之前普通员工只会觉得“这系统怎么不动”——**这种事应该他们自己先用一遍发现**。说明文档偶尔有技术词，也有和门户实际不一致的地方。想说的：**刚上线还没给我们开生产账号，新人培训、权限找我老板要，别让我们自己猜。**」
- **甲方技术（技术底子 A- / 工程纪律 B-/C+ / 沟通态度 A-）**：「最大问题是预验收不真实——3.6GB 全量库换进来后不复跑演练脚本；首页 `load()` 只在定时器里调用、首屏不加载这种状态 bug 自己测不出；切生产脚本没 bootstrap 超管；门户邀请有效期、OTP 双签、**批准备注入档（两次 `comment_len=0`）**都有洞；还有**老板初始口令是 6 位数字、通过聊天明文传递**，应尽快改强口令并不再用明文渠道。这些不是小毛病，是**“把演示当生产”**。给二期的硬建议：预验收必须全量数据 + 端到端状态 + 生产前置清单（账号初始化/权限/密钥/门户）三件齐；**让他们交《自测失败与未验证清单》，别只交“通过清单”**。」

### 8.2 三方评价新揪出的 4 项深层缺陷（`D-076`～`D-079`）
- **`D-076`（P0 · 班底“只交通过清单、不交《自测失败与未验证清单》”，制度性助长「把演示当生产」与「证明自己过，而非找自己死」）**：
  - 当前班底证据、快照、HTML 报告只突出“通过率 / 绿灯 / 48 passed”，既不强制标注每条证据的运行条件（演示小库 vs 全量生产体量、Mock vs 真机浏览器、盘中 vs 盘后），也不要求交付《自测失败与未验证清单》（哪些项未真跑、为什么 skip、本轮踩过哪些红灯、哪些前提依赖生产环境才能验证）。这正是老板与甲方技术一致打低工程纪律分（B-/C+）的根本原因。
- **`D-077`（P1 高 · 班底客户门户审批备注丢失/空备注放行驳回：`apr_*` 查盘实锤两次 `comment_len=0`，含一次 `AC-8` 空原因驳回归档）**：
  - **已查盘实锤**：`G:\tmp\bandi-phase-a\bandi-data\fde\engagements\eng-2026-01\portal\approvals\` 中：① `apr_20261231T031521574476_a04f6c7b.json`（`AC-7` 批准）`"comment": ""`；② `apr_20261231T071039542011_7fb6e508.json`（`AC-8` **驳回**）`"comment": ""`；第 3 次（`apr_20261231T073101113706_ccc45ed2.json`）才写入完整备注。
  - **源码根因（[fde-portal/src/portalPages.tsx](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/portalPages.tsx#L820-L874) & [App.tsx](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/App.tsx#L438)）**：① 备注框放在确认弹窗外部，弹窗内不可编辑，用户直接点按钮易遗漏；② 前后端均未强制拦截「`decision == rejected` 且 `comment` 为空」的提交；③ Go-Live 批准硬编码传空串 `''`。
- **`D-078`（P1 高 · 生产账号与凭据交接安全/上岗双断层：6 位弱数字口令 + 聊天明文传递 + 缺首次登录强制改密 + 上线 Day-0 员工无账号无上岗指引）**：
  - 安全侧：交付系统密码校验仅判 `len >= 6`（允许纯 6 位弱数字），缺复杂度策略、缺 `must_change_password` 首登强制改密、缺非明文一次性凭据交接；
  - 员工侧：切生产仅 bootstrap 老板 1 个超管，员工刚上线没账号、不知权限与培训找谁——班底 Day-0 上线门禁必须涵盖「强口令策略 + 首登改密 + 非明文交接 + 首批员工账号与《员工上岗一页卡》」。
- **`D-079`（P1 高 · 缺少“跨时段 + 普通员工冷开视角”的破坏性找死自查，演示态掩盖盘后 68.59s 致命状态 bug）**：
  - 演示验收发生在盘中（15s 轮询）且按既定脚本点测，漏掉 15:05 盘后 60s 轮询导致普通员工看到 68.59 秒卡死的体验故障。班底验收剧本须强制覆盖跨时段（盘前/盘中/盘后/休市）、异常态与冷登录普通员工视角，禁止只跑顺风演示剧本。








