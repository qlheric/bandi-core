# 班底文档入口

## 当前口径（先读）

- [README](../README.md)：项目定位（`v4.0.0` 第一性原理百倍架构跃迁：Rust `bandi-edge v3.0.0` 双物理隔离 `serve-stdio` 池与多核检索、51/51 域零共享盘 HA 3 表批读 `<= 3 SQL`、防篡改 `O(1)` 事件检查点、PgBouncer 安全 `EventBroker` 零空闲查询 SSE、原生 FastAPI `APIRouter` + 流式二进制归档、Active-Active `SKIP LOCKED` 分布式作业与 DAG 批量 AC 扇出、KV-Cache 项目前缀与 `local_executor` WASM/Keep-Alive/流式升级、单 RTT `/bootstrap` + `/authority` + 组合只读副驾、`.br`/`.gz`/`304` 静态加速、零 `motion` `fde-portal` `84.08 kB` gzip、`postNavCls=0.0016` 与统一懒加载 `bandi` CLI）、里程碑总览、运行入口与实测口径。
- [CHANGELOG](../CHANGELOG.md)：全版本单一变更总账（`v1.0.0` → `v4.0.0`）。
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
