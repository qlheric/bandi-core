# 2026-12 月度能力报告 · Java/Spring 开发底座（第 2 期）

> 汇报人：DSH（大脑侧）｜生成时间：2026-12-01 09:05（Asia/Shanghai）｜对象：老大
> 期次：第 2 期（定时任务自动出报首期）。数据窗口：2026-11-08 基线上次落库 → 2026-12-01 09:05。
> 证据口径：三项验收在 AgentSkills 工作区**命令实测**（输出见「验收」）；版本基线**只采官方 release notes**，逐条附出处；班底仓内不可直接复核的项已标注。
> 纪律：查不到官方出处写「未核到」，不许编；失败写「未完成 + 原因 + 时间」，不许静默。

## 一句话

本月能力底座**零新增交付**（停在 11-08）；三项验收 **2 绿 1 红** —— 注入预算 22,994 字符，超 20,000 红线 2,994。

## 本月交付

| 项 | 结果 | 验收 |
|---|---|---|
| 能力底座新增 | **无**。AgentSkills HEAD `22e59ea`、workagent2 HEAD `f1c42d9` 均停在 2026-11-08；11-09 → 12-01 共 23 天无能力底座提交 | `git log --since=2026-11-09` 两边均为空 |
| 本次例行核对（本报告产出） | 三项验收复测 + 版本矩阵 9 行刷新 + 环境实测 4 项 + 上期基线勘误 2 条 | 命令与输出见「验收」及各表 |
| 版本矩阵 | 9 项全部取到官方出处；其中 4 项版本上移：Boot 4.1.2→**4.1.3**、Spring AI 2.0.2→**2.1.0**、LangChain4j 1.23.0→**1.24.1**、Redis 8.2→**8.10.1** | 见「版本基线」 |
| 环境实测 | Maven 3.9.16 / Gradle 9.8.0 在位；JDK 25.0.4.1、21.0.11、17.0.20.1 三套并存；**Docker 引擎未运行**；6 个 Java 插件仍未装 | 见「缺口」4/5 |

> 口径说明：本报告只管「AI 员工能力底座」（技能库 / 工具链 / 插件 / 版本矩阵）。班底仓本身 11 月有大量业务交付（控制台、派活、飞书闭环），不计入本口径，见仓 `git log`。

## 版本基线（本月核对）

| 组件 | 基线 | 出处 |
|---|---|---|
| Spring Boot | **4.1.3**（2026-11-20 GA；同日 4.0.10）。3.5 线 OSS 收在 **3.5.16**（2026-06-25，末版 OSS 补丁） | [4.1.3 发布公告](https://spring.io/blog/2026/11/20/spring-boot-4-1-3-available-now/)；[3.5.16 末版说明](https://spring.io/authors/wilkinsona/) |
| JDK | OpenJDK **25.0.5.1** GA（2026-11-17）；本机实装 25.0.4.1 / 21.0.11 / 17.0.20.1（PATH 默认 17） | [OpenJDK 25u 发布页](https://wiki.openjdk.org/pages/diffpagesbyversion.action?pageId=170131468&originalVersion=16&revisedVersion=22)；本机 `java -version` 实测 |
| Spring AI | **2.1.0 GA** 与 **2.0.3 GA**（2026-11-20）；2.1 构建在 Boot 4.2 上，含 MCP 2026-07-28 无状态支持 | [Spring AI 2.1.0 GA](https://spring.io/blog/2026/11/20/spring-ai-2-1-0-GA-available-now) |
| LangChain4j | **1.24.1** / 1.24.1-beta34（2026-11-26） | [1.24.1 release notes](https://newreleases.io/project/github/langchain4j/langchain4j/release/1.24.1#1) |
| MCP Java SDK | 稳定线 **2.0.1**（2026-08-19，spec 2025-11-25）；**2.2.0-M1** 预发布支持无状态 MCP 2026-07-28（2026-10-15） | [java-sdk releases](https://github.com/modelcontextprotocol/java-sdk/releases) |
| MySQL / PostgreSQL | MySQL **8.4.13 LTS**（2026-10 GA）、9.7.4 LTS；PostgreSQL **19 GA**（2026-11-19），18.7 维护版（2026-11-12） | [MySQL 2026-10 GA](https://blogs.oracle.com/mysql/mysql-october-2026-ga-releases-now-available)；[PG 19 Release Notes](https://www.postgresql.org/docs/current/release-19.html)；[PG 18.7 发布](https://www.postgresql.org/about/news/postgresql-187-1712-1616-1520-1425-and-19-rc-2-released-3442/) |
| Redis | Open Source **8.10.1**（2026-08，含安全修复）/ 8.10.0 GA（2026-07） | [Redis OS 8.10 release notes](https://redis.io/docs/latest/operate/oss_and_stack/stack-with-enterprise/release-notes/redisce/redisos-8.10-release-notes/) |
| Maven / Gradle | Maven **3.10.1**（2026-11-14；本机 3.9.16）；Gradle **9.8.2**（2026-10-19；本机 9.8.0）；Maven 4 仍 RC-7 | [ASF Maven releases](https://projects.apache.org/project.html?maven)；[Gradle releases](https://gradle.org/releases/) |
| Testcontainers | **2.0.5**（2026-04-21，本期未变） | [Maven Central 版本页](https://central.sonatype.com/artifact/org.testcontainers/testcontainers/versions) |

## 缺口与待办（需要老大或环境支持）

1. **注入预算破红线（红）**：22,994 > 20,000，超 **2,994**（+15.2%）。最大五户：`orchestration` 1,011 / `orca-cli` 884 / `archify` 666 / `planning-with-files` 632 / `orca-computer-use` 575（合计 **3,768**）。
   - 移停这 5 个 ⇒ **19,226**（达标）；只移停前 4 个 ⇒ **19,801**（达标）；只移停前 3 个 ⇒ 20,433（**仍超**）。
   - 另有 4 个「目录有、profile 无」的技能被脚本计入：`setup-ts-deep-modules` 213 / `claude-handoff` 118 / `writing-shape` 97 / `loop-me` 92（合计 520）。
   - **需老大拍板停哪些；本轮按纪律未动技能库。**
2. **预算口径待定**：`build-catalog --measure` 按**目录**算（103 个）；`check-drift` 按 **profile 清单**算（dsh 82 个 / 目录实测 86 个）。两边差 4 个技能 —— 先定「预算按目录还是按清单」，20,000 红线才知道对谁算。
3. **check-drift 判绿但报多余**：dsh 侧 4 个、claude 侧 40 个、agents 侧 43 个「目录有但 profile 无」，脚本仍 exit 0。要不要把「多余」升级为红，属口径决策（未擅改脚本）。
4. **Docker 引擎当前未运行**：`wsl -l -v` ⇒ `docker-desktop` = Stopped；`docker version` 报 npipe 连不上。**本期 compose 全链路无法复验** —— 上期「已装通可跑」只在 11-08 当时成立。
5. **6 个 Java DSH 插件 + jdtls 仍未装**：profile 只有 `hindsight` 与 `orca-agent-hooks` 两条；`dsh-lsp-java`、`dsh-dep-vuln-scan`、`dsh-refactor-insight`、`dsh-leak-guard`、`dsh-spring-boot-launcher`、`dsh-ide-database` 均未装。等老大放行后按「先审后装」四步走。
6. **上期基线勘误 2 条**（上期报告未回改，不改历史，在此勘误）：
   - 上期写「Temurin 21.0.13 并装」，实装是 **21.0.11**；
   - 上期写「JDK 25 LTS」，但本机 `JAVA_HOME` 与 PATH 默认仍指 **17.0.20.1**（25 / 21 装了却没上 PATH）⇒ 新进程默认用 17，跑 Boot 4 样例前必须显式切 JDK。
7. **跨工作区证据**（上期缺口 5，未解）：三项验收与版本矩阵实证在 AgentSkills 工作区，班底仓内无法直接复核。

## 下月（2027-01）增量动作

1. 版本矩阵复刷：按本期 9 行口径，只采官方 release notes，逐条附出处；取不到写「未核到」。
2. 注入预算压回 ≤20,000：按老大拍板的停用清单执行 → `build-catalog.py --measure` 复测 → `check-drift.py` 复跑。
3. Docker 复验：引擎起来后跑一次 compose 全链路（mysql/redis healthy + `/actuator/health` UP）；起不来则写「未完成 + 原因 + 时间」。
4. 插件推进：6 个 Java 插件先审后装，jdtls 一并。
5. 决策矩阵按真实使用反馈补条目（MyBatis-Plus / JPA 取舍案例）。

## 验收（三个数）

| 项 | 值 | 口径 |
|---|---|---|
| 技能注入预算 | **22,994 字符 —— 红（红线 20,000，超 2,994）** | `python build-catalog.py --measure` ⇒ exit 0，输出「常驻技能数 = 103 / 注入字符数 = 22994」；2026-12-01 09:03 实测 |
| 真源一致性 | **exit 0 —— 绿** | `python check-drift.py` ⇒ 真源 library 510、dsh-parked 428 全一致；2026-12-01 09:04 实测 |
| 落库 | **AgentSkills `22e59ea`**（2026-11-08 03:31；工作区另有 8 处未提交改动，不计入 sha）；workagent2 `f1c42d9` | `git rev-parse HEAD` |

## 失败记录（如有）

- **未完成：注入预算超红线** —— 22,994 / 20,000，超 2,994。时间 2026-12-01 09:03。原因：本期范围只许改 `docs/reports/`，压预算须移停技能（属改行为），留待老大拍板清单后执行。
- **未完成：Docker compose 全链路复验** —— 时间 2026-12-01 09:06。原因：Docker 引擎未运行（`docker-desktop` 发行版 Stopped），未擅自启动服务。
- **未完成：6 个 Java 插件 + jdtls 安装** —— 时间 2026-12-01。原因：等老大放行（上期即挂起，非本期新阻塞）。

## 施工记录

本期无施工流水；上期基线期逐轮记录见 [changelog-2026-11.md](changelog-2026-11.md)。
