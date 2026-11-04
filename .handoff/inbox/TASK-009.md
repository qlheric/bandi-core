# TASK-009（V2；T5a）· 交付门禁脚本骨架（八步 + 读回真状态 + 幂等）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-05 05:15 脑验收：221 绿；secrets 阴性对照真红且不回显；干净树上门禁 exit 0；见 `T5a-verdict.md`） |
| _Boundary:_ | 只许**新建**：`scripts\delivery_gate.py`、`docs\delivery-gate.md`、`tests\integration\test_delivery_gate.py`、`.handoff\outbox\RESULT-009.md` |
| _Depends:_ | T4（213 测试绿）· `scripts\check_contract_drift.py`（已有）· M1 `java/control-plane`（已有 42 测试） |
| 依据 | autoloop `plugins/delivery/delivery.ts` 的语义（**每步读回真状态、不信上一步响应、失败可续、幂等重跑**）；交接件 §四「② CI 门禁 · 八步」 |

## 1. 目标（一句话）

写一个**本地交付门禁** `scripts/delivery_gate.py`：八步逐项**读真状态**（不信任上一步输出）、失败即停并精确指出哪步、重跑幂等、最后落一份机器可读 verdict；配一份 `docs/delivery-gate.md` 写清八步定义与 autoloop 语义对照。

## 2. 八步定义（本单以此为准）

| # | 步骤 id | 跑什么 | 怎么"读回真状态" |
|---|---|---|---|
| 1 | `scope` | 变更范围 vs 单据边界 | `git status --porcelain` + `git diff --name-only <base>..HEAD`，与最新 TASK 卡的 `_Boundary:_` 比对；越界 ⇒ fail（列出越界文件） |
| 2 | `contract` | 契约漂移 | 跑 `scripts/check_contract_drift.py`（读 `vendor/FREEZE.sha256` 实际比对；exit≠0 ⇒ fail） |
| 3 | `secrets` | 敏感信息扫描 | 扫**变更文件**：`sk-[A-Za-z0-9]{20,}`、`AUTH_TOKEN\s*[:=]\s*\S{8,}`、`BEGIN .*PRIVATE KEY`；命中 ⇒ fail（只报文件:行，**不回显内容**） |
| 4 | `tests` | V2 全量测试 | 真跑 `.venv/Scripts/python.exe -m pytest tests -q`，取**真实 exit code**（不许解析 stdout 猜） |
| 5 | `m1` | M1 全量测试（跨仓） | 真跑 `G:/develop/apache-maven-3.9.16/bin/mvn.cmd -f <M1>/java/control-plane/pom.xml clean test`，取真实 exit code |
| 6 | `docs` | 交接四件套 | 最新 TASK 卡状态=已完成；对应 `RESULT-*.md` 存在；交接件 mtime 晚于最后一次提交？——**只做前两项硬判**，第三项输出"提示"不计 fail |
| 7 | `rollback` | 回滚方案可执行 | 记录 `git rev-parse HEAD` 为 base；检查 `git revert --no-commit <base> --dry-run` 等价性用 `git revert` 到临时 worktree？——**简化**：要求 `git cat-file -e <base>` 通过 + 工作树干净，并在 verdict 里写 `rollback_cmd="git revert <base>"` |
| 8 | `verdict` | 汇总 | 写 `var/delivery/<HEAD前12>.json`：`{sha, when, steps:[{id, ok, detail, ms}], status: success|failure}`；同时更新 `var/delivery/latest.json` 软链/副本 |

**语义要求（照 autoloop）**：
- 每步执行后**重新读一次系统真状态**（如 exit code、文件内容），不信上一步的缓存；
- 任一步 fail ⇒ 立即停（fail-fast），verdict 里 status=failure 且保留已跑步骤；
- **可续**：`--only scope,contract` 可只跑子集；`--resume` 从上次 verdict 的失败步继续（已通过的步跳过但**重新确认**）；
- **幂等**：同一 HEAD 重跑两次，verdict 除 `when`/`ms` 外内容一致（测试要断言）。

## 3. CLI

```bash
python scripts/delivery_gate.py                     # 全八步
python scripts/delivery_gate.py --only scope,secrets,docs   # 子集
python scripts/delivery_gate.py --base <sha>        # 指定 base（默认 HEAD~1）
python scripts/delivery_gate.py --json              # 只输出 verdict JSON（给 CI/脑用）
```
退出码：全过 0；任一步 fail 2；环境错误（缺 python/mvn/git）1。

## 4. 测试 `tests/integration/test_delivery_gate.py`（≥6 条）

1. 全过场景：`--only scope,contract,secrets,docs` 在当前干净仓上跑 ⇒ exit 0，verdict 文件生成且 `status=success`。
2. `scope` 越界：临时造一个不在边界内的文件（未跟踪）⇒ 该步 fail，exit 2，detail 含文件名（用临时 git 仓或 monkeypatch 边界文件，**不许改真仓 TASK 卡**）。
3. `secrets` 命中：临时文件里写假 token（`sk-` + 30 位）⇒ fail，detail 只含路径不含内容。
4. `contract` 漂移：临时改一个 vendor 文件副本？——**不许动真 vendor**：用 monkeypatch 让 drift 返回 exit 2 ⇒ fail。
5. **幂等**：同一 HEAD 连跑两次 `--only scope,docs`，两次 verdict 的 `steps[].ok` 与 `status` 一致。
6. fail-fast：构造 `--only secrets,tests` 让 secrets 失败 ⇒ `tests` **未被记录**（或 status=failure 且只含 secrets）。

## 5. 判据
1. `pytest tests -q` 全绿（213 不许红）。
2. `python scripts/delivery_gate.py --only scope,contract,secrets,docs` ⇒ exit 0（真实输出）。
3. drift 0；vendor 零改动。
4. 6 条测试逐条贴名与结果。
5. `docs/delivery-gate.md` 含八步表 + autoloop 语义对照（读回/幂等/可续/失败留待重试）。
6. 回执 `RESULT-009.md` 七节 + 真实输出。

## 6. 纪律
- 不新增依赖（纯标准库 subprocess/json）；第一步就 Write 建 `scripts/delivery_gate.py`。
- 不改 vendor/、M1 仓、既有测试、真仓 TASK 卡；不 commit/push；不改 TASK 状态；遇到环境错误原样报停。
