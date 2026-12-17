# TASK-098　Discovery Brief 版本化持久化 + 只读 CLI（check/save/show）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-17 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-17 脑验收：Discovery 存储+契约 188 passed；FDE 回归 314 passed；CLI help/真跑） |
| **_Boundary:**（只许动） | `v2/fde/discovery.py`、`scripts/fde_discovery.py`（新增）、`tests/unit/test_fde_discovery_store.py`（新增）、`docs/fde-discovery-contract.md`、`.handoff/outbox/RESULT-098.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、运行新脚本；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并申报）；不得 commit/push、不得联网、不得改 settings、不得调其它 agent、不得连仍何数据库 |
| **_Depends:_**（依赖） | TASK-097 已验收（`8aedd18`）；当前 HEAD `294cf79` |
| **_Commit:_**（对应提交） | 25caf71 |

## 1. 目标

让 TASK-097 的 Discovery 契约可实际使用且文件优先（D-031）：在 Engagement 目录下版本化保存 Brief（不覆盖旧版本），CLI 可校验/保存/读取并输出门禁报告；保持纯文件、无 DB/API/Portal/旧数据修改。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `294cf79`；未跟踪 review-receipts 不读不改不提交。

## 2. 契约

只改 Boundary；不改变 TASK-097 已验收的校验/门禁语义（只新增函数与必要 import）；不改 models/store/api/Portal/前端/事件账；标准库。

### A. `v2/fde/discovery.py` 增加文件持久化

1. 路径：`<data_dir>/fde/engagements/<engagement_id>/discovery/brief-<version>.json`（如 `brief-1.json`）；通过 `fde_store.engagement_dir` 校验 id/路径安全；`version` 为正整数（不接受 bool/路径字符）。
2. `save_brief(data_dir, brief, *, now=None) -> Path`（或等价）：
   - 先 `validate_brief(brief)`（KeyError/坏类型须转为 `DiscoveryError("invalid")`，不裸抛；注意当前 validate 可能抛 `DiscoveryError`；确保不因 `data["x"]` 抛裸 KeyError，请测试）；
   - `fde_store.load_engagement(Path(data_dir), engagement_id)` 校验存在/合法，缺失 → `DiscoveryError("not_found", ...)`，**不得创建目录/文件**；
   - 已有同版本文件：
       * 若现有内容与本次 (canonical JSON) 相同 → 幂等返回 existing path，不改 mtime（或可接受重写同内容？优先不写）；
       * 不同内容 → `DiscoveryError("version_conflict", ...)`，**不覆盖旧版本/不写临时文件残留**；
   - 新版本：`discovery/` 目录按需创建，原子写 temp+replace（同目录 `.tmp` 或唯一临时名，失败清理/不破坏旧文件）；JSON UTF-8 `ensure_ascii=False, indent=2`；写入后文件可被 `load_brief` 读回且 canonical 相等；
   - 不写其他文件/不管 `now` 可接受但不必写时间；不改 Engagement 旧文件；不写事件账。
3. `load_brief(data_dir, engagement_id, version) -> dict`：校验 engagement/version 安全；不存在或坏 JSON → `DiscoveryError("not_found"|"corrupt")`；读取后 `validate_brief`（形状完整性；缺需 gate 的 role 不在此报 invalid，仍返回并可由 gate 报告）；返回独立 dict（无外部共享状态）。
4. `list_brief_versions(data_dir, engagement_id) -> list[int]`：校验 engagement；目录不存在→[]；仅识别 `brief-<正整数>.json`；忽略无关文件（不读取/破坏）；按版本升序返回；坏文件名忽略。
5. `latest_brief(data_dir, engagement_id) -> tuple[int, dict] | None` 或返回 dict 含 version；无任何版本→None；有版本取最大可加载（若损坏应报 corrupt 而非静默跳过）；函数名/返回形状清晰，测试固定。
6. `__all__` 增导出；不改变既有 validate/gate 结果/原测试。

### B. 新 CLI `scripts/fde_discovery.py`

7.  argparse 子命令（所有均不联网/无 DB/不执行 SQL）：
   - `check --input <brief.json> [--claims <claims.json>] [--target poc|mvd|shadow|production] [--json]`
       * 读取 JSON brief（坏文件/坏 JSON/缺少/类型清晰错误 stderr 简短、exit 2 无 traceback）；`validate_brief` + `evaluate_brief_gate`；
       * 若提供 `--claims`（JSON 数组）必须同时给 `--target`（反之亦然）；调 `evaluate_evidence_gate` 把结果放 `evidence_gate`；否则可 `evidence_gate: null` 或省略（固定一种，回执说明）；
       * `--json` 输出可解析 JSON 含 `gate`（ready_for_ard/blocked_reasons/...）与可选 `evidence_gate`；非 json 输出简短中文摘要（ready/blockers）；退出码：`ready_for_ard` True 且（若给了 evidence_gate）gate_satisfied True → exit 0；校验通过但 gate 未通过 → exit 1；文件/JSON/结构非法 → exit 2；**不写任何文件**（只读）。
   - `save --data-dir <dir> --input <brief.json> [--json]`
       * 读取 brief；若 brief.engagement_id 与顶层的 --engagement 可选？简化：`--engagement <eid>` 必须与 brief.engagement_id 一致（不一致 exit 2，不写），调用 `save_brief`；保存成功输出路径与 gate（或 JSON `{path, engagement_id, version, gate}`）；版本冲突 exit 2（或 1？固定：业务冲突 exit 1，坏输入 exit 2；写清）；不打印全文敏感内容。
   - `show --data-dir <dir> --engagement <eid> [--version <int>] [--json]`
       * 无 --version 用 `latest_brief`；无版本 → stderr 简短、exit 1；读到返回 brief + gate（`--json` 或中文摘要）；坏/不存在 exit 2（无版本可 exit 1）；只读。
   - `--help`；`main(argv)` 可被测试直接调用；错误不 traceback；所有输出 path/摘要不含整段敏感输入。

### C. 测试 `tests/unit/test_fde_discovery_store.py`

8. 覆盖（复用/类似 TASK-097 合法 brief helper，seed Engagement e1）：
   - `save_brief` 新建 `brief-1.json` 可 load 回、canonical 相等；写 second version 保留 first（文件集合/内容）；`list_brief_versions` 升序、忽略无关文件；`latest_brief` 最大版本/空 None；
   - 幂等保存相同内容返回原路径/文件字节不变（mtime 可测或至少字节/内容）；不同内容同版本 → `version_conflict` 且旧文件字节不变、无 `.tmp` 残留；坏 brief → `invalid` 不落盘；未知/路径穿越 engagement → `not_found`/invalid，不建目录；损坏已有 JSON → `corrupt` 不崩；非法 version（0/bool/字符串/路径）拒绝；
   - 只读 load/list/latest 不修改目录文件集合/字节；save 不改 Engagement/其他文件；新目录结构只在 save 时创建；
   - CLI：用 `main([...])`/subprocess：check 合法 ready exit0 JSON；blocked brief exit1；坏文件/坏 JSON/缺 claims target 配对 exit2 无 traceback；`--claims` 合成 poc 与 real mvd 通过/不通过 exit 码；save 成功写文件、冲突 exit1（或卡定口径）、未知 engagement exit2；show latest/version、无版本 exit1、坏文件 exit2；所有 CLI 读命令不写盘；
   - 旧 `test_fde_discovery.py` 120 条 & 相关回归全绿。

### D. 文档更新 `docs/fde-discovery-contract.md`

9. 增加“版本化存储与 CLI”一节：路径/版本不可变/幂等与冲突、CLI check/save/show 示例与 exit code 口径、文件优先且未接 API/事件账；保留原安全/限制说明。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | Discovery 存储/CLI 测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_discovery_store.py tests/unit/test_fde_discovery.py -q -p no:cacheprovider` | 全绿 |
| 2 | FDE 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py tests/unit/test_fde_models.py tests/unit/test_fde_events.py tests/unit/test_fde_index_review.py -q -p no:cacheprovider` | 全绿 |
| 3 | CLI 真跑（合成合法 brief） | 由手构建临时合法 brief 后跑 `check --input ... --json`（临时文件可放仓外并自删；回执贴命令与输出） | exit 0/JSON ready_for_ard true；坏 brief exit2 |
| 4 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改旧 models/store/api/Portal/前端/事件账；不覆盖旧 Brief 版本；不写事件账/审批/发布；不把合成 brief 标为真实客户/减少 TASK-097 门禁；不写 raw token/OTP/key。

## 5. 回滚

回退 Boundary 到 `294cf79` 并删回执；已有新文件路径未接业务，不会影响旧数据。

## 6. 回执要求

写 `.handoff/outbox/RESULT-098.md`：探针/基线、diff（存储路径/版本冲突/CLI 行为）、§3 真实完整输出、新测试与修复前会红理由、遗留（API/事件账接入未做）、下次第一件事。禁止写 raw token/OTP/key。
