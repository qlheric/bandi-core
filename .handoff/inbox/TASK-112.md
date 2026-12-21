# TASK-112　v0.1.0 开发第一版封版：README/runbook/release notes/known limitations

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-21 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-21 脑验收：文档边界/旧口径检查通过；全仓亲跑 3750 passed, 4 skipped, 0 failed） |
| **_Boundary:**（只许动） | `README.md`、`docs/fde-portal-runbook.md`、`docs/fde-mail-adapter.md`、`docs/fde-aliyun-directmail-setup.md`、`docs/fde-l3-replay-intake.md`、`docs/fde-simulated-postgres-replay.md`、`docs/release-v0.1.0.md`（新增）、`.handoff/outbox/RESULT-112.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件；允许 `.venv/Scripts/python.exe` 查证测试/脚本帮助、`git diff`/`git status` 只读；不得 commit/push/tag、不得联网、不得改 settings、不得调其它 agent、不得改业务代码/测试/配置/数据 |
| **_Depends:_**（依赖） | 当前 HEAD `cc936e3`；用户同意按建议封版（开发第一版/v0.1.0 候选，非生产正式版）；TASK-069～111 已验收 |
| **_Commit:_**（对应提交） | 5bdd3f2 |

## 1. 目标

把仓库文档与当前真实状态对齐，给 **v0.1.0 开发第一版** 一个诚实、可读的封版说明（**不是生产/客户正式上线版，也不是真实 L3**）：
- README 的“现在到哪了”已过时（2026-11-17、1431 passed）；按读者视角重构/更新到当前状态，别只叠加；
- `fde-portal-runbook.md` 仍写“SMTP/扫描器未配置/保持关闭”已过时；更新本机已完成配置（不写任何密码/密钥值）与启动 helper 说明；
- `fde-mail-adapter.md` 仍写“未做真实 SMTP smoke”已过时；更新 2026-12-21 阿里云 DirectMail 真实外发已验收（不写凭据）；
- `fde-l3-replay-intake.md` 仍只提模拟器之前状态；补指向 `scripts/fde_sim_pg.py` 模拟 PostgreSQL 基准（source=synthetic、非 L3）；
- 新增 `docs/release-v0.1.0.md`：版本定位、包含能力、验证证据、**known limitations**（真实 L3/DBA 未做、Template Catalog 只到契约未接 API/UI/CLI/持久化、事件账未接 Portal 写入且客户 Portal 生命周期仍 legacy_stage_mapping、旧数据未迁移、SSE 在内部读认证下退化轮询、FDE 重型管理台未做、可选真实部署前需重设/轮换本地生成的 SMTP 密码并确认 ClamAV 更新等）；明确“开发第一版/内部验收，不是生产正式版”；不要写成营销文。
- `fde-aliyun-directmail-setup.md`/`fde-simulated-postgres-replay.md` 如仅少量过时，在同一原则下小修（不扩大）；不改既有安全/未做口径。
- **不要声称本轮做了新功能或真实 L3**；只把已有事实写准。**不打印/写入任何 SMTP 密码、OTP、token、真实个人数据**；不读 `var/secrets` 内容（文档只需路径说明）。不要修改 `.handoff/outbox` 旧报告（只新建 RESULT-112）。
## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --short HEAD
git status --porcelain -uall
.venv/Scripts/python.exe -m pytest tests --collect-only -q -p no:cacheprovider | Select-Object -Last 2
```

HEAD `cc936e3`；近况：TASK-111 已提交/推送（cc936e3），当前收集 **3754 tests**；未跟踪 review-receipts 不读不改不提交。**先检查上述文档当前过时段落再改，不照抄记忆。**

## 2. 文档要求（短、准确、可操作）

- README：
  * 更新“现在到哪了”到当前：引擎/飞书/console/FDE/Portal/门禁/索引顾问/真实 SMTP/ClamAV/模拟 PostgreSQL 等（简短表格或列表，勿长文）；
  * 增加 v0.1.0 开发第一版标识/链接 `docs/release-v0.1.0.md`；写清“开发第一版，非生产/真实 L3”；保留原有核心定位、快速开始、红线、命名说明、凭据纪律；按读者视角去重，不堆历史。
  * 不承诺未验证事实；不删除安全/红线/凭据提醒。
- FDE Portal Runbook：
  * 移除/更新过时“SMTP/扫描器未配置/保持关闭”的说法；写“未配置时 fail-closed 仍然成立；本机已由 TASK-109/110 接入真实 SMTP/ClamAV，配置在本地 gitignored secret/env，不入库”；列出 `var\secrets\start_console_with_aliyun.ps1` helper（仅本机存在，不提交）；不要把密钥内容写入文档；
  * 保留/强化 fault 排查、数据目录、备份、访问控制、CR/OTP 流程等已有有用内容；不要削弱安全边界；
  * 更新核心索引顾问小节：真实 L3/DBA 仍未做；开发阶段用 `var/fde-sim/...` synthetic 基准（TASK-111），非生产。
- `fde-mail-adapter.md`：把“尚未真实 smoke”改为历史/完成记录（2026-12-21：阿里云 DirectMail `mail.qinlihang.com` 验证、`no-reply@mail.qinlihang.com` 发信地址、真实外发已收到；凭据只在本地密钥文件）；保留配置/错误/默认关闭语义。
- `fde-l3-replay-intake.md`：在适用位置补“开发阶段模拟业务库见 `scripts/fde_sim_pg.py`/`docs/fde-simulated-postgres-replay.md`，source=synthetic 非真实 L3；l3_replay 仅等待将来真实脱敏包/DBA”；不要改契约代码/规则。
- `release-v0.1.0.md`：
  * 标题“班底 v0.1.0 — 开发第一版（2026-12-21）”；
  * 一句定位：**开发阶段/内部验收第一版；合成数据与本地模拟库；不是生产正式版/真实 L3/客户上线验收**；
  * 已完成能力摘要（T0–T10/FDE 交付门禁/事件账/索引顾问+回放+模拟 PostgreSQL/Portal 安全与真实 SMTP+ClamAV/前端与 E2E）；
  * 验收证据：最近全仓（脑侧最终运行见后续 tag/commit；可写“见 v0.1.0 tag 最终验证记录”+ 不要乱编最终数）；TASK-111 新测 78、旧回归 408；TASK-109/110 定向结果在 STAGE7；不夸大；
  * known limitations 精确列出（至少上文六项）；写“下一步 v0.1.x：真实数据/DBA 前不宣称 L3；Template Catalog 持久化/CLI；事件账接 Portal 写入/快照；真实部署前安全配置复核（SMTP 密码轮换、ClamAV 更新与 EICAR/扫描器决策）”。
  * 不写 token/OTP/密码/个人邮箱/电话/身份证等。
- 校验：`git diff --check`；`git diff --stat`；用 grep 确认 README/runbook 中旧句子已无仅余必要解释；全仓测试不必在本单运行（脑侧会跑最终全仓），但运行 `pytest tests --collect-only -q`/相关文档测试若存在；回执附真实输出。

## 3. 验收判据

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 收集/边界 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary + 既有 receipts；无代码/测试改动 |
| 2 | 文档无旧口径 | `Set-Location 'G:\Agentwork_v2'; Select-String -Path README.md,docs\fde-portal-runbook.md,docs\fde-mail-adapter.md,docs\release-v0.1.0.md -Pattern '1431 passed|未配置.*保持关闭|未做真实外部 SMTP smoke'` | 无过时断言（说明性历史除外，回执写明） |
| 3 | 卫生 | `Set-Location 'G:\Agentwork_v2'; git diff --check` | 无输出；`git diff --stat` 只显示 Boundary |
| 4 | 文档可读 | 人工核对 README、release-v0.1.0、runbook 中英/路径/链接正确；不引用不存在的文件 | 准确、简短、可执行 |

## 4. 禁区

- 不 commit/push/tag（大脑做）；不改任何业务代码、测试、fixtures、配置、脚本、数据、旧 `.handoff` 报告；不读/改/提交 review-receipts 或 `var/secrets`；不联网；不改 settings；不调其它 agent；不写真实凭据/OTP/密码/个人数据；不把开发第一版写成生产/真实 L3 已验收。
## 5. 回滚

回滚 Boundary 文档到 `cc936e3` 并删新增文档/回执即可。
## 6. 回执要求

写 `.handoff/outbox/RESULT-112.md`：改了哪些文档/为什么、旧口径核对结果、`git diff --check`/status 输出、仍未实现项、下次第一件事。禁止写 raw token/OTP/key/真实凭据。
