# TASK-017（V2；T10a-2）· 可装配包：verify 运行层 + copier + 备用机装配步骤

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-05 22:05 脑验收：364 绿；真起 M1 后 runtime 4/4、event-e2e 0.14s、all 9/9 exit 0；M1 不在时 exit 2 无 SKIP；见 `T10a-2-verdict.md`） |
| _Boundary:_ | 只许**新建/修改**：`scripts\verify.py`（填运行层）、`scripts\touchstone.py`（加 `--include-handoff`）、`copier.yml`（新建）、`docs\备用机装配步骤.md`（新建）、`tests\conformance\test_packaging.py`（追加）、`.handoff\outbox\RESULT-017.md` |
| _Depends:_ | T10a-1（`9664138`：touchstone + 制度层 5/5） |
| 依据 | 交接件 §六 T10：「`copier.yml` + `verify.py`（两级：运行层+制度层）+ `touchstone.py` + 一页『备用机装配步骤』」；备用机判据：`copier copy` → `verify.py` 两级全绿 → `touchstone` 零凭据 → 起得来 → 投一个事件 → **30 秒内跑完** |

## 1. 目标（一句话）

把 `verify.py` 的**运行层**做成真的（真起链路、真投事件、真计时），再给一份**能照着点**的装配步骤与 `copier.yml`，让"备用机上装起来"变成可复跑的四步。

## 2. 要交付什么

### 2.1 `verify.py` 运行层（`--level runtime`）

四项（每项 `[OK]/[FAIL]/[SKIP] <id> <说明>`）：
1. **`contract`**：子进程跑 `scripts/check_contract_drift.py`，取**真实 exit code**（0 ⇒ OK）。
2. **`conformance`**：子进程跑 `<venv python> -m pytest tests/conformance -q`，exit 0 ⇒ OK；打印摘要行。
3. **`m1`**：调 `M1_BASE_URL`（默认 `http://127.0.0.1:18085`）`/healthz` ⇒ 200 且 `ok=true`、`degraded=false`；不通 ⇒ **FAIL 并提示"先起 M1（scripts/dev_up.ps1）"**（**不许 SKIP 假装绿**）。
4. **`event-e2e`**：用 `v2.chain.run_dispatch_guarded`（不传 worker）对真 M1 投一条 dispatch，**计时**；成功 + `elapsed < 30s` ⇒ OK（打印 run_id 与耗时）。
整体退出码：全 OK ⇒ 0；任一 FAIL ⇒ 2；环境错误（venv 缺、M1_BASE_URL 非法）⇒ 1。`--level all` = 制度层 + 运行层，两层都全绿才 0（否则 2；未实现不再有 3）。

### 2.2 `touchstone.py --include-handoff`

- 默认仍跳过 `.handoff/`；`--include-handoff` 时**连 .handoff 一起扫**（供人工审计）。
- 输出与退出码语义不变。

### 2.3 `copier.yml`（根目录）

- 合法 copier 模板配置：`_subdirectory: .`、`_exclude`（`.git/`、`.venv/`、`var/`、`vendor/`? **vendor 要保留**——契约冻结件必须随包）、`_templated` 禁止（值里无 Jinja 需求）。
- 问题：`project_name`（默认 `agentwork-v2`）、`m1_repo`（默认 `G:\Agentwork_mvp\m1-agent-run-control-plane`）、`m1_base_url`（默认 `http://127.0.0.1:18085`）。
- `_tasks` **留空**（装配动作写进文档，不让 copier 偷偷执行命令）。
- 在文件头注释写清：`copier copy <本仓> <目标>`；本机若无 copier，用 `uvx copier` 或 `pip install copier`。

### 2.4 `docs/备用机装配步骤.md`（一页，老大能照着点）

按顺序、可勾选：
1. 前置检查（Python 3.14、JDK 25、Maven 3.9.16、Git；版本命令）
2. 取代码（`git clone` 或 `copier copy`）
3. 建 venv + 装依赖（`python -m venv .venv`、`.venv\Scripts\pip install -e .`）
4. 起 M1（`scripts/dev_up.ps1 -CheckOnly` 先探，再真起；端口冲突用 18085）
5. 两级验收：`python scripts/verify.py --level all`（期望 exit 0；含四项运行层说明）
6. 凭据扫描：`python scripts/touchstone.py`（期望 0 命中）
7. 投一个事件：`python scripts/verify.py --level runtime`（event-e2e 一项即可）；或给一条 `python -m v2.chain` 示例
8. 常见坑（18080 被占 / GBK 控制台 / 权限垫片 `cc-with-allow.ps1`）

### 2.5 `test_packaging.py` 追加（≥4 条）

1. `touchstone --include-handoff`：`.handoff/` 里放假 token ⇒ 命中；**不带该 flag ⇒ 不命中**。
2. verify 运行层 `m1` 项：用本地 `http.server` 桩（返回 `{"ok":true,"degraded":false}`）⇒ OK；桩返回 500 ⇒ FAIL。
3. verify 运行层 `event-e2e`：对桩 M1（假 HTTP）不行——该用例用 **monkeypatch** 时间源/或跳过真实 M1：**若无法注入，就断言"M1 不可达时 m1 项 FAIL 且整体 exit 2"**（这是可测的真实行为）。
4. `copier.yml`：用 `yaml` 解析（`pyyaml` 若不在依赖里，用最小自检：存在、含 `_subdirectory`/`_exclude`/三个问题键，**不许为此新增依赖**——用 `json` 管不了 YAML，改为**文本断言**：文件存在且含关键键名）。

## 3. 判据
1. `pytest tests -q` 全绿（350+4 条；**修好的 healthz 那条也要绿**）。
2. **真跑**（M1 由脑侧/手侧起在 18085）：`python scripts/verify.py --level runtime` ⇒ exit 0，四项全 OK，`event-e2e` 耗时打印 <30s。
3. `python scripts/verify.py --level all` ⇒ exit 0（有 M1 时）。
4. **M1 不在时**：`--level runtime` ⇒ exit 2 且 `m1` 项 FAIL 提示"先起 M1"（**不许 SKIP 假绿**）——贴真实输出。
5. `copier.yml` 与 `docs/备用机装配步骤.md` 存在且内容齐全。
6. 契约零改动；不 commit/push/改 TASK 状态。

## 4. 纪律
纯标准库（不新增依赖）；先写代码再跑测试；真跑前用 `scripts/dev_up.ps1` 起 M1（或 `mvn exec:exec`），结束**杀进程**；遇到错误原样报停。
