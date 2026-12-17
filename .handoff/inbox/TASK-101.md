# TASK-101　能力矩阵与交接演练的版本化存储 + CLI

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-17 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-17 脑验收：新存储/CLI+旧契约 274 passed；FDE 回归 232 passed） |
| **_Boundary:**（只许动） | `v2/fde/capability_matrix.py`、`v2/fde/handover_drill.py`、`scripts/fde_gates.py`（新增）、`tests/unit/test_fde_gate_store.py`（新增）、`docs/fde-capability-handover-contract.md`、`.handoff/outbox/RESULT-101.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、运行新脚本；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并申报）；不得 commit/push、不得联网、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | 当前 HEAD `f27297b`；TASK-100 纯契约已验收；用户“按你推荐继续” |
| **_Commit:_**（对应提交） | b729fee |

## 1. 目标

让 TASK-100 的能力矩阵/交接演练契约可持久化并可由 CLI 生成数据，为下一步 FDE API/工作台接入做好准备，延续 TASK-098 Discovery 的文件优先模式：版本不可变、同内容幂等、冲突拒绝、原子写、未知 Engagement 不建目录。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `f27297b`；未跟踪 review-receipts 不读不改不提交。

## 2. 契约

只改 Boundary；不改旧 validate/gate 语义或旧字段；标准库；不改 API/UI/store/events/旧测试。

### A. `v2/fde/capability_matrix.py` 增加版本化存储

1. 路径 `<data_dir>/fde/engagements/<engagement_id>/capability/matrix-<version>.json`；使用 `fde_store.engagement_dir` 保证 id/路径安全；version 正整数（bool/字符串拒绝）。
2. `save_capability_matrix(data_dir, matrix) -> Path`：
   - `validate_matrix` 先执行（坏输入沿用 `CapabilityError("invalid")`；不要把 KeyError/TypeError 裸抛）；
   - `fde_store.load_engagement` 校验存在，缺失/非法 → `CapabilityError("not_found", ...)`，**不建目录/文件**；
   - 已存在同 version：canonical JSON（sort_keys/ensure_ascii=False/separators）相同→幂等返回原路径且不重写（字节/mtime 不变）；不同→`CapabilityError("version_conflict", ...)` 不覆盖旧文件、无 `.tmp` 残留；
   - 不存在：创建 `capability/`，原子写同目录临时名 + replace；UTF-8 JSON（indent=2, ensure_ascii=False）；失败清理临时；
   - 不写其他文件/不写事件账。
3. `load_capability_matrix(data_dir, engagement_id, version) -> dict`：校验 engagement/version 安全；文件缺失/坏 JSON/形状非法→`CapabilityError("not_found"|"corrupt")`（明确区分）；成功返回 dict（重新 `validate_matrix`）；只读不改文件/不创建锁。
4. `list_capability_versions(data_dir, engagement_id) -> list[int]`：校验 engagement；目录不存在→[]；仅识别 `matrix-<正整数>.json`；忽略无关文件；升序；坏文件不必读取（或按约定）。`latest_capability_matrix(data_dir, engagement_id) -> tuple[int, dict] | None`（或等价固定 shape）：无版本→None；最大版本损坏应报 corrupt 不静默跳过；只读。
5. `CapabilityError` 可带 `code`（既有 `invalid`，新增 `not_found/corrupt/version_conflict/io_error`），`__all__` 增导出。
### B. `v2/fde/handover_drill.py` 增加版本化存储

6. 路径 `<data_dir>/fde/engagements/<engagement_id>/handover/drill-<version>.json`；规则同 A（validate/gate 语义不变，坏输入 `HandoverError("invalid")`；未知 engagement not_found 不建目录；同内容幂等、不同冲突不覆盖、原子写、坏文件 corrupt、list/latest 只读/排序/忽略无关）：
   - `save_handover_drill(data_dir, drill) -> Path`
   - `load_handover_drill(data_dir, engagement_id, version) -> dict`
   - `list_handover_versions(data_dir, engagement_id) -> list[int]`
   - `latest_handover_drill(data_dir, engagement_id) -> tuple[int, dict] | None`
   - `HandoverError` 支持对应 code；`__all__` 增导出。
7. 存储函数不调用 `evaluate_*` 改变保存语义（未通过门禁的矩阵/演练是否允许保存？**允许保存以保留草稿/阻塞状态**；save 只做 validate；gate 结果由 CLI/API 派生；写清文档与测试）。

### C. 新 CLI `scripts/fde_gates.py`

8. argparse 子命令：
   - `capability check --input <matrix.json> [--json]`：validate + evaluate；`--json` 输出 `{"gate": ...}` 或直接 gate 结构（固定一种，文档说明）；ready true exit 0，ready false exit 1，坏输入 exit 2（stderr 简短无 traceback，只读不写盘）。
   - `capability save --data-dir <dir> --engagement <eid> --input <matrix.json> [--json]`：读取并校验 input；`matrix.engagement_id` 必须等于 --engagement（不一致 exit2 不写）；调用 save；成功输出 path/version/gate（JSON 或中文摘要）；版本冲突 exit1；坏输入/未知 engagement exit2；不覆盖旧版本。
   - `capability show --data-dir <dir> --engagement <eid> [--version N] [--json]`：最新/指定版本读取并输出 matrix+gate（或摘要）；无版本 exit1；坏/不存在 exit2；只读。
   - `handover check/save/show` 同构（gate 为 `ready_for_handover`/`blocked_reasons`；save 校验 `drill.engagement_id` 匹配 `--engagement`、允许保存未通过门禁的草稿）。
   - `--help`；主函数 `main(argv)` 可测试；全 CLI 不联网/不连 DB/不执行真实备份恢复。
9. 输出不得打印整段敏感输入（gate 摘要/路径/版本即可）。

### D. 新测试 `tests/unit/test_fde_gate_store.py`

10. 覆盖（seed Engagement e1，使用合法 matrix/drill helper）：
    - capability：save 新版本写 `capability/matrix-1.json`、load 回 canonical 相等；版本 1/2 并存/list 升序/latest 最大；同内容幂等不重写（字节/mtime 不变）、不同内容冲突不覆盖且无 tmp 残留；坏 matrix/坏类型 → invalid 不落盘；未知/穿越 engagement → not_found 不建目录；坏已有 JSON → corrupt；version 0/bool/字符串/路径非法拒；只读 load/list/latest 不改目录/字节；无关文件忽略；未通过 gate 的 matrix 可保存（save 只 validate），CLI check ready false exit1。
    - handover：同套存储/版本/幂等/冲突/损坏/未知 eid/只读/未通过门禁可保存；drill 有效仅部分动作也可保存；load/latest 正常；坏类型 invalid。
    - CLI：main 调用或 subprocess 对 check/save/show 的 capability/handover 全部入口：ready true exit0、blocked exit1、坏输入 exit2 无 traceback；save 成功写文件；eid 不匹配 exit2 不写；冲突 exit1；show 无版本 exit1/坏 exit2；`--help`；静态无 DB/网络/实际备份命令。
    - 旧 `test_fde_capability_handover.py` 134 + `test_fde_discovery.py` 等回归。
### E. 文档更新 `docs/fde-capability-handover-contract.md`

11. 增加版本化存储/CLI 一节：路径、版本不可变/幂等/冲突、未过门禁可保存、check/save/show 示例/退出码、纯文件未接 API/事件账/真实备份；保留原限制。
## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新存储/CLI 测试 + 旧能力/交接测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_gate_store.py tests/unit/test_fde_capability_handover.py -q -p no:cacheprovider` | 全绿 |
| 2 | FDE 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_discovery.py tests/unit/test_fde_discovery_store.py tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py tests/unit/test_fde_models.py -q -p no:cacheprovider` | 全绿 |
| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改旧校验/门禁语义/旧测试/models/store/api/events/Portal/前端；不覆盖旧版本；不把未通过门禁当通过；不实际备份/恢复/不接触密钥；不写敏感正文；不写 raw token/OTP/key。
## 5. 回滚

回退 Boundary 到 `f27297b` 并删除新测试/CLI/回执；无旧数据影响。
## 6. 回执要求

写 `.handoff/outbox/RESULT-101.md`：探针/基线、diff（路径/版本/CLI 退出码）、§3 真实完整输出、新测试与修复前会红理由、遗留（API/UI 未接）、下次第一件事。禁止写 raw token/OTP/key。
