# RESULT-112　对应 TASK-112

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-21 |
| 结论 | 完成 |

## 1. 改了哪些文件

| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `README.md` | 重构「现在到哪了」到 2026-12-21 / v0.1.0 开发第一版；加版本标识与 `docs/release-v0.1.0.md` 链接；补 portal-only 启动命令、FDE/Portal/SMTP/扫描器/索引顾问等文档链接；更新目录（`v2/console`、`v2/fde`、`v2/portal`、`fde-portal`、`fde-ui`、测试 3754）；凭据纪律补本地 gitignored secret/helper；移除 2026-11-17 / 1435 collected / 1431 passed 等旧行 | +28 / -17 |
| `docs/fde-portal-runbook.md` | §5 拆为 5.1「本机已完成配置」（真实 SMTP、ClamAV、启动 helper、状态自查；未配置 fail-closed 仍然成立；不写密钥值）与 5.2「仍未启用 / 未完成」（生命周期 `legacy_stage_mapping`、事件账未接 Portal 写入、索引顾问 + 模拟 PostgreSQL `source=synthetic` 非 L3、Template Catalog 仅契约、FDE 重型管理台未做、存量未迁移、SSE 退化）；§6 备份补 `var\secrets\` 说明 | +18 / -8 |
| `docs/fde-mail-adapter.md` | 头部与 §7 把「未做真实外部 SMTP smoke」改为 2026-12-21 阿里云 DirectMail 真实外发已验收的历史/完成记录（`mail.qinlihang.com`、`no-reply@mail.qinlihang.com`、`smtpdm.aliyun.com:465`；无凭据）；保留配置/错误/默认关闭/fail-closed/本地假 SMTP 语义 | +5 / -2 |
| `docs/fde-aliyun-directmail-setup.md` | 更新日期与首页状态（SMTP + ClamAV，未配置 fail-closed）；「首次真实 smoke（等账号/域名/凭据准备好后）」改为「真实外部 smoke 记录（2026-12-21 已完成）」；不扩大安全/未做口径 | +6 / -6 |
| `docs/fde-l3-replay-intake.md` | 状态块、§7、§9 补指向 `scripts/fde_sim_pg.py` / `docs/fde-simulated-postgres-replay.md`（`source=synthetic`、`l3_acceptance=false`、非真实 L3、不替代真实脱敏回放包与独立 DBA 复核）；不改契约代码/规则 | +4 / -0 |
| `docs/release-v0.1.0.md` | **新增**：标题「班底 v0.1.0 — 开发第一版（2026-12-21）」；定位（开发阶段/内部验收第一版；合成数据与本地模拟库；不是生产正式版/真实 L3/客户上线验收）；已完成能力摘要；验收证据（TASK-109/110/111 定向、真实 SMTP、TASK-110 后全仓 3672 passed / 4 skipped、封版基线收集 3754 tests、最终全仓见 v0.1.0 tag 最终验证记录）；9 条 known limitations；v0.1.x 下一步；参考链接 | 73 行（新增） |
| `docs/fde-simulated-postgres-replay.md` | 核对后**未改**：TASK-111 新写，当前口径无过时断言（无 1431 passed / 未做真实外部 SMTP smoke / 未配置保持关闭） | 0 |
| `.handoff/outbox/RESULT-112.md` | 本回执（新增） | — |

**豁免申报 / 卫生说明**：

- 运行 `pytest` 可能刷新 `__pycache__/`、`*.pyc`（被 `.gitignore` 忽略，未出现在 `git status`）；所有 pytest 均带 `-p no:cacheprovider`，未生成 `.pytest_cache/`。
- 未读/未改/未提交 `fde-portal/review-receipts/`、`fde-ui/review-receipts/`（开工前既有未跟踪文件，原样保留）。
- 未读 `var/secrets` 内容（仅在文档中按路径说明 `var\secrets\aliyun-directmail.json` 与 `var\secrets\start_console_with_aliyun.ps1`）。
- 未改任何业务代码、测试、fixtures、配置、脚本、数据、旧 `.handoff` 报告；未改 `.handoff/inbox/TASK-112.md`；未 commit / push / tag / 改 TASK 状态 / 调其它 agent / 联网 / 改 settings；未写任何 SMTP 密码 / OTP / token / 真实个人数据。
- 落盘方式：5 份已存在文档用 `Write` 整份重写（未用 `Edit`）；新增 `docs/release-v0.1.0.md` 与本回执用 `Write`。

## 2. 关键 diff 摘要

`README.md`：

```markdown
> 当前版本：**v0.1.0 开发第一版（2026-12-21）** —— 开发阶段 / 内部验收；**不是生产正式版，不是真实 L3，不是客户上线验收**。发布说明与已知限制见 [`docs/release-v0.1.0.md`](docs/release-v0.1.0.md)。

## 现在到哪了（2026-12-21 · v0.1.0 开发第一版）
...
| 测试 | 全仓收集 **3754 tests**（2026-12-21 基线）；已验收的定向结果与最终全仓口径见 [`docs/release-v0.1.0.md`](docs/release-v0.1.0.md) |
```

`docs/fde-portal-runbook.md` §5：

```markdown
## 5. 本机已配置能力与仍未完成项

### 5.1 本机已完成配置（凭据只在本地 gitignored 位置，不入库）

- **Portal 真实 SMTP（TASK-109 接入；2026-12-21 阿里云 DirectMail 真实外发已验收）**：... **未配置或配置非法时 fail-closed 仍然成立** ...
- **上传扫描器（TASK-110 接入）**：... **默认关闭**，未配置/配置非法时 fail-closed ...
- **本机启动 helper（仅本机存在，不提交）**：`var\secrets\start_console_with_aliyun.ps1` ...

### 5.2 仍未启用 / 未完成（不要描述成已完成）
- **生命周期**：... 仍为旧 `stage` 映射 ... 事件账内核已交付，但**尚未接入 Portal 写入** ...
- **核心索引顾问**：... 本地模拟 PostgreSQL 18.1 + 真实 EXPLAIN synthetic 基准（`scripts/fde_sim_pg.py` ... `source=synthetic`、`l3_acceptance=false`、`dba_reviewed=false`）... 真实 L3 ... 仍未做、不得冒充 ...
```

`docs/fde-mail-adapter.md` 头部：

```markdown
> **真实外部 SMTP 已验收（2026-12-21，历史记录）**：阿里云 DirectMail 发信域名 `mail.qinlihang.com` 验证通过，
> 发信地址 `no-reply@mail.qinlihang.com` 经 `smtpdm.aliyun.com:465`（`ssl`）真实外发成功，账号持有人确认收到；
> 临时隔离 Portal HTTP 的 `/api/portal/otp/go-live` 返回 200、`smtp_ready=true`、响应只含 `challenge_id`。
> 凭据只保存在本机 gitignored 密钥文件（`var\secrets\aliyun-directmail.json`），不入库、不写进文档/日志/回执。
```

`docs/fde-l3-replay-intake.md` 新增指向：

```markdown
> 开发阶段若需真实 PostgreSQL 计划驱动的 synthetic 基准，见 `scripts/fde_sim_pg.py` 与 `docs/fde-simulated-postgres-replay.md`（`source=synthetic`、`l3_acceptance=false`，非真实 L3、无独立 DBA 复核）；本 `l3_replay` 仅等待将来经授权的真实脱敏回放包与独立 DBA 复核。
```

`docs/release-v0.1.0.md` 头部与 known limitations 概要：

```markdown
# 班底 v0.1.0 — 开发第一版（2026-12-21）

**定位：开发阶段 / 内部验收第一版；使用合成数据与本地模拟库；不是生产正式版，不是真实 L3，不是客户上线验收。**
...
## 3. Known limitations（已知限制，必须如实对外说明）
1. 不是生产正式版，不是真实 L3，不是客户上线验收。
2. 真实 L3 / 独立 DBA 未做。
3. Template Catalog 只到契约。
4. 事件账未接 Portal 写入；客户 Portal 生命周期仍为旧映射。
5. 旧数据未迁移。
6. SSE 在内部读认证下退化轮询。
7. FDE 重型管理台未做。
8. 真实部署前必须复核安全配置（SMTP 密码轮换、ClamAV 更新与 EICAR/扫描器决策等）。
9. 其他已知限制（token/成本预算读不到；前端 OTP 入口与 FDE 工作台仍轻量）。
```

## 3. 我亲跑过的自测（真实输出）

> 以下命令在本会话 Git Bash 下执行（与 TASK 的 PowerShell 判据等价；带 `| head` / `| tail` 的已标注过滤）。

### 3.0 开工基线 / 收集

```text
$ git rev-parse --short HEAD && echo '---status---' && git status --porcelain -uall | head -50 && echo '---collect---' && .venv/Scripts/python.exe -m pytest tests --collect-only -q -p no:cacheprovider | tail -3
cc936e3
---status---
?? .handoff/inbox/TASK-112.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
---collect---
tests/unit/test_zcode_adapter.py::test_zcode_is_registered

3754 tests collected in 2.04s
```

> 过滤说明：`git status` 用 `| head -50`、pytest 用 `| tail -3`（已截断到上述行数）。

### 3.1 判据 2（文档无旧口径）

```text
$ grep -nE '1431 passed|未配置.*保持关闭|未做真实外部 SMTP smoke' README.md docs/fde-portal-runbook.md docs/fde-mail-adapter.md docs/release-v0.1.0.md
（无输出）
```

```text
$ .venv/Scripts/python.exe -c "import re,pathlib; pat=re.compile(r'1431 passed|未配置.*保持关闭|未做真实外部 SMTP smoke'); files=['README.md','docs/fde-portal-runbook.md','docs/fde-mail-adapter.md','docs/release-v0.1.0.md']; hits=[(f,i+1,l.rstrip()) for f in files for i,l in enumerate(pathlib.Path(f).read_text(encoding='utf-8').splitlines()) if pat.search(l)]; print('matches:', len(hits)); print(hits)"
matches: 0
[]
```

### 3.2 判据 3（卫生）

```text
$ git diff --check
（无输出）

$ git diff --stat
 README.md                           | 45 +++++++++++++++++++++++--------------
 docs/fde-aliyun-directmail-setup.md | 12 +++++-----
 docs/fde-l3-replay-intake.md        |  4 ++++
 docs/fde-mail-adapter.md            |  7 ++++--
 docs/fde-portal-runbook.md          | 26 +++++++++++++++-------
 5 files changed, 61 insertions(+), 33 deletions(-)

$ git diff --numstat
28	17	README.md
6	6	docs/fde-aliyun-directmail-setup.md
4	0	docs/fde-l3-replay-intake.md
5	2	docs/fde-mail-adapter.md
18	8	docs/fde-portal-runbook.md
```

> 说明：`git diff --stat` / `--numstat` 只统计已跟踪文件的改动；新增的 `docs/release-v0.1.0.md`（Boundary）与 `.handoff/outbox/RESULT-112.md` 为 untracked，见 §3.3 / §3.7 的 `git status`。

### 3.3 判据 1（收集 / 边界）

```text
$ git status --porcelain -uall
 M README.md
 M docs/fde-aliyun-directmail-setup.md
 M docs/fde-l3-replay-intake.md
 M docs/fde-mail-adapter.md
 M docs/fde-portal-runbook.md
?? .handoff/inbox/TASK-112.md
?? docs/release-v0.1.0.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
```

> 该输出为本回执落盘前的快照；回执落盘后的最终 status 见 §3.7。

### 3.4 相关文档测试与复跑收集

```text
$ .venv/Scripts/python.exe -m pytest tests/unit/test_cr_policy_surface.py -q -p no:cacheprovider
.......                                                                  [100%]
7 passed in 1.08s
```

```text
$ .venv/Scripts/python.exe -m pytest tests --collect-only -q -p no:cacheprovider | tail -2
3754 tests collected in 1.14s
```

> 过滤说明：pytest 用 `| tail -2`。`test_cr_policy_surface.py` 会读取 `docs/fde-portal-runbook.md`（以及 FDE UI 源码、portal-only 测试），本单改 runbook 后仍 7 passed。

### 3.5 链接存在性核对

```text
$ .venv/Scripts/python.exe -c "import pathlib,re; root=pathlib.Path('.'); files=['README.md','docs/fde-portal-runbook.md','docs/fde-mail-adapter.md','docs/fde-aliyun-directmail-setup.md','docs/fde-l3-replay-intake.md','docs/release-v0.1.0.md']; missing=[]; [missing.append((f,t)) for f in files for t in re.findall(r'\]\(([^)#]+\.md)\)', (root/f).read_text(encoding='utf-8')) if not ((root/f).parent/t).is_file()]; print('missing_links:', missing)"
missing_links: []
```

### 3.6 文档行数

```text
$ wc -l docs/release-v0.1.0.md docs/fde-portal-runbook.md docs/fde-mail-adapter.md docs/fde-aliyun-directmail-setup.md docs/fde-l3-replay-intake.md README.md
 73 docs/release-v0.1.0.md
191 docs/fde-portal-runbook.md
168 docs/fde-mail-adapter.md
 44 docs/fde-aliyun-directmail-setup.md
260 docs/fde-l3-replay-intake.md
140 README.md
876 total
```

### 3.7 回执落盘后的最终边界 / 卫生

```text
$ git status --porcelain -uall
 M README.md
 M docs/fde-aliyun-directmail-setup.md
 M docs/fde-l3-replay-intake.md
 M docs/fde-mail-adapter.md
 M docs/fde-portal-runbook.md
?? .handoff/inbox/TASK-112.md
?? .handoff/outbox/RESULT-112.md
?? docs/release-v0.1.0.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl

$ git diff --check
（无输出）
```

## 4. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据（命令/输出） |
|---|---|---|---|
| 1 | 收集/边界：`git status --porcelain -uall` 仅 Boundary + 既有 receipts；无代码/测试改动 | 通过：改动/新增仅 Boundary（README、4 个 docs、release-v0.1.0、RESULT-112）＋开工前既有 TASK 卡与两份 receipts；无代码/测试/配置改动 | §3.3、§3.7 |
| 2 | 文档无旧口径：`1431 passed` / `未配置.*保持关闭` / `未做真实外部 SMTP smoke` 无过时断言 | 通过：grep 无输出；显式计数 `matches: 0`、`[]`（唯一保留的是历史/完成说明，不含这些旧句式） | §3.1 |
| 3 | 卫生：`git diff --check` 无输出；`git diff --stat` 只显示 Boundary | 通过：`git diff --check` 无输出；`git diff --stat` 仅 Boundary 5 个已跟踪文件（untracked 新文件也属 Boundary，见 §3.3 / §3.7） | §3.2、§3.7 |
| 4 | 文档可读：人工核对中英/路径/链接正确；不引用不存在的文件 | 通过：markdown 链接检查 `missing_links: []`；人工核对路径/命令/链接；相关测试 7 passed；收集 3754 | §3.4、§3.5 |

## 5. 遗留 / 不确定 / 需要拍板

- **全仓最终数未在本单运行**：按 TASK 约定由脑侧跑最终全仓并在 v0.1.0 tag 落最终验证记录；`docs/release-v0.1.0.md` 已写「全仓最终验证见 v0.1.0 tag / 最终验证记录」，未编造最终数。
- **`docs/fde-simulated-postgres-replay.md` 未改**：核对后为 TASK-111 新写且当前口径无过时内容，按「不扩大」原则未动。
- **旧 README 概览行移除**：原「备用机验证」「对外契约提案」两行与 2026-11-18 长单说明在本次「现在到哪了」重构中移除（对外契约链接仍在「命名说明」保留；token/成本预算限制写入 release notes 第 9 条）。如大脑希望概览中保留，请拍板。
- **本机 helper / 密钥路径**：按文档与既有回执记作 `var\secrets\start_console_with_aliyun.ps1` / `var\secrets\aliyun-directmail.json`，按禁区未读取 `var/secrets` 内容、未验证其当前存在性；仅作文档路径说明。
- **未 commit / push / tag / 改状态**：均由大脑处理。

## 6. 建议下一步

- 大脑验收 TASK-112 并 commit / push（如封版则打 v0.1.0 tag），补记 `docs/release-v0.1.0.md` §2 的「v0.1.0 最终全仓」真实结果。
- v0.1.x 按 release notes §4 推进：Template Catalog 持久化/CLI；事件账接 Portal 写入/快照并替换 `legacy_stage_mapping`；真实部署前安全配置复核（SMTP 密码轮换、ClamAV 更新与 EICAR/扫描器决策）。

## 7. 下次接着做什么（**写给下一轮的你**）

- 做到哪了：TASK-112 已完成文档封版对齐——`README.md`、`docs/fde-portal-runbook.md`、`docs/fde-mail-adapter.md`、`docs/fde-aliyun-directmail-setup.md`、`docs/fde-l3-replay-intake.md` 已更新，新增 `docs/release-v0.1.0.md`；HEAD 仍为 `cc936e3`，未 commit。
- 下一步第一件事：读 `.handoff/inbox/` 最新一单；若大脑验收通过，由大脑 commit/push/tag 并在 release notes §2 补最终全仓结果。
- 要绕开的坑：① 本机无 `Edit`，改已存在文件用 `Write` 整份重写；② 不读/不改 `review-receipts`，不读 `var/secrets` 内容；③ `git diff --stat` 不含 untracked 新文件，边界要配合 `git status --porcelain -uall`；④ 判据 2 正则是 `未配置.*保持关闭`，同一行不要同时出现这两个词；⑤ 改 runbook 后跑 `tests/unit/test_cr_policy_surface.py`（会读 runbook 文案）；⑥ 不把开发第一版写成生产/真实 L3 已验收。
