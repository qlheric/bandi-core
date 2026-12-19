# TASK-110　接入 ClamAV 扫描器适配器到 Portal 上传流程（默认关闭；假扫描器 + 真实安装 smoke）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-19 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-19 脑验收：扫描器接线 18 passed；Portal 回归 297 passed；Chrome E2E 1 passed） |
| **_Boundary:**（只许动） | `v2/portal/http_api.py`、`tests/unit/test_portal_scanner_integration.py`（新增）、`tests/unit/test_portal_http.py`（如必要）、`docs/fde-scanner-adapter.md`、`.handoff/outbox/RESULT-110.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、运行本地 fake scanner / 已安装 `E:\ClamAV\clamscan.exe`（仅临时测试文件）；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换；不得 commit/push、不得联网、不得改 settings、不得调其它 agent、不得安装/下载软件 |
| **_Depends:_**（依赖） | 当前 HEAD `cc82099`；TASK-107 扫描器适配器已验收；ClamAV 1.5.5 已安装 `E:\ClamAV`，数据库已更新（本机已由大脑验证）；TASK-109 SMTP 接线已完成 |
| **_Commit:_**（对应提交） | 48a8c22 |

## 1. 目标

把 TASK-107 的独立 ClamAV 适配器接入 Portal 上传路由的实际 scanner 解析：优先显式注入 `handler.app.portal_upload_scanner` / `UPLOAD_SCANNER`；否则尝试环境 `PORTAL_SCANNER_EXECUTABLE` + `PORTAL_SCANNER_ARGS_JSON` 等配置派生 `clamav_scanner`；无配置或配置非法 → `None`，上传保持现有 fail-closed `failed`（绝不自动 clean）。保持所有既有上传/OOXML/隔离区/下载门规则。
真实安装 smoke：用已安装 `E:\ClamAV\clamscan.exe`（数据库 `E:\ClamAV\database`）对合成 clean 文件与自定义测试签名（非 EICAR）验证经适配器返回 clean/rejected；不提交/打印敏感内容。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
Test-Path 'E:\ClamAV\clamscan.exe'
& 'E:\ClamAV\clamscan.exe' --version
git status --porcelain -uall
```

HEAD `cc82099`；未跟踪 review-receipts 不读不改不提交。**不要修改安装目录/数据库**；只读运行 `clamscan`，临时测试文件放 `Tmp` 并在结束时清理。

## 2. 契约

只改 Boundary；不改 `scanner.py`/`uploads.py`/`mailer.py`/前端/旧数据；纯标准库；不联网。
- `v2/portal/http_api.py`：
  1. `_scanner(handler)`（或等价解析点）：
     - 第一优先 `handler.app.portal_upload_scanner` 若 `is not None` 直接返回（测试/显式注入兼容，即使 env 也设了，显式注入优先）；
     - 第二优先模块级 `UPLOAD_SCANNER` 若 `is not None` 返回（现有测试 monkeypatch 行为保持）；
     - 否则 `try: cfg = portal_scanner.ScannerConfig.from_env(); return portal_scanner.clamav_scanner(cfg) if cfg.is_configured() else None`；`ScannerError`/非法配置 → 返回 `None`（fail-closed，不抛 500、不打印配置、不自动 clean）；注意：`ScannerConfig.from_env()` 缺 executable 会抛 `invalid_config`，必须捕获；`from_env` 成功但 `is_configured()` 可能 false？按 cfg.is_configured 校验。
     - 关键：旧 `UPLOAD_SCANNER` 默认 None 时且无 env → 仍 None（旧测试完全不变）；如果 env 设置但显式 monkeypatch `UPLOAD_SCANNER = None`，该旧测试怎么期望？旧代码默认 None 表示关闭；现在第二优先只看 `is not None`；`UPLOAD_SCANNER` 为 None 时无法区分“未设置”和“显式关闭”；测试 monkeypatch `None` 且环境无 env 通常仍 None；若有人设 env 同时 monkeypatch None，将仍按 env 启用。契约要求不破坏旧测试：如果怕被 env 影响，可在测试 fixture 清 env；本机 env 当前无 `PORTAL_SCANNER_*`。保持上述优先级即可；若要禁止 env 在 `UPLOAD_SCANNER is None` 显式关闭时生效，难以区分；不要求。
  2. 不改上传成功/失败响应字段；不改 uploads 内核；确保真实 scanner 返回 rejected 时上传 status rejected（不可下载），clean 时 clean，ScannerError/异常被 uploads 捕获→failed。
  3. 不打印/不写日志 env/argv 原文或扫描输出；不把 scanner 的 `ScannerError` 原文回显客户端（沿用现有 `scanner_error:<type>` 或 `failed` 固定—不要改变现有错误展示规则）。
- 测试：
  4. 新增 `tests/unit/test_portal_scanner_integration.py`：
     - 无 env、`UPLOAD_SCANNER=None`、app.portal_upload_scanner None → `_scanner` None；HTTP 上传小 txt（用现有 portal fixture 或等价）→ failed/`scanner_unavailable`，不可读；
     - 配置 env 指向临时 Python fake scanner（`executable=sys.executable`, args JSON [script]）→ `_scanner` 返回 callable；真实上传路由/内核得到 clean/rejected（exit 0/1）两类并验证状态/可读性；出错/超时 fake → failed；env 非法（缺 executable/坏 args JSON）→ `_scanner` None 且上传 failed，不抛 500；
     - 显式 `app.portal_upload_scanner=lambda...` 优先于 env，`UPLOAD_SCANNER` 非 None 优先于 env（如实现）且旧 monkeypatch 行为；
     - 静态无 shell/log 敏感、不修改 scanner.py。
  5. 更新 `tests/unit/test_portal_http.py` 如精确断言/夹具需清 `PORTAL_SCANNER_*` 环境（当前 env 无此变量，可不改；若需确保测试稳定可加 fixture 清 scanner env，保护旧断言）。不得弱化旧断言。
  6. 可选真实安装 smoke：在测试外或测试中用 `E:\ClamAV\clamscan.exe` + args_prefix `["--database=E:\\ClamAV\\database"]` 跑一个合成 clean 文件与一个自定义测试签名文件（可建临时 .ndb 并通过 args_prefix 加 `--database=<自定义目录>`? 注意命令形式 `[clamscan, args_prefix..., --no-summary,--infected,--,path]`；可用 args_prefix `["--database=E:\\ClamAV\\database", "--database=<tmp-ndb-dir>"]` 两个 --database？ClamAV 支持多 database 参数；如果不确定，可只用已安装数据库扫 clean 文件，rejected 已由 fake scanner 覆盖；**不要改 E:\ClamAV database**）。真实 smoke 结果写回执；不要在自动测试中强依赖 E 盘路径（可 skip 只能明确说明？本机必跑；但旧 CI 可能没有 E:\ClamAV，建议 smoke 作为手工/pytest `skipif`? 用户要求真实验收；可让测试有 fake，另在回执手工跑真实；不要在新增自动测试中因为安装不存在而失败，或用 `pytest.mark.skipif(not Path(...))` 明确环境依赖）。
- 文档更新 `docs/fde-scanner-adapter.md`：Portal 接线状态、优先级、环境变量示例（针对本机 `PORTAL_SCANNER_EXECUTABLE=E:\ClamAV\clamscan.exe`，`PORTAL_SCANNER_ARGS_JSON=["--database=E:\\ClamAV\\database"]`，不写真实秘密）、默认关闭/fail-closed、本地 fake/真实安装 smoke 说明。
## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新扫描器接线测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_scanner_integration.py -q -p no:cacheprovider` | 全绿，fake scanner 真子进程 |
| 2 | Portal 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_scanner.py tests/unit/test_portal_http.py tests/unit/test_portal_uploads.py tests/unit/test_portal_ooxml_hardening.py tests/unit/test_portal_otp_delivery.py -q -p no:cacheprovider` | 全绿 |
| 3 | Portal E2E（默认关闭） | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/e2e/test_portal_browser.py -q -p no:cacheprovider -s` | 1 passed，0 skip（若 env 被污染则清掉；测试默认无配置 fail-closed） |
| 4 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改 `scanner.py`/`uploads.py`/mailer/前端/旧数据；不改现有错误响应/安全规则；不自动把 failed/timeout/坏配置当 clean；不打印/记录扫描器输出/env 原文/路径秘密；不修改/删除 `E:\ClamAV` 安装目录或病毒库；不下载/安装新软件；不写 raw token/OTP/key。
## 5. 回滚

回退 Boundary 到 `cc82099` 并删新测试/回执；Portal 回默认未接扫描器、上传 fail-closed。
## 6. 回执要求

写 `.handoff/outbox/RESULT-110.md`：探针/基线、关键 diff（scanner 优先级/env 解析/失败处理）、§3 真实完整输出、真实 ClamAV smoke（若做，clean 结果；不得写敏感/真实文件内容）、新测试与修复前会红理由、遗留、下次第一件事。禁止写 raw token/OTP/key。
