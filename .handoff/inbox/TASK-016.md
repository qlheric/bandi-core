# TASK-016（V2；T10a-1）· 可装配包：touchstone 凭据扫描 + verify 制度层

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-05 20:50 脑验收：touchstone 真仓 0 命中 / verify policy 5/5 / all exit 3；跨仓 healthz 过严断言已由脑侧修正；见 `T10a-1-verdict.md`） |
| _Boundary:_ | 只许**新建/修改**：`scripts\touchstone.py`（新建）、`scripts\verify.py`（填制度层）、`tests\conformance\test_packaging.py`（新建）、`.handoff\outbox\RESULT-016.md` |
| _Depends:_ | T5（`delivery_gate.py` 已在用）、T9（182/323 测试绿） |
| 依据 | 交接件 §六 T10 交付物：「`touchstone.py`（扫凭据）」+「`verify.py`（两级：运行层+制度层）」；备用机判据含「`touchstone.py` 零凭据」 |

## 1. 目标（一句话）

把「凭据零命中」与「四条制度红线」做成**可复跑脚本**：`touchstone.py` 扫全仓凭据（只报位置、不回显内容），`verify.py --level policy` 跑制度层四项（R1/R2/R6/回执在位+touchstone）并给真实退出码。

## 2. 要交付什么

### 2.1 `scripts/touchstone.py`

```bash
python scripts/touchstone.py [--root DIR] [--json]
```
- 扫描 `--root`（默认仓根）下**所有文本文件**，跳过：`.git`、`.venv`、`vendor/`、`var/`、`__pycache__`、`.pytest_cache`、二进制（NUL 字节判定）。
- 命中规则（**只报位置**）：
  1. `sk-[A-Za-z0-9]{20,}`（OpenAI 风格）；
  2. `AUTH_TOKEN\s*[:=]\s*["']?[A-Za-z0-9_\-]{16,}`；
  3. `-----BEGIN [A-Z ]*PRIVATE KEY-----`；
  4. `password\s*[:=]\s*["'][^"']{8,}["']`（仅带引号的字面量）。
- **占位符白名单**（不算命中）：`<redacted>`、`***`、`${...}`、`xxxx`、`your-*`、`example`、`placeholder`、`REPLACE_ME`、`...`。
- 输出：`命中 N 处`；每处 `相对路径:行号 [规则名]`（**绝不打印命中内容**）；`--json` 单行 JSON `{"findings":[{"path","line","rule"}],"count":N}`。
- 退出码：0 无命中 / 2 有命中 / 1 环境错误（root 不存在）。
- **自身不能把规则写在会被自己扫到的明文字面量里**——用拼接/正则部件构造（测试会扫自己：脚本自身零命中）。

### 2.2 `scripts/verify.py` 制度层

保留 `--level runtime|policy|all`：
- `--level policy`：跑 4 项，每项输出 `[OK]/[FAIL] <id> <说明>`，最后汇总；全过 exit 0，任一红 exit 2，环境错误 exit 1。
  1. **R1**：`v2/**` 里除 `v2/bridge/**` 外出现 `run.status`（或 `run_status`）⇒ fail；
  2. **R2**：`v2/**` 里除 `v2/bridge/**` 外出现实现级 `idempot`/`budget`/`audit` 关键字（**排除注释/文档字符串**：用 `ast` 解析，只看源码字符串常量以外？简化：只匹配 `import`/赋值/函数名，不含 `#` 注释行与三引号内文本——实现方式你定，但必须在回执写清口径）⇒ fail；
  3. **R6**：`v2/**` 出现 `stderr` 且同文件出现 `returncode|success=` 判定逻辑 ⇒ fail（**R6 是「不许用 stderr 判成败」**，不是「不许出现 stderr」）；
  4. **回执在位**：扫 `.handoff/inbox/TASK-*.md` 中 `状态` 含 `已完成` 的卡号，要求对应 `.handoff/outbox/RESULT-<同号>.md` 存在（对 `TASK-016a` 这类后缀，允许 `RESULT-016a.md`；没有 ⇒ fail 并列出缺失）；
  5. **touchstone 零命中**：内部调用 `touchstone` 逻辑（import 而非 subprocess），有命中 ⇒ fail。
- `--level runtime`：**保持现状 exit 3**（未实现，T10a-2 填）；`--level all` = runtime 未实现 ⇒ exit 3（**不许假绿**）。
- 写清每项检查的**判据与口径**在 `--help`/文档字符串里。

### 2.3 `tests/conformance/test_packaging.py`（≥9 条）

1. touchstone：干净临时仓 ⇒ 0 命中、exit 0。
2. touchstone：写 `sk-` + 24 位假 token ⇒ 命中，**输出不含 token 原文**（断言输出里没有那段字符串）。
3. touchstone：`AUTH_TOKEN = "abcdefghijklmnop1234"` ⇒ 命中。
4. touchstone：私钥块标记 ⇒ 命中（测试里用字符串拼接构造，避免文件自身被扫）。
5. touchstone：占位符 `<redacted>` / `${AUTH_TOKEN}` / `your-token-here` ⇒ **不命中**。
6. touchstone：二进制文件（含 NUL）⇒ 跳过、不崩。
7. verify R1：临时 v2/ 里放 `run.status`（bridge 外）⇒ 该检查 fail；放 `v2/bridge/` 里 ⇒ 通过。
8. verify R6：临时文件含 `stderr` 但无 `returncode` ⇒ 通过；同时含 `returncode` 且用它判 `success` ⇒ fail。
9. verify 回执：造 `TASK-099.md` 标已完成但无 `RESULT-099.md` ⇒ fail 并列出 099；补上 ⇒ 通过。
10. `verify.py --level all` 在 runtime 未实现时 ⇒ **exit 3**（防假绿回归）。

（测试用 `tmp_path` 造小仓 + 直接 import 模块函数，必要时 subprocess 跑 CLI；**不要**依赖真仓现状。）

## 3. 判据
1. `pytest tests -q` 全绿（323 不许红）。
2. `python scripts/touchstone.py` 在**真仓**上 ⇒ exit 0（当前仓无凭据；真实输出贴回执）。
3. `python scripts/verify.py --level policy` 在**真仓**上 ⇒ exit 0（真实输出贴回执）。
4. `python scripts/verify.py --level all` ⇒ exit 3（未实现，防假绿）。
5. ≥9 条用例逐条贴名与结果。
6. 契约零改动；不 commit/push/改 TASK 状态。

## 4. 纪律
纯标准库；先写代码再跑测试；只碰边界内文件；不改既有测试；遇到错误原样报停。
