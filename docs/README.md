# 班底文档入口

## 当前口径（先读）

- [README](../README.md)：项目定位（`v4.10.0` 双轨受控 FDE Harness 交付闭环、双前端「一屏一件事」与外部老板验收就绪工作台、Windows 双击桌面端 `portal-desktop/` 离线验收包/防篡改回执闭环、四大托管引擎 Track 2 实时流与 `agy acp` 交互式 PEP 多轮桥接、四眼晋升正式证据与六条工程红线）。
- [CHANGELOG](../CHANGELOG.md)：全版本单一变更总账（`v1.0.0` → `v4.10.0`）。
- [fde-workbench-migration-equivalence-ledger.md](fde-workbench-migration-equivalence-ledger.md)：`G:\fde-workbench` 10 份领域 Skill 收编、子系统处置与单仓收口等价核验台账。
- [skills/bandi-harness-driver/SKILL.md](../skills/bandi-harness-driver/SKILL.md) & [skills/bandi-field-discovery-and-cutover/SKILL.md](../skills/bandi-field-discovery-and-cutover/SKILL.md)：外部编码 Agent 反向驱动协议（`bandi next`）与四行业现场摸底追问 Rubric / Pre-Cutover 门禁。
- [bandi-fde-project-bid-v43.md](bandi-fde-project-bid-v43.md)：企业级项目技术标书与实施交付标准方案模板（面向采购/CIO/CISO/QA，基于 OpenSpec 契约与 `v4.3.0` 实测数据）。
- [bandi-fde-executive-briefing-v43.md](bandi-fde-executive-briefing-v43.md)：给企业老板与非开发业务总监的 15 分钟白话讲解手册（4 本账、两档部署、5 分钟现场演示剧本与 10 个刁钻提问答法）。
- [bandi-v43-kernel-freeze-and-phase-a-handoff.md](bandi-v43-kernel-freeze-and-phase-a-handoff.md)：班底内核 `v4.3.0` 封版宣言与 Phase A 真实业务仓试炼交接卡。
- [release-v1.9.0.md](release-v1.9.0.md)：`v1.9.0` ALCOA+ 单文件离线合规证据包、框架无关便携知识资产包导出/防伪造导入与备份演练外部回执核验发布说明。
- [release-v1.8.0.md](release-v1.8.0.md)：`v1.8.0` 独立双视角配置、外部只读回执三态验真（`DataQualityReceipt` / `VendorEvalReceipt`）与轻量供应商准入治理发布说明。
- [release-v1.7.0.md](release-v1.7.0.md)：`v1.7.0` 本地受控只读多步工具循环、`pg_stat_statements` 写放大/存储上限排序、Nginx/Envoy/JSONL 去 PII 日志排障与多渠道 SSRF 脱敏告警发布说明。
- [release-v1.6.0.md](release-v1.6.0.md)：`v1.6.0` 有界线程池与 `SIGTERM` 优雅排空、Portal HTTP 瘦身、三方 Schema 守卫与 100 项目并发/R4 压测发布说明。
- [release-v1.5.0.md](release-v1.5.0.md)：`v1.5.0` 双前端沉稳浅金属质感换代、`NextActionBar` 阶段牵引条、`Ctrl+K` 快捷检索面板与 `fde-portal` 模块化拆解发布说明。
- [showcase/index.html](showcase/index.html) & [showcase/architecture.html](showcase/architecture.html) & [showcase/demo-playbook.md](showcase/demo-playbook.md)：离线零外链交互展示页、全屏可探索 SVG 架构图谱与 5 分钟零外部客户数据现场演示剧本。
- [release-v1.4.0.md](release-v1.4.0.md)：`v1.4.0` 离线展示页、架构探索图、一键 Demo 沙箱（`fde demo-prepare`）与开源安全/协作治理包（`SECURITY.md` / `CONTRIBUTING.md`）发布说明。
- [release-v1.3.0.md](release-v1.3.0.md)：`v1.3.0` 零外部数据 15 步内部 Shadow Dogfooding、单文件离线防篡改 HTML 交付报告、只读 SLA 排障加速器与内置模板种子、ClamAV `clamdscan`/TCP `zINSTREAM` 守护进程加速发布说明。
- [release-v1.2.0.md](release-v1.2.0.md)：`v1.2.0` K8s/Helm Restricted 基线、云原生探针与脱敏 `/metrics`、CI/供应链审计、结构瘦身、D-031 只读索引与云派发策略收口发布说明。
- [release-v1.1.0.md](release-v1.1.0.md)：`v1.1.0` 私有化本地模型执行器桥、企业 OIDC RS256/JWKS 与全量 CLI/UI 对齐发布说明。
- [release-v1.0.0.md](release-v1.0.0.md)：`v1.0.0` GA 正式版发布说明、双跨族终审清零表与全仓验收证据。
- [fde-privatization-operations-handbook.md](fde-privatization-operations-handbook.md)：私有化双容器部署、受控密钥与 OIDC/SSO、气隙打包验真、8 项预检、一致性备份演练与回滚总册。
- [fde-api-v1.0.schema.json](../openspec/contracts/fde-api-v1.0.schema.json) & [fde-domain spec](../openspec/specs/fde-domain/spec.md)：SDD v1.0 稳定 API 契约与 OpenSpec 活规格。
- [dual-lane.md](dual-lane.md)：native / Orca 双产线，默认原链路、不自动跨线。
- [frontend-tooling-2026-11-23.md](frontend-tooling-2026-11-23.md)：前端拆分、3D 按需加载、冒烟与视觉修正。
- [desktop-shortcut.md](desktop-shortcut.md)：桌面快捷方式、图标与启动器。
- [quality-gates.md](quality-gates.md)：八步质量门与 `dep_vuln_scan` 边界。
- [goal-loop.md](goal-loop.md)：长目标闭环模板（复用现有 tasks/M1/Orca，不新增状态机）。

## 报告与历史

- [archive/](archive/)：已归档的 2026-11 历史状态、首跑与阶段复盘记录（不作为当前口径）。
- [reports/bandi-benchmark-pr-review-20261127.md](reports/bandi-benchmark-pr-review-20261127.md)：对标项目 PR 的六类优化清单。
- [reports/bandi-long-audit-20261118.md](reports/bandi-long-audit-20261118.md)：长程审计报告。

## 文档纪律

- 新的当前口径进本入口；旧状态/修复记录只作为历史，不再复制到新文档。
- 同一事实只留一个主文档，其他位置只链接，不重复整段。
