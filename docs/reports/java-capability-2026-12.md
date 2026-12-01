# 2026-12 月度能力报告 · Java/Spring 开发底座（第 2 期）

> 汇报人：DSH（大脑侧）｜生成时间：2026-12-01 09:28（Asia/Shanghai）｜对象：老大
> 期次：第 2 期（定时任务自动出报首期）。数据窗口：2026-11-08 基线落库 → 2026-12-01 09:28。
> **出报说明**：同日 09:05 已有一版出报（commit `1bd25ea`）。本版是**做完真源更新与技能停放后的最终版**，取代该版；两版差异见「两版关系」，不删历史。
> 纪律：查不到官方出处写「未核到」，不许编；失败写「未完成 + 原因 + 时间」，不许静默。

## 一句话

版本矩阵整体升到 **Spring Boot 4.2 代际**（Framework 7.1 / Cloud 2026.0 / Spring AI 2.1 / MCP spec 2026-07-28），并把技能注入从 **22,994 → 19,867 字符**（≤20,000），三项验收 **3 绿**。

## 本月交付

| 项 | 结果 | 验收 |
|---|---|---|
| 版本矩阵刷新 | 任务清单 27 项逐条查官方 release notes / 文档，**每条附 URL**；清单外的 17 项标「沿用，未复核」，不冒充满核 | `references/version-matrix.md` 2026-12 基线 |
| 代际升级 | Boot 4.1.2→**4.2.0**、Framework 7.0→**7.1.0**、Cloud 2025.1→**2026.0.0「Paddington」**、Security 7.1→**7.2.0**、Spring AI 2.0.2→**2.1.0**、LangChain4j 1.23→**1.24.1**、MCP SDK 2.0.1→**2.2.0** | 同上 |
| 数据库/中间件 | PostgreSQL 18→**19.0**（PG14 已 EOL）、MySQL **8.4.13**、Redis **8.12.0**、Valkey **9.2.1**、Kafka **4.4.0**、RocketMQ **5.5.1**、RabbitMQ **4.4.1**、ES **9.5.7**、Nacos **3.3.1** | 同上 |
| 构建/文档/ORM | Maven 3.9→**3.10.2**（Maven 4 仍 rc-7）、Gradle **9.9.3**、springdoc **3.2.1**、MyBatis-Plus **3.5.19**、Hibernate **7.4.17** | 同上 |
| 联动真源 | `decision-matrix.md`（JDK/框架/Redis/ES/Security 默认值）、`ai-stack.md`（AI 三件套版本+坐标）、`delivery-stack.md`（基线行/springdoc/本机缺口）、`artifacts.md` + `examples/order-admin.md` | 各文件末尾「变更记录」 |
| 新增断崖条目 | Boot 4.2 弃用 RestTemplate/TestRestTemplate；springdoc 3.2 的 swagger 坐标去掉 `-jakarta`；Spring AI 2.1 弃用 ChatMemory；MCP 2.2 modern/legacy 双栈；SCA 只到 Boot 4.0.x | `version-matrix.md` §七 |
| 技能注入治理 | 22,994 → **19,867**（92 个常驻）；11 个非核心技能移入停放，profiles 同步 | `--measure` + `check-drift.py` exit 0 |
| 上游跟踪 | `langchain-skills` 落后 31 commit（新增 4 个技能、重构为 skills/ + eval CI、插件 0.4.2）；decebals / Dancan254 / developer-kit / redis-agent-skills 均无新提交 | `git fetch` 实测，未盲目替换 |
| 环境实测 | Maven **3.9.16**、Gradle **9.8.0** 在位；`JAVA_HOME` 与 PATH 默认仍是 **JDK 17.0.20.1**（25 装了但没上 PATH）；**Docker 引擎未运行**（`docker-desktop` = Stopped） | 本机命令实测 09:24 |
| 落库 | AgentSkills commit **`729821e`**（20 files，+963/−124） | `git log` |

## 版本基线（本月核对，含出处）

| 组件 | 基线 | 出处 |
|---|---|---|
| Spring Boot | **4.2.0**（2026-11-19；维护线 4.1.3 / 4.0.10） | [spring.io 4.2.0 公告](https://spring.io/blog/2026/11/19/spring-boot-4-2-0-available-now) · [系统要求](https://docs.spring.io/spring-boot/4.2/system-requirements.html) |
| JDK | 25 LTS，最新补丁 **25.0.5.1**（2026-11-17）；Boot 4.2 支持 17–27 | [Oracle JDK 25 release notes](https://www.oracle.com/java/technologies/javase/25all-relnotes.html) |
| Spring Cloud | **2026.0.0「Paddington」**（2026-11-20，基于 Boot 4.2.0） | [Spring Cloud 公告](https://spring.io/blog/2026/11/20/spring-cloud-2026-0-0-has-been-released) |
| Spring Cloud Alibaba | **2025.1.0.0**（只适配 Boot 4.0.x + SC 2025.1.x） | [SCA 版本说明](https://sca.aliyun.com/docs/2025.x/overview/version-explain/) |
| Spring AI | **2.1.0**（Boot 4.2）/ **2.0.3**（Boot 4.0/4.1） | [Spring AI v2.1.0](https://github.com/spring-projects/spring-ai/releases/tag/v2.1.0) |
| LangChain4j | **1.24.1**（starter `1.24.1-beta34`） | [LangChain4j 1.24.1](https://github.com/langchain4j/langchain4j/releases/tag/1.24.1) |
| MCP Java SDK | **2.2.0**（spec **2026-07-28**，新增 modern 无状态实现） | [java-sdk v2.2.0](https://github.com/modelcontextprotocol/java-sdk/releases/tag/v2.2.0) |
| MySQL / PostgreSQL | **8.4.13** / **19.0**（PG18.7 维护，14 已 EOL） | [MySQL 8.4.13](https://docs.oracle.com/cd/E17952_01/mysql-8.4-relnotes-en/news-8-4-13.html) · [PG 版本表](https://www.postgresql.org/support/versioning/) |
| Redis / Valkey | **8.12.0** / **9.2.1** | [Redis 8.12](https://redis.io/docs/latest/develop/whats-new/8-12/) · [Valkey 9.2.1](https://github.com/valkey-io/valkey/releases/tag/9.2.1) |
| Maven / Gradle | **3.10.2** / **9.9.3**（Maven 4 仍 rc-7，不用） | [Maven history](https://maven.apache.org/docs/history.html) · [Gradle release notes](https://docs.gradle.org/current/release-notes.html) |
| Testcontainers | **2.0.5**（2026-04，本轮无新版本） | [testcontainers 2.0.5](https://github.com/testcontainers/testcontainers-java/releases/tag/2.0.5) |
| springdoc / Security | **3.2.1**（Boot 4.2 线）/ **7.2.0** | [springdoc.org](https://springdoc.org/) · [Security 7.2.0](https://github.com/spring-projects/spring-security/releases/tag/7.2.0) |

## 缺口与待办

1. **SCA 卡在 Boot 4.0.x**：Spring Cloud Alibaba 最新 2025.1.0.0 只适配 Boot 4.0.x + SC 2025.1.x，用 Nacos/Sentinel 整合的项目**不能直接上 4.2**；已写进决策矩阵与断崖清单，等上游发版。
2. **本机工具链落后基线**：Maven 3.9.16（基线 3.10.2）、Gradle 9.8.0（基线 9.9.3）；**PATH 默认 JDK 17**，跑 Boot 4 样例前必须显式切 25；Redis 8.12 / PG 19 未装。
3. **Docker 引擎未运行**：`docker version` 取不到 server，Testcontainers 与 compose 全链路**本期无法复验**（未擅自启动服务）。
4. **ES 9.6 未 GA**：9.6 只发了 serverless（2026-11-23 公告），self-managed/ECH 预计 12 月初 → 12 月复核。
5. **预算口径（待拍板）**：`--measure` 按**目录**算（92 个），`check-drift` 按 **profile 清单**算（dsh 71 个）；有 4 个「目录有、profile 无」的实目录（`setup-ts-deep-modules` / `claude-handoff` / `writing-shape` / `loop-me`，合计 520 字符）被计入预算。要不要把它们也移停，属口径决策，本轮未动。
6. **跨工作区证据**：三个数由 AgentSkills 仓产出，班底仓不能直接复跑；如需仓内可核，需把输出落 `docs/reports/evidence/`（待定）。

## 下月（2027-01）增量动作

1. 复核 ES 9.6 GA 与 SCA 是否发 2026.x 对应版本，更新矩阵相应两行。
2. 用「Boot 4.2 + Spring AI 2.1 + MCP 2.2」跑一个最小 RAG/MCP 样例（本机 Ollama 无 key），验证 session memory 与 modern MCP 写法。
3. 上游 `langchain-skills` 差 31 commit：按「先审后放」评估新增 4 个技能是否重放，不盲目替换。
4. 环境补齐：切 PATH 到 JDK 25、装 Maven 3.10.2 / Redis 8.12 / PG 19；Docker 引擎起来后补跑 compose 全链路。
5. 预算盯梢：本月 19,867（余 133），新增常驻技能前先 `--measure`；停放的 11 个可按需恢复。
6. 6 个 Java DSH 插件 + jdtls 仍等放行，按「先审后装」四步走。

## 验收（三个数）

| 项 | 值 | 口径 |
|---|---|---|
| 技能注入预算 | **19,867 字符**（≤20,000，92 个常驻）——绿 | `python G:\AgentSkills\scripts\build-catalog.py --measure`（09:18 实测） |
| 真源一致性 | **exit 0** —— 绿（dsh-parked 439 全一致；仅 4 个历史遗留「多余目录」告警，非失败） | `python G:\AgentSkills\scripts\check-drift.py`（09:18 实测） |
| 落库 | AgentSkills **`729821e`** —— 绿 | `git -C G:\AgentSkills log --oneline -1` |

## 本月技能变更（停放的 11 个，可恢复）

| 技能 | 字符 | 停放理由 |
|---|---|---|
| planning-with-files | 632 | 与 writing-plans 重叠 |
| multi-ai-team-os | 350 | 与 obsidian-collab / brain-hands-handoff 重叠 |
| prd-writer | 348 | 产物模板由 artifacts.md 覆盖 |
| win-disk-offload | 345 | 低频运维 |
| aoci-code | 251 | 低频（仅 stock-tool 索引） |
| find-plugins | 239 | 与 official-plugins + skill-catalog 重叠 |
| java-code-review | 222 | 与 structured-code-review / code-review 重叠 |
| obsidian-collab | 214 | 协作正文在「超级大脑」库内 |
| executing-plans | 192 | 与 writing-plans / subagent-driven-development 重叠 |
| dsh-acceptance-discipline | 186 | 与 gov-acceptance 同正文 |
| dsh-hot-memory | 148 | 低频 |

恢复：把 `~/.dsh/skills-parked/<类>/<技能>` 的 junction 移回 `~/.dsh/skills/`，名字从 `profiles/dsh-parked.txt` 挪回 `dsh-active.txt`，再跑 `build-catalog.py`。

## 两版关系（同日 09:05 出报 vs 本版）

09:05 版（commit `1bd25ea`）把本轮范围理解成「只许改 `docs/reports/`」，因此结论是「零新增交付、注入超红线、需老大拍板停哪些」。本版按任务书第 2 步执行了真源更新与技能停放，差异如下：

| 项 | 09:05 版 | 本版（实测） |
|---|---|---|
| Spring Boot | 4.1.3 | **4.2.0**（2026-11-19 GA） |
| Redis | 8.10.1 | **8.12.0**（2026-11-22） |
| MCP Java SDK | 2.0.1 / 2.2.0-M1 | **2.2.0**（2026-11-16 GA） |
| Maven | 3.10.1 | **3.10.2**（2026-11-18） |
| 注入预算 | 22,994（红） | **19,867**（绿，停放 11 个） |
| AgentSkills 落库 | `22e59ea`（未落库） | **`729821e`** |

09:05 版里的环境实测（Maven 3.9.16 / Gradle 9.8.0 / JDK 17 默认 / Docker 未运行 / 6 插件未装）经本版复核**属实**，已并入「本月交付—环境实测」与「缺口」。上期勘误两条（Temurin 实为 21.0.11、PATH 默认 17）一并在本版保留。

## 失败记录（如有）

- **飞书未发**：M1（http://127.0.0.1:18085）2026-12-01 09:01 实测连接被拒（Connection refused），按纪律未编造发送结果。
- **Docker compose 全链路未复验**：2026-12-01 09:24 实测 `docker-desktop` 发行版 Stopped、docker CLI 不在 PATH，未擅自启动服务。
- **GitHub REST API 403（rate limit）**：09:03 批量查 releases 全量 403；改用官方 `releases.atom` 与官方站点核对，未影响数据来源。
- **工作区遗留改动**：AgentSkills 仓有 11-23/26 遗留的 8 个技能正文改动与 3 个新增 references，非本任务产出；按任务「add -A」一并入库，已在 commit message 注明。
- **Python 不在 PATH**：`python` 命令不可用，改用 `C:\Windows\py.exe`（3.14.7），脚本行为一致。
