# 2026-11 月度能力报告 · Java/Spring 开发底座（首版）

> 汇报人：DSH（大脑侧）｜生成时间：2026-11-08 03:05｜对象：老大
> 机制：自本月起，每月 1 日 09:00 自动增量更新并出本报告；失败必须写「未完成 + 原因 + 时间」，不许编。

## 一句话

老大要的「看原型图/需求文档就知道用什么实现」已经落成技能 `stack-decider`，并把 123 个 Java/AI 第三方技能收进技能库、把 JDK21 + Maven 装到本机；下月起自动每月增量更新。

## 本月交付

| 项 | 结果 | 验收 |
|---|---|---|
| 需求→技术选型技能 `stack-decider` | 自研：SKILL.md + 5 份 references（决策矩阵/版本矩阵/AI 栈/交付栈/产物模板）+ 2 个 worked example | skill 工具可加载；见 DSH 记录 |
| Java/AI 技能包入仓 | decebals Java 18、Dancan254 Spring 17、developer-kit 45、Redis 官方 14、LangChain 官方 22、prd-writer | 技能库 508 个；常驻 82 / 停放 426 |
| 注入预算 | 19,745 字符（≤20,000） | `build-catalog.py --measure` |
| 工具链 | Temurin JDK 21.0.13 + Maven 3.9.16，写用户环境变量 | 新进程 `java -version` / `mvn -v` 亲验通过 |
| 一致性 | 真源与各 agent 目录一致 | `check-drift.py` exit 0 |
| 落库 | AgentSkills commit e4f80db / 606ae2e / a41b90a | git log 可查 |

## 版本基线（本月核对）

| 组件 | 基线 | 备注 |
|---|---|---|
| Spring Boot | **4.1.2**（2026-10-22） | ⚠️ 3.5 开源支持 2026-06-30 已结束 |
| JDK | 25 LTS（21 LTS 保守） | Boot 3.5 支持 17–25 |
| Spring Cloud / SCA | 2025.1 / 2025.1.x | Nacos 3.2.4、Sentinel 1.8.10、Seata 2.5.0 |
| Spring AI | **2.0.2**（Boot4）/ 1.1.8（Boot3.5） | 坐标按 BOM 解析，2.0 工具执行移到 ToolCallingAdvisor |
| LangChain4j | 1.23.0（boot4 starter 1.23.0-beta33） | 声明式 AiServices |
| MCP Java SDK | 2.0.1 | spec 2025-11-25 |
| MySQL / PostgreSQL | 8.4 LTS / 18 | MySQL 8.0 已 EOL（2026-04） |
| Redis | 8.2（Valkey 9.1.3 备选） | Redisson 3.52 |
| Maven / Gradle | 3.9.16 / 9.9 | Maven 4 仍 RC，不用 |
| Testcontainers | 2.0.x（模块/包改名） | 需 Docker |
| springdoc | 3.1.1（Boot4）/ 2.9.1（Boot3） | Knife4j 4.5 无 Boot4 starter |

## 缺口与待办（需要老大或环境支持）

1. **Redis**：Memurai 安装因非管理员失败（MSI exit 1603），需 UAC 或 Docker；当前无 6379。
2. **Docker Desktop**：未装（Testcontainers 集成测试与容器化部署的前提），需管理员/UAC。
3. **jdtls**：未装，`dsh-lsp-java` 装了才有用。
4. **DSH Java 插件**：`dsh-lsp-java`、`dsh-dep-vuln-scan`、`dsh-refactor-insight`、`dsh-leak-guard`、`dsh-spring-boot-launcher`、`dsh-ide-database` —— 等老大放行后按「先审后装」四步走。
5. **Boot 4 适配**：Dancan254 技能包按 Spring Boot 4 写；Boot 3.5 项目须按 `stack-decider/references/version-matrix.md` 降级（已在每个迁入技能头部标注）。

## 下月（2026-12）增量动作

1. 版本矩阵刷新：Spring Boot / Spring AI / LangChain4j / MCP SDK / Nacos / Redis / MySQL / Testcontainers，只采官方 release notes，逐条附出处。
2. 决策矩阵按本月真实使用反馈补条目（例如实际用到的 MyBatis-Plus / JPA 取舍案例）。
3. 技能包维护：跟踪上游更新（decebals / Dancan254 / developer-kit / redis / langchain），有新版则重放并 diff；过期条目移到停放池。
4. 环境推进：Redis/Docker/jdtls 就绪后，补跑「Spring Boot + MySQL + Redis + Spring AI 最小项目全链路验收」。
5. 若本月新增 DSH 插件安装，记录插件清单与权限审计结论。

## 11-08 追加：验收样例跑通（P0 证据）

- 样例工程：`G:\workagent2\_acceptance\java-demo`（订单管理后台：分页/创建/支付状态机 + ProblemDetail 错误码 + Flyway 迁移 + Dockerfile/compose）。
- `mvn -B -ntp test` → **10 测试通过、0 失败、2 跳过**（第二轮：全上下文 H2+JPA+RedisConnectionFactory+Spring AI ChatModel 装配通过；2 个真实 MySQL 集成测试按设计在无 Docker 时跳过），`package` 出 **164 MB** Boot 4 fat jar。
- 依赖审计（OSV API 实查）：Boot 4.1.2 / Spring AI 2.0.2 / Lettuce 7.5.2 / mysql-connector-j 9.7.0 / Flyway 12.4.0 —— **已知漏洞 0**（OSV 公开库口径）。
- 第三轮：`springdoc-openapi 3.1.1`（Boot 4 线）接入并验证 `/v3/api-docs` 返回订单契约 → 测试数 **11**（0 失败/2 跳过）；产出可复用审计流水线 `tools/java-upkeep/audit-java-project.ps1`（mvn verify → 依赖清单 → OSV → 凭据扫描 → 报告），对样例实测通过。workagent2 commit `ce26dce`。
- 第四轮：交付 Runbook 落库 `docs/java-delivery-runbook.md`（需求→选型→计划→TDD→审查→审计→部署→上线检查单的固定动作与判据）；按审查建议加分页上限 + actuator 健康检查，测试增至 **13**（0 失败/2 跳过），审计脚本复跑 exit 0；workagent2 commit `0e9fc2a`。
- 第五轮：交付检查单自动化 `tools/java-upkeep/check-java-delivery.ps1`（17 项检查全过）、校验错误统一 ProblemDetail+VALIDATION_ERROR、生产配置 application-prod.yml；workagent2 commit `7ba24c7`。
- 第六轮：**真实 MySQL 端到端验证通过**——独立临时 MySQL 8.0.34（3307，无需管理员）上跑 prod：Flyway 迁移成功 → `/actuator/health` UP → 创建/分页/支付接口 → 直连 MySQL 核对落库 → `/v3/api-docs` OpenAPI 3.1；实测出 Boot 4 断崖「Flyway 必须用 `spring-boot-starter-flyway`」，已回写 version-matrix。workagent2 `58d1df1`、AgentSkills `b923ffa`。剩：Redis 实例（需管理员/Docker）、真实 LLM 调用（无 key）、容器部署。
- 第七轮：**真实 LLM 链路打通**——Spring AI 2.0.2 接本机 Ollama（qwen3.5:0.8b），`/api/v1/assistant/chat` 实测返回真实回答；测试增至 **15**（0 失败/2 跳过）；提供双击安装脚本 `install-redis-memurai.cmd` / `install-docker-desktop.cmd`（需 UAC）。workagent2 `3db07fc`、AgentSkills `22e59ea`。剩：Redis 实例与 Docker 部署（脚本已备好，等单击）。
- 第八轮（阻塞确认）：本机无法无管理员安装 Redis/Docker——Memurai MSI `exit 1603`、`winget --scope user` 报「无适用安装器」、当前进程非管理员；另 3 个低风险只读 DSH 插件待拍板。**目标在此阻塞**；解阻塞仅需：双击两个安装脚本 + 回一句「插件装」。
- 实测依赖：Boot 4.1.2（`spring-boot-starter-webmvc`）、Spring AI 2.0.2、Lettuce 7.5.2、Flyway、MySQL 驱动。
- 实测踩坑并已写回 version-matrix：**Boot 4 的 `@WebMvcTest` 换包**（`org.springframework.boot.webmvc.test.autoconfigure`）；**Flyway 必须 `spring-boot-starter-flyway`**。
- 未验：Redis 实例（需管理员）、Docker/Testcontainers（需管理员）；真实 LLM 已用本机 Ollama 验证通过。
- 插件审查：6 个 Java 相关社区插件已出报告（`G:\workagent2\docs\plugin-audit-java-2026-11.md`），3 个低风险只读件待老大拍板后安装。

## 月度机制（钉死）

- **时间**：每月 1 日 09:00（Asia/Shanghai），由 DSH 定时任务执行。
- **报告路径**：`G:\Agentwork_v2\docs\reports\java-capability-YYYY-MM.md`，同时在 `docs/reports/README.md` 追加索引行。
- **纪律**：查不到官方出处的版本写「未核到」，不许编；失败写「未完成 + 原因 + 时间」。
- **验收**：`build-catalog.py --measure` ≤20,000、`check-drift.py` exit 0、AgentSkills 有 commit；报告里附这三个数。
- 第八轮补：两个安装脚本首版 UTF-8 无 BOM + 中文导致 cmd 按 GBK 解码乱码；已改为「纯 ASCII .cmd 包装 + UTF-8 BOM .ps1（中文/错误处理/-DryRun 自检）」，`-DryRun` 端到端亲验通过，workagent2 commit `3105a35`。
- 第九轮（Redis 通）：Memurai 已装并 `PING=PONG`；缓存联调通过——首次查询写 `java-demo:orderPage::...`（TTL=59s）、二次查询命中、创建订单后 `@CacheEvict` 清空、`/actuator/health` UP；测试 15（0 失败/2 跳过）。Docker Desktop 已装但引擎不可达：**WSL2 未安装**（需管理员 `wsl --install` + 重启），已备 `install-wsl2.cmd` 双击脚本；Testcontainers/compose 待此。workagent2 `07ab77e`。
- 第十轮（WSL2 根因）：`wsl --install` 没装上的真实原因 = Windows 功能 `Microsoft-Windows-Subsystem-Linux` 与 `VirtualMachinePlatform` 均为未启用（Win32_OptionalFeature InstallState=1），自动安装没启用功能；已把安装器改成提权后 **DISM 启用两个功能 + `wsl --update` + `wsl --set-default-version 2`**，日志落 `tools/java-upkeep/logs/wsl-install-*.log`，装完重启即可；新增 `check-java-env.cmd` 自检（JDK/Maven/Redis/MySQL/Docker/WSL/重启状态）。workagent2 `53aba55`。
- 第十一轮：WSL2 安装日志核验——DISM 启用 `Microsoft-Windows-Subsystem-Linux` 与 `VirtualMachinePlatform` 均「操作成功完成」、exit=3010（成功、需重启）；`wsl --update` / `--set-default-version 2` 在重启前报错属预期。RebootPending=True，待重启后启动 Docker Desktop 即可。日志：`tools/java-upkeep/logs/wsl-install-20261108-040825.log`。
- 第十二轮（全链路闭环）：WSL2 官方 MSI 2.7.14 安装成功（SHA256 校验、msiexec exit=0），Docker 引擎 29.9.2 启动；Testcontainers 真集成测试 **15 测试/0 失败/0 跳过**；`docker compose up` 一键部署通过——mysql/redis healthy、app `/actuator/health` UP、Flyway 迁移、创建/分页/支付、容器内 MySQL 落库核对、Redis 缓存命中、OpenAPI 3.1；验收后 down -v 清理。workagent2 待提交（Dockerfile/compose/evidence）。**目标验收标准已达成**。
