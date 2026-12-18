# TASK-108　L3/DBA 回放入场包校验与导入器（脱敏 manifest + ground truth，本地合成测试）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-19 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-19 脑验收：L3 入场测试 162 passed；索引/域回归 463 passed） |
| **_Boundary:**（只许动） | `v2/fde/l3_replay.py`（新增）、`scripts/fde_l3_replay.py`（新增）、`tests/unit/test_fde_l3_replay.py`（新增）、`docs/fde-l3-replay-intake.md`（新增）、`.handoff/outbox/RESULT-108.md` |
| **_Capability:_**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、运行新脚本；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并申报）；不得 commit/push、不得联网、不得改 settings、不得调其它 agent、不得连任何数据库 |
| **_Depends:_**（依赖） | 当前 HEAD `6ddb33d`；TASK-090/092/096/108 依赖链；用户同意先做本地回放导入器+合成测试，真实数据未提供 |
| **_Commit:_**（对应提交） | 40c77c8 |

## 1. 目标

把“真实 L3 历史脱敏回放”的**入场包与校验/导入流程**先落地并用合成 desensitized 包测试，为后续用户提供真实脱敏数据时无缝运行：
- 定义回放包目录（文件优先，D-027/D-031）：`meta.json` + `tables.json` + `queries.jsonl` + `ground_truth.jsonl` + `manifest.json`；
- `manifest.json` 登记来源/时间窗/owner/脱敏方法/脱敏复核/DBA ground-truth 复核（reviewer/role/reviewed_at/decision=approved）/不包含原始客户数据声明/四个数据文件 sha256+bytes；
- 校验：文件存在且非符号链接、哈希/字节数匹配、meta source 必须 `desensitized_replay`、manifest 脱敏/DBA 复核/源信息齐全、ground truth 覆盖每个 query 且无多余/重复/非法动作；
- 复用 `index_review.load_review_input` 校验 tables/queries，复用 `index_advisor.evaluate_cases` 评估（把 ground_truth 合并进每 case）；输出 metrics/negative_controls 与复核状态；
- **绝不自称 L3 通过**：本单报告 `l3_acceptance` 恒为 `False`，`validated=true`/`dba_reviewed=true` 仅是入场包完整性/声明校验；需独立 DBA/人复核评估报告后才可能升级口径；不读取真实客户数据、不连 DB、不执行 SQL/DDL、不落盘拷贝（除 CLI 测试临时目录）。
+
## 1.5 基线（先跑并贴入回执）
+
+```powershell
+Set-Location 'G:\Agentwork_v2'
+git rev-parse --show-toplevel
+.venv/Scripts/python.exe -V
+git status --porcelain -uall
+```
+
+HEAD `6ddb33d`；未跟踪 review-receipts 不读不改不提交。
+
+## 2. 契约
+
+只新增 Boundary；纯标准库；不改 index_review/index_advisor/旧模块/API/Portal/前端/旧测试/旧数据；本单不添加真实客户数据或真实数据样例（只用项目现有合成 fixture/生成合成 ground truth）。
+
+### A. 回放包布局（目录）
+
+```
+<package_dir>/
+  meta.json            # {"format_version":1,"source":"desensitized_replay","engine":"postgresql"}
+  tables.json          # 与 index_review 相同
+  queries.jsonl        # 与 index_review 相同；query_id 唯一
+  ground_truth.jsonl   # 每行一 query 的独立 DBA 标注
+  manifest.json        # 来源/脱敏/DBA 复核/文件哈希
+```
+`ground_truth.jsonl` 每行：
+```
+{"query_id":"q-001","expected_action":"recommend","expected_recommendations":[{"table":"orders","columns":["customer_id","status"]}]}
+```
+`expected_action ∈ {"recommend","no_action","reject_readonly"}`；`expected_recommendations` list，每项 `{table: 非空str, columns: 非空 list[非空str]}`；`recommend` 时非空（可为空？固定：recommend 必须非空；no_action/reject_readonly 必须为空 list）；query_id 必须与 queries.jsonl 精确一一对应（无缺、无多、无重复）。
+
+`manifest.json`：
+```
+{
+  "format_version": 1,
+  "package_id": "l3-pkg-001",
+  "source_kind": "desensitized_replay",
+  "source_system": "客户/系统/数据集说明（非空str）",
+  "window": {"start":"2026-01-01T00:00:00+00:00","end":"2026-02-01T00:00:00+00:00"},
+  "owner": "数据 owner（非空str）",
+  "anonymization": {"method":"...","reviewed_by":"...","reviewed_at":"ISO"},
+  "dba_review": {"reviewer":"...","role":"...","reviewed_at":"ISO","decision":"approved"},
+  "contains_raw_customer_data": false,
+  "files": {
+    "meta.json": {"sha256":"<64hex>","bytes":<int>},
+    "tables.json": {...}, "queries.jsonl": {...}, "ground_truth.jsonl": {...}
+  }
+}
+```
+规则：format_version==1；source_kind 必须 `"desensitized_replay"`；source_system/owner/package_id 非空 str；window start/end 必须是可解析 ISO 日期时间且 end>start；anonymization.method/reviewed_by 非空、reviewed_at ISO；dba_review.reviewer/role 非空、reviewed_at ISO、decision 必须 `"approved"`；`contains_raw_customer_data is False`（必须显式 false）；files 必须恰好包含四个文件名（`meta.json`/`tables.json`/`queries.jsonl`/`ground_truth.jsonl`）且每个 sha256 是 64 hex、bytes 是非负 int；未知顶层 extra 可忽略（files 内 extra 文件键拒绝或忽略固定：要求四个必须、额外拒绝？选择 strict：只接受这 4 个 key）；任何坏/缺失/类型错 → `ReplayPackageError("invalid")`（带字段路径，不吐正文）。
+
+### B. 新模块 `v2/fde/l3_replay.py`
+
+1. `ReplayPackageError(Exception)`（code="invalid" 等，消息清晰）。
+2. `load_replay_package(package_dir) -> dict`：
+   - `package_dir` 必须存在目录；`manifest.json` 读取/结构校验（`validate_manifest` 可单独公开）；必须为常规文件（若 symlink/路径逃逸拒绝：四个数据文件 `is_file() and not is_symlink()`，parent 解析在 package_dir 内；不用 manifest 中的路径读取，只读固定文件名）；
+   - 实际字节 SHA256（lower hex）与 `len` 必须与 manifest.files 匹配，任何不一致 → `ReplayPackageError("integrity_error" or "invalid")`；缺失文件→错误；大小限制可设合理（如每个文件 ≤20MB? 文档/实现固定；测试可用小文件）；
+   - `meta.json` 读取（复用/对齐 `index_review.load_review_input`；`meta.source` 必须 `desensitized_replay`；engine 可为非空 str；用 `index_review.load_review_input(package_dir)` 得到 input dict 并校验 tables/queries）；若 meta.source 非 desensitized → 拒绝（不能拿 synthetic 包冒充 L3）；
+   - 读并校验 `ground_truth.jsonl`（格式/覆盖/推荐列/唯一 query_id）；构造 `cases`（每 query 合并 tables/plan/sql/statement_type 与 ground_truth，case_id=query_id，source="desensitized_replay"），用 `index_advisor.evaluate_cases(cases)` 计算 `metrics`/`negative_controls`（不直接使用其中 non_claims/ l3_acceptance 字段；只取 metrics/negative_controls）；
+   - 返回 `{"manifest": <manifest dict>, "input": <index_review input>, "ground_truth": {query_id: gt}, "cases": cases}`（或等价；JSON 可序列化；不写盘/不修改文件）；
+   - **不调用真实 DB/不执行 SQL/不执行输入中命令**；包内其他文件不读；不跟随 symlink；不打印内容。
+3. `evaluate_replay_package(package_dir) -> dict`：
+   ```
+   {"format_version":1, "package_id": manifest.package_id,
+    "validated": true, "source": "desensitized_replay",
+    "dba_reviewed": true, "dba_review": {"reviewer":..., "role":..., "reviewed_at":..., "decision":"approved"},
+    "contains_raw_customer_data": false,
+    "l3_acceptance": false,
+    "l3_acceptance_note": "入场包完整性与声明已校验；仍需独立 DBA/人复核评估报告后才可升级 L3 口径",
+    "metrics": {...}, "negative_controls": {...}, "case_count": int,
+    "manifest_sha256": "<64hex>", "files": {"meta.json": {"sha256","bytes"}, ...}} # 可给
+   ```
+   - 必须调用 load_replay_package 校验；DBA reviewed true 仅表示 manifest 声明通过 schema；l3_acceptance 恒 false（不得返回 true）。
+   - `validate_replay_package(package_dir) -> dict`（或 load 的摘要）：返回 `validated`, `package_id`, `dba_reviewed`, `contains_raw_customer_data`, `file_count`, `query_count`, `ground_truth_count`, `errors=[]`；坏包抛 `ReplayPackageError`（或返回 invalid? 固定抛错，CLI exit2）。
+4. `__all__` 导出 `ReplayPackageError`, `validate_manifest`, `load_replay_package`, `evaluate_replay_package`（+ validate helper if useful）；纯函数/只读。
+
+### C. 新 CLI `scripts/fde_l3_replay.py`
+
+5. argparse：`validate --package <dir> [--json]`、`evaluate --package <dir> [--json]`；
+   - 成功输出 JSON（`--json`）或安全短摘要；退出 0；坏包/缺文件/结构/哈希/ground truth 问题 → stderr 简短、exit 2、无 traceback；不写盘/不连 DB/不联网、不打印 raw manifest/ground truth 全文（只摘要计数/package_id/错误码）。
+   - `--help` 说明本单只入场校验，不代表 L3 通过。
+### D. 新测试 `tests/unit/test_fde_l3_replay.py`
+
+6. 在 tmp_path 构造**合成 desensitized 回放包**：复用现有合成 tables/queries（可复制/生成少量，勿读真实数据），生成对应 ground_truth（期望动作/推荐）并计算 manifest sha256/bytes；验证 load/evaluate 通过、metrics/negative_controls 与 index_advisor 预期一致、case_count 正确、l3_acceptance is False、dba_reviewed True、manifest hash 正确、只读（前后文件集合/字节不变）。
+   - 坏包必须拒：缺 manifest/四个文件之一、文件是 symlink（如平台支持）或哈希不符/字节数不符、meta source synthetic/missing、manifest source_kind 非 desensitized、contains_raw_customer_data true/缺失、window 非法倒置、DBA decision 非 approved/缺 reviewer/时间、脱敏方法缺失、ground_truth 缺 query/多出 query/重复/未知动作/recommend 空/no_action 非空/推荐列非法、queries 与 manifest 不一致、文件坏 JSON/坏表/重复 query、manifest 坏格式/未知 files extra。各类 `ReplayPackageError` 不崩；错误不含大段原文。
+   - CLI：validate/evaluate 合成包 exit0 JSON 可解析包含关键字段；坏包 exit2 无 traceback；`--help`；不写盘。
+   - 静态：模块/脚本无 DB/网络/子进程执行 SQL；不改 index_review/index_advisor；旧实验/闭环测试全绿。
+### E. 文档 `docs/fde-l3-replay-intake.md`
+
+7. 说明：D-027/D-031 file-first L3 入场包目录结构/manifest/ground_truth schema/哈希/DBA 复核；推荐数据存放位置：开发阶段仅放 **`G:\Agentwork_v2\var\fde-l3\<engagement-id>\<package-id>\`**（`var/` gitignore、绝不提交/不外发）；正式客户/生产数据放客户受控存储（只读脱敏导出、访问最小权限、密钥不入库）；本机脱敏包只是 intake candidate，不入 Git，真实运行前需 DBA/owner 授权；`l3_acceptance` 保持 false 的原因（manifest 是自声明，独立 DBA/人复核报告后才升级）；后续步骤（真实数据/哈希/复核、运行报告、隔离 EXPLAIN 反事实）；未连 DB/未执行 SQL。
+## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）
+
+| # | 判据 | 命令 | 期望 |
+|---|---|---|---|
+| 1 | 新 L3 入场测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_l3_replay.py -q -p no:cacheprovider` | 全绿 |
+| 2 | 索引/旧实验回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_index_experiment.py tests/unit/test_fde_index_review.py tests/unit/test_fde_events.py tests/unit/test_fde_discovery.py tests/unit/test_fde_models.py -q -p no:cacheprovider` | 全绿 |
+| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |
+
+## 4. 禁区
+
+- 不 commit/push；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
+- 不改 index_review/index_advisor/旧模块/API/Portal/前端/旧测试；不读取/写入真实客户数据；不连任何 DB、不执行 SQL/DDL/反事实；不把自声明 manifest 当 L3 通过（l3_acceptance 恒 false）；不落盘拷贝/不改输入；不泄露包正文/凭据到错误/日志；不写 raw token/OTP/key；不把真实数据放进 fixture/回执。
+## 5. 回滚
+
+删除新增模块/CLI/测试/文档/回执；无旧数据影响。
+## 6. 回执要求
+
+写 `.handoff/outbox/RESULT-108.md`：探针/基线、包结构/manifest/哈希/ground truth/评估规则、§3 真实完整输出、新测试与修复前会红理由、未做真实 L3/DBA/数据存放建议、下次第一件事。禁止写 raw token/OTP/key。
