# 来源：M1 run 语义契约（只读）

| 项 | 值 |
|---|---|
| 源仓 | `G:\Agentwork_mvp\m1-agent-run-control-plane` |
| 源目录 | `contract\` |
| 源仓 commit | `440c906`（2026-11-05；新增权威转移表 `status-transitions.json`，契约 17→18 文件） |
| 文件数 | 18（`README.md` / `CONFORMANCE.md` / `status-transitions.json` / `run_semantics.schema.json` + 14 个 fixture） |
| 拷贝时间 | 2026-11-04 首次 / 2026-11-05 随 `57965cb` 重新 vendor |
| 升级入口 | `scripts/pull_contract.ps1 -Which m1` |
| 指纹 | `vendor/FREEZE.sha256` |

## 版本沿革（只记有用的）

- `8c1d607` = TASK-000；`88cd530` = TASK-000b 修正（契约在此定稿）；`6bf11ea` = docs。
- **`57965cb`（2026-11-05）** = `contract/CONFORMANCE.md` 追加 §3.1「退出码纪律」：
  `mvnw exec:java` 会把 ≥1 退出码折叠成 1 ⇒ invalid fixture 的 `exit 2` 只能靠直连 JVM 形态
  （`python java/control-plane/contract_check.py …`）对拍。**协议/fixtures/期望路径/digest 均未改。** |

## ⚠️ sha 口径纠错（别照抄交接件的 `8c1d607`）

- `8c1d607` = **TASK-000** 的交付提交（2026-11-02 19:24）。
- `88cd530` = **TASK-000b** 的修正（`capability_tier` 归 `run.policy`、状态转移表移文档根），
  **契约是在这之后才定稿的**。
- `6bf11ea` = 之后的 docs 提交，`contract/` 未变。

⇒ 本 vendor 取的是 `6bf11ea` 工作树内容，与 `88cd530` 的 `contract/` 逐字节一致。
证据：`git -C <M1仓> diff --stat 8c1d607..HEAD -- contract` 显示 17 个文件有改动；
`TASK-000b` 状态为「已完成」（2026-11-02 脑验收，7 条判据亲跑通过）。

## 没 vendor 的东西

- `../tools/contract_check.py`（26843 B）：**M1 自己的校验器**，属 M1 工具链。
  V2 不复用它、也不搬它 —— V2 用 `tests/conformance/` 里的 jsonschema 校验（`jsonschema` 已在本机）。
