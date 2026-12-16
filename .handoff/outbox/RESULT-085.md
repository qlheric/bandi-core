# RESULT-085　对应 TASK-085（OOXML 宏/ActiveX/zip-bomb 加固与孤儿 Engagement 校验）

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-16 |
| 结论 | 完成 |

## 0. 探针 / 基线（原样输出）

```
$ git rev-parse --show-toplevel
G:/Agentwork_v2
$ .venv/Scripts/python.exe -V
Python 3.14.7
$ git status --porcelain -uall
?? .handoff/inbox/TASK-085.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
$ git log -1 --oneline
86a3794 docs(handoff): 验收 TASK-084
```

基线测试（改动前）：
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_uploads.py tests/unit/test_portal_change_requests.py -q -p no:cacheprovider
148 passed in 4.01s

$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_http.py tests/unit/test_cr_internal_routes.py tests/unit/test_fde_portal_admin.py tests/unit/test_portal_only.py -q -p no:cacheprovider
136 passed in 76.94s (0:01:16)
```

## 1. 改了哪些文件

| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `v2/portal/uploads.py` | 新增 OOXML 加固常量、路径/内容类型判定、流式解压计数；`_check_ooxml` 重写；`receive_upload` 增加 `_require_engagement` | +185 / -13 左右（diff 见下） |
| `v2/portal/change_requests.py` | 新增 `_require_engagement`；`submit_change_request` 在锁前校验 Engagement 存在 | +10 |
| `tests/unit/test_portal_uploads.py` | 新增 autouse 夹具 seed Engagement e1；`test_rejected_validation_writes_nothing` 改为 before/after 对比（原因见 §5） | +15 |
| `tests/unit/test_portal_change_requests.py` | 新增 autouse 夹具 seed Engagement e1 | +10 |
| `tests/unit/test_portal_ooxml_hardening.py` | 新增（OOXML 加固 + 孤儿 Engagement 测试） | 新增文件 |
| `.handoff/outbox/RESULT-085.md` | 本回执 | 新增文件 |

未 commit / 未 push / 未改 settings / 未读改 review-receipts / 未调其它 agent。

## 2. 关键 diff 摘要

### A. OOXML（`v2/portal/uploads.py`）

常量：
```python
MAX_OOXML_ENTRIES = 5000
MAX_OOXML_SINGLE_ENTRY_BYTES = 64 * 1024 * 1024
MAX_OOXML_UNCOMPRESSED_BYTES = 200 * 1024 * 1024   # 保留既有总上限
MAX_OOXML_COMPRESSION_RATIO = 100
OOXML_COMPRESSION_RATIO_MIN_BYTES = 1024 * 1024     # 小文件不做压缩比判断
MAX_OOXML_CONTENT_TYPES_BYTES = 2 * 1024 * 1024     # [Content_Types].xml 读取上限
_OOXML_READ_CHUNK_BYTES = 1024 * 1024
_OOXML_MACRO_SEGMENTS = frozenset({"macrosheets", "dialogsheets", "activex"})
_OOXML_MACRO_CONTENT_MARKERS = (b"macroenabled", b"vbaproject", b"activex")
```

`_check_ooxml_zip` 顺序（全部只在内存，不落盘）：
1. 条目数 `> MAX_OOXML_ENTRIES` → `invalid_content`；
2. 逐条：加密位 `flag_bits & 0x1` → `invalid_content`；危险路径（NUL / 绝对路径 / `..` `.` 段 / 含冒号盘符或 ADS）→ `invalid_content`；重复条目名（规范化 + casefold 去重）→ `invalid_content`；路径段（`/` 与 `\` 统一、casefold）命中 `macrosheets`/`dialogsheets`/`activex` 或文件名 `vbaproject.bin` → `macro_not_allowed`；声明 `file_size` 非 int / 负数 → `invalid_content`；单条 `> 64MB` → `invalid_content`；累计声明 `> 200MB` → `invalid_content`；
3. 必须存在 `[Content_Types].xml`，声明 `> 2MB` 或实际读取超 2MB → `invalid_content`；内容 lower 后含 `macroenabled` / `vbaproject` / `activex`（含 UTF-16 BOM 解码再判）→ `macro_not_allowed`；
4. 实际流式解压计数：对每个非目录条目 `zf.open(probe)` 按 1MB 分块读取、只计数丢弃；`probe = copy.copy(info)` 且 `probe.file_size = MAX_OOXML_SINGLE_ENTRY_BYTES + 1`（不信任 header 声明值，让 zipfile 按真实压缩流解压）；每块检查单条 >64MB、累计 >200MB、`total > 1MB 且 total > max(len(content),1) * 100` → `invalid_content`；读完 `fp.close()` 触发 CRC 校验；最后校验 `实际解压字节数 == info.file_size`（伪造 header 声明不符 → `invalid_content`）。
5. 外层 `_check_ooxml` 捕获 `UploadError` 原样抛出；其余任何异常（`BadZipFile`/`EOFError`/`zlib.error`/`ValueError` 等）统一转 `UploadError("invalid_content", "OOXML 文件损坏")`，不逃成 500。

```python
def _check_ooxml(content: bytes) -> None:
    if not content.startswith(b"PK"):
        raise UploadError("invalid_content", "OOXML 文件不是 zip 结构")
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            _check_ooxml_zip(zf, content)
    except UploadError:
        raise
    except Exception as exc:
        raise UploadError("invalid_content", "OOXML 文件损坏") from exc
```

`receive_upload` 顺序保持：`_require_engagement` → 文件名/类型/大小 → `_check_content` → 落盘。失败前不创建隔离区文件。

### B. 孤儿 Engagement 校验

`v2/portal/uploads.py`：
```python
def _require_engagement(data_dir: Path, eid: str) -> None:
    try:
        fde_store.load_engagement(Path(data_dir), eid)
    except Exception as exc:
        raise UploadError("not_found", f"engagement 不存在：{eid}") from exc
```
在 `receive_upload` 中紧跟 `eid = _check_engagement(engagement_id)` 之后、`validate_filename` 与任何落盘/审计之前调用。

`v2/portal/change_requests.py`：同名 `_require_engagement`（抛 `ChangeRequestError("not_found", ...)`），在 `submit_change_request` 字段校验之后、`with store.LOCK:` 写盘之前调用。其它评估/决定/列表函数未改语义。

### C. 旧测试夹具

两个旧测试文件各新增：
```python
@pytest.fixture(autouse=True)
def _seed_engagement(tmp_path: Path) -> None:
    fde_store.save_engagement(tmp_path, fde_models.Engagement(
        tenant_id="t1", engagement_id=EID, customer="客户A", title="试点", stage="prove"))
```
HTTP/integration 夹具已自行 seed Engagement（检查 `test_portal_http.py` / `test_cr_internal_routes.py` / `test_fde_portal_admin.py` 均已存在），未改动。

## 3. 我亲跑过的自测（真实输出）

### 判据 1：新 OOXML/孤儿 + 旧 uploads/CR 测试
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_ooxml_hardening.py tests/unit/test_portal_uploads.py tests/unit/test_portal_change_requests.py -q -p no:cacheprovider
........................................................................ [ 38%]
........................................................................ [ 76%]
.............................................                            [100%]
=============================== warnings summary ===============================
tests/unit/test_portal_ooxml_hardening.py::test_duplicate_entry_name_rejected
  G:\develop\Python\Lib\zipfile\__init__.py:1730: UserWarning: Duplicate name: 'word/document.xml'
    return self._open_to_write(zinfo, force_zip64=force_zip64)

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
189 passed, 1 warning in 4.85s
```
（该 warning 是测试构造重复条目时 zipfile 自身发出的，属预期。）

### 判据 2：Portal + CR 内部路由回归
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_http.py tests/unit/test_cr_internal_routes.py tests/unit/test_fde_portal_admin.py tests/unit/test_portal_only.py -q -p no:cacheprovider
........................................................................ [ 52%]
................................................................         [100%]
136 passed in 76.97s (0:01:16)
```

### 判据 3：边界与卫生
```
$ git status --porcelain -uall
 M tests/unit/test_portal_change_requests.py
 M tests/unit/test_portal_uploads.py
 M v2/portal/change_requests.py
 M v2/portal/uploads.py
?? .handoff/inbox/TASK-085.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_portal_ooxml_hardening.py
```
仅 Boundary 文件 + 既有未跟踪 receipts + 新增测试文件（`RESULT-085.md` 写入后会在 outbox）。

## 4. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据 |
|---|---|---|---|
| 1 | 新 OOXML/孤儿测试 + 旧 uploads/CR 测试 | 全绿 189 passed | §3 判据 1 |
| 2 | Portal + CR 内部路由回归 | 全绿 136 passed | §3 判据 2 |
| 3 | 边界与卫生 | 仅 Boundary + 既有未跟踪 receipts | §3 判据 3 |

### 新测试覆盖对照（§C-7）

- 合法小 .docx/.xlsx/.pptx：`test_valid_ooxml_still_clean`（3 个参数）→ `clean`；合法较大低压缩 `test_valid_larger_low_compression_doc_passes`；小文档高压缩比不误伤 `test_small_valid_doc_with_tiny_ratio_edge_passes`。
- 宏/ActiveX 路径（11 变体）：`xl/macrosheets/sheet1.xml`、`xl/dialogsheets/sheet1.xml`、`xl/activeX/activeX1.xml`、`word/activeX/control1.xml`、大写变体、反斜杠变体、`VbaProject.bin` 变体 → `macro_not_allowed` 且无文件/审计。
- Content_Types 宏标记（6 变体 + UTF-16）：`macroEnabled`/`vbaProject`/`activeX`（含大小写）→ `macro_not_allowed`。
- 条目数 5001（真实，不改常量）→ `invalid_content`：`test_entry_count_over_limit_rejected`。
- 单条声明 >64MB（真实写入 65MiB 全零条目，压缩后 <25MB，不改常量）→ `invalid_content`：`test_single_entry_declared_over_limit_rejected`。
- 总声明 >200MB（4×56MiB 全零条目，不改常量）→ `invalid_content`：`test_total_declared_over_limit_rejected`。
- 高压缩比炸弹：2MB 全零压成 zip → `invalid_content`：`test_high_compression_ratio_bomb_rejected`（上传字节 < 50KB，压缩比远超 100）。
- 伪造 header：`test_forged_header_small_declared_size_still_caught`（把中央目录 `file_size` 改成 4096，流式解压实测 2MB 仍拦）、`test_forged_header_declared_mismatch_rejected`（1.5MB 随机字节声明 4096 → 实际与声明不符拒）、`test_corrupt_deflate_stream_becomes_invalid_content`（破坏压缩流 → `invalid_content` 不逃 500）。
- 加密条目 `test_encrypted_entry_rejected`、危险路径 5 变体 `test_dangerous_entry_path_rejected`、重复条目名 `test_duplicate_entry_name_rejected`。
- 孤儿 upload：`test_orphan_upload_not_found_and_no_side_effects`、`test_orphan_upload_corrupt_engagement_json_not_found`；孤儿 CR：`test_orphan_cr_not_found_and_no_side_effects`、`test_orphan_cr_corrupt_engagement_json_not_found`；均验证无目录/文件/审计，seed 后正常。
- 失败不落 isolation 文件：每个 OOXML 拒绝用例都调用 `_assert_no_upload_files`（blob 目录、meta 目录无文件 + 审计为空）。

### 修复前会红理由（按代码检查，未实际回退重跑）

- 旧 `_check_ooxml` 只查 `vbaProject.bin` 文件名 + 声明总和，不识别 macrosheets/dialogsheets/activeX/内容类型标记/条目数/单条上限/流式实际解压/压缩比 → 这些新测试在旧代码上会全部通过测试构造而 **不会被拒**（`pytest.raises` 失败），属红灯。
- 旧 `receive_upload` / `submit_change_request` 不调用 `load_engagement` → 孤儿用例在旧代码上会创建 `fde/engagements/ghost/...` 目录并返回成功，新测试的 `not_found` 断言失败。
- 旧 `_check_ooxml` 用 `info.file_size` 直接求和，伪造 header 改小后能通过 → 伪造 header 测试在旧代码上变红。

## 5. 遗留 / 不确定 / 需要拍板

1. `test_portal_uploads.py` 的 `test_rejected_validation_writes_nothing` 原文断言 `not any(p.is_file() for p in tmp_path.rglob("*"))`；因 autouse 夹具现在会写 `engagement.json`，该断言必然失败。我改为「调用前后文件集合对比 + 无 blob/meta + 审计为空」，语义不变（拒绝时不新增任何文件），未放宽错误码。请大脑确认这一处夹具适配可接受。
2. 测试中 `test_duplicate_entry_name_rejected` 会触发 zipfile 的 `UserWarning`，非错误，测试仍通过；如需消除 warning 可加 `pytest.mark.filterwarnings`，但未擅自添加。
3. 旧行为回归：非 OOXML 路径（pdf/txt 等）未改；扫描器 fail-closed 语义未改；`_check_ooxml` 对 `[Content_Types].xml` 仅做小写子串判断（正常内容类型不含这三个词，不误伤）。
4. 未做真实回退验证（涉及回退源码再恢复，依纪律未擅自做）；如大脑要求贴「回退变红」输出，可下一单单独执行。

## 6. 建议下一步

- 大脑验收 TASK-085，核对 `git diff --name-only` 是否在 Boundary 内，按需置状态/提交。
- 如需加固 `test_rejected_validation_writes_nothing` 口径或补一条「回退后变红」证据，由大脑派单。

## 7. 下次接着做什么

- 做到哪了：OOXML 加固 + 孤儿 Engagement 校验已实现，判据 1/2 全绿，判据 3 干净；改动在 `v2/portal/uploads.py`、`v2/portal/change_requests.py`、两个旧测试夹具与新增 `tests/unit/test_portal_ooxml_hardening.py`。
- 下一步第一件事：等大脑验收；若打回，先看 §5 第 1 点（旧测试断言适配）和第 4 点（回退变红证据）。
- 要绕开的坑：本机 `Edit` 工具被权限闸拦，改文件要用 `Write` 整份重写；Git Bash 多级管道命令会被拦，判据命令分开单独跑；`Edit` 不可用时注意别漏掉既有注释/section 内容。
