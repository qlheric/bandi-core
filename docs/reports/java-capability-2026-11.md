# 2026-11 月度能力报告 · Java/Spring 开发底座（首版）

> 汇报人：DSH（大脑侧）｜生成时间：2026-11-08｜对象：老大
> 期次说明：**本期是基线期**（11-08 当日把底座从 0 搭到全链路验收），不是完整自然月；2026-12-01 起由定时任务按月出综合报告。
> 证据口径：交付证据在 **workagent2 / AgentSkills** 两个工作区（commit 哈希、日志路径），**班底仓不能直接复核**；本报告引用其结论，逐轮细节见 [施工记录](changelog-2026-11.md)。
> 纪律：查不到官方出处的版本写「未核到」，不许编；失败写「未完成 + 原因 + 时间」。

## 一句话

「看原型图/需求文档就知道用什么实现」已落成技能 `stack-decider`；123 个 Java/AI 技能入仓、JDK21 + Maven 装好，并在样例工程上跑通 **MySQL→Redis→Docker/Compose→Spring AI 真实 LLM** 全链路验收（15 测试 / 0 失败 / 0 跳过）。

## 本月交付

| 项 | 结果 | 验收 |
|---|---|---|
| 需求→技术选型技能 `stack-decider` | 自研：SKILL.md + 5 份 references（决策矩阵/版本矩阵/AI 栈/交付栈/产物模板）+ 2 个 worked example | 可加载、有样例 |
| Java/AI 技能包入仓 | decebals Java 18、Dancan254 Spring 17、developer-kit 45、Redis 官方 14、LangChain 官方 22、prd-writer | 技能库 508（常驻 82 / 停放 426） |
| 工具链 | Temurin JDK 21.0.13 + Maven 3.9.16（用户级环境变量） | 新进程 `java -version` / `mvn -v` 实测通过 |
| 样例工程全链路 | 订单后台：分页/创建/支付状态机、ProblemDetail、Flyway、OpenAPI 3.1、Redis 缓存、Spring AI 接 Ollama | `mvn test` **15/0/0**；`docker compose up` mysql/redis healthy、`/actuator/health` UP |
| 可复用流水线 | `audit-java-project.ps1`（mvn verify→依赖清单→OSV→凭据扫描→报告）、`check-java-delivery.ps1`（17 项） | 对样例实测通过 |
| 依赖审计 | Boot 4.1.2 / Spring AI 2.0.2 / Lettuce 7.5.2 / mysql-connector-j 9.7.0 / Flyway 12.4.0 | OSV 公开库：已知漏洞 **0** |

## 版本基线（本月核对）

| 组件 | 基线 | 出处 |
|---|---|---|
| Spring Boot | **4.1.2**（2026-10-22；3.5 开源支持 2026-06-30 结束） | [spring.io 发布公告](https://spring.io/blog/2026/10/23/spring-boot-4-1-2-available-now) |
| JDK | 25 LTS（本机 25.0.4.1）；保守线 Temurin 21.0.13 已并装 | 本机 `java -version` 实测 |
| Spring AI | **2.0.2**（Boot4）/ 1.1.8（Boot3.5） | [Spring AI 项目页](https://spring.io/projects/spring-ai) |
| LangChain4j | 1.23.0（boot4 starter 1.23.0-beta33） | [LangChain4j releases](https://github.com/langchain4j/langchain4j/releases) |
| MCP Java SDK | 2.0.1（spec 2025-11-25） | [java-sdk CHANGELOG](https://github.com/modelcontextprotocol/java-sdk/blob/main/CHANGELOG.md) |
| MySQL / PostgreSQL | 8.4 LTS / 18（8.0 已于 2026-04 EOL） | [MySQL 8.4 LTS 说明](https://scalingo.com/blog/mysql-8-4-is-now-available) / PostgreSQL 18 **未核到** |
| Redis | Open Source 8.2（Valkey 9.1.3 备选） | [Redis OSS 8.2（AWS Marketplace 公告）](https://redis.io/blog/redis-oss-is-now-available-on-aws-marketplace.md) |
| Maven / Gradle | 3.9.16（本机实测）/ Gradle 9.9 **未核到** | Maven 本机实测；Maven 4 仍 RC，不用 |
| Testcontainers | 2.0.5（2.0 线；模块/包名有变） | [Testcontainers 2.0.5](https://newreleases.io/project/github/testcontainers/testcontainers-java/release/2.0.5) |
| springdoc | 3.1.1（Boot 4 线）/ 2.9.1（Boot 3） | [springdoc.org](https://springdoc.org/) |

## 缺口与待办（需要老大或环境支持）

1. **Docker Desktop / WSL2**：本期已装通（WSL2 官方 MSI + DISM 启用两功能 + 重启），engine 29.9.2 可跑；换机需重做一次（脚本已备：`install-wsl2.cmd` / `install-docker-desktop.cmd`）。
2. **jdtls**：未装，`dsh-lsp-java` 装了才有用。
3. **DSH Java 插件**：`dsh-lsp-java`、`dsh-dep-vuln-scan`、`dsh-refactor-insight`、`dsh-leak-guard`、`dsh-spring-boot-launcher`、`dsh-ide-database` —— 等老大放行后按「先审后装」四步走。
4. **Boot 3.5 项目**：Dancan254 技能包按 Boot 4 写；Boot 3.5 须按 `stack-decider/references/version-matrix.md` 降级（每个迁入技能头部已标注）。
5. **跨工作区证据**：本报告证据在 workagent2 / AgentSkills；若要求班底仓内可复核，需把证据摘要落 `docs/reports/evidence/`（待定）。

## 下月（2026-12）增量动作

1. 版本矩阵刷新：Spring Boot / Spring AI / LangChain4j / MCP SDK / Nacos / Redis / MySQL / Testcontainers，只采官方 release notes，逐条附出处。
2. 决策矩阵按真实使用反馈补条目（例如 MyBatis-Plus / JPA 取舍案例）。
3. 技能包维护：跟踪上游更新（decebals / Dancan254 / developer-kit / redis / langchain），有新版则重放并 diff；过期条目移到停放池。
4. 环境推进：jdtls / Java 插件就绪后补跑「Spring Boot + MySQL + Redis + Spring AI 最小项目全链路验收」。
5. 新增 DSH 插件安装记录（清单 + 权限审计结论）。

## 验收（三个数）

| 项 | 值 | 口径 |
|---|---|---|
| 技能注入预算 | **19,745 字符**（≤20,000） | `build-catalog.py --measure`（AgentSkills 仓） |
| 真源一致性 | **exit 0** | `check-drift.py`（AgentSkills 仓） |
| 落库 | AgentSkills commit `e4f80db` / `606ae2e` / `a41b90a`；workagent2 `3105a35` 等 | 各自 `git log` |

> 三个数由 AgentSkills 工作区产出，班底仓不复跑；如需班底仓内可核，按「缺口 5」补证据落库。

## 施工记录

逐轮施工流水（12 轮 + 脚本修补 + 未验项）已移至 [changelog-2026-11.md](changelog-2026-11.md)，本报告只保留综合结论。
