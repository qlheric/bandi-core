# 交付门禁（delivery gate）

> 脚本：`scripts/delivery_gate.py` · 单据：`TASK-009`（T5a）

## 一句话

**本地交付门禁**：八步逐项**读真状态**（不信任上一步输出）、失败即停并精确指出哪步、
重跑幂等，最后落一份机器可读 verdict 给 CI / 脑看。

```bash
python scripts/delivery_gate.py                              # 全八步
python scripts/delivery_gate.py --only scope,secrets,docs    # 子集
python scripts/delivery_gate.py --base <sha>                 # 指定 base（默认 HEAD~1）
python scripts/delivery_gate.py --json                       # 只输出 verdict JSON
python scripts/delivery_gate.py --resume                     # 从上次失败步继续
```

退出码：**0** 全过 · **2** 任一步 fail · **1** 环境/用法错误（缺 git/mvn/python 等）。

## 八步定义

| # | id | 跑什么 | 怎么「读回真状态」 | 判红条件 |
|---|---|---|---|---|
| 1 | `scope` | 变更范围 vs 单据边界 | `git status --porcelain -uall` + `git diff --name-only <base>..HEAD`，与最新 TASK 卡的 `_Boundary:_` 比对 | 有文件不在边界内（detail 列出文件名） |
| 2 | `contract` | 契约漂移 | 真跑 `scripts/check_contract_drift.py`（读 `vendor/FREEZE.sha256` 实际比对），取**真实 exit code** | exit ≠ 0 |
| 3 | `secrets` | 敏感信息扫描 | 扫**变更文件**：`sk-[A-Za-z0-9]{20,}`、`AUTH_TOKEN\s*[:=]\s*\S{8,}`、PEM 私钥块 | 命中（只报 `文件:行`，**不回显内容**） |
| 4 | `tests` | V2 全量测试 | 真跑 `.venv/Scripts/python.exe -m pytest tests -q`，取**真实 exit code** | exit ≠ 0 |
| 5 | `m1` | M1 全量测试（跨仓） | 真跑 `mvn -f <M1>/java/control-plane/pom.xml clean test`，取真实 exit code | exit ≠ 0 |
| 6 | `docs` | 交接四件套 | 最新「已完成」卡的 `RESULT-<卡号>.md` 存在 | 回执缺失 |
| 7 | `rollback` | 回滚方案可执行 | `git cat-file -e <base>` + 已跟踪文件工作树干净 | base 不存在 / 工作树脏 |
| 8 | `verdict` | 汇总 | 写 `var/delivery/<HEAD前12>.json` + `latest.json` | —（永远存在，永远最后） |

## autoloop 语义对照

autoloop 的 `plugins/delivery/delivery.ts` 语义是「**每步读回真状态、不信上一步响应、
失败可续、幂等重跑**」。本脚本逐条对应：

| autoloop 语义 | 本脚本怎么落地 | 代码位置 |
|---|---|---|
| **读回真状态** | 每步自己重新读一次系统：git 命令、进程 exit code、文件内容。`read_changed()` **每次调用都重新问 git**，不缓存上一步的结论 | `read_changed()` |
| **不信上一步响应** | 每步的 `ok` 只由**它自己**读到的状态决定；上一步的结果只进 verdict 的 `detail`，不参与判定 | `STEP_FUNCS` / `run_gate()` |
| **失败可续** | `--resume` 从上次 verdict 的**失败步**继续；已过的便宜步真重跑（= 重新确认），昂贵步（`tests`/`m1`）沿用上次结果并在 detail 里注明「未重跑」 | `run_gate()` |
| **失败留待重试** | 任一步 fail ⇒ **立刻停**，后面的步**不记录**；verdict 保留已跑步骤，`status=failure`，退出码 2 | `run_gate()` 的 `break` |
| **幂等重跑** | 同一 HEAD 重跑两次，verdict 除 `when` / `ms` 外内容一致（`detail` 里刻意剔除了 pytest 耗时） | `_pytest_summary()` / 测试断言 |
| **可观测** | 每次跑都落一份机器可读 verdict（JSON），给 CI / 脑直接读 | `write_verdict()` |

## verdict 格式

```json
{
  "sha": "9cc08200ac7a...",
  "base": "HEAD~1",
  "when": "2026-11-05T05:12:33+08:00",
  "steps": [
    {"id": "scope", "ok": true, "detail": "6 个变更文件全部落在 TASK-009 的 _Boundary:_ 内", "ms": 75},
    {"id": "contract", "ok": true, "detail": "check_contract_drift exit 0；OK: 34 个文件与 FREEZE.sha256 一致", "ms": 143}
  ],
  "status": "success",
  "rollback_cmd": "git revert HEAD~1",
  "notes": ["docs：当前卡 TASK-009 状态为「待执行」（脑还没验收，提示，不计 fail）"]
}
```

* 落盘位置：`var/delivery/<HEAD前12>.json` + `var/delivery/latest.json`（`var/` 已 gitignore ⇒ 运行产物）。
* `status`：`success` / `failure`。

## 几个刻意的设计取舍

### 1. `scope` 的豁免清单（制度/单据，不由 TASK 卡边界定义）

豁免分两类，且**被豁免的文件会在该步 detail 里列出来**，不静默吞：

* **目录前缀**：`vendor/`（冻结契约，由第 2 步 drift 精确判定）、`.handoff/`（脑侧单据：TASK 卡、回执、verdict）。
* **文件名**（任意层级）：`.gitignore`、`.gitattributes` —— 仓库制度文件，改动属脑侧制度变更，不是业务交付物。

其余路径一律严格按 `_Boundary:_` 判定，**越界就 fail 并列出文件名**。

### 2. `docs` 步只对「回执存在」硬判，状态只提示

卡状态由**脑**维护（手不动状态字段，见 `CLAUDE.md` 的收尾与状态规则）。
若门禁把「脑还没验收」当成代码问题，就会形成死锁：

```
写回执 → 脑验收（置状态）→ 跑门禁 → 门禁要求状态=已完成 → 但脑要等门禁过才验收
```

所以：`docs` 步**硬判**「最新已完成的卡，其 `RESULT-*.md` 存在」（没落文件 = 没发生），
当前卡的状态 / 回执是否已落盘 / 交接件 mtime 晚不晚于最后一次提交，都只进 `notes`（提示）。

需要硬判状态时用 `--strict-docs`（脑在验收通过后跑一次即可）。

### 3. 退出码分三档

| 码 | 含义 | 例子 |
|---|---|---|
| 0 | 全过 | 判据达标 |
| 2 | **任一步判红** | 越界 / 漂移 / 命中密钥 / 测试红 / 回执缺失 |
| 1 | **环境或用法错误** | 缺 git、缺 maven、找不到 M1 pom、`--only` 写了未知步 id |

分开的理由：环境错误是「门禁自己跑不起来」，判红是「交付有问题」——
前者该修环境，后者该改代码。混成一个码就没法让 CI 区分「重跑就行」和「必须处理」。

### 4. 编码：Windows 管道强制 UTF-8

Windows 下管道里的子进程默认用 GBK 编码 stdout；父进程按 UTF-8 解码会得到一堆
U+FFFD 替换字符（看着像中文乱码，实则是编码不匹配）。脚本统一：
子进程侧 `PYTHONIOENCODING=utf-8` + `PYTHONUTF8=1`，自身 stdout/stderr `reconfigure` 成 UTF-8。

### 5. 递归自锁的规避

门禁的第 4 步会跑 `pytest tests`，而 `tests/` 里就有门禁自己的测试文件
⇒ 测试再跑门禁 ⇒ 无限套娃。门禁内部跑 pytest 时打环境变量
`DELIVERY_GATE_ACTIVE=1` 标记自身，测试文件据此**不触发**全量门禁运行
（本仓的测试只跑 `--only` 的便宜步）。

### 6. 扫描器不扫自己

第 3 步会扫变更文件，而门禁脚本自己也在变更文件里 ⇒ 源码里写着模式定义会自指命中。
故扫描器**跳过自身文件**；另外 PEM 私钥标记在源码里**拆成字符串拼接**，
避免源码里出现连续的「标记头 … 尾标记」文本。

## 已知边界

* `scope` 步只比对**路径**，不比对内容 —— 内容越界（比如把 A 文件的代码抄进 B 文件）它管不了。
* `rollback` 步只验证「回滚点合法 + 工作树干净」，**不真的 revert**（真 revert 要改工作树，
  门禁不该有副作用）；实际回滚命令写在 verdict 的 `rollback_cmd`。
* `m1` 步会真跑 maven 并写 M1 仓的 `target/`（M1 自己 gitignore，不产生越界），
  但**不跑真 headless worker**（那会烧 token / 需要 key）。
* `docs/` 已在 `.gitignore` 白名单里（`!docs/**`，2026-11-05 加），`docs/delivery-gate.md` 正常入库。
* `scope` 只看得见 **git 跟踪面**：被 `.gitignore` 挡住的越界文件（仓根普通文件）门禁抓不到——
  这是「先全排除 + 白名单」制度的固有盲区，已知并记录；需要时用 `git status --ignored` 单独探。
