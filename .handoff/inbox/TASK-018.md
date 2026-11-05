# TASK-018（V2；T10b）· 契约对外提案稿 + README 重构

| 项 | 值 |
|---|---|
| 状态 | 已完成（**已发布**：公开仓 + review issue #1，CI 绿；待 ≥2 家外部回应） |
| _Boundary:_ | `README.md`、`docs/contract-proposal.md`、`.handoff/inbox/TASK-018.md`、`.handoff/outbox/RESULT-018.md` |
| 执行者 | **脑侧自执行**（文档/提案，非代码派单） |
| 依据 | 交接件 §五 T10「＋ M1 契约对外提案（合并：提案不能免，V2 同作者不算外部采纳）」；用户 10-03 令「README 每次更新必须重构」 |

## 1. 交付
1. `docs/contract-proposal.md`：M1 run 语义契约 v0.1 对外提案（问题/形状/conformance/参考实现/5 个具体问题/不主张什么/已知缺口/回应方式）。
2. `README.md` **重构**（不是叠加）：现状（T0–T10a + 测试数）、快速开始（起 M1 → verify 两级 → touchstone → 门禁）、目录与红线、**提案状态表**（0 家外部回应，目标 ≥2）。
3. 发布稿（供老大复制到 GitHub Discussions）：见交付回复全文（按"要他转手的东西必须全文进对话"规则）。

## 2. 判据
1. touchstone 真仓 0 命中（提案/README 不引入凭据样式）。
2. `verify.py --level policy` ⇒ 5/5（R1/R2/R6/回执/凭据）。
3. README 内所有相对链接目标存在（docs 三件 + scripts 六件）。
4. 提案稿头部含「等待外部回应」状态与回应方式；README 提案状态表与提案稿一致。
5. 契约零改动；V2 已推送。

## 3. 边界
- 提案稿里的"参考实现测试数"以当时实测为准（V2 364 / M1 182）；更新时同步。
- **外部回应不由 DSH 代劳**：发布与要回应属老大动作；收到回应后由 DSH 逐条记入 README 提案状态表。
