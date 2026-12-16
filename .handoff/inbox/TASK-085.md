# TASK-085　OOXML 宏/ActiveX/zip-bomb 加固与孤儿 Engagement 校验（P2 安全）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：OOXML/孤儿 189 passed；Portal+CR 回归 136 passed） |
| **_Boundary:**（只许动） | `v2/portal/uploads.py`、`v2/portal/change_requests.py`、`tests/unit/test_portal_uploads.py`、`tests/unit/test_portal_change_requests.py`、`tests/unit/test_portal_ooxml_hardening.py`（新增）、`.handoff/outbox/RESULT-085.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并在回执申报）；不得 commit/push、不得联网装包、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | 当前 HEAD `86a3794`；TASK-066/076/082 已验收 |
| **_Commit:_**（对应提交） | f4e612d |

## 1. 目标

1. OOXML 上传判定从“只看文件名/声明大小”升级为：拒绝 XLM 宏表（macrosheets/dialogsheets）、ActiveX、macroEnabled/vbaProject/activeX 内容类型；限制 zip 条目数量/单条/总声明体积，并按**实际流式解压计数**校验体积/压缩比（防伪造 header 的 zip bomb），仍不落解压内容，不写盘。
2. 创建孤儿对象收口：`submit_change_request` / `receive_upload` 必须先验证 Engagement 存在（`fde_store.load_engagement`），不存在 → `not_found`，不创建目录/文件/审计；避免坏请求在磁盘建孤儿项目。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `86a3794`；未跟踪 review-receipts 不读不改不提交。基线 Portal 全量/相关测试（TASK-084 回归 93 passed；完整见前单）。

## 2. 契约

只改 Boundary。不改 HTTP 路由/前端/Console/其它内核；保持正常 .docx/.xlsx/.pptx（无宏/无 ActiveX、体积正常）仍 accepted。

### A. OOXML（`v2/portal/uploads.py`）

1. 常量（标准库无新依赖）：
   - `MAX_OOXML_ENTRIES = 5000`
   - `MAX_OOXML_SINGLE_ENTRY_BYTES = 64 * 1024 * 1024`
   - 既有 `MAX_OOXML_UNCOMPRESSED_BYTES = 200 * 1024 * 1024` 保留（总上限）；
   - `MAX_OOXML_COMPRESSION_RATIO = 100`（实际解压总量 / 压缩后输入大小，超过且解压总量 > 1MB 时拒；或等价防炸弹阈值，必须有测试证明高压缩比炸弹被拒）。可定义小文件阈值常量。
2. `_check_ooxml(content)`：
   - 条目数 >5000 → `UploadError("invalid_content", ...)`；加密条目（flag_bits & 0x1）或重复条目名/危险路径可拒 `invalid_content`；
   - 路径段（兼容 `/` `\\`，casefold）出现 `macrosheets`、`dialogsheets`、`activex`，或文件名 `vbaproject.bin` → `UploadError("macro_not_allowed", ...)`；
   - 必须有 `[Content_Types].xml`，且单条声明 ≤ 合理上限（如 2MB? 或按单条 64MB）读取内容（只读此小条目），lower 后包含 `macroenabled` / `vbaproject` / `activex` → `macro_not_allowed`；内容类型中的其他正常字符串不误伤；
   - 声明 `file_size`：任何条目 >单条上限或总和 >总上限 → `invalid_content`；负数/异常按 0 或拒；
   - **实际流式解压计数**：对每个非目录条目 `zf.open(info)` 分块（如 1MB）读取并只计数丢弃，不保存内容；若单条实际 >单条上限或累计实际 >总上限 → `invalid_content`；若遇到坏压缩/CRC/解压异常（BadZipFile/EOFError/zlib.error/ValueError）→ `invalid_content`；解压异常不得逃成 500。
   - 压缩比：实际解压总量 > 1MB 且 `actual_total > max(len(content),1) * MAX_OOXML_COMPRESSION_RATIO` → `invalid_content`（2MB 全零测试应触发）；合法正常大小文档（高压缩但总量小/比例受控）应通过。
3. 不写临时解压文件/不新依赖；失败前不创建上传隔离区文件（`receive_upload` 先 `_check_content` 再做落盘，保持此顺序）。

### B. 孤儿 Engagement 校验

4. `uploads.receive_upload`：在 `eid = _check_engagement(...)` 后、任何落盘/审计前，`fde_store.load_engagement(Path(data_dir), eid)`；不存在/非法/读失败 → `UploadError("not_found", f"engagement 不存在：{eid}")`；不得创建 `fde/engagements/<eid>/` 或 `fde/portal/uploads/` 下任何文件。正常已验证 e1 行为不变。
5. `change_requests.submit_change_request`：先 `eid = _check_engagement(...)`，验证 `fde_store.load_engagement(Path(data_dir), eid)`；不存在/非法/读失败 → `ChangeRequestError("not_found", f"engagement 不存在：{eid}")`，不建目录/CR 文件/审计。后续字段校验顺序可按现有：建议存在于字段/角色校验后但在锁内写盘前；确保异常类型/码明确且不写盘。其它评估/决定/列表只操作已有对象，不新增校验语义。
6. 旧测试更新：`test_portal_uploads.py`、`test_portal_change_requests.py` 的 tmp_path 用例需要在测试夹具中 seed Engagement e1（新写 helper/autouse fixture）；不得删断言/放宽错误码。HTTP/integration 测试夹具已 seed Engagement 应保持绿。

### C. 新测试 `tests/unit/test_portal_ooxml_hardening.py`

7. 至少覆盖（全部走 `uploads.receive_upload` 或 `_check_ooxml` 真实路径，带 seeded Engagement）：
   - 合法小 .docx/.xlsx/.pptx（现有 helper 或等价最小 zip）仍 `clean`；
   - `xl/macrosheets/sheet1.xml`、`xl/dialogsheets/sheet1.xml`、`xl/activeX/activeX1.xml`、`word/activeX/...`、`vbaProject.bin`（大小写/反斜杠变体）→ `macro_not_allowed` 不落盘；
   - `[Content_Types].xml` 含 `macroEnabled` / `vbaProject` / `activeX` 内容类型（大小写变体）→ `macro_not_allowed`；
   - 条目数 5001（空条目/小条目）→ `invalid_content`；单条声明 >64MB → `invalid_content`；总声明 >200MB → `invalid_content`（可用 zipfile 写大 string 不实际？注意测试时间；可用可控重复字节或 monkeypatch 常量降低阈值来测，但必须有不改常量的真实触发至少一种；回执说明）；
   - 高压缩比炸弹：2MB 全零（或等价）压成 zip（上传字节远小于解压量）→ `invalid_content`；验证 `_check_ooxml` 流式解压会实际读到超阈值，不依赖伪造 `file_size` 声明（可构造 symlink? 标准 zip 头声明正常即可；说明）；
   - 正常较大但低压缩/小文档仍通过；失败不落任何 isolation 文件。
   - 孤儿 upload（engagement 不存在）→ `UploadError("not_found")`，无 blob/meta 文件、无 `fde/engagements/<ghost>` 目录、无审计；孤儿 CR（`submit_change_request` engagement ghost）→ `ChangeRequestError("not_found")`，无目录/文件/审计；seed e1 后正常。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新 OOXML/孤儿测试 + 旧 uploads/CR 测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_ooxml_hardening.py tests/unit/test_portal_uploads.py tests/unit/test_portal_change_requests.py -q -p no:cacheprovider` | 全绿 |
| 2 | Portal + CR 内部路由回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_http.py tests/unit/test_cr_internal_routes.py tests/unit/test_fde_portal_admin.py tests/unit/test_portal_only.py -q -p no:cacheprovider` | 全绿 |
| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网装包；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改变正常 OOXML 白名单/大小/扫描 fail-closed 语义；不落盘解压内容；不引第三方库；不绕过扫描器（clean 仍需 scanner）。
- 不放宽既有测试断言；不把 `not_found` 改成通用 500；不触碰 HTTP/前端/Console。
- 不写 raw token/OTP/key 到代码/日志/回执；测试只放合成样本，不含真实客户数据。

## 5. 回滚

回退 Boundary 源码到 `86a3794`、恢复测试夹具并删除新测试/回执；无数据迁移（孤儿目录问题修正后新请求不再产生；旧孤儿目录不自动清理）。

## 6. 回执要求

写 `.handoff/outbox/RESULT-085.md`：探针/基线、改动文件+关键 diff（OOXML 规则/流式计数/孤儿校验位置）、§3 命令真实完整输出、新测试与修复前会红理由、遗留项、下次第一件事。禁止写 raw token/OTP/key。
