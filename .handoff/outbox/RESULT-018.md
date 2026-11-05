# RESULT-018　对应：TASK-018（T10b · 契约对外提案 + README 重构）

## 1. 交付物
- `docs/contract-proposal.md`（新建，提案稿 v0.1）
- `README.md`（重构：去 T0 过时描述、合并重复、按读者视角重排）
- 发布稿：见本轮交付回复（GitHub Discussion 中文全文 + 英文摘要 + 发布 checklist）

## 2. 机器可核（真实输出）
- `python scripts/touchstone.py` ⇒ 0 命中 / exit 0
- `python scripts/verify.py --level policy` ⇒ 5/5 通过 / exit 0
- README 相对链接逐一存在（docs 三件、scripts 六件）

## 3. 口径
- 提案稿 §7 保留**诚实清单**（README grep 依据、OTel/JCS/Spring 支持矩阵未核、fixtures 样例表与权威表不一致等）。
- README「提案状态」表：**外部技术回应 = 0 家（等待中，目标 ≥2）**；明确写「V2 同作者不算外部采纳」。
- 收到外部回应后：逐条列名 + 写清采纳/不采纳理由，更新 README 状态表与提案稿头部。

## 4. 待老大动作
1. 把发布稿贴到 GitHub Discussions（或 Issue），并在一处技术社区同步；
2. 把外部回应贴回对话，DSH 负责逐条核对、落 README、订正提案稿。

## 5. 下次接着做什么
- 备用机装配（按 `docs/备用机装配步骤.md` 走一遍，判据 `verify.py --level all` 绿 + 事件 <30s）；
- 外部回应归档与订正；之后进入长期维护（门禁 + verify 每次交付跑一遍）。
