# RESULT-116　对应 TASK-116

| 项 | 值 |
|---|---|
| 任务 | TASK-116　Template Catalog 持久化 + CLI（版本化文件存储，独立于真实业务数据） |
| 基线 HEAD | `4e94228` |
| 执行（手） | Claude Code |
| 日期 | 2026-12-22 |
| 状态 | 待大脑验收 |

> 安全：本回执不含任何 raw token / OTP / 密码 / 真实凭据；未读、未改 `review-receipts`、`var/secrets`、`var/`。

## 0. 基线（亲跑）

```
$ git rev-parse --short HEAD
4e94228
$ git status --porcelain -uall
?? .handoff/inbox/TASK-116.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_template_catalog.py -q -p no:cacheprovider
100 passed in 0.12s
```

## 1. 改了哪些文件

| 文件 | 变更 | 说明 |
|---|---|---|
| `v2/fde/template_store.py` | 新增 | 版本化不可变文件存储（纯标准库，见 §2） |
| `scripts/fde_templates.py` | 新增 | 最小 CLI：`check/save/list/show`（见 §3） |
| `tests/unit/test_fde_template_store.py` | 新增 | 35 个 store 单测 |
| `tests/unit/test_fde_templates_cli.py` | 新增 | 23 个 CLI 测试 |
| `docs/fde-template-catalog-store.md` | 新增 | 存储布局 / API / CLI / 退出码 / 边界 / 未做项 |
| `docs/fde-template-catalog-contract.md` | 改（+4 行，只追加状态指针） | 在头部追加「实现状态（TASK-116）」指针；旧契约口径未改 |
| `docs/release-v0.1.0.md` | 改（+10/-6 行） | v0.1.x 增补 TASK-116、能力表行、验收证据行、known limitations 第 3/5/7 条、§4 下一步、§5 参考 |
| `.handoff/outbox/RESULT-116.md` | 新增 | 本回执 |

未动：`v2/fde/template_catalog.py`、`v2/fde/events.py`、API / UI / Portal、旧测试、`var/`。`__pycache__` 为运行副产品（gitignored）。

## 2. 存储设计（`v2/fde/template_store.py`）

- **存储根**：`<data_dir>/fde/template-catalog/`（与 `fde/engagements/` 分离，全局模板目录，无需 engagement_id）。
- **布局**：`<root>/templates/<sha256(template_id)>/<sha256(version)>.json`（64 位十六进制路径段）。
  任意非空字符串 `template_id`/`version`（含 `../`、`/`、`\`、盘符、保留名、Unicode、超长）经 UTF-8 sha256 映射，
  不可能穿越目录；读取/列举走同一映射，且校验文件内 `template_id/version` 与路径对应（不匹配 → `corrupt`）。
- **文件内容**：输入合法 JSON 的稳定序列化（`sort_keys=True, ensure_ascii=False, indent=2` + 末尾换行）；顶层未知键原样保留，不增不删字段、不改 level；拒绝 `NaN/Infinity`。
- **API**：
  * `TemplateStoreError(code)`：`invalid / not_found / version_conflict / corrupt / io_error`；消息只含字段路径/安全相对文件片段，不回显正文；
  * `check_template(data) -> report`（纯内存 validate+evaluate，`invalid` 抛 `TemplateStoreError`）；
  * `save_template(data_dir, data) -> {template_id, version, path, idempotent, ...evaluate 报告}`；
  * `get_template(data_dir, template_id, version) -> 原始模板 dict`；
  * `list_templates(data_dir, *, level="", owner="", customer="", eligible_only=False) -> list[dict]`
    （每条含 `template_id,name,level,owner,version,measured_at,eligible,blocked_reasons,successful_reuses,distinct_customers,required_*,feedback_ref_count,path`；按 `(template_id, version)` 升序）；
  * `store_root(data_dir)`、`STORE_SCHEMA`。
- **幂等 / 冲突 / 损坏**：已存在 → 先读+校验；规范化字节一致 → 幂等（不重写、mtime 不变）；不同 → `version_conflict`；坏 JSON/非对象/不合契约 → `corrupt`；**一律不覆盖**。校验失败先于创建任何目录。
- **原子写**：`tempfile.mkstemp(prefix=".tmp-", suffix=".part", dir=<版本目录>)` → 写入 + `fsync` → `os.replace`；失败清理临时文件并抛 `io_error`。
- **锁**：模块级 `threading.RLock` + 跨进程锁文件 `<root>/.template-catalog.lock`（Windows `msvcrt.locking` / 其它 `fcntl.flock`，与 `v2/fde/events.py` 同一写法）；`save_template` 全程持锁。
- **`list_templates` 损坏行为（已选定并写文档）**：遇到损坏/不合契约/路径不匹配文件 **抛 `TemplateStoreError("corrupt")`**，不静默跳过、不改文件。TASK-117 的只读 API 需捕获该错误转明确错误响应。
- 读路径（`get_template`/`list_templates`）不创建目录、不写文件；不自动评估/修正/升级 level；不写事件账。

## 3. CLI（`scripts/fde_templates.py`）

全局 `--data-dir`（缺省 `<仓根>/var`）、`--json`（子命令前后均可）。

| 子命令 | exit 0 | exit 2 | `--json` shape |
|---|---|---|---|
| `check <file> [--require-eligible]` | schema 合法（即使 eligible=false）；加 `--require-eligible` 时要求 eligible=true | 文件缺失/不可读/坏 JSON/schema 非法/require-eligible 且 not eligible | `{"valid": true, ...evaluate 报告}` |
| `save <file>` | 保存或幂等命中 | invalid / version_conflict / corrupt / io_error / 顶层非对象 | `save_template` 返回值 |
| `list [--level --owner --customer --eligible-only]` | 成功（无目录 → 空列表） | 损坏 / io_error | `{"templates": [...], "count": N}` |
| `show <template_id> <version>` | 成功 | not_found / corrupt / 参数非法 | `{"template": {...}, "report": {...}}` |

错误写 stderr 简短中文+错误码，无 traceback、不回显正文。

## 4. 判据真实输出

### 判据 1（store 单测）
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_template_store.py -q -p no:cacheprovider
...................................                                      [100%]
35 passed in 0.68s
```

### 判据 2（CLI + 旧契约回归）
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_templates_cli.py tests/unit/test_fde_template_catalog.py -q -p no:cacheprovider
........................................................................ [ 58%]
...................................................                      [100%]
123 passed in 8.75s
```

### 判据 3（真实 CLI 烟雾，临时 data-dir）

`python scripts/fde_templates.py --help` 单独运行：exit 0（输出完整 usage，略）。

临时目录（`tempfile.TemporaryDirectory`，用后清理 `cleaned: True`）里用合成模板 `tpl-smoke/1.0.0` 跑真实子进程（`subprocess` 调 `scripts/fde_templates.py`），摘要如下（中文在管道下因控制台编码显示为乱码，退出码/字段名正常）：

```
CMD: check <tmp>\ok.json => exit 0
    valid: true / level: pattern / eligible: true / blocked_reasons: []
CMD: save <tmp>\ok.json --data-dir <tmp>\data => exit 0
    template_id: tpl-smoke / version: 1.0.0 / level: pattern / eligible: true / blocked_reasons: [] / path: <tmp>\data\fde\template-catalog\templates\<64hex>\<64hex>.json
CMD: save <tmp>\ok.json --data-dir <tmp>\data --json => exit 0
    { "template_id": "tpl-smoke", ..., "idempotent": true, "eligible": true, "level": "pattern", ... }
CMD: save <tmp>\bad.json --data-dir <tmp>\data => exit 2
  ERR 错误：version_conflict: ...
CMD: list --data-dir <tmp>\data => exit 0
    模板版本数: 1
      tpl-smoke@1.0.0  level=pattern  owner=owner@local  eligible=true  blocked=[]
CMD: show tpl-smoke 1.0.0 --data-dir <tmp>\data => exit 0
    template_id: tpl-smoke / version: 1.0.0 / level: pattern / eligible: true
CMD: check <tmp>\broken.json => exit 2
  ERR 错误：输入不是合法 JSON（第 1 行）
CMD: show nope 1 --data-dir <tmp>\data => exit 2
  ERR 错误：not_found: ...
cleaned: True
```
（同一临时目录首次运行列出的文件仅 `.template-catalog.lock` 与版本 JSON，无残留 `.tmp-*`。）

### 判据 4（卫生/边界）
```
$ git status --porcelain -uall
 M docs/fde-template-catalog-contract.md
 M docs/release-v0.1.0.md
?? .handoff/inbox/TASK-116.md
?? docs/fde-template-catalog-store.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? scripts/fde_templates.py
?? tests/unit/test_fde_template_store.py
?? tests/unit/test_fde_templates_cli.py
?? v2/fde/template_store.py
$ git diff --check
（无输出，exit 0）
```
仅 Boundary + 既有 `TASK-116.md`/`review-receipts`（未读未改）；无空白错误。

## 5. 修复前会红理由（阴性对照）

- `test_corrupt_file_not_overwritten_and_reported`：若实现改成静默跳过损坏文件或覆盖重写，`corrupt` 断言会红；若 `list_templates` 不校验损坏，则 `list` 抛错断言变红。
- `test_misplaced_file_detected_as_corrupt`：若去掉「内容与路径哈希对应」检查，会把错位文件当合法条目，`corrupt` 断言变红。
- `test_same_version_different_content_conflict_keeps_original`：若覆盖写而非 `version_conflict`，被红。
- `test_weird_ids_roundtrip_inside_root`：若直接用未净化字符串拼路径，`../escape` 等用例会越出存储根，`root in path.parents` 断言变红。
- `test_atomic_write_failure_cleans_tmp_and_leaves_no_target`：若不做 `os.replace` 失败清理，残留 `.tmp-*` 会被断言抓到。
- `test_save_does_not_change_level_even_when_not_eligible`：若保存时按门禁改 level，`level` 断言变红。

## 6. 未做项 / 遗留

- 未接 API / UI / Portal（TASK-117：内部 Console 只读 API + FDE 管理页只读模板目录）；
- 未写事件账、未做导入/迁移工具；
- 不自动认证、不改 level；
- 注意：`list_templates` 对损坏文件抛 `corrupt`，TASK-117 只读 API 需捕获并返回明确错误。

## 7. 下次第一件事

TASK-117：内部 Console 只读 API（如 `GET /api/fde/templates` / `GET /api/fde/templates/{id}/{version}`）调用
`template_store.list_templates` / `get_template`（捕获 `corrupt`/`not_found`/`invalid`），并在 FDE 管理页加只读模板目录。
