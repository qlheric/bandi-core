# RESULT-119 — README 重构 + 发布说明/运维文档同步到当前 master

- 任务：`.handoff/inbox/TASK-119.md`
- 基线 HEAD：`f0203e0`（未 commit / 未 push / 未打 tag / 未改 TASK 状态）
- 日期：2026-12-22

## 1. 改动文件（均在 Boundary 内）

| 文件 | 改动 |
|---|---|
| `README.md` | 全文重构（见 §2） |
| `docs/release-v0.1.0.md` | 重构为「v0.1.0 历史发布 + master v0.1.x 增量」（见 §3） |
| `docs/fde-portal-runbook.md` | 4 处过时/矛盾句修复（见 §4） |
| `pyproject.toml` | 仅 `description` 一行（`version` 仍 `0.1.0`，未 bump；见 §5） |
| `.handoff/outbox/RESULT-119.md` | 本回执 |

未新增 `docs/STATUS.md`（可选，未加）。未改业务代码/测试/配置/其它 docs/旧 `.handoff` 报告。

## 2. README 重构摘要

按新读者视角重排为 10 节：定位与范围（三块要造的 + 不做）→ 当前版本与进度（master）→ 已知限制 → FDE 交付能力一览 → 快速开始 → 文档导航 → 目录 → 运行账轮转（T17a）→ 红线与治理 → 命名/两个 GitHub 库 → 凭据纪律。

- **版本口径**：写明 `v0.1.0` = tag `157b896`（当时 3750 passed/4 skipped）；master 含 v0.1.x 增量（TASK-113～118）、**未另打 tag（没有 v0.1.1）**；不是生产正式版/真实 L3/客户上线验收。
- **测试数**：当前收集 **3928 tests**（本单手跑 collect 确认）；最近全仓 **3924 passed, 4 skipped, 0 failed**（2026-12-22，STAGE12）；并注明与 tag 3750 / 封版收集 3754 不混用。删除了旧 `3754 tests` / `2026-12-21 基线` 口径。
- **状态表**更新：SSE 改 `fetch` + `X-Console-Token`（15s 轮询兜底）；FDE 重型管理台「管理」页三片；Portal OTP 前端入口；Template Catalog 存储+CLI+只读 API+TEMPLATES 面板（保存仅 CLI/不自动认证/不改 level/未接 Portal·事件账）；事件账仅接 Portal 新 AC/Go-Live 签认（双投影安全选源、`lifecycle_shadow`）；SMTP/ClamAV；模拟 PostgreSQL synthetic（非 L3）。
- **删除的过时/矛盾句**：`3754 tests`、`Template Catalog 仅契约内核`、`事件账未接 Portal 写入`、`SSE 退化轮询`、`FDE 重型管理台未做`、`FDE 最小 CLI（只列 CLI）`。
- **保留**：品牌定位与执行内核定位、三块+不做、六条红线、运行账轮转 T17a、命名与 `qlheric/bandi-core` vs `qlheric/bandi` 区别、凭据纪律、快速开始命令、目录树（补 `fde_templates`/`fde_event_reconcile`/`template_store.py`）。
- 所有链接为相对链接并校验存在（§6）。

## 3. release notes 整理摘要（`docs/release-v0.1.0.md`）

- 标题副标改为「v0.1.0（历史发布）+ master 上的 v0.1.x 增量（未另打 tag）」，文件名不变。
- 删除顶部堆叠的 5 段「tag 后 v0.1.x 增补」引用块（原来 118 在 117 前、116 处写「未接 API / UI」与 117 矛盾），改为：
  - §1 v0.1.0 历史发布（tag `157b896`，3750 passed/4 skipped，当时口径；并标明当时事件账未接 Portal、Template Catalog 只有契约内核）；
  - §2 当前 master 的 v0.1.x 增量：按 TASK-113→118 顺序一行一单的表格，统一当前口径。
- §3 验收证据：保留全部历史数字（3672 / 3754 封版收集 / 3750 tag / 3824 STAGE11），新增 **最新全仓 3924 passed, 4 skipped, 0 failed（2026-12-22）** 与 **当前收集 3928**，并加「不同时点不混用」说明。真实 SMTP 行去掉了具体域名/地址（只保留事实）。
- §4 Known limitations：按 TASK §2 重写 9 条；不再写「Template Catalog 仅契约」「未接 API / UI」「SSE 退化轮询」「重型管理台未做」「事件账未接 Portal 写入」；改为事件账仅 AC/Go-Live 已接、证据/CR/交接/phase 未接、存量不迁移不补录。
- §5 下一步：已完成项单列一行；剩余项列「事件账写入扩展 / 旧数据策略」「Template Catalog 事件账·人工认证·Portal」「真实 L3/DBA」「真实部署前安全复核」「v0.1.1 待封版决定」。
- §6 参考：补 `fde-event-ledger-portal.md`、`fde-template-catalog-store.md`。

## 4. runbook 矛盾修复（`docs/fde-portal-runbook.md`，4 处）

1. 头部简介：`FDE 最小 CLI、FDE 重型管理台` → `FDE 最小 CLI + FDE 重型管理台（内部工作台 /fde/「管理」页）`。
2. §3 标题：`FDE 操作（最小 CLI）` → `FDE 操作（最小 CLI；重型管理台见 §3.4）`。
3. §5.2 `Template Catalog` 条目：删掉重复且自相矛盾的「事件账仍未接 Portal 写入」，拆成三条独立表述——Template Catalog 已完成存储+CLI+只读 API/UI（未接事件账/Portal、保存仅 CLI、不自动认证/不改 level）；重型管理台三片已完成；事件账仅 AC/Go-Live 已接、证据/CR/交接/phase 未接、真实 L3/DBA 未做。
4. §6 末尾：发布/可见性/CR 管理走 CLI 或管理页，补一句模板保存走 `scripts/fde_templates.py save`。

其余安全/运维段落未动。runbook 内无 3754/旧测试数。

## 5. pyproject（可选）

仅改 `description` 一行：`dispatch（点将台）⇄ run（M1）的翻译层` → `班底执行内核：dispatch⇄run 翻译、交付门禁、FDE/Client Portal 与事件治理`。`version` 保持 `0.1.0`。

> 申报：该文件原为 CRLF 工作副本，git diff 仅一行内容变化；git 提示「CRLF will be replaced by LF the next time Git touches it」（既有属性，改动前同样存在），无空白错误（`git diff --check` 通过）。

## 6. 判据实测输出

### 基线

命令：`git rev-parse --short HEAD && git status --porcelain -uall && .venv/Scripts/python.exe -m pytest tests --collect-only -q -p no:cacheprovider`（尾部）

```
f0203e0
?? .handoff/inbox/TASK-119.md
?? fde-portal/review-receipts/
?? fde-ui/review-receipts/
3928 tests collected in 1.30s
```

### 判据 2：过时口径 grep

命令：`grep -n -E '3754 tests|3754 条|Template Catalog 仅契约|事件账未接 Portal 写入|FDE 重型管理台未做|SSE 退化轮询|事件账仍未接 Portal|未接 API / UI' README.md docs/release-v0.1.0.md docs/fde-portal-runbook.md`

输出（仅 1 行）：

```
docs/release-v0.1.0.md:53:| 封版基线收集（2026-12-21） | `tests --collect-only -q`：**3754 tests collected**（v0.1.0 封版当时） | 历史记录 |
```

说明：该行是 TASK §2 / §B 要求保留的**历史事实**（v0.1.0 封版当时的收集数，已标注「v0.1.0 封版当时」「历史记录」并注明与 3928 不混用），保留。其余全部清零；README 与 runbook 均无命中。

### 判据 3：链接/卫生

命令：`git diff --check && git status --porcelain -uall && git diff --stat`（git diff --check 无输出）

```
warning: in the working copy of 'pyproject.toml', CRLF will be replaced by LF the next time Git touches it
 M README.md
 M docs/fde-portal-runbook.md
 M docs/release-v0.1.0.md
 M pyproject.toml
?? .handoff/inbox/TASK-119.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
 README.md                  | 116 +++++++++++++++++++++++++++++----------------
 docs/fde-portal-runbook.md |  10 ++--
 docs/release-v0.1.0.md     | 114 ++++++++++++++++++++++--------------------
 pyproject.toml             |   2 +-
 4 files changed, 143 insertions(+), 99 deletions(-)
```

- 只动 Boundary 四个文件（+ 本回执）；未跟踪的 `inbox/TASK-119.md` 与既有 `review-receipts/` 不算越界（未读/未改）。
- 无代码/测试改动。

### 判据 4：链接存在性（只读校验）

用 `.venv/Scripts/python.exe -c` 扫三份文档中的相对 `](...)` 链接，逐个检查文件存在；输出 `link check done`，无 `MISSING`（全部有效，含 `docs/release-v0.1.0.md`、`docs/fde-template-catalog-store.md`、`docs/fde-event-ledger-portal.md`、`docs/fde-portal-runbook.md`、`docs/备用机装配步骤.md` 等）。

### 工具副产品 / 临时文件申报

- 仓外临时脚本 `C:\Users\38628\AppData\Local\Temp\t119_patch.py`、`t119_patch2.py` 已运行后删除（已确认不存在）；不在仓库内。
- 未生成 `__pycache__` 新改动（`git status` 无变化）；未创建 `docs/STATUS.md`。
- 未读/未改 `review-receipts/`；未联网；未 commit/push/tag；未改 settings。

## 7. 口径与准确度自检

- 版本：v0.1.0 tag `157b896`（3750/4 skipped）；master TASK-113～118 未另打 tag ✅
- 测试：收集 3928；最新全仓 3924 passed / 4 skipped / 0 failed（2026-12-22）✅
- 非生产/非真实 L3/非客户上线验收，多处明确 ✅
- Template Catalog：存储+CLI+只读 API+管理页只读面板；保存仅 CLI、不自动认证、不改 level、未接 Portal/事件账 ✅
- 事件账：仅 AC/Go-Live 新签认已接；证据/CR/交接/phase 未接；旧数据不迁移不补录 ✅
- 未写真实凭据/域名/邮箱/手机；SMTP 行只留事实描述 ✅
- 两个 GitHub 库：`qlheric/bandi-core`（代码仓）vs `qlheric/bandi`（产品/制度仓）✅

## 8. 遗留项 / 需要拍板

- 无阻塞项。可选后续：是否新增 `docs/STATUS.md` 一页；下次封版时是否打 `v0.1.1` 并把 README §2「未另打 tag」更新。

## 9. 下次接着做什么

1. 大脑验收本单（看 `git diff` 四个文件 + 本回执）。
2. 验收通过后由大脑 commit/push 并记 `_Status:_` / `_Commit:_`。
3. 下一单若继续 v0.1.x：事件账写入扩展到证据/CR/交接/phase，或 Template Catalog 人工认证边界——先出 TASK 再动手。
