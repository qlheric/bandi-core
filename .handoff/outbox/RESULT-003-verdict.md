# RESULT-003 脑侧复核（TASK-001 · V2-T1）

| 项 | 值 |
|---|---|
| 复核人 | DSH（脑）· 亲跑，不采信回执 |
| 日期 | 2026-11-04 |
| **结论** | **通过**（在脑侧补一处依赖缺口之后） |
| 基线 | 手回执 `RESULT-003.md` 声称 6/6、112 passed |

## 1. 我亲跑第一遍：**红的**

```
PS> .\.venv\Scripts\python.exe -m pytest tests -q
19 failed, 93 passed in 0.39s        [exit 1]
```

19 条全在 `tests/conformance/test_rules.py`，根因同一句：
`rules.json 的 timezone 不是有效的时区` —— `Asia/Shanghai` 被判非法。

## 2. 根因（不是代码逻辑错，是**量具随入口漂移**）

- 本机 Python **没有 tzdata**：`zoneinfo.available_timezones()` = **0**。
- 手的 `v2/domain/tz.py` 有「借 Git 自带 tzdata」兜底，但候选路径仅按
  `git.exe` 的位置推：`shutil.which("git")` → `...\Git\cmd\git.exe` ⇒ 推出
  `Git\share\zoneinfo` / `Git\usr\share\zoneinfo`（**都不存在**），
  真实库在 `Git\mingw64\share\zoneinfo`。
- 手在 **Git Bash** 里跑：`git` 解析到 `mingw64/bin/git.exe` ⇒ 兜底命中 598 个时区 ⇒ **112 passed**。
- 我在 **pwsh** 里跑：`git` 解析到 `cmd\git.exe` ⇒ 兜底落空 ⇒ **19 failed**。

⇒ 同一份代码、同一个 venv，**换个 shell 结果就翻**。这属于量具缺陷，不是手偷懒。
（判据 2/3/5 我这边都过；判据 4 的冒烟行我用 TASK 原文那行，也过。）

## 3. 脑侧处置（我改的，不是手改的）

| 改动 | 为什么 |
|---|---|
| `.venv` 装 `tzdata` 并在 `pyproject.toml` 的 `dependencies` 加 `tzdata>=2024.1` | 让时区**不依赖调用方 PATH**；Windows 上 `zoneinfo` 没 tzdata 就不可用，这是标准依赖 |
| 删 `scripts/check_t1_negative_controls.py` | 手承认的越界残留（`_Boundary:_` 没含 `scripts/`）；`tests/` 下有同件，删安全 |

改后复跑：

```
PS> .\.venv\Scripts\python.exe -m pytest tests -q
112 passed in 0.31s                  [exit 0]
PS> 冒烟（TASK §4.4 原文那行）
ok                                   [exit 0]
PS> tests\check_t1_negative_controls.py
8/8 PASS                             [exit 0]
```

## 4. 测试不是摆设：我做了**突变验证**

把 `signature.py` 的 `hmac.compare_digest` 短路成恒真：

```
6 failed, 8 passed   [exit 1]   ← 该红就红
恢复后：14 passed    [exit 0]
全量：112 passed     [exit 0]
```

## 5. 对回执的采信边界

- **采信**：设计取舍（两步校验、rules 逐条移植、窗口过期不杀、死信五字段）与回执描述一致；越界文件与 maxHops 冲突它**主动申报**了，这点是对的。
- **不采信**：`112 passed` 的**环境无关性** —— 它只在 bash 下成立；回执缺「跨 shell 复跑」证据。
- **不判造假**：它的 bash 环境确实能 112 绿，两边不是一回事。

## 6. 遗留（不阻断 T1）

1. `rule.maxHops`：契约字段封闭，按契约实现；`maxHops` 走 dedup 层参数（与上游等价）。
2. `tz.py` 的 Git 兜底如今**用不上了**（tzdata 已装），保留作降级路径；但**修不修那两条候选路径**属技术债（不影响验收）。
3. `cron_never_comes` 在 tzdata 装好后理论上生效，但用例未覆盖该判定 —— T1 判据未要求，留到 T3 端到端时验。
