# Template Catalog 版本化文件存储与 CLI（TASK-116）

> 模块：`v2/fde/template_store.py`（纯标准库） · CLI：`scripts/fde_templates.py`
> 测试：`tests/unit/test_fde_template_store.py`、`tests/unit/test_fde_templates_cli.py`
> 状态：**已完成持久化 + 最小 CLI**；**未**接入 API / UI / Portal / 事件账（API 与只读管理页由 TASK-117 负责）。
> 契约内核：`v2/fde/template_catalog.py`（TASK-105，未改动）；契约文档：`docs/fde-template-catalog-contract.md`。

## 1. 边界

- 校验与门禁完全复用 `validate_template` / `evaluate_template`，**不改契约内核**；
- **不自动认证**：`eligible` 只是 `evaluate_template` 的只读计算结果；保存时原样保存输入的 `level` 与证据，
  **不升级 / 不降级 / 不修改 level**，认证与对外承诺仍由人工负责（见契约文档 §3）；
- **不写事件账**、不碰真实业务库、不读 `var/secrets`、不写仓库跟踪文件；
- 存储根与真实业务数据（`fde/engagements/`）分离：`<data_dir>/fde/template-catalog/`；
- 不迁移任何存量数据。

## 2. 存储布局

```
<data_dir>/fde/template-catalog/
├── .template-catalog.lock           # 跨进程文件锁（save 时创建）
└── templates/
    └── <sha256(template_id)>/       # 64 位十六进制
        └── <sha256(version)>.json   # 64 位十六进制 + .json
```

- **路径安全**：`template_id` / `version` 可以是任意非空字符串（契约只要求非空）；落盘时对 UTF-8 字节做
  sha256 作为路径段，读取与列举走同一映射。`../`、`/`、`\`、盘符、Windows 保留名、超长字符串都不会穿越目录；
  读路径只访问 `<root>/templates/<64hex>/<64hex>.json`，不直接拼接未净化字符串；
- **文件内容**：输入合法 JSON 的稳定序列化——`sort_keys=True`、`ensure_ascii=False`、`indent=2`、末尾一个换行；
  顶层未知键**原样保留**，不增删字段；拒绝 `NaN` / `Infinity` 等非标准常量；
- **版本不可变**：同 `template_id + version` 只有一个文件；不存在索引文件，列举靠目录扫描。

## 3. `v2/fde/template_store.py` API

导出：`TemplateStoreError`、`check_template`、`save_template`、`get_template`、`list_templates`、
`store_root`、`STORE_SCHEMA`。

### 3.1 错误 `TemplateStoreError`

`.code` 取值：`invalid`（契约校验失败 / 参数非法）、`not_found`、`version_conflict`、`corrupt`、`io_error`。
消息只含错误码、字段路径、安全的相对文件名片段（哈希前 12 位），**不回显模板正文**。

### 3.2 `check_template(data) -> dict`

纯内存只读：`validate_template` + `evaluate_template`；非法抛 `TemplateStoreError("invalid")`；
合法返回 `evaluate_template` 报告。不写盘。

### 3.3 `save_template(data_dir, data) -> dict`

1. 先 `check_template(data)`（非法 → `invalid`，不创建任何目录）；
2. 取文件锁后检查目标版本文件：
   - 已存在且可解析、符合契约、内容与路径哈希对应、规范化字节与输入一致 → **幂等**：不重写（mtime 不变），
     `idempotent=True`；
   - 已存在但内容不同 → `version_conflict`，**不覆盖**；
   - 已存在但损坏（坏 JSON / 非对象 / 不符合契约 / 内容与路径不匹配）→ `corrupt`，**不覆盖不修复**；
3. 不存在：在同目录写临时文件（`tempfile.mkstemp`，前缀 `.tmp-`），`fsync` 后 `os.replace` 原子落盘；失败清理临时文件并抛 `io_error`；
4. 返回值：`{template_id, version, path, idempotent, ...evaluate_template 报告字段}`；`path` 为字符串路径。

### 3.4 `get_template(data_dir, template_id, version) -> dict`

只读：参数非法 → `invalid`；不存在 → `not_found`；损坏或内容与请求的 id/version 不匹配 → `corrupt`。
不创建目录、不修复文件、不自动评估/重写。返回保存的原始 JSON 对象。

### 3.5 `list_templates(data_dir, *, level="", owner="", customer="", eligible_only=False) -> list[dict]`

- 只读、不创建目录；存储根或 `templates/` 不存在 → 空列表；
- 每条含：`template_id, name, level, owner, version, measured_at, eligible, blocked_reasons,
  successful_reuses, distinct_customers, required_successful_reuses, required_distinct_customers,
  feedback_ref_count, path`；按 `(template_id, version)` 升序；
- 过滤：`level` / `owner` 精确匹配；`customer` 匹配 `success is True` 的复用证据的 `customer_ref`
  （失败记录不算）；`eligible_only=True` 只留 eligible；
- **损坏文件行为（已选定）**：遇到坏 JSON / 非对象 / 不符合契约 / 内容与路径不匹配的文件时，
  抛 `TemplateStoreError("corrupt")`（含安全相对路径片段），**不静默跳过、不修改文件**；
  TASK-117 的只读 API 需捕获该错误并转成明确错误响应。

### 3.6 并发与原子性

- 模块级可重入 `threading.RLock` + 跨进程锁文件 `<root>/.template-catalog.lock`
  （Windows `msvcrt.locking` / 其它平台 `fcntl.flock`，与 `v2/fde/events.py` 同一写法，标准库）；
- `save_template` 全程持锁，同进程多线程与跨进程并发保存不会互相覆盖或丢更新；
- 锁文件在存储根下，随临时 data-dir 一起清理；测试不写真实 `var/`。

## 4. CLI `scripts/fde_templates.py`

全局选项 `--data-dir PATH`（缺省 `<仓根>/var`，与 Console 一致）、`--json`（写在子命令前或后均可）。

```bash
python scripts/fde_templates.py --help
python scripts/fde_templates.py check template.json [--require-eligible] [--json]
python scripts/fde_templates.py save template.json [--data-dir var] [--json]
python scripts/fde_templates.py list [--level L] [--owner O] [--customer C] [--eligible-only] [--json]
python scripts/fde_templates.py show <template_id> <version> [--data-dir var] [--json]
```

| 子命令 | 成功 exit 0 | exit 2 | 输出 |
|---|---|---|---|
| `check` | schema 合法（即使 `eligible=false`）；加 `--require-eligible` 时要求 `eligible=true` | 文件缺失 / 不可读 / 坏 JSON / schema 非法 / 加 `--require-eligible` 且 `eligible=false` | 文本：`valid/level/eligible/blocked_reasons`；`--json`：`{"valid": true, ...evaluate 报告}` |
| `save` | 保存成功或幂等命中 | invalid / version_conflict / corrupt / io_error / 非对象 JSON | 文本：template_id/version/level/eligible/blocked_reasons/path；`--json`：`save_template` 返回值 |
| `list` | 枚举成功（无目录 → 空列表） | 损坏文件 / io_error | 文本摘要；`--json`：`{"templates": [...], "count": N}` |
| `show` | 读取成功 | not_found / corrupt / 参数非法 | 摘要 + 完整模板 JSON（模板是内部可配置数据，不含真实客户数据）；`--json`：`{"template": {...}, "report": {...}}` |

- 错误写 stderr，简短中文 + 错误码，不打印 traceback，不回显模板正文；
- `save` 只写 `--data-dir` 下的 `fde/template-catalog/`；`check` / `list` / `show` 不写盘。

## 5. 示例

```bash
python scripts/fde_templates.py check docs_example_template.json
python scripts/fde_templates.py save docs_example_template.json
python scripts/fde_templates.py list --level accelerator --eligible-only
python scripts/fde_templates.py show tpl-1 1.0.0
```

## 6. 测试覆盖

- 正例：pattern / accelerator / certified_solution 保存、读取、列表；文件规范化 JSON；评估结果与内核一致；不修改输入、不改 level；
- 幂等（bytes/mtime 不变）、冲突（原文件不变）、损坏（坏 JSON / 非对象 / 不合契约 / 路径不匹配）不覆盖不修复；
- `not_found`；读操作不创建目录；路径安全（`../`、`/`、`\`、绝对路径、保留名、Unicode、超长 ID 往返且不越出存储根）；
- 过滤（level/owner/customer/eligible_only）；并发线程保存不同/相同版本；原子写失败清理临时文件；
- CLI：`--help`、`check`（valid / not eligible / `--require-eligible` / invalid / 坏 JSON / 只读）、`save`（首存 / 幂等 / 冲突 / invalid / corrupt）、`list`（无目录空 / 过滤 / 损坏）、`show`（ok / not_found / corrupt）、`--json` 位置、缺省 data-dir。

## 7. 未做项 / 后续

- **未接 API / UI / Portal**：内部 Console 只读 API 与 FDE 管理页模板目录由 **TASK-117** 负责；
- **未写事件账**；未做模板迁移/导入工具；
- 不自动认证、不自动升级/降级 level；
- 未对真实客户数据做任何读写。
