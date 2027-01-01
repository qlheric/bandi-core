---
name: bandi-field-discovery-and-cutover
description: 班底（Bandi）Day-1 现场多源只读摸底、语义口径收敛、三区隔离失败回流与 Pre-Cutover 生产切服必答门禁标准作业手册，内含非 IT 四行业追问话术与 Pre-Mortem 排雷 Rubric。
---

# 班底现场摸底、语义收敛与 Pre-Cutover 必答门禁手册（Portable Skill）

> **定位**：面向一线 FDE 与接入班底的外部强 Agent，把 12/31 真实交付血泪教训（`D-007`、`D-066`、`D-073`、`D-075`、`D-078`）沉淀为可复跑的轻量命令 + 必答清单 + 四行业追问话术，绝不把行业差异写死进笨重后端引擎。

## 一、Day-1 只读摸底与立项 5 件套

1. **代码仓均衡摸底（已修 `D-007`）**：
   ```bash
   bandi discover --data-dir <data_dir> --engagement <eid> --workspace <target_repo> --apply --json
   ```
   - 自动按语言家族均衡提取前后端符号（防止 `.py` 吃光额度致前端 0 符号）；
   - 自动覆盖 `AGENTS.md` / `CLAUDE.md` / `HANDOFF*.md` / `briefs/**` / `sops/**` 并检出跨文档 SLA/阈值冲突；
   - 自动静态提取 FastAPI/Flask/Express/Spring 路由候选；**写路由候选绝不绕过写门禁**，进入 `open_questions` 待客户 DRI 明确 `approval_policy` 与 `retry_safety`。
2. **多源数据与 SOP 雷达（净化版，零 SQLite 明细抽样、`zhclean` 可选）**：
   ```bash
   bandi radar data --source <data_dir_or_db> --preset <industry> --out <out_dir> --json
   bandi radar docs --source <docs_dir> --out <out_dir> --json
   bandi radar pack --interview <notes.md> --out <out_dir> --customer "<客户>" --title "<项目>" --engagement <eid> --industry <industry> --data-level L2 --json
   ```
   - 严禁向客户虚构 ROI 美元/占比数字；`03-tco-assumptions-template.yaml` 仅提供待填基线，所有成本假设须由客户实测填报。
3. **四行业追问话术与 Pre-Mortem 排雷**：现场访谈前必读同目录下 [industry-interview-rubrics.md](industry-interview-rubrics.md)，在写第一行代码前先交付可点击假界面原型并把大白话翻译进 `context_ledger` 语义元数据（`semantic_meta.term_key` / `contract_meta.retry_safety`）。

## 二、运行反馈三态与三区隔离失败回流飞轮

- **记录运行反馈（严守 R4：`outcome_unknown` 与 `non_replayable` 写接口永禁自动重试）**：
  ```bash
  bandi feedback record --engagement <eid> --data-dir <data_dir> --layer tool_error --outcome outcome_unknown --summary "<脱敏摘要>" --json
  ```
- **三区隔离回流黄金集**：
  1. `raw_zone`：`bandi review-zone ingest ...`（只读捕获脱敏样本与 SHA-256）；
  2. `annotation_zone`：`bandi review-zone annotate ... --target-path .bandi/candidate-output.json --assertions-file <assertions.json>`；
  3. `review_zone`：`bandi review-zone review ... --actor <independent_reviewer> --decision approved`（硬拦自审 `sod_violation`）；
  4. 回流：`bandi review-zone promote ...` → 仅已复核通过样本进入 `golden_eval`。

## 三、Pre-Cutover 五项必答门禁卡（切生产前硬校验）

上线切服前必须由 `fde_lead` / `tenant_admin` 逐项核实并落盘 `pre-cutover-checklist.json`（每项必须附 `evidence_ref` 或显式 `waiver_reason`）：

| 门禁项 ID | 历史教训 | 切服前必答核验点 |
| --- | --- | --- |
| `day0_admin_bootstrap` | `D-075` | 切服脚本是否包含生产建库、超管幂等 bootstrap、管理员提权校验及切后实测登录探针？ |
| `credential_hygiene` | `D-078a` | 是否禁用弱口令、禁用聊天工具明文传密，并开启首登强制改密？ |
| `staff_day0_onboarding` | `D-078b` | 是否在上线当天同步开通首批员工生产账号并交付 1 页白话《员工上岗卡》？ |
| `dry_run_full_chain` | `D-073` | Dry-Run 是否走穿全部路径解析、切后快检与回滚分支（无提前 `exit 0` 跳过后段）？ |
| `detached_daemon_watchdog` | `D-066` | 是否经 `bandi autostart install` 或独立服务拉起，关闭 Agent Shell 后服务仍存活？ |

命令验收：
```bash
bandi pre-cutover show --engagement <eid> --data-dir <data_dir> --json
bandi fde preflight --data-dir <data_dir> --engagement <eid> --strict-privatization --json
```

## 四、远程门户安全暴露与无管理员常驻

- **仅客户门户对外暴露**：使用独立 `--portal-only --allow-portal-non-loopback`（或 `PORTAL_ALLOW_NON_LOOPBACK=1`），配齐原生 TLS 或受信反代 HTTPS + `PORTAL_TRUSTED_PROXIES`、`PORTAL_COOKIE_SECURE=1`、`PORTAL_ALLOWED_HOSTS`、`PORTAL_ALLOWED_ORIGINS`；内部工作台永久锁在本地回环或内网隔离环境。
- **无管理员常驻自启**：
  ```bash
  bandi autostart install --role console --data-dir <data_dir> --json
  bandi autostart install --role portal --data-dir <data_dir> --port 18087 --json
  ```
