# TASK-116　Template Catalog 持久化 + CLI（版本化文件存储，独立于真实业务数据）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-22 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-22 脑验收：store/CLI/旧契约 158 passed；真实 CLI 烟雾通过；边界/卫生通过） |
| **_Boundary:**（只许动） | `v2/fde/template_store.py`（新增）、`scripts/fde_templates.py`（新增）、`tests/unit/test_fde_template_store.py`（新增）、`tests/unit/test_fde_templates_cli.py`（新增，或合为前者）、`docs/fde-template-catalog-store.md`（新增）、`docs/fde-template-catalog-contract.md`（只追加实现状态/指针，不改旧契约口径）、`docs/release-v0.1.0.md`（仅 v0.1.x 增补/known limitations 更新）、`.handoff/outbox/RESULT-116.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、只读 `git diff`/`git status`；不得 commit/push/tag、不得联网、不得改 settings、不得调其它 agent、不得改 `v2/fde/template_catalog.py`、不得改 API/UI/Portal/events/旧测试/旧数据 |
| **_Depends:_**（依赖） | 当前 HEAD `4e94228`（v0.1.0 tag + v0.1.x 可选功能/管理台已验收）；`v2/fde/template_catalog.py` 纯契约（validate_template/evaluate_template/TEMPLATE_LEVELS/MIN_*）；用户已同意先做 Template Catalog、再做事件账接入；D-031 文件优先 |
| **_Commit:_**（对应提交） | 2e138a2 |

## 1. 目标

把纯契约 `v2/fde/template_catalog.py` 落成可用的**版本化文件存储 + 最小 CLI**（不需要真实业务库/L3/DBA），作为后续 API/UI 与回流治理的基础：
- 新增 `v2/fde/template_store.py`：凭 `validate_template`/`evaluate_template` 严格校验，保存/读取/列出/查询模板版本；**不可变版本、同版本同内容幂等、同版本不同内容 conflict、损坏文件不覆盖、原子写**；
- 新增 `scripts/fde_templates.py` CLI：`check <file>`、`save <file>`、`list`、`show <template_id> <version>`（支持 `--data-dir`、`--json`，可加过滤参数），风格参考现有 `scripts/fde_gates.py`/`scripts/fde_portal_admin.py`，退出码明确（0/2）；
- 测试覆盖正反例/幂等/冲突/损坏/路径安全/原子性/CLI；文档写清存储布局、CLI、未做项（不自动认证/不改 level/不写事件账、未接 API/UI/Portal）；
- 为 TASK-117（内部 Console API + FDE 管理页只读模板目录）提供稳定 store API；不在本单改 API/UI。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --short HEAD
git status --porcelain -uall
.venv/Scripts/python.exe -m pytest tests/unit/test_fde_template_catalog.py -q -p no:cacheprovider
```

HEAD `4e94228`；未跟踪 review-receipts 不读不改不提交。**先读** `v2/fde/template_catalog.py`、`docs/fde-template-catalog-contract.md`、`scripts/fde_portal_admin.py` 的参数/退出码/输出风格、`v2/fde/store.py`/`v2/portal/admin.py` 中版本化文件存储风格（如有）。

## 2. 契约

### A. 新模块 `v2/fde/template_store.py`（纯标准库；无网络/子进程；不碰真实客户数据）
建议 API（等价可，但当单据必须实现，供 TASK-117 调用）：
- 异常 `TemplateStoreError(Exception)`：`.code`，至少区分 `invalid`（契约校验失败，可由 TemplateCatalogError 包装/保留 code=invalid）、`not_found`、`version_conflict`、`corrupt`、`io_error`（若需要）；消息只含安全字段/路径/错误码，**不回显模板正文/敏感数据**。
- 存储根：`<data_dir>/fde/template-catalog/`（无需 engagement_id；全局模板目录）。**不得**写到真实业务库/`var/secrets`/仓库跟踪文件；测试用 tmp_path。
- **路径安全**：`template_id` 与 `version` 可能含任意非空字符串（validate 只要求非空）；落盘路径必须安全映射（例如每个 segment 用 URL-safe 编码或 sha256 映射，禁止 `..`/`/`/`\`/盘符/保留名穿越）；读取也走同一映射，**不得**直接用未净化字符串拼路径。若选择限制 template_id/version 的安全字符，须在保存/读取前明确拒绝非法值 code=invalid，且不破坏既有 template_catalog 契约（只是存储层额外约束可接受，但要写文档）。
- 建议布局（手可按实际调整但必须版本化、可枚举、可检测损坏）：`<root>/templates/<template_id_token>/<version_token>.json` 或等价；文件内容为规范化 UTF-8 JSON（sort_keys/ensure_ascii=False/indent=2 + 末尾换行；忽略顶层未知键？`validate_template` 允许未知键；建议保存时原样保存**输入合法 JSON**并做稳定序列化，**不添加/不删字段/不改 level**；或保留输入字段但规范化排序——在文档写清楚，并测试读回 == 输入（若顶层 unknown keys 的处理明确））。可选索引文件可不用（目录扫描即可）。所有读路径不创建目录/不写文件。
- 函数（建议签名，等价实现可调整但需在回执/文档说明）：
  * `save_template(data_dir: Path, data: dict) -> dict`：先 `validate_template(data)`（异常转换为 `TemplateStoreError(code="invalid")` 或允许原 TemplateCatalogError 向上？TASK-117 需统一；建议统一 `TemplateStoreError`）；`evaluate_template(data)` 得报告。若目标版本文件已存在：读取/解析/校验现有内容，内容与规范化输入**字节/逻辑一致** → 幂等返回原路径/原文件，不重写（mtime 不变）；内容不同 → `TemplateStoreError("version_conflict")`，**绝不覆盖**；已有文件损坏（坏 JSON/非对象/不符合契约?）→ `TemplateStoreError("corrupt")`，不覆盖。不存在 → 确保父目录存在，先写同目录临时文件（含 pid/随机后缀），`os.replace` 原子落盘；失败清理临时；返回 `{template_id, version, path (str), eligible, blocked_reasons, created?/idempotent?}`（不要返回无关内部堆栈；路径可为绝对或相对，文档写清）。
  * `get_template(data_dir, template_id, version) -> dict`：返回保存的模板结构（可包含原始字段；校验合法才返回；不存在 `not_found`；损坏 `corrupt`，不修复/不覆盖）。
  * `list_templates(data_dir, *, level="", owner="", customer="", eligible_only=False) -> list[dict]`：枚举有效模板版本，每条至少含 `template_id,name,level,owner,version,measured_at,eligible,blocked_reasons,successful_reuses,distinct_customers,path`（可按实际增字段）；按稳定顺序排序（如 template_id,version）。过滤：level/owner 精确匹配；customer 对 `reuse_evidence` 中 `success is True` 的 `customer_ref` 匹配（或文档定义）；eligible_only 为 true 只返回 evaluate eligible。**读路径不创建目录**；缺失根目录 → 空列表（或明确 not_found？建议空列表，方便 UI）；损坏文件：不能静默当合法条目；应 `TemplateStoreError("corrupt")` 或显式跳过并记录？为安全/可发现，建议默认遇到损坏文件抛 `corrupt`（含安全路径/文件名），但可提供 `list_templates(..., strict=False)` 跳过? TASK-117 需稳健 UI；在文档和测试明确一种行为：**建议 list 返回合法条目并对损坏文件用 `corrupt_files` 结果或抛错**——选一种，测试覆盖，不隐藏损坏。若采用抛错，TASK-117 API 需捕获；若采用 `list_templates` 返回 `{items, corrupt_files}` 会更复杂。请以简单+安全优先：`list_templates` 抛 `TemplateStoreError("corrupt")`（不修改文件），并文档注明；或提供独立 `list_templates_report`；在回执写明。
  * `get_template`/`list` 不自动评估/重写/修正；评估是只读计算。
- 并发/原子：至少 file lock（参考现有 `v2/fde/events.py` `_ledger_lock` 或 `os.open` 锁；Windows 兼容）或原子 replace+存在检查；同进程/跨进程同版本并发保存不得覆盖/丢更新（可锁整个 save）；锁文件也应在 root 下、不提交。不得在测试外留下锁。
- 不自动创建模板 / 不改 level / 不自动升级降级认证；保存原始 level+证据，`eligible` 是 evaluate 结果；**认证/对外承诺仍由人工**；文档保留 TASK-105 边界。

### B. 新 CLI `scripts/fde_templates.py`
- 参考 `scripts/fde_portal_admin.py` 的 UTF-8 输出/参数风格；全局 `--data-dir`（缺省 `<repo>/var`，与 Console 一致）、`--json`（子命令前后可用）；
- 子命令：
  * `check <file>`：读 JSON 文件（不可读/坏 JSON → 安全错误 exit 2；不输出全文/路径可）；`validate_template` + `evaluate_template`；输出合法/eligible/blocked_reasons 摘要；`--json` 输出机器可读（如 `{valid, eligible, level, blocked_reasons, report}` 或直接 report；文档写清）；**默认 check 退出码：schema 非法/坏 JSON=2；schema 合法（即使 eligible=false）输出报告/退出 0，除非加 `--require-eligible`（加后 eligible=false → exit 2）**（可选参数；若无则明确文档）。
  * `save <file>`：读 JSON → `save_template`；成功输出 template_id/version/eligible/blocked_reasons/path/idempotent；invalid/conflict/corrupt/io → exit 2 安全错误（不打印模板正文/凭据）；同版本同内容第二次成功幂等不重写；同版本不同内容 exit 2 且文件不变；保存前不自动改 level。
  * `list`：调用 `list_templates`；支持 `--level/--owner/--customer/--eligible-only`（至少 level/owner/customer 之一可；`eligible_only` 可选）；输出列表或 JSON；无目录 → 空列表 exit 0；损坏 → exit 2 安全错误。
  * `show <template_id> <version>`：显示模板摘要 + 报告（不必输出整份敏感正文？模板是内部可配置，不含真实客户；可输出完整模板 JSON 供操作员；但避免 untrusted 终端控制字符? 可 safe JSON；按现有 CLI 风格；文档写明）；not_found/corrupt exit 2。
  * `--help`/子命令 help。
- CLI 不得写 `var/` 以外（`save` 写到 data-dir）；不联网/不读 review-receipts/secrets；不打印 token/密码。

### C. 测试（新增）
1. `tests/unit/test_fde_template_store.py`：
   - 合法 `pattern`/`accelerator`/`certified_solution`（用合成 fixture，如 docs 示例）保存/读取/列表；返回值/文件 JSON 合法性/稳定排序；`evaluate` 结果与内核一致（不修改输入、不自动改 level）；
   - 同版本同内容幂等（mtime/bytes 不变）；同版本不同内容 `version_conflict`（原文件不变）；corrupt 文件（坏 JSON/非法结构）`corrupt` 不覆盖不修复；`get` not_found；读操作不创建目录；
   - 路径安全：`../x` / `a/b` / 空/反斜杠/绝对路径/Windows 保留名等（按实现约定）不会写出 root；若用 encode/hash 能正常 round-trip 怪异 ID 则测试；不允许穿越；模板未知额外字段/ Unicode 正常；
   - 过滤 `level/owner/customer/eligible_only`；`list` 损坏行为；原子写失败清理（可用 monkeypatch/只读父目录等测试；若平台不可靠则用现有风格证明替换原子性/无残留 tmp）；
   - 并发/锁至少测试两次保存相同/不同版本不丢；若跨进程不便，进程内线程/多次顺序；文档记录。
2. `tests/unit/test_fde_templates_cli.py`：`check/save/list/show/--json/--help` 退出码与输出（valid eligible/invalid/not eligible/version_conflict/corrupt/not_found；无目录 list 空；save 幂等；不打印敏感）；如需 `--require-eligible` 覆盖。
3. 回归 `tests/unit/test_fde_template_catalog.py` 全绿（不改契约内核）。
4. 文档 `docs/fde-template-catalog-store.md`：存储布局/安全路径/函数/CLI 示例/退出码/幂等/冲突/损坏/不做自动认证、未接 API/UI/事件账/不迁移真实数据、后续 TASK-117；更新 `docs/fde-template-catalog-contract.md` 状态指针；`docs/release-v0.1.0.md` 的 v0.1.x 增补与 known limitations 中 Template Catalog 只到契约→持久化/CLI 已完成、API/UI 仍待 TASK-117；不要改历史 tag 验收数据/不声称认证。
- 不写真实个人数据/凭据；测试 fixture 只用合成值（`owner@local`, `cust-a` 等）。

## 3. 验收判据

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | store 单测 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_template_store.py -q -p no:cacheprovider` | 全绿 |
| 2 | CLI + 旧契约回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_templates_cli.py tests/unit/test_fde_template_catalog.py -q -p no:cacheprovider` | 全绿 |
| 3 | 真实 CLI 烟雾（临时 data_dir） | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' scripts\fde_templates.py --help`；用临时合成模板 JSON 跑 `check`→`save`→`list`→`show`（回执贴命令/输出摘要；临时文件用后清理，不碰 var/secrets） | exit 0；幂等/冲突/坏文件负例 exit 2；无残留 |
| 4 | 卫生/边界 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall; git diff --check` | 仅 Boundary + 既有 receipts；无空白错误 |

## 4. 禁区

- 不 commit/push/tag；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts/`var/secrets`；不改 `v2/fde/template_catalog.py`、`v2/fde/events.py`、Portal/Console API/UI、旧测试安全断言；不写真实客户/个人数据/凭据/OTP；不打印 token/密码/正文敏感信息；不自动认证/升级/降级/修改 level；不把文件写到 data-dir 外。
## 5. 回滚

删除新增文件并回退 Boundary 文档到 `4e94228`；无已有数据/内核改动；临时/测试数据可删。
## 6. 回执要求

写 `.handoff/outbox/RESULT-116.md`：改了哪些文件、store API/路径布局/锁与原子方案/CLI 退出码、§3 真实完整输出、修复前会红理由、未做项（API/UI/events）、下次第一件事。禁止写 raw token/OTP/密码。
