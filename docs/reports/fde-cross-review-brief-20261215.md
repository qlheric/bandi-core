# FDE 全量设计评审 + Client Portal 代码评审 brief（2026-12-15）

评审性质：独立只读评审。**不得修改任何文件、不得 commit/push、不得执行外部写操作**；可读取、grep、运行只读检查（pytest 只读用于验证，若产生缓存视为工具副产品，不在报告中声称改了代码）。

## 1. 背景与评审对象

仓库：`G:\Agentwork_v2`（master，基线 `8977ac4`；Portal 实现范围 `e5ea6d0..8977ac4`）。

本仓是 FDE（Forward Deployed Engineer，现场交付工程师）工程 v0.1：
- Client Portal（客户评审门户）刚完成主体实现，剩余已知项：SMTP/OTP 发信、comments、client-visible 演示证据、真实点击 E2E。
- 此前已完成 FDE Workspace 只读四页（`fde-ui/`）与五对象内核（`v2/fde/`）。
- 模型政策：Bandi 无头 Codex 用 `gpt-6.1-sol`；桌面端 6.3 人工用；Claude Code 实现用 `cc 10`（词元 Opus 5.5）。

评审对象分两轨，**两份输出分开写**：

### 轨道 A — FDE 全量设计评审（战略/架构/产品）
必读：
- `docs/decisions/2026-12-11-fde-product-decisions.md`（D-001～D-049）
- `docs/decisions/2026-12-15-client-portal-decisions.md`（D-050～D-066）
- `docs/reports/fde-decision-review-synthesis-20261211.md`
- `docs/reports/fde-decision-review-brief-20261211.md`
- `AGENTS.md`（大脑/手交接纪律）
- 关键实现：`v2/fde/`、`fde-ui/`、`v2/portal/`、`fde-portal/`、FDE/agent 相关 `v2/console/` 路由
- 测试与回执：`tests/unit/test_fde_*.py`、`tests/unit/test_portal_*.py`、`.handoff/outbox/RESULT-062..068.md`

回答：
1. D-001～D-066 有无相互矛盾、未定义术语、职责/角色冲突？
2. v0.1 范围是否仍可交付？16 条 Portal 决策是否把 v0.1 推回过重？建议砍/延期哪 3 件事？
3. 五对象、数据分级、FDE Workspace 四页、Client Portal 权限/可见性/批准语义是否一致？有无假闭环？
4. 模型与 agent 政策是否自洽？评审/实现职责分离是否真实？哪些结论仍缺实测？
5. 给出按严重度排序的 Top findings（每条：证据文件/行、影响、建议），并明确哪些只是已接受的延期项（不要当 bug）。

### 轨道 B — 本次 Client Portal 代码/安全评审
重点阅读：`v2/portal/*`、`fde-portal/src/*`、`tests/unit/test_portal_*.py`、`v2/console/server.py` 的 Portal 接线、`v2/fde/models.py` 的 visibility；可对照 D-050～D-066。

重点检查（不是只列清单，要验证实现）：
- 邀请 token 一次性、哈希、24h、撤销；会话 8h/30m；Cookie HttpOnly/SameSite/Path、Secure 配置；CSRF 头；跨 Engagement 访问、跨 Session 访问、路径遍历/静态文件越界。
- OTP 挑战：10 分钟、单次、5 次失败、指纹/邮箱绑定、Go-Live 缺 SMTP fail-closed；是否可能绕过或重放。
- 批准：封存快照 SHA-256、内容修改 OUTDATED、AC 单人、Go-Live business→risk 串行、不同邮箱、自批/代批、拒绝终止、版本绑定；并发/幂等。
- CR：客户提交、FDE 评估、标准/普通/高风险/紧急、自批、顺序、邮箱不同、状态机。
- 上传：白名单、25MB、宏/zip bomb、随机名、webroot 外、扫描器缺失 fail-closed、未 clean 不可读、路径/文件名注入、审计不含 bytes。
- 审计：append-only、字段完整、不写 raw token/OTP、失败路径记录。
- 前端：API 字段是否匹配、错误处理、token 不进 localStorage/console、四页信息架构、XSS/危险 HTML、Go-Live 禁用提示、CSRF 持久化已知问题。
- 测试是否真能抓错（阴性对照/假通过）；是否有遗漏的关键负例。

输出：按严重级别（P0/P1/P2/P3）列 findings，每条含 `file:line`、证据/复现、影响、修复建议；独立列出“已确认无问题”的关键控制点（不要泛泛说 good）；无法确认的写“未验证”，不要猜。

## 2. 评审报告格式（两者相同）

```
# FDE Cross Review — <Codex|Antigravity>
评审日期：2026-12-15
范围/基线：
## A. 全量设计评审
### 结论（≤120 字）
### 发现（按严重度）
...
### 建议 v0.1 保留 / 延期
...
## B. Portal 代码安全评审
### 结论
### Findings（P0..P3）
...
### 已核实无问题的控制
...
### 未验证/局限
...
```
每条发现必须带证据，不要照抄 brief；不要返回代码修改。最终答案控制在可读范围，重点高信号。
