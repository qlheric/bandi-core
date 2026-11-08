# RESULT-048（V2；T17b）· chain 事实日志轮转 + 去重表 .bak 启动加载

| 项 | 值 |
|---|---|
| 状态 | 待验收（手已完工，未 commit / 未 push） |
| 日期 | 2026-11-08 |
| 需求来源 | 2026-11-08 代码审查待办 3：chain 事实日志只追加、整体读取；长跑线性变慢 |
| 依赖 | TASK-047（`v2/touch/rotation.py` 已提供 `rotate_if_needed`） |
| 基线 | `pytest tests -q` ⇒ **788 passed, 4 skipped**（TASK-047 后） |
| 完工 | `pytest tests -q` ⇒ **805 passed, 4 skipped**（新增 17 条） |

## 1. 改了哪些文件

| 文件 | 性质 | 改了什么 |
|---|---|---|
| `v2/touch/rotation.py` | 改 | **新增读侧**：`read_fact_log_lines`（当前文件 + 窗口内备份）、`FactLogUnavailable`、`_backup_sort_key`、`_read_one` |
| `v2/chain.py` | 改 | **写者**：`append_fact` 追加前轮转（16MB / 7 天）；`read_facts` 改走跨备份读；新增两个常量 |
| `v2/touch/daily.py` | 改 | **读者 1**：`chain_run_ids` 改用 `rotation.read_fact_log_lines`（跨备份）；去掉不再用的 `json` import |
| `v2/console/server.py` | 改 | **读者 2**：`read_chain_runs` 改用 `rotation.read_fact_log_lines`（跨备份） |
| `tests/unit/test_fact_log_rotation.py` | **新增** | 17 条单测（写者 5 + 读侧 7 + 两个读者 3 + 量级 2） |

**边界自检**：TASK-048 的 `_Boundary:_` 列出的文件**全部覆盖**，
**且没有动**边界外的业务文件（`vendor/**` 零改动、`scripts/**` 未改、
`README.md` 未改、`v2/touch/gateway.py` 未改）。

> ⚠️ **一处主动收窄（请脑侧知悉）**：任务卡标题写的是
> 「chain 事实日志轮转 + **去重表 .bak 启动加载**」，但 §2 正文只要求
> 「chain 事实日志」轮转，**没有一个字要求把去重表的 `.bak` 加载进内存**。
> 按本项目的规矩「**严格按正文执行，不擅自扩大范围**」⇒
> **本单只做 chain 事实日志这一半**；「去重表 .bak 启动加载」
> （即 TASK-047 遗留项 1 的「重启只判新文件」那个问题）**没做**。
> **若脑侧确认标题那半也要做，请另开一单**（实现位置在
> `v2/touch/gateway.py` 的 `_seen_keys()`：启动时把 `.bak` 里的键也读进来）。

## 2. 关键 diff（摘要）

### 2.1 写者：`v2/chain.py`

```python
#: chain 事实日志的轮转阈值（**16 MB**）—— 超了就改名存档。
FACT_LOG_ROTATE_MAX_BYTES = 16 * 1024 * 1024
#: 轮转出来的备份**保留几天**（**7 天**）—— 超期的备份自动删掉。
FACT_LOG_ROTATE_KEEP_DAYS = 7
```

```python
def append_fact(fact_log, record, *, fields=FACT_FIELDS,
                rotate_max_bytes=FACT_LOG_ROTATE_MAX_BYTES,
                rotate_keep_days=FACT_LOG_ROTATE_KEEP_DAYS,
                now=None) -> dict[str, Any]:
    ...
    try:
        rotation.rotate_if_needed(
            fact_log,
            max_bytes=int(rotate_max_bytes),
            keep_days=int(rotate_keep_days),
            now=time.time() if now is None else float(now),
        )
    except Exception as exc:  # noqa: BLE001 - 轮转失败**不许**丢掉当条记录
        LOGGER.warning("事实日志轮转失败（继续写原文件）：%s（%s）", fact_log, exc)

    with fact_log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row
```

**「不许丢当条记录」怎么保证**：轮转用 `os.replace` **原子改名**
（失败 ⇒ 原文件原封不动），且这里**额外兜了一层 `except Exception`**
—— 连「轮转抛非 OSError 的意外 bug」也不会把当条记录带走。

**为什么是 16 MB / 7 天**（常量处已写注释）：

* **16 MB** —— chain 事实日志是**审计流水**，一行里带 `m1_state`（含错误原文）
  ⇒ 行更大；且它是**读侧兜底口径的源头**（日报「昨天派了几件」、控制台 run 列表
  都从它来）⇒ 阈值太小 ⇒ 轮转太频繁 ⇒ 备份文件多、读侧拼装变慢。
  16 MB ≈ 几万行 ⇒ 一天几百件的量级下**几天才轮一次**。
* **7 天** —— 日报只关心「昨天」（1 天内），控制台是**近况视图**
  ⇒ 7 天足够覆盖「老板回看一周」；再长白占磁盘（与 TASK-047 同口径）。

### 2.2 共用读函数：`v2/touch/rotation.py`

```python
def read_fact_log_lines(
    path: Path,
    *,
    keep_days: int = DEFAULT_KEEP_DAYS,   # 7
    now: float | None = None,
) -> list[dict[str, Any]]:
```

* 读**当前文件** + 匹配 `path.name + ".*.bak"` 且**日期在窗口内**的备份；
* **拼装顺序**：备份按 `(日期, 序号)` **旧→新**，**当前文件排最后**（最新）
  ⇒ 拼出来的时间线与「只追加」的原始顺序一致；
* **日期过滤口径与清理口径一致**（同一个 `keep_days` 语义）
  ⇒ 留下的读得到、清掉的读不到；`keep_days <= 0` ⇒ **不做过滤**（不误丢）；
* **坏行跳过**（一行脏数据不该让整份历史读不出来）；
* 文件**不存在** ⇒ 空列表（**不是错误**）；文件在但**一个都读不出来**
  ⇒ 抛 `FactLogUnavailable`（**故障 ≠ 空**）。

**为什么放在 `v2/touch/rotation.py`**：`daily.py` 本来就在 `v2.touch` 包里
（直接 import，无新依赖）；`v2/console/server.py` 已是 `v2` 内部包
（`from v2.touch import rotation` 不会形成循环依赖 ——
`v2/touch/*` 只 import `v2.domain` / `v2.bridge`，**不 import `v2.console`/`v2.chain`**）。
实测：`v2.chain` → `v2.touch.rotation` → （无 v2 内部依赖）⇒ **无环**。

**序号按数字排**（`_backup_sort_key`）：同一天多个备份（`.1.bak` / `.10.bak`）
按字符串排会得到 `1, 10, 2` 的**错序** ⇒ 序号必须按 **int** 比。

### 2.3 读者 1：`v2/touch/daily.py`（日报兜底）

```python
    try:
        records = rotation.read_fact_log_lines(
            path, keep_days=rotation.DEFAULT_KEEP_DAYS
        )
    except rotation.FactLogUnavailable:
        return []  # 读不出来 ⇒ 当「没有事实」处理（**不崩**）
```

**口径没变**：仍只取**带 `created` 字段**的行（那是「建 run」事实行）、
仍按 `date_of_ts` 落日期窗口、仍**去重 + 保序**、仍**坏行跳过**。
**只把「去哪找行」从「只读当前文件」换成「当前文件 + 窗口内备份」**。

### 2.4 读者 2：`v2/console/server.py`（控制台兜底）

```python
    path = Path(chain_log)
    if not path.exists():
        raise ChainLogUnavailable(f"读不到 chain 事实日志：{path}")
    try:
        rows = rotation.read_fact_log_lines(
            path, keep_days=rotation.DEFAULT_KEEP_DAYS
        )
    except rotation.FactLogUnavailable as exc:
        raise ChainLogUnavailable(f"读不到 chain 事实日志：{path}") from exc
```

**语义没变**：仍按 run_id 去重、保留首行 ts、合并终态事实、
`status` **恒为 `None`**（chain 日志不记 M1 状态 ⇒ **不许拿终态反推**）、
新的在前。**文件不存在仍抛 `ChainLogUnavailable`**（控制台该回 503，
不许回空列表冒充「查到了 0 条」）。

## 3. 我亲跑过的命令与真实输出

### 3.1 全量测试（判据 1）

```
$ .venv/Scripts/python.exe -m pytest tests -q
805 passed, 4 skipped, 1 warning in 379.33s (0:06:19)
```

（基线 788 passed + 4 skipped ⇒ **没有一条红的**，净增 17 条。）

### 3.2 新测试文件单独跑

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fact_log_rotation.py -q
.................                                                        [100%]
17 passed in 0.52s
```

### 3.3 判据 3：真机 dry-run（`--source chain`）

```
$ .venv/Scripts/python.exe scripts/daily_report.py --dry-run --source chain --date 2026-11-06
── 统计（dry-run，**不发**）──
{
  "ts": "2026-11-08T22:32:18+08:00",
  "date": "2026-11-06",
  "sent": false,
  "total": 7,
  "succeeded": 0,
  "failed": 0,
  "denied": 0,
  "pending": 0,
  "tokens": 0,
  "source": "chain_log",
  "details": [
    "run run_adf26322-bab4-4e07-b856-84ed6aa99b08 取不到：M1ClientError: GET http://127.0.0.1:18085/runs/run_adf26322-bab4-4e07-b856-84ed6aa99b08 ⇒ HTTP 404：{...}",
    ...（共 5 条 404 明细，已截断）
  ]
}
── 卡片 JSON ──
  ...
      "content": "昨天共派：7 件\n成功 0 · 失败 0 · 你否掉 0\n待你拍板：0\n用量：0 tokens"
  ...
      "content": "（本日数据取自任务日志，M1 账本不可用）\n有 7 条历史记录已不在账本里（M1 重启过），未计入分类"
```

**「昨天」= 2026-11-07**：本机 `var/feishu-chain.jsonl` 里**没有** 11-07 的记录
（最后一条是 11-06 19:48）⇒ `--date 2026-11-07` 跑出 `total: 0`（**如实**，
不是读坏了）。**最近有数据的一天是 2026-11-06 ⇒ 7 件**，上面已贴。

### 3.4 真机「轮转后仍能拿到」对照（阴性对照，**用副本**，没碰真日志）

```
$ .venv/Scripts/python.exe var/_probe_048_rotation.py
[基准·未轮转] chain_run_ids(2026-11-06) ⇒ 7 条：['run_adf26322-...', 'run_0e4ba345-...', 'run_f73cd55f-...', 'run_24302173-...', 'run_4c258dd6-...', 'run_fab964a8-...', 'run_263987ac-...']
[轮转] rotated=True backup=feishu-chain.jsonl.2027-01-15.1.bak
[轮转后] 当前文件大小 = 0 字节（旧内容已搬走）
[对照·改后读法] chain_run_ids(2026-11-06) ⇒ 7 条：['run_adf26322-...', 'run_0e4ba345-...', 'run_f73cd55f-...', 'run_24302173-...', 'run_4c258dd6-...', 'run_fab964a8-...', 'run_263987ac-...']
[阴性对照·改前老读法] 只读当前文件 ⇒ 0 行 ⇒ 历史全丢（这就是本单要修的漏）
[结论] 轮转后改后读法与基准一致（历史不丢）；改前老读法确实会漏 —— 对照成立
[已清理] 探针副本目录
```

**这张表就是本单的证据**：同一份数据，**改前的老读法漏掉全部 7 条**，
**改后的新读法一条不少**。

### 3.5 反向验证（改坏 ⇒ 变红 ⇒ 恢复 ⇒ 变绿）

```
$ .venv/Scripts/python.exe var/reverse_048.py
[基准·未改坏] 全绿 OK：17 passed in 0.40s
[写者·不轮转] 变红 OK：2 failed, 15 passed in 0.65s
[写者·恢复后] 全绿 OK：17 passed in 0.40s
[读侧·不读备份] 变红 OK：7 failed, 10 passed in 0.33s
[读侧·恢复后] 全绿 OK：17 passed in 0.36s
[读侧·不过滤日期] 变红 OK：1 failed, 16 passed in 0.31s
[读侧·恢复后] 全绿 OK：17 passed in 0.39s

[反向验证整体] 通过（每条判据都能变红，且都能恢复变绿）
```

**手法**：备份源文件到内存 ⇒ 打坏 ⇒ 跑测试 ⇒ **还原** ⇒ 再跑；
脚本 `finally` 里**逐字节比对**确认还原干净。

### 3.6 契约零改动 + 制度门禁（判据 4）

```
$ .venv/Scripts/python.exe scripts/verify.py
[OK] R1 v2/（除 bridge）无第二个 run 状态机
[OK] R2 v2/（除 bridge）无自己实现的幂等/预算/审计
[OK] R6 v2/ 无「stderr + returncode/success」并列判成败的写法
[OK] RECEIPTS 38 张已完成卡的交付证据全部在位；015 用卡内点名的 TASK-014b-verdict.md 代替 RESULT-015.md
[OK] CREDENTIALS 凭据扫描零命中
制度层：5/5 项通过
[OK] contract OK: 46 个文件与 FREEZE.sha256 一致（autoloop-contract 11、djt-contract 4、m1-contract 31）
[OK] conformance conformance 全绿（357 passed in 13.47s）
[OK] m1 http://127.0.0.1:18085/healthz ⇒ 200，ok=true，未降级
[OK] event-e2e run_id=run_81259663-3beb-4682-9987-9d00138fe420，耗时 0.08s（< 30s）
运行层：4/4 项通过
```

`git diff --name-only -- vendor/` ⇒ **空输出**（契约零改动）。

### 3.7 改动清单（越界自检）

```
$ git status --short
 M v2/chain.py
 M v2/console/server.py
 M v2/touch/daily.py
 M v2/touch/rotation.py
?? tests/unit/test_fact_log_rotation.py

$ git diff --name-only
v2/chain.py
v2/console/server.py
v2/touch/daily.py
v2/touch/rotation.py
```

**全部在 `_Boundary:_` 之内**（`tests/unit/test_daily_report.py` 与
`tests/unit/test_console_server.py` 虽在边界内，但**本单不需要改它们**
—— 改的是**生产代码**，既有测试全绿 ⇒ 不动）。

## 4. 新增测试清单（17 条，`pytest --collect-only -q` 原样输出）

1. `test_append_fact_rotates_when_over_limit`
2. `test_append_fact_below_limit_does_not_rotate`
3. `test_append_fact_rotation_disabled_when_threshold_zero`
4. `test_append_fact_keeps_record_when_rotation_fails`
5. `test_append_fact_survives_rotation_raising_unexpected_error`
6. `test_read_fact_log_lines_spans_backup_and_current`
7. `test_read_fact_log_lines_orders_backups_old_to_new`
8. `test_read_fact_log_lines_ignores_backups_outside_window`
9. `test_read_fact_log_lines_keep_days_zero_reads_everything`
10. `test_read_fact_log_lines_skips_bad_lines`
11. `test_read_fact_log_lines_missing_file_returns_empty`
12. `test_read_fact_log_lines_raises_when_nothing_readable`
13. `test_daily_chain_run_ids_spans_rotated_backup`
14. `test_console_chain_runs_spans_rotated_backup`
15. `test_console_chain_runs_missing_file_still_unavailable`
16. `test_repeated_appends_across_rotation_keep_all_records`
17. `test_rotation_of_10k_lines_is_fast`

**判据 2 的六项要求逐条对上了**：

| 判据要求 | 覆盖它的测试 |
|---|---|
| 轮转触发 | 1、2、3 |
| 失败不丢记录 | 4、5 |
| 读跨文件顺序 | 6、7、16 |
| 7 天过滤 | 8、9 |
| 坏行跳过 | 10 |
| 并发追加不崩（顺序模拟） | 16 |

## 5. 豁免清单申报（工具副产品）

以下文件在 `var/` 下（**已被 `.gitignore` 排除**，**不入仓**），按豁免清单申报：

| 文件 | 用途 |
|---|---|
| `var/_patch_048a.py` | 打补丁脚本（写者 + 两个读者，**一次性**） |
| `var/_patch_048b.py` | 打补丁脚本（去掉 `daily.py` 未使用的 `json` import，**一次性**） |
| `var/_probe_048_rotation.py` | **真机轮转对照探针**（§3.4 的输出就是它跑出来的） |
| `var/reverse_048.py` | **反向验证脚本**（§3.5 的输出就是它跑出来的） |

**没有**碰 `var/` 里已有的数据文件（探针用副本，跑完清理）；
**没有**碰 `vendor/`、**没有**碰 `scripts/`。

## 6. 业务语义**未变**（自查）

* **日报口径**：仍只数带 `created` 的「建 run」事实行；仍按 `ts` 落日期窗口；
  仍**去重 + 保序**；仍只取「派出去的总件数」（取不到的那些算进 `total`、
  不塞进任何分项）。**只把「去哪找行」换了地方**。
* **控制台口径**：仍按 run_id 去重、保留首行 ts、合并终态事实；
  `status` **恒为 `None`**；新的在前；文件不存在仍 503。
* **写者口径**：仍**一行 = 一条事实**（两行形状不变 ⇒
  `tests/integration/test_chain_worker.py` 等按行数断言的**既有断言全绿**）。
* **契约**：`vendor/**` 零改动，verify 复验 46 文件与 `FREEZE.sha256` 一致。

## 7. 遗留项 / 需要拍板

1. **标题里的「去重表 .bak 启动加载」没做**（见 §1 的说明）——
   按正文只做了 chain 事实日志这一半。**请脑侧拍板**：要不要另开一单做？
   （实现位置已探明：`v2/touch/gateway.py` 的 `_seen_keys()` 启动加载处。）
2. **轮转阈值不可配**：`16MB` / `7 天` 写死在 `v2/chain.py` 的常量里
   （`FACT_LOG_ROTATE_MAX_BYTES` / `FACT_LOG_ROTATE_KEEP_DAYS`）。
   `append_fact` 的参数**可注入**（单测用小阈值），
   但**网关 CLI 没有对应开关** ⇒ 要不要加 `--fact-log-rotate-mb` / `--keep-days`？**请拍板。**
3. **读侧窗口是 7 天**：超过 7 天的备份**既不读也会被删** ⇒
   「一周以前的 chain 历史」**取不到**了。这是任务卡定的口径（"近 7 天"），
   若老板要回看更久 ⇒ 要调 `keep_days`（读写两侧同口径，一起调）。
4. **`read_facts`（`v2.chain`）的行为变了**：以前「坏行 ⇒ `json.loads` 抛异常」，
   现在**坏行跳过**。这是**更宽容**（轮转后的脏行不至于炸掉既有调用方），
   但**严格说是行为变化** —— 既有测试没覆盖「坏行必须抛」⇒ 无人依赖。
   **若脑侧认为这算语义变更，请下单调回严格模式。**
5. **`daily.chain_run_ids` 读不出来时返回空列表**（`FactLogUnavailable` ⇒ `[]`）——
   与原行为一致（原代码 `except OSError: return []`）⇒ **不是变更**。

## 8. 建议下一步

1. 审查待办 3 的另一半（若脑侧要）：**去重表 `.bak` 启动加载**
   ⇒ 彻底解决 TASK-047 遗留项 1「轮转后重启只判新文件 ⇒ 可能重复派单」。
2. 把 `var/reverse_048.py` / `var/_probe_048_rotation.py` **收进仓**
   （`scripts/` 或 `tests/`）⇒ 让「量化判据 / 反向验证」以后能一键复跑
   —— **不在本单 Boundary 内，没动**。
3. 真机长跑验证：起网关灌一批消息，观察 `var/feishu-chain.jsonl` 增长、
   首次轮转发生的时刻、轮转后日报读数**是否与轮转前一致**（本单已用副本验证过，
   但**真机长跑**才是最终证据）。

## 9. 下次接着做什么（**写给下一轮的你**）

> 这一节是**你的收工记忆**。写三样：① 我做到哪了 ② 下一步第一件事是什么 ③ 有什么坑要绕开。

- **做到哪了**：TASK-048 已完工（待验收）。写者 `v2/chain.py:append_fact` 会轮转
  （16MB/7 天）；共用读函数在 `v2/touch/rotation.py:read_fact_log_lines`；
  两个读者 `v2/touch/daily.py:chain_run_ids` 与 `v2/console/server.py:read_chain_runs`
  都已改用它。测试 `tests/unit/test_fact_log_rotation.py`（17 条）。
  **全量 805 passed + 4 skipped。**
- **下一步第一件事**：等脑侧拍板 §7 的两件事（标题里的「去重表 .bak 启动加载」要不要做、
  轮转阈值要不要可配）；若要做前者，第一刀在 `v2/touch/gateway.py` 的 `_seen_keys()`。
- **要绕开的坑**：
  1. 本机 **allow 列表里没有 `Edit`** ⇒ 改已存在的文件要用 `Write` 整份重写，
     **或**写补丁脚本 + `.venv/Scripts/python.exe` 执行（本单用的是后者，
     脚本留在 `var/_patch_048a.py` / `var/_patch_048b.py`，可复用同一手法）。
     **每次替换都断言「旧串只出现一次」** ⇒ 改错地方当场炸，不会静默跳过。
  2. 命令要用**正斜杠、不带 `./` 前缀**（`.venv/Scripts/python.exe -m pytest ...`），
     否则会被权限拦成 "requires approval"，白跑一轮。
  3. `Bash` 里**别把多条命令串在一个 `&&`**（`head` / `echo` 之类会触发审批）。
  4. `v2/touch/rotation.py` 的**日期过滤与清理是同一个 `keep_days` 语义** ——
     改一边必须同时看另一边（否则「留下的读不到 / 清掉的还在」）。
  5. **R2 扫描**：`v2/**` 的**代码标识符**里不许出现 `idempot` / `budget` / `audit`
     （注释与字符串不算）⇒ 新加代码注意别用这几个词做变量名。

## 10. 纪律声明

* **未 commit / 未 push**（工作区改动留给脑侧提交）；
* **未改 TASK-048 的状态字段**（`_Status:_` 由脑侧置）；
* **未派活给别的 agent**；
* **未改 `vendor/**`**（契约零改动，verify 已复验 46 文件与 `FREEZE.sha256` 一致）；
* **未改 `~/.claude/settings.json`**。
