# RESULT-110　对应 TASK-110

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-19 |
| 结论 | 完成 |

## 1. 改了哪些文件

| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `v2/portal/http_api.py` | 模块 docstring 加 TASK-110 三行；新增 `from . import scanner as portal_scanner`；`UPLOAD_SCANNER` 注释更新为三级优先级；`_scanner(handler)` 改为：① `handler.app.portal_upload_scanner` 非 None 直接返回 → ② 模块 `UPLOAD_SCANNER` 非 None 返回 → ③ `ScannerConfig.from_env()` + `is_configured()` → `clamav_scanner(cfg)`；`ScannerError`/任何配置异常 → `None`（fail-closed，不抛 500、不打印配置、不自动 clean） | +28 / -3 |
| `tests/unit/test_portal_scanner_integration.py` | **新增**：18 个测试（无 env/无注入 fail-closed；env 假扫描器真子进程 clean/rejected/error/timeout；缺 executable / 坏 ARGS JSON / 坏 timeout、max_output；三级优先级与旧 monkeypatch 兼容；静态卫生） | 新增 550 行 |
| `tests/unit/test_portal_http.py` | docstring 加 TASK-110 一行；新增 autouse 夹具 `_clean_scanner_env`（清 `PORTAL_SCANNER_EXECUTABLE/ARGS_JSON/TIMEOUT_SECONDS/MAX_OUTPUT_BYTES`）；**旧断言未改未弱化** | +16 / -0 |
| `docs/fde-scanner-adapter.md` | 更新为 TASK-110 已接入 Portal：接线状态、`_scanner` 三级优先级、本机环境变量示例（`E:\ClamAV\clamscan.exe` + `["--database=E:\\ClamAV\\database"]`）、默认关闭/fail-closed、本地 fake 与真实安装 smoke 说明、明确未做/后续 | +113 / -34 |
| `.handoff/outbox/RESULT-110.md` | 本回执（新增） | 新增 |

**豁免申报 / 卫生说明**：
- 运行副产物：`__pycache__/`、`*.pyc`（被 `.gitignore` 忽略，未出现在 `git status`）；`.pytest_cache/` 未生成（所有 pytest 均带 `-p no:cacheprovider`）。
- 未读/未改/未提交 `fde-portal/review-receipts/`、`fde-ui/review-receipts/`（开工前已存在的未跟踪文件，原样保留）。
- 未改 `.handoff/inbox/TASK-110.md`、**未改** `v2/portal/scanner.py`、`v2/portal/uploads.py`、`v2/portal/mailer.py`、前端、旧数据；未改任何现有错误响应/安全规则。
- 真实 ClamAV smoke 只在系统 Tmp 下建临时目录（`task110-smoke-*`，内含合成 clean 文件与临时自定义 `.ndb` 测试签名，**非 EICAR**），只读运行 `E:\ClamAV\clamscan.exe`，结束 `shutil.rmtree` 清理；**未改/未删 `E:\ClamAV` 安装目录或病毒库**。
- 未 commit / push / 改 TASK 状态 / 调其它 agent / 联网 / 改 settings / 下载安装软件；未写 raw token / OTP / key。
- 落盘方式：`v2/portal/http_api.py` 用 `.venv/Scripts/python.exe` 单行内联脚本做唯一命中精确替换（替换前断言 `count == 1`）；新增测试与文档用 Write；`tests/unit/test_portal_http.py` 用一次单行内联脚本做两处唯一命中替换（各自断言 `count == 1`）；未使用 Edit。

## 2. 关键 diff 摘要

`v2/portal/http_api.py`：

```python
from . import scanner as portal_scanner
...
#: 上传扫描器（未配置 = None ⇒ 内核 fail-closed 标 failed）。
#: 解析优先级（TASK-110）：handler.app.portal_upload_scanner（非 None）→ 本变量（非 None）→
#: PORTAL_SCANNER_* 环境配置派生的 clamav_scanner；无配置/配置非法一律 None（绝不自动 clean）。
#: 测试可 monkeypatch 本变量或 app.portal_upload_scanner。
UPLOAD_SCANNER: Callable[[Path], Any] | None = None
...
def _scanner(handler: Any) -> Callable[[Path], Any] | None:
    """解析本次上传使用的扫描器（TASK-110；任何配置问题 fail-closed 返回 None，不抛 500）。

    优先级：1) handler.app.portal_upload_scanner（显式注入，非 None 即用）；
    2) 模块级 UPLOAD_SCANNER（旧测试 monkeypatch 兼容，非 None 即用）；
    3) 环境 PORTAL_SCANNER_* 派生 clamav_scanner（ScannerConfig.from_env + is_configured）。
    缺必填 / 坏配置 → None（内核标 failed/scanner_unavailable）；不打印、不记录 env/argv 原文。
    """
    injected = getattr(handler.app, "portal_upload_scanner", None)
    if injected is not None:
        return injected
    if UPLOAD_SCANNER is not None:
        return UPLOAD_SCANNER
    try:
        config = portal_scanner.ScannerConfig.from_env()
    except portal_scanner.ScannerError:
        return None
    except Exception:  # noqa: BLE001 - 配置解析的任何异常都按未配置 fail-closed 处理
        return None
    if not config.is_configured():
        return None
    return portal_scanner.clamav_scanner(config)
```

`tests/unit/test_portal_http.py`（仅夹具，不动旧断言）：

```python
_SCANNER_ENV_KEYS = (
    "PORTAL_SCANNER_EXECUTABLE",
    "PORTAL_SCANNER_ARGS_JSON",
    "PORTAL_SCANNER_TIMEOUT_SECONDS",
    "PORTAL_SCANNER_MAX_OUTPUT_BYTES",
)

@pytest.fixture(autouse=True)
def _clean_scanner_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for _key in _SCANNER_ENV_KEYS:
        monkeypatch.delenv(_key, raising=False)
```

`tests/unit/test_portal_scanner_integration.py` 要点：
- autouse 夹具清 4 个 `PORTAL_SCANNER_*` env 并把 `http_api.UPLOAD_SCANNER` 置 `None`；
- `fake_scanner` 夹具在 `tmp_path` 写纯合成 Python 假脚本（`sys.executable` + args JSON `[script]`，真子进程），按上传内容里的合成标记决定退出码（`FAKE-SCANNER-MARKER-REJECT`→1、`...-ERROR`→2 并输出哨兵、`...-TIMEOUT`→sleep 30、否则 0），sidecar 记录 argv/target/pid；
- 用例清单（18 项）：
  1. `test_scanner_none_without_env_or_injection`
  2. `test_http_upload_without_scanner_fails_closed`
  3. `test_env_fake_scanner_clean_upload_is_downloadable`
  4. `test_env_fake_scanner_rejected_upload_not_downloadable`
  5. `test_env_fake_scanner_error_marks_failed_without_output_leak`
  6. `test_env_fake_scanner_timeout_marks_failed`
  7. `test_env_missing_executable_returns_none_and_upload_failed`
  8. `test_env_bad_args_json_returns_none_and_upload_failed`
  9. `test_env_bad_scalar_config_returns_none`（参数化 5 档：timeout 0/nan/121、max_output 10/abc）
  10. `test_app_upload_scanner_takes_priority_over_env`
  11. `test_module_upload_scanner_takes_priority_over_env`
  12. `test_app_scanner_none_falls_through_to_env`
  13. `test_legacy_monkeypatch_none_without_env_stays_none`
  14. `test_http_api_scanner_wiring_static_hygiene`

### 新测试「修复前会红」理由

- 旧 `_scanner`（HEAD `cc82099`）只做 `getattr(app, "portal_upload_scanner", None)` → 否则 `UPLOAD_SCANNER`，完全不读 env：
  - 用例 3（env 假扫描器 clean）`callable(None)` 为 False → 红；
  - 用例 4（rejected）上传得 `failed`/`scanner_unavailable`，断言 `status == "rejected"` 红；
  - 用例 5/6（error/timeout）`scanner_detail` 为 `scanner_unavailable`，断言 `scanner_error:ScannerError` 红；
  - 用例 12（app=None 回落 env）`callable(None)` 为 False → 红。
- 旧 `http_api.py` 文件本身无 `from . import scanner as portal_scanner`、`_scanner` 无 `from_env`/`is_configured`/`clamav_scanner` 属性 ⇒ 用例 14 在 HEAD 文件上红。
- 已做运行时反向对照（不落盘改文件，内存把 `http_api._scanner` 换回旧实现后跑新测试，见 §3.5）：`5 failed, 13 passed`，退出码 1；失败项正是上面 3/4/5/6/12（用例 14 读盘，故内存对照下仍绿，旧文件上会红）。用例 1/2/7/8/9/10/11/13 是 fail-closed / 优先级契约的回归保护，旧实现下本来就该绿。
- 新增的 `test_portal_http.py` autouse 夹具只清 env，未改任何旧断言；宿主若设了 `PORTAL_SCANNER_*` 旧用例也稳定。

## 3. 我亲跑过的自测（真实输出）

### 3.0 开工基线与探针

```text
$ git rev-parse --show-toplevel
G:/Agentwork_v2

$ .venv/Scripts/python.exe -V
Python 3.14.7

$ git log --oneline -3
cc82099 docs(handoff): 验收 TASK-109
d43e9b6 feat(portal): TASK-109 SMTP 适配器接入 OTP 发送与失败作废
f2622f6 docs(handoff): 记录 SMTP/扫描器适配器与 L3 回放入口交付

$ .venv/Scripts/python.exe -c 'import pathlib, subprocess, os; exe = pathlib.Path(r"E:\ClamAV\clamscan.exe"); print("exists:", exe.is_file()); r = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=60); print("rc:", r.returncode); print("version:", r.stdout.strip()); print("scanner_env:", {k: v for k, v in os.environ.items() if k.startswith("PORTAL_SCANNER_")})'
exists: True
rc: 0
version: ClamAV 1.5.5/28216/Sat Dec 19 14:27:06 2026
scanner_env: {}

$ git status --porcelain -uall   # 改动前基线
?? .handoff/inbox/TASK-110.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl

$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_scanner.py tests/unit/test_portal_uploads.py -q -p no:cacheprovider   # 改动前基线
195 passed in 4.86s
```

### 3.1 判据 1（新扫描器接线测试）

```text
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_scanner_integration.py -q -p no:cacheprovider
..................                                                       [100%]
18 passed in 10.62s
```

### 3.2 判据 2（Portal 回归）

```text
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_scanner.py tests/unit/test_portal_http.py tests/unit/test_portal_uploads.py tests/unit/test_portal_ooxml_hardening.py tests/unit/test_portal_otp_delivery.py -q -p no:cacheprovider
........................................................................ [ 24%]
........................................................................ [ 48%]
........................................................................ [ 72%]
........................................................................ [ 96%]
.........                                                                [100%]
============================== warnings summary ===============================
tests/unit/test_portal_ooxml_hardening.py::test_duplicate_entry_name_rejected
  G:\develop\Python\Lib\zipfile\__init__.py:1730: UserWarning: Duplicate name: 'word/document.xml'
    return self._open_to_write(zinfo, force_zip64=force_zip64)

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
297 passed, 1 warning in 54.63s
```

### 3.3 判据 3（Portal 浏览器 E2E，默认关闭）

```text
$ .venv/Scripts/python.exe -m pytest tests/e2e/test_portal_browser.py -q -p no:cacheprovider -s
[portal-browser-e2e] ��ʱ 9.8s��summary={"ok": true, "browser": "Chrome", "checks": {"token_stripped_from_url": true, "token_absent_from_storage": true, "overview_shows_customer": true, "requirements_readonly_reviewer": true, "evidence_hides_internal": true, "requests_reviewer_no_golive_approve": true, "upload_failed_fail_closed": true, "cr_submit_ok": true, "cross_tab_isolated": true, "cross_submit_rejected_session_changed": true, "no_js_or_console_errors": true}, "upload": {"filename": "e2e-upload.txt", "status_text": "ɨ��ʧ�� �� δ����", "result_class": "upload-result is-failed", "no_clean_text": true}, "cross": {"error_text": "��ǰ��¼�Ự���л��������´򿪱���Ŀ�������ӣ�session_changed��", "tab_b_customer": "E2E�ͻ�-e2", "tab_a_customer_after_b": "E2E�ͻ�-e1", "tab_a_customer_after_cross": "E2E�ͻ�-e1", "tab_a_cr_titles": ["E2E-OK-E1"], "success_flash_seen": false, "flash_log_entries": 1}, "errors": [], "network_log_count": 3, "evidence": {"cr_ok_title": "E2E-OK-E1", "flash_ok_text": "����������ύ���ȴ� FDE ����"}}
.
1 passed in 10.38s
```

> 标注：原始输出中的中文乱码来自子进程控制台编码（Git Bash 下 GBK/UTF-8 显示差异），未做任何过滤或改写；JSON 关键字段 `ok: true`、`errors: []`、`checks` 全 `true`、`upload.status_text` 为失败类（`upload-result is-failed`、`no_clean_text: true`）。

### 3.4 判据 4（边界与卫生）

```text
$ git status --porcelain -uall
 M docs/fde-scanner-adapter.md
 M tests/unit/test_portal_http.py
 M v2/portal/http_api.py
?? .handoff/inbox/TASK-110.md
?? .handoff/outbox/RESULT-110.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_portal_scanner_integration.py
```

> 说明：`M` 三处均为 Boundary（`v2/portal/http_api.py`、`tests/unit/test_portal_http.py`、`docs/fde-scanner-adapter.md`）；`??` 中新增的 `tests/unit/test_portal_scanner_integration.py` 与 `.handoff/outbox/RESULT-110.md` 为 Boundary，其余三条（`.handoff/inbox/TASK-110.md` 与既有未跟踪的两份 receipts）为开工前既有、未读未改。

### 3.5 反向对照（内存替换旧 `_scanner`，不改文件）

```text
$ .venv/Scripts/python.exe -c 'import pytest; from v2.portal import http_api; old = lambda h: (lambda s: s if s is not None else http_api.UPLOAD_SCANNER)(getattr(h.app, "portal_upload_scanner", None)); http_api._scanner = old; rc = pytest.main(["-q", "-p", "no:cacheprovider", "tests/unit/test_portal_scanner_integration.py"]); print("negative-control rc:", rc)'
..FFFF.........F..                                                       [100%]
...
FAILED tests/unit/test_portal_scanner_integration.py::test_env_fake_scanner_clean_upload_is_downloadable
FAILED tests/unit/test_portal_scanner_integration.py::test_env_fake_scanner_rejected_upload_not_downloadable
FAILED tests/unit/test_portal_scanner_integration.py::test_env_fake_scanner_error_marks_failed_without_output_leak
FAILED tests/unit/test_portal_scanner_integration.py::test_env_fake_scanner_timeout_marks_failed
FAILED tests/unit/test_portal_scanner_integration.py::test_app_scanner_none_falls_through_to_env
5 failed, 13 passed in 7.48s
negative-control rc: 1
```

> 已截断：完整 traceback 略，仅保留失败用例名与汇总行。关键断言行：clean 用例 `assert callable(None)`；rejected 用例 `AssertionError: assert 'failed' == 'rejected'`；error/timeout 用例 `AssertionError: assert 'scanner_unavailable' == 'scanner_error:ScannerError'`；回落用例 `assert callable(None)`。静态卫生用例读盘（新文件），内存替换下仍绿；HEAD 旧文件上会红（无 `from . import scanner as portal_scanner`、`_scanner` 无 `from_env`/`is_configured`/`clamav_scanner`）。恢复：未改文件，无需恢复；随后 §3.1 正常跑为 18 passed。

### 3.6 真实 ClamAV 安装 smoke（手工；合成 clean + 临时自定义 `.ndb`，非 EICAR）

```text
$ .venv/Scripts/python.exe -c 'import sys,time,tempfile,pathlib,shutil; from v2.portal import scanner as ps; tmp=pathlib.Path(tempfile.mkdtemp(prefix="task110-smoke-")); db=tmp/"db"; db.mkdir(); clean=tmp/"clean.txt"; clean.write_bytes(b"task-110 synthetic clean sample\n"); signed=tmp/"signed.txt"; signed.write_bytes(b"synthetic signed payload TASK110-SIGN end\n"); (db/"task110-test.ndb").write_text("Task110.TestSignature:0:*:5441534b3131302d5349474e\n", encoding="ascii"); exe=r"E:\ClamAV\clamscan.exe"; cfg_off=ps.ScannerConfig(executable=exe, args_prefix=(r"--database=E:\ClamAV\database",), timeout_seconds=120.0); cfg_both=ps.ScannerConfig(executable=exe, args_prefix=(r"--database=E:\ClamAV\database", "--database="+str(db)), timeout_seconds=120.0); t0=time.monotonic(); r1=ps.run_clamav_scan(cfg_off, clean); print("official_clean:", r1, round(time.monotonic()-t0,2)); t0=time.monotonic(); r2=ps.clamav_scanner(cfg_both)(clean); print("custom_clean:", r2, round(time.monotonic()-t0,2)); t0=time.monotonic(); r3=ps.clamav_scanner(cfg_both)(signed); print("custom_signed:", r3, round(time.monotonic()-t0,2)); shutil.rmtree(tmp); print("cleaned:", not tmp.exists())'
official_clean: clean 18.06
custom_clean: clean 16.88
custom_signed: rejected 16.77
cleaned: True
```

> 说明：自定义签名是纯合成 ASCII 串 `TASK110-SIGN`（hex `5441534b3131302d5349474e`），`.ndb` 写在 Tmp 临时目录里并作为第二个 `--database=` 传入（ClamAV 支持多个 `--database`）；未碰 `E:\ClamAV` 安装目录/病毒库；临时目录已删除。耗时约 17–18s/次（含加载官方库），故不放进自动测试。

## 4. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据（命令/输出） |
|---|---|---|---|
| 1 | 新扫描器接线测试 | 通过：18 passed，fake scanner 真子进程（pid ≠ 当前进程，sidecar 校验 argv） | §3.1 |
| 2 | Portal 回归（scanner/http/uploads/ooxml/otp_delivery） | 通过：297 passed（1 个既有 zipfile 重名 warning，与本单无关） | §3.2 |
| 3 | Portal 浏览器 E2E（默认关闭） | 通过：1 passed，0 skip | §3.3 |
| 4 | 边界与卫生 | 通过：仅 Boundary 文件 + 既有未跟踪 receipts（+ 本回执） | §3.4 |

## 5. 遗留 / 不确定 / 需要拍板

- **真实 ClamAV smoke 未放进自动测试**：依赖 `E:\ClamAV` 安装路径且每次 `clamscan` 加载官方库约 17–18s；本单以 §3.6 手工 smoke 交付，自动测试保留 `tmp_path` 合成假扫描器（真子进程）作回归。
- **未做 EICAR 测试**：真实 smoke 用临时自定义 `.ndb` 合成测试签名（非 EICAR）；EICAR 样本是否使用留待大脑/部署环境另行决定。
- **`UPLOAD_SCANNER is None` 无法区分「未设置」与「显式关闭」**（契约已注明）：若同时设了合法 env，第三优先级仍会启用；要关闭请清掉 env。两个测试文件都用 autouse 夹具清 `PORTAL_SCANNER_*` env。
- **`from_env()` 不检查可执行文件是否存在**：env 指向不存在的可执行文件时 `_scanner` 仍返回 callable，每次扫描抛 `ScannerError("executable_missing")` → 上传 `failed` / `scanner_error:ScannerError`（fail-closed）。已写入文档 §6。
- **真实 clamscan 耗时约 17–18s/次**：生产若启用需评估上传时延并把 `PORTAL_SCANNER_TIMEOUT_SECONDS` 设到足够大（上限 120）或改用常驻扫描服务（另立单）。
- 无需大脑拍板的分歧项；`docs/fde-scanner-adapter.md` 已按 TASK-110 §2 文档要求更新。

## 6. 建议下一步

- 大脑验收本单（commit / push 由大脑处理）。
- 可选另开单：部署环境真实 smoke（按需 EICAR 或保持自定义签名）；如生产启用真实 `clamscan`，评估超时/时延或常驻扫描服务。

## 7. 下次接着做什么（**写给下一轮的你**）

- 做到哪了：TASK-110 已把 `v2/portal/scanner.py` 接入 `v2/portal/http_api.py::_scanner`（三级优先级 + 异常 fail-closed），新增 `tests/unit/test_portal_scanner_integration.py`（18 passed），`tests/unit/test_portal_http.py` 加清 env 夹具，更新 `docs/fde-scanner-adapter.md`，真实 ClamAV smoke 跑通（official clean / custom clean / custom signed），本回执已落盘。
- 下一步第一件事：读 `.handoff/inbox/` 最新一单；若为部署/真实扫描 smoke 单，先清点环境变量 `PORTAL_SCANNER_*`，再跑 `tests/unit/test_portal_scanner_integration.py` 与 Portal 回归。
- 要绕开的坑：① Git Bash 下含 `&&`/`;`/`|` 的组合命令会被权限闸拦，判据命令必须单独跑；② 本机权限白名单没有 `Edit`，改已存在文件用 Write 整份重写或 `.venv/Scripts/python.exe` 单行内联脚本唯一命中替换（断言 count==1）；③ `v2/portal/scanner.py` 旧注释里提到 `http_api.UPLOAD_SCANNER`，静态断言别用「不含 http_api 字符串」，要用 AST 检查无反向 import；④ 测试必须自带清 `PORTAL_SCANNER_*` env 的 autouse 夹具，否则宿主 env 会让旧 fail-closed 断言变红；⑤ 真实 `clamscan` 每次 17–18s 且依赖 E 盘，不要塞进自动测试；⑥ 不读/不改 review-receipts，不 commit/push，不改 `E:\ClamAV`。
