# TASK-066　Portal 客户上传隔离区（白名单/限额/扫描/不可读保护）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-15 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-15 脑验收：218 passed） |
| **_Boundary:**（只许动） | 新增 `v2/portal/uploads.py`、`tests/unit/test_portal_uploads.py`、`.handoff/outbox/RESULT-066.md`；不改其它文件 |
| **_Capability:**（只许用） | 读文件、写 Boundary 文件、跑本地 pytest；不得 commit/push、不得联网、不得调其它 agent |
| **_Depends:_**（依赖） | TASK-065 已验收（`0454fb8`） |
| **_Commit:_**（对应提交） | afcfdd9 |

## 1. 目标（一句话）
实现客户上传的隔离存储与扫描状态：白名单/限额/随机文件名/未 clean 不可读；不写 HTTP、前端、SMTP。

## 1.5 基线
`G:\Agentwork_v2` 跑 `git status --porcelain -uall` 并贴回执（预期干净）。

## 2. 范围（只许动这些）
- 新增 `v2/portal/uploads.py`
- 新增 `tests/unit/test_portal_uploads.py`
- 新增 `.handoff/outbox/RESULT-066.md`
- 不改其它文件。

## 2.5 契约（照此实现）

### 常量
- `ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".docx", ".xlsx", ".csv", ".txt", ".pptx"}`
- `MAX_UPLOAD_BYTES = 25 * 1024 * 1024`
- 禁止压缩包、可执行、宏、SVG：不在白名单即拒绝（至少测试 `.exe`, `.zip`, `.rar`, `.7z`, `.svg`, `.docm`, `.xlsm`, `.pptm`, `.bat`, `.cmd`, `.ps1`, `.js`）。

### 数据模型（dataclass）
`PortalUpload` 至少含：
`upload_id, engagement_id, uploaded_by_email, original_filename, stored_name, byte_size, extension, content_type, status, scanner_detail, sha256, created_at, updated_at`
- `status`：`received | scanning | clean | rejected | failed`
- 元数据：`<data_dir>/fde/engagements/<id>/portal/uploads/<upload_id>.json`
- 文件字节：`<data_dir>/fde/portal/uploads/<upload_id>.bin`（webroot 外；不按原始文件名/扩展存储）
- 原子写/锁/UTC ISO/可注入 `now`。
- 异常：`UploadError(PortalError)`，code 至少 `type_not_allowed | macro_not_allowed | too_large | empty | invalid_content | not_found | not_clean`。

### 公开 API
```python
@dataclass(frozen=True)
class UploadScanResult:
    # 可选：scanner 返回字符串或本对象；统一成 status "clean"|"rejected"
    status: str
    detail: str = ""
```
```python
def validate_filename(filename: str) -> tuple[str, str]   # 返回 (safe_basename, lower_ext)；拒绝空/路径遍历/超长(>200)
def receive_upload(data_dir: Path, *, engagement_id: str, uploader_email: str, filename: str, content: bytes, content_type: str = "", scanner: Callable[[Path], str | UploadScanResult] | None = None, now: datetime | None = None) -> PortalUpload
def load_upload(data_dir: Path, engagement_id: str, upload_id: str) -> PortalUpload
def read_upload_bytes(data_dir: Path, engagement_id: str, upload_id: str) -> bytes
def list_uploads(data_dir: Path, engagement_id: str, status: str | None = None) -> list[PortalUpload]
```
- `receive_upload`：
  - 校验 email 非空、filename 安全 basename（只取最后一段并清理控制字符；原始名可保留用于展示但不得用于路径）。
  - 扩展名 lower 必须 ∈ ALLOWED_EXTENSIONS，否则 `type_not_allowed`。
  - `content` 非空且 `len(content) <= MAX_UPLOAD_BYTES`，否则 `empty` / `too_large`。
  - OOXML（docx/xlsx/pptx）若为 zip 且包含 `vbaProject.bin`（大小写不敏感）→ `macro_not_allowed`；非法 zip / 损坏文件 → `invalid_content`（拒绝宏，不执行/不解压到磁盘）。其它类型若 header 明显可执行（`MZ`/`\x7fELF`/`#!`/`PK` 但扩展不是 OOXML）→ `invalid_content`。
  - 随机 `upload_id`（`up_`+随机），`stored_name` 仅用 `upload_id + ".bin"`；保存 metadata 初始 `received`。
  - 若 `scanner is None`：状态 `failed`，`scanner_detail="scanner_unavailable"`（fail-closed，不可读）；写审计 `upload_received`、`upload_scan_failed`。
  - 若 scanner 存在：状态先 `scanning`，调用 `scanner(blob_path)`；返回 `"clean"` 或 `UploadScanResult("clean")` → `clean`；`"rejected"`/异常/未知 → `rejected` 或 `failed`；写审计 `upload_scanned`（不要写文件内容/原始 OTP）。
  - `receive_upload` 返回最终 metadata；`byte_size` 真实大小；`sha256` hex；`original_filename` 只用于显示（清洗后）。
- `read_upload_bytes`：仅 `status == "clean"` 才返回字节；否则 `UploadError("not_clean")`；文件缺失 `not_found`。
- `load_upload` 不存在 `not_found`；`list_uploads` 稳定排序（created_at/upload_id）。
- 审计用 `v2.portal.auth.append_audit`；不写 bytes/敏感内容。
- 不新增第三方依赖（标准库 zipfile/hashlib/secrets 等可用）。

## 3. 验收判据
| # | 判据 | 怎么验 | 期望 |
|---|---|---|---|
| 1 | 上传单测全绿 | `& 'G:\Agentwork_v2\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_uploads.py -q` | 全部 passed |
| 2 | 旧门户测试不破 | `& 'G:\Agentwork_v2\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_auth.py tests/unit/test_portal_approvals.py tests/unit/test_portal_change_requests.py -q` | 全部 passed（118） |
| 3 | 安全边界 | 测试覆盖白名单拒绝、宏拒绝、25MB 超限/空文件、无扫描器 fail-closed、扫描 rejected、异常 fail、未 clean 读取被拒、随机存储名、路径遍历文件名清洗、审计不含 bytes/code | 通过 |
| 4 | 边界 | `git status --porcelain -uall` | 仅 Boundary 文件 |

## 4. 禁区
- 不改 `v2/console/server.py`、`v2/fde/**`、`docs/**`、`.gitignore`、`fde-ui/**`、TASK-062~065 代码。
- 不执行上传内容、不联网、不 commit/push、不调其它 agent。

## 5. 回滚
删除 `v2/portal/uploads.py`、`tests/unit/test_portal_uploads.py`、`.handoff/outbox/RESULT-066.md`。

## 6. 回执
`.handoff/outbox/RESULT-066.md`：边界/真实命令输出/已知问题/回滚；不得写未跑验证。

