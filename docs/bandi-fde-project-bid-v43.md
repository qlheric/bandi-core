# 班底（Bandi FDE）企业级 AI 交付操作系统
# 项目技术标书与实施交付标准方案（`v4.3.0` 标准模板）

> **文档性质**：面向政企/医药/金融/制造业甲方采购、CIO、CISO、QA 合规官与交付总监的**项目技术标书与实施方案标准模板**。  
> **真相源与诚实边界**：本方案所有技术指标、接口契约与实测数据均严格源自 `bandi-core v4.3.0` 仓库源码、[`openspec/contracts/fde-api-v1.0.schema.json`](../openspec/contracts/fde-api-v1.0.schema.json)、[`openspec/specs/fde-domain/spec.md`](../openspec/specs/fde-domain/spec.md) 及三跨族独立红队终审实测结果；本产品提供技术控制与密码学审计证据，**不替代第三方监管认证（合规包明确声明 `regulatory_certification=false`）**。文中 `[待商务填写]` 处供项目投标团队按具体标段填入商务与周期信息。

---

## 第一章 项目建设背景、目标与核心交付承诺

### 1.1 业务痛点与建设目标

企业引入 AI 辅助软件研发与系统交付（Forward Deployed Engineering, FDE）时，普遍面临四大落地卡点：
1. **数据泄密焦虑**：核心源码、数据库结构与业务单据（L2/L3 密级）严禁外发公有云大模型；
2. **黑盒不可信与假通过**：AI 生成的补丁可能偷偷修改测试用例制造“假绿”，或修好一个问题却让旧功能悄悄退化；
3. **权责不清与审批流于形式**：写代码的人、改补丁的人与批准上线的人缺乏硬性隔离，出事后无法追溯“谁在什么证据下签了字”；
4. **交付即失控（供应商锁定）**：项目结项后缺少可脱离原系统独立核验的交接证据包与可回滚交付物，长期运维成本高企。

**班底（Bandi FDE）交付操作系统（`v4.3.0`）**同时服务**乙方交付工程团队**与**甲方治理/验收/审计方**，以“**本地隔离执行、只读影子验真、四眼防自批、离线可核验、不推不改原仓**”为不可妥协的工程底座，将 AI 从“不可控的对话工具”升级为“可审计、可回滚、可交接的企业级交付流水线”。

### 1.2 核心交付承诺（四条不可豁免内核铁箍）

无论客户选用轻量单机档（`solo`）还是高可用企业档（`enterprise`），班底内核在代码层硬编码锁死以下四条红线（不可经前端开关关闭）：

| 铁箍编号 | 硬约束内容 | 技术实现锚点 |
|---|---|---|
| **铁箍 1 · 密级断路** | L2/L3 涉密项目强制仅路由至本地隔离执行器（`worker:local-*`），严禁外发公有云 API | `v2/fde/dispatch_bridge.py`、`v2/fde/local_executor.py`（DNS/IPv6 IMDS/ULA 阻断 + 桥接 IP 钉死） |
| **铁箍 2 · 零直写生产** | 所有摸底、SQLite 探查、补丁生成与测试均在原仓 100% 只读副本或只读连接内完成；严禁自动改生产库或自动 `git push` | `v2/fde/patch_sandbox.py`（`.git`-stripped 影子树）、`v2/fde/patch_git_apply.py`（`auto_pushed=false`） |
| **铁箍 3 · 密码学证据链** | 所有关键事件写入防篡改 SHA-256 哈希链，所有交付包/合规包/补丁包均支持断网独立验签 | `v2/fde/events.py`、`v2/fde/handover_bundle.py`、`rust/bandi-edge`（原生零依赖 Rust 单二进制） |
| **铁箍 4 · 落盘前脱敏** | 外部回执、日志采样、模型流式输出、诊断包与客户门户视图落盘/出站前强制擦除 PII、密钥与宿主机路径 | `v2/fde/security_primitives.py`、`v2/fde/worker_token_stream.py`（跨片截留窗 DLP） |

---

## 第二章 总体技术架构与跨平台隔离设计

### 2.1 物理双面隔离拓扑

系统严格拆分**内部 FDE 工作台**与**客户验收门户**两个独立监听面，实现进程与路由级物理隔离（而非前端隐藏按钮）：

```text
[甲方业务/风控/合规审批人]                 [乙方 FDE 交付工程师 / Lead / 审计员]
            │                                              │
            ▼ (HTTPS / OIDC / 一次性邀请+OTP)               ▼ (HTTPS / OIDC PKCE / HttpOnly Cookie)
┌─────────────────────────────┐              ┌──────────────────────────────────┐
│ Client Portal（portal-only）│              │ 内部 FDE Console（全量/引导双模） │
│ 默认监听 :18087              │              │ 默认监听 :18086                   │
│ 仅开放 /portal/* /api/portal/*│            │ /api/fde/*、/mcp、SSE 实时流      │
│ 其余路径物理返回 404         │              │ RBAC + engagement_scopes 项目隔离  │
└──────────────┬──────────────┘              └────────────────┬─────────────────┘
               │                                              │
               └──────────────────────┬───────────────────────┘
                                      ▼
         ┌──────────────────────────────────────────────────────────┐
         │ 统一双模状态层（53/53 持久化域 100% 覆齐 · 0 共享盘锁死）   │
         │  · Solo 档：File-First（跨进程锁 + fsync 原子写，零数据库） │
         │  · Enterprise 档：PostgreSQL 16 (5 表 Active-Active HA)  │
         │    + S3/MinIO BlobStore + PG LISTEN/NOTIFY 事件总线       │
         └───────────────┬──────────────────────────┬───────────────┘
                         ▼                          ▼
         ┌───────────────────────────┐  ┌────────────────────────────────┐
         │ 原生零依赖 Rust bandi-edge │  │ 隔离代码验证沙箱（Tier-0/Tier-1）│
         │ v3.1.0 · < 650 KiB · 0 crate│  │ --network=none --read-only     │
         │ #![forbid(unsafe_code)]   │  │ --user 65534:65534 --cap-drop=ALL│
         │ 离线验签/代码图谱/WASM/防注入│  │ 支持 6 语言 + 防作弊测试禁改锁   │
         └───────────────────────────┘  └────────────────────────────────┘
```

### 2.2 跨平台交付与本地算力适配（`v4.3.0` 全三端对齐）

- **操作系统全覆盖**：原生支持 **macOS（Apple Silicon M 系列 / Intel）**、**Linux（含 SELinux enforcing 宿主机自动标签适配）** 与 **Windows**；提供锁版本一键安装脚本（`scripts/install.sh` / `scripts/install.ps1`）及非可编辑 Python 包独立 CLI 入口（`bandi up / doctor / discover / verify / apply-pack`）。
- **容器运行时自动发现**：统一探测 Docker Desktop、macOS **OrbStack** / **Colima** / Lima 与 Linux Docker Engine；POSIX 宿主机自动将只读工作区暂存于 `0711` + 128-bit UUID 隔离目录，保障容器内非 root `65534:65534` 可读且零跨用户泄漏。
- **本地私有化推理接入**：无缝对接内网 OpenAI-compatible 推理服务（vLLM / SGLang / Ollama / **Apple Silicon MLX `mlx_lm.server`** / LM Studio）；容器内部访问宿主机模型时，对 `host.docker.internal` / `host.orb.internal` 实施 DNS 解析校验 + 已校验 IP 钉死（防 DNS Rebinding 与云元数据 SSRF）。

### 2.3 双规模高可用与零共享盘存储架构

- **小微/试点档（`File-First`）**：零数据库运维，直接以本地 JSON/JSONL 账本为唯一真相源，配合跨进程文件锁、全文件 SHA-256 防篡改检查点与 `fsync` 原子落盘，3 分钟单机启动。
- **企业生产档（`Active-Active HA`）**：通过 `BANDI_STORAGE_BACKEND=postgres` 一键启用 PostgreSQL 16 + S3/MinIO 对象存储（纯标准库 SigV4 零外部 SDK），**53/53 持久化域 100% 脱离共享磁盘**，仅用 5 张核心表承载全部状态、事件哈希链与 `FOR UPDATE SKIP LOCKED` 分布式任务队列；提供无损双向迁移工具（`bandi migrate` / `bandi restore`）与 `REPEATABLE READ` 流式逻辑备份演练。

---

## 第三章 核心功能与交付能力矩阵（对齐 OpenSpec 契约）

| 能力域 | 核心功能与工程机制 | 面向客户的关键价值 |
|---|---|---|
| **1. Day-1 混合源只读摸底** | `bandi discover` 四通道只读扫描：5,000–10,000 文件代码符号提取（Rust 多核）、SOP 跨单位指标冲突识别、脏 CSV/JSONL 全行匿名化画像、只读零副作用 SQLite Schema 探查与间接提示注入告警 | 进场第 1 天分钟级摸清遗留系统家底，零触碰生产库、绝不自动锁版需求文档（ARD） |
| **2. 多语言沙箱代码补丁与 1-Hop 自修** | `.git`-stripped 洁净影子树生成补丁；Rust `repo-map` 注入项目级 KV-Cache 前缀；跨文件 1-Hop AST 聚焦切片（单文件零额外开销 Fast-Path）；Tier-0 零宿主机 RCE 静态安全/AST 核验 + Opt-In Tier-1 断网只读 Docker 单测（Python `unittest`/`pytest`、Node `node_test`/`npm_test`、Go `go_test`、Rust `cargo_test`）；默认锁定**反作弊测试禁改锁（`TEST-FILE-LOCK`）**与最多 2 轮有界 TDRL 自修 | 杜绝 AI 乱改原仓、杜绝 AI 改测试造假绿；单机 8B 本地模型即可在隔离容器内完成跨文件双 Bug 修复与真实单测验真 |
| **3. 人机协同接管（HITL）与异构模型升级** | 补丁失败时支持：① **人工 FDE 接管**（`POST .../patch/takeover`）提交人工补丁并强制重走影子树+Docker 验真；② **升级本地强模型**（`POST .../patch/escalate`）继承脱敏诊断续跑（L2/L3 严禁升级至公有云）。派生全新不可变子记录，严守四眼防自批（接管者绝不能自审自批） | 彻底打破“AI 搞不定就卡死重来”的死循环，同时保住人机接力全过程审计谱系与四眼红线 |
| **4. 离线可回滚补丁包与安全 Git 分支落地** | 四眼审批后导出 `bandi-patch-handoff-pack/1.0` ZIP；`bandi apply-pack --git-branch [--worktree]` 前置 Rust 离线验签、隔离全部 `GIT_*` 环境、封锁 `.git/hooks` / `core.fsmonitor` / `filter.*` / `include.path` / `extensions.worktreeConfig` 与 `mode 120000` 符号链接攻击、前后逐文件 SHA-256 核验，任一异常自动全回滚且绝不自动 `git push` | 客户现场工程师一条命令将已审批补丁安全落入独立分支或隔离 Worktree，主工作区 0 字节污染 |
| **5. 确定性防退化评测与盲态 Shadow-Diff** | 9 类零 LLM 确定性断言引擎（含无损 `Decimal`、严格类型、防 ReDoS 与轨迹防作弊）；4 类真实失败自动沉淀脱敏黄金回归用例；5 维不可变盲态 `Shadow-Diff`（任何基线缺失或新增失败即硬阻断 `REGRESSION_BLOCKED`）；Operate 自动巡检 | 每次模型升级、提示词调整或版本迭代均以确定性测试说话，彻底堵死“修新坏旧” |
| **6. 双视角工作台与甲方独立验真门户** | 内部工作台支持“引导白话模式 / 专家全量模式”一键切换、4 步开干向导、零幻觉离线只读副驾与实时 Token SSE；客户门户（零 `localStorage`、极轻首包 `<= 85 KiB` gzip）支持业务/风控双签 OTP、变更单管理及独立 `/api/portal/attestation` Before/After 验真铁证 | 非技术业务总监可直接看懂进度与对比证明；客户审计师可断网双击 HTML 报告或运行单文件 Rust 程序独立核验 |

---

## 第四章 信息安全、私有化部署与合规边界声明

### 4.1 身份认证、权限与数据安全

- **零前端持久凭据**：双前端严格保持 **`0` `localStorage`**，内部控制台采用 `HttpOnly; SameSite=Lax` 会话 Cookie + `X-FDE-CSRF` 令牌；支持企业 OIDC/SSO（Auth Code + PKCE `S256`、`RS256` / `ES256` / 离线 JWKS 文件，严拒 `alg=none`）。
- **细粒度项目与岗位隔离**：支持命名操作员 RBAC（`tenant_admin` / `fde_lead` / `fde` / `reviewer` / `auditor`）与 `engagement_scopes` 项目白名单隔离；关键审批严格执行 NFKC 与邮箱别名归一化的**四眼分离（SoD）**；`independent_reviewer` 强制回避构建模型家族。
- **执行层安全纵深防御**：
  - **间接提示注入防御**：Rust `bandi-edge` 双分级扫描（Unicode Tags / Bidi 伪造 / 密集零宽字符 / LLM 围栏逃逸标签实时中和）；
  - **零导入 WASM 沙箱**：原生 Rust 燃料计量 WebAssembly 解释器（硬拒绝全部宿主导入、零文件/零网络、`<= 4 MiB` 内存上限防死循环）；
  - **标准只读 MCP Streamable HTTP（`POST /mcp`）**：RFC 9728 资源发现、RFC 8707 `aud` 受众隔离、`readOnly` 策略钳制，写类提案仅返回 `input_required` Elicitation 交由人工四眼审批，绝不绕过 PEP。
  - **托管密钥与可观测性**：支持环境变量、K8s Secret 只读文件与 HashiCorp Vault KV2；支持 Prometheus `/metrics`（OTel GenAI `NO_CONTENT` 隐私默认）与异步有界 SIEM Webhook（防 SSRF 重定向）。

### 4.2 行业合规技术控制映射与诚实声明

本系统内置面向受监管行业（医药 GxP / 金融 / 政务）的**技术控制与证据留痕能力**：
- **ALCOA+ 单文件离线合规证据包**：导出后支持断网下 Python / Rust 双引擎独立校验事件哈希链、文件 SHA-256 与零外链 HTML 纯度；
- **21 CFR Part 11 §11.50 技术控制支持**：AC 与 Go-Live 签认绑定签署人显示名、受控 `signature_meaning` 枚举与时间戳，提供不可重叠区间的周期性审计追踪复核接口（`/trail-reviews`）；
- **FDA CSA 风险分级 & EU AI Act Annex IV 映射**：支持验收条款标注风险等级（`direct_gxp_high` / `indirect_medium` / `support_low`），并在合规包内生成 Annex IV 交叉索引表。

> **重要合规诚实声明**：上述能力属于软件工程级技术控制（Technical Controls）。所有合规证据包与离线报告均明确机器锁定 **`regulatory_certification=false`**，且在客户独立 DBA/领域专家完成真实环境签认前，`l3_acceptance` 恒为 `false`。最终法规认证（如 FDA CSV/CSA 计算机化系统验证、等保测评或 EU AI Act 合格评定）须结合甲方组织制度与持牌第三方评估机构共同完成。

---

## 第五章 实施交付里程碑、验收门禁与灾备回滚方案

### 5.1 标准化五阶段交付与硬门禁

| 阶段 | 核心交付物 | 放行硬门禁（系统自动校验） | 预计周期 |
|---|---|---|---|
| **Phase 0 · 准入与摸底** | NDA/SOW/客户 DRI 建档、Day-1 混合源只读摸底报告、数据机会图谱 | D-003 四项准入齐备方可脱离 `draft` 态 | `[待商务填写，建议 3–5 工作日]` |
| **Phase 1 · 需求锁版与 POC** | 锁定版 ARD 与 AC 验收清单、14 天 POC 契约（含预先证伪条件） | ARD 锁版；POC 超 14 天须显式延期审批 | `[待商务填写，建议 1–2 周]` |
| **Phase 2 · 沙箱构建与双签** | AC 级沙箱补丁、Tier-0/Tier-1 单测铁证、黄金回归集、Shadow-Diff 报告 | 跨家族/独立四眼签收 + `REGRESSION_BLOCKED == 0` | `[待商务填写，按 AC 规模定]` |
| **Phase 3 · 私有化与四段灰度** | `bandi preflight --strict-privatization` 绿灯、沙箱回放 → Shadow → Canary（1–25%）→ Cutover | 不可逆动作硬阻断自动全量；门户业务+风控双签 OTP | `[待商务填写，建议 1–2 周]` |
| **Phase 4 · 交接与持续运营** | 离线可验真交接包 ZIP、ALCOA+ 合规包、备份恢复沙箱演练回执、Operate 巡检配置 | `client_approved` + `release_ready` + `operate_ready` 三段全绿 | `[待商务填写，含 30/60/90 天复盘]` |

### 5.2 灾备恢复与故障回滚 SLA

- **气隙离线打包与核验**：交付介质经 `airgap-build` 逐文件计算 SHA-256，部署前执行 `airgap-verify` 防篡改、防 Zip Slip/Bomb 核验。
- **一致性逻辑备份与空沙箱演练**：支持 `bandi backup --drill`（PG16 `REPEATABLE READ` 分页流式导出，排除易失会话与密钥，自动在独立空沙箱验证完整性与哈希链）。
- **确定性回滚**：所有代码补丁落地均有基线 SHA-256 备份与 Git 分支/Worktree 隔离，失败自动回滚不留脏状态；版本镜像依据 `SolutionManifest.rollback_ref` 分钟级回退。

---

## 第六章 部署资源配置与商务拆分模板

### 6.1 两种标准部署规格

| 维度 | 档位 A：单团队/试点开箱档（`solo`） | 档位 B：大型企业高可用私有化档（`enterprise`） |
|---|---|---|
| **适用场景** | 中小企业、单一研发/业务部门、快速 POC 试点 | 集团/药企/金融多项目并发、等保/合规严控、多副本高可用 |
| **推荐硬件** | 单台 Mac（Apple Silicon ≥ 24GB 统一内存）或 Windows/Linux 主机（≥ 8C/16G + 可选 RTX 8GB+ GPU） | 2+ 节点 K8s / Docker 主机（每 Pod 2C/2Gi 起）+ PostgreSQL 16 + S3/MinIO + 内网 vLLM/MLX 推理节点 |
| **运行模式** | File-First 零数据库、3 分钟单机启动 | Active-Active 2+ 副本零共享盘 HA、Console/Portal 双容器隔离、Helm PSS Restricted + NetworkPolicy |
| **治理档位** | 默认 `solo_fast`（仍锁死全部 4 条安全铁箍） | 默认 `enterprise_strict`（强制四眼双签、OIDC RS256/ES256、Vault/Secret File、SIEM 导出） |
| **安装方式** | `bash scripts/install.sh` 或 `pwsh scripts/install.ps1` | `deploy/docker-compose.ha.yml` 或 `deploy/helm/bandi-fde/values-ha-postgres.yaml` |

### 6.2 报价与服务拆分模板（供商务团队套用）

| 序号 | 交付项 | 计费单位 | 含税单价 | 数量 | 小计 | 备注 |
|---|---|---|---|---|---|---|
| 1 | 班底 FDE 交付 OS 软件许可与私有化部署实施 | 套 | `[待商务填写]` | 1 | `[待商务填写]` | 含 Console + Portal 双隔离面与 Rust 边缘验签核 |
| 2 | 企业身份集成（OIDC/SSO）与私有模型联调 | 项 | `[待商务填写]` | 1 | `[待商务填写]` | 对接甲方既有 IdP、Vault 与内网推理集群 |
| 3 | Day-1 业务系统摸底、黄金回归集构建与首个试点交付 | 人天/项 | `[待商务填写]` | `[待填]` | `[待商务填写]` | 按实际业务系统复杂度核定 |
| 4 | 首年运维巡检支持、版本升级与 30/60/90 天价值复盘 | 年 | `[待商务填写]` | 1 | `[待商务填写]` | 含季度备份恢复演练支持 |

---

## 第七章 工程质量实证与第三方独立红队终审背书（`v4.3.0`）

本方案所依托的 `bandi-core v4.3.0` 内核在封版前通过了全量自动化门禁与**三家完全独立模型家族的交叉红队终审**：

| 验证维度 | 实测口径与结果 |
|---|---|
| **三跨族独立全项目红队终审** | **Codex (`gpt-6.3-astra`)** 10/10 闭环 + **Claude Code** 10/10 闭环 + **DeepSeek Harness (`DeepSeek-V4-Pro`)** 3/3 闭环 = **23/23（22 项去重）真实安全与架构缺陷 100% 修复并配行为回归锁** |
| **原生零依赖 Rust 边缘核** | `rust/bandi-edge v3.1.0`：**0 外部 crate**、`#![forbid(unsafe_code)]`、离线编译 **`573 KiB`（`< 650 KiB`）**、`29/29` 离线单测全绿 |
| **真机硬件 + Docker 实战** | 本地 RTX 5070（`qwen3:8b`）+ 断网只读 Docker（`python:3.14-slim`）在跨文件双 Bug 结算任务中自动触发 1-Hop 聚焦，2 轮 TDRL / `76.07s` 同时修复 2 文件通过 **6/6 隔离单测（`677 ms`）** → HITL 接管防自批 → Rust 离线验签 → `bandi apply-pack --git-branch --worktree` 落地零污染原仓、恶意 Git 钩子 0 触发 |
| **零共享盘 HA 混沌验证** | 真 Docker PostgreSQL 16 + S3/MinIO 跨前缀灾难恢复 **14/14 场景全通过**，53/53 域 100% 无共享盘依赖 |
| **前端性能与安全纯度** | `fde-ui` 首包 `<= 115 KiB` gzip、`fde-portal` 首包 `<= 85 KiB` gzip（零 `motion` 依赖）、双端 **`0` `localStorage`**、离线展示页 **`0` 外链**、Chromium CDP 视觉与 390px 移动端零溢出 |
| **跨平台与供应链 CI 门禁** | GitHub Actions 双端真机流水线（`ubuntu-latest` + **`macos-latest` Apple Silicon**）、冻结契约 `48/48` 一致、供应链 `5/5`、凭据扫描 `0` 命中、制度层 R1–R6 `5/5` 全绿 |
