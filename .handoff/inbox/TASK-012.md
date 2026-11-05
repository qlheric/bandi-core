# TASK-012（V2；T6a）· 治理状态机（总开关 / 墙钟 / 死人开关）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-05 11:40 脑验收：259 绿；我独立 13 条断言全过（fail-closed/三态/墙钟/重启/原子写/CLI）；见 `T6a-verdict.md`） |
| _Boundary:_ | 只许**新建**：`v2\governance\__init__.py`、`v2\governance\state.py`、`scripts\governance.py`、`tests\conformance\test_governance_state.py`、`.handoff\outbox\RESULT-012.md` |
| _Depends:_ | T5（223 测试绿） |
| 依据 | 交接件 §五 T6「治理：总开关/墙钟/死人开关」· §六 纪律「触线必须当场处置」 |

## 1. 目标（一句话）

一个**可注入时钟**的治理状态机：**总开关**（三态）、**墙钟上限**（按 run 累计）、**死人开关**（心跳 TTL 超时即停手）；状态原子落盘、重开进程可读、每次变更追加事件日志。

## 2. 要交付什么

### 2.1 `v2/governance/state.py`

```python
class Switch(str, Enum): ON = "on"; READ_ONLY = "read_only"; OFF = "off"

class Governor:
    def __init__(self, base_dir: Path, *, clock: Callable[[], float] = time.time,
                 heartbeat_ttl_s: float = 900.0, wallclock_limit_s: float = 3600.0)
    def switch(self) -> Switch
    def set_switch(self, value: Switch, *, reason: str = "") -> Switch   # 写事件
    def heartbeat(self) -> None                    # 记一次心跳
    def deadman_ok(self) -> bool                   # now - last_heartbeat <= ttl
    def can_start_run(self) -> bool                # switch==ON 且 deadman_ok()
    def tick_run(self, run_id: str, seconds: float) -> None   # 累计墙钟，超限抛 WallclockExceeded
    def run_wallclock(self, run_id: str) -> float
    def status(self) -> dict                       # 机器可读快照（含 switch/heartbeat/ttl/deadman_ok/wallclock）
```

规则：
- **三态语义**：`on` 可跑；`read_only` 只读（`can_start_run()==False`，但**不**改数据）；`off` 停手（`can_start_run()==False` 且 `set_switch` 仍可用）。
- **死人开关**：初始无心跳 ⇒ `deadman_ok()==False`（fail-closed：**没心跳就不许开跑**）；`heartbeat()` 后为 True；超过 `ttl`（用注入时钟算）⇒ 自动 False。
- **墙钟**：`tick_run` 累计；`used > limit` ⇒ 抛 `WallclockExceeded(run_id, used, limit)`；负数/NaN 入参 ⇒ `ValueError`。
- **落盘**：`base_dir/state.json` **原子写**（tmp + `os.replace`），内容含 `switch/heartbeat_at/wallclock/runs`；`base_dir/events.jsonl` 追加 `{ts, kind, payload}`（switch 变更、heartbeat、wallclock 超限各一条）。
- **重启可读**：新 `Governor` 实例读回同状态（switch、run 墙钟累计）。
- 线程安全：`threading.Lock`。
- **不联网、不跑外部进程**。

### 2.2 `scripts/governance.py`（薄 CLI）

```bash
python scripts/governance.py status            # 一行 JSON（stdout）
python scripts/governance.py switch on|off|read_only --reason "..."
python scripts/governance.py heartbeat
```
- 退出码：成功 0；参数错 1。
- 数据目录默认 `var/governance`（可用 `--dir` 覆盖，测试用临时目录）。

### 2.3 `tests/conformance/test_governance_state.py`（≥9 条，全部用假时钟）

1. 初始无心跳 ⇒ `deadman_ok()` False、`can_start_run()` False（fail-closed）。
2. `heartbeat()` 后 ⇒ True；假时钟前移超过 ttl ⇒ 自动 False。
3. `set_switch(OFF)` ⇒ `can_start_run()` False；`READ_ONLY` 同理；事件日志各追加一条。
4. 非法 switch 值 ⇒ `ValueError`。
5. 墙钟累计：`tick_run` 两次累加正确；超限抛 `WallclockExceeded` 且消息含 run_id/used/limit。
6. 负数/NaN 秒 ⇒ `ValueError`。
7. **重启可读**：写状态 → 新实例 → `switch`/`run_wallclock` 一致。
8. **原子写**：`state.json.tmp` 成功后不存在（或临时文件不残留）；JSON 可解析。
9. CLI：`status` 输出单行合法 JSON 且退出 0；`switch off` 后 `status` 反映 off。

## 3. 判据
1. `.\.venv\Scripts\python.exe -m pytest tests -q` 全绿（223 不许红）。
2. `python scripts/governance.py status` 真实输出 + exit 0。
3. drift exit 0；vendor 零改动。
4. ≥9 条用例逐条贴名与结果。
5. 回执 `.handoff/outbox/RESULT-012.md` 七节 + 真实输出。

## 4. 纪律
- 纯标准库；不新增依赖；**第一步就 Write 建 `v2/governance/state.py`**。
- 不改 vendor/M1/既有测试；不 commit/push/改 TASK 状态；遇到错误原样报停。
