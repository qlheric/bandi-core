# 班底（bandi-core）`v4.3.0` 内核毕业封版宣言与 Phase A 真实战场交接卡

> **用途**：将本文件作为**下一条干净新会话（Phase A：真实业务仓试炼与减法迭代）**的首条上下文输入，确保新会话零历史包袱、严守内核封版红线，直接开打真实业务仓库试炼。

---

## 1. `v4.3.0` 内核封版基线总账

- **仓库与分支**：`G:\Agentwork_v2`（远端 `origin = https://github.com/qlheric/bandi-core.git`，Tag **`v4.3.0`**）；伴随客户端 `G:\fde-workbench`（纯本地仓，**0 远端，严禁推送**）。
- **核心能力封版完备度**：
  - **跨平台三端一致**：macOS Apple Silicon / Linux（含 SELinux）/ Windows 原生支持、锁版本一键安装脚本（`scripts/install.sh` / `scripts/install.ps1`）、非可编辑 wheel 独立 CLI（`bandi up/doctor/discover/verify/apply-pack`）、GitHub Actions 双端真机 CI（`ubuntu-latest` + `macos-latest`）；
  - **完整 FDE 交付闭环**：Day-1 四通道只读摸底 → Rust `bandi-edge v3.1.0` 代码图谱与离线验签（`0` crate / `#![forbid(unsafe_code)]` / `< 650 KiB`）→ 跨文件 1-Hop AST 聚焦 + 6 语言断网只读 Docker TDRL（反作弊测试禁改锁）→ 不可变父子谱系 HITL 人工接管 & 本地强模型升级（铁血四眼防自改自批）→ 9 类确定性断言 + 4 源黄金回归 + 5 维盲态 Shadow-Diff → 离线补丁包 + `bandi apply-pack --git-branch --worktree`（全隔离 Git 环境防 RCE + 自动不误伤回滚）→ 双视角工作台 + 甲方门户双签与离线 ALCOA+ 合规包；
  - **架构与红线基线**：`vendor/**` 冻结契约 `48/48` 一致；R1–R6 零违规；53/53 持久化域 100% 零共享盘 HA（`0` 新 PG 表）；7 个核心文件行数预算全部达标（`patch_sandbox.py < 650`、`ac_worker.py < 700`、`worker_runtime.py < 1350`、`fde_routes.py < 920`、`portal/http_api.py < 950`、`AcWorkerPanel.tsx < 550`、`fde-portal/App.tsx < 600`）；双前端 `fde-ui <= 115 KiB`、`fde-portal <= 85 KiB` gzip、`0` `localStorage`。
- **三跨族全项目独立红队终审清零**：
  - **Codex (`gpt-6.3-astra`)**：10/10 核实修复并锁入回归测试；
  - **Claude Code**：10/10 核实修复并锁入回归测试；
  - **DeepSeek Harness (`DeepSeek-V4-Pro`)**：3/3 核实修复并锁入回归测试；
  - **合计**：23 项（22 项去重）+ 1 项真机 Docker `unittest` 目录发现缺陷 **100% 闭环**；真机 RTX 5070 (`qwen3:8b`) + Docker (`python:3.14-slim`) 跨文件双 Bug 复仇战 **6/6 全绿**。
- **对外商业文档已齐备**：
  - 企业技术标书模板：[`docs/bandi-fde-project-bid-v43.md`](bandi-fde-project-bid-v43.md)
  - 非技术老板/业务总监白话讲解手册：[`docs/bandi-fde-executive-briefing-v43.md`](bandi-fde-executive-briefing-v43.md)

---

## 2. 内核封版纪律（Phase A 期间强制生效）

1. **停止内生“造新引擎”**：Phase A 期间**严禁**出于假设继续往 `bandi-core` 叠加新大模块、新数据库表或新前端重页面；
2. **只做“实战痛点修复 + 减法瘦身”**：唯一允许改动 `bandi-core` 的理由是真实业务仓试炼中暴露的**真实 Bug、真摩擦、假报错或冗余界面/冗余代码删除**（发布为 `v4.3.x` 补丁版）；
3. **生产仓零污染铁律**：拿本机真实业务仓（如 `stock-tool` 或任意客户仓）做试炼时，**必须先在独立临时目录 `git clone --no-hardlinks` 或只读副本上操作**，**绝对禁止**直接写入生产仓库工作区，**绝对禁止**向生产虚拟环境（如 `G:\workagent1\stock-tool\backend\.venv`）安装包或修改生产数据库。

---

## 3. Phase A 真实业务仓试炼 5 步计分卡（新会话直接照此执行）

在一条全新干净对话中，选定 1 个真实业务代码仓的**隔离副本**，按顺序实跑并记录每一环节的真实耗时、摩擦点与减法清单：

| 步骤 | 实操命令 / 动作 | 必须采集的真实战果 |
|---|---|---|
| **Step 1 · Day-1 现场摸底** | `bandi discover --engagement <eid> --workspace <隔离副本> --apply` | 耗时、扫描文件数、Rust 符号数、SOP 冲突数、PII/注入误报率与真实命中数 |
| **Step 2 · 真实需求补丁闭环** | 挑选 1–2 个真实历史 Bug / 小需求，跑 `local_patch_proposal` + 隔离 Docker 单测 | 1-Hop 跨文件聚焦是否精准命中、TDRL 轮次、Docker 真实测试通过数、是否触发误拦截 |
| **Step 3 · 人工接管 / 模型升级** | 故意选 1 个本地 8B 一次搞不定的真实难题，走 UI/API HITL 接管或升级本地强模型 | 体验是否顺滑、是否有报错歧义、四眼 SoD 防自批是否可靠 |
| **Step 4 · 安全 Git 落地** | 独立复核批准 → 导出补丁包 → `bandi apply-pack --git-branch bandi/real-trial --worktree <隔离wt>` | 原隔离副本 0 字节改动、worktree 内真实测试全绿、diff 可直接提 PR |
| **Step 5 · 痛点复盘与做减法** | 产出一份《Phase A 真实战场摩擦与减法台账》 | 列出“最顺手的 3 个点 / 最卡手的 3 个点 / 应该删掉或简化的 3 处冗余” |

---

## 4. 新会话开场建议首句（直接复制即可开打）

> “老大，基于 `G:\Agentwork_v2` 已封版的 `v4.3.0`（见 `docs/bandi-v43-kernel-freeze-and-phase-a-handoff.md`），我们现在进入 Phase A 真实业务仓试炼与减法迭代。请指定本次拿哪个真实仓库的**隔离副本**开打（我先建隔离副本、不碰原仓也不碰原仓 `.venv`），然后按 5 步计分卡全程真跑记录摩擦与减法清单。”
