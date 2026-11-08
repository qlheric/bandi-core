# 2026-11 施工记录（java-capability）· 逐轮流水

> 本文件是月度报告的**施工记录**（证据流水），不是月报正文。月报见 [java-capability-2026-11.md](java-capability-2026-11.md)。
> 来源：2026-11-08 由 DSH 在 workagent2 工作区执行、老大逐轮追加；证据（commit 哈希/日志路径）**在 workagent2 / AgentSkills 仓，班底仓不可直接复核**。

## 交付样例工程

- 样例：`G:\workagent2\_acceptance\java-demo`（订单管理后台：分页 / 创建 / 支付状态机 + ProblemDetail 错误码 + Flyway 迁移 + Dockerfile/compose）。

## 逐轮记录

1. **第 1 轮**：`mvn -B -ntp test` → 10 测试通过 / 0 失败 / 2 跳过；`package` 出 **164 MB** Boot 4 fat jar。
2. **第 2 轮**：全上下文装配通过（H2 + JPA + RedisConnectionFactory + Spring AI ChatModel）；2 个真实 MySQL 集成测试在无 Docker 时按设计跳过。
3. **第 3 轮**：依赖审计（OSV 公开库实查）：Boot 4.1.2 / Spring AI 2.0.2 / Lettuce 7.5.2 / mysql-connector-j 9.7.0 / Flyway 12.4.0 ⇒ **已知漏洞 0**；接入 `springdoc-openapi 3.1.1`，`/v3/api-docs` 返回订单契约；测试 **11**；产出可复用审计流水线 `tools/java-upkeep/audit-java-project.ps1`（mvn verify → 依赖清单 → OSV → 凭据扫描 → 报告）。workagent2 `ce26dce`。
4. **第 4 轮**：交付 Runbook 落库 `docs/java-delivery-runbook.md`（需求→选型→计划→TDD→审查→审计→部署→上线检查单）；加分页上限 + actuator 健康检查，测试 **13**；审计脚本复跑 exit 0。workagent2 `0e9fc2a`。
5. **第 5 轮**：交付检查单自动化 `tools/java-upkeep/check-java-delivery.ps1`（17 项全过）；校验错误统一 ProblemDetail + VALIDATION_ERROR；生产配置 `application-prod.yml`。workagent2 `7ba24c7`。
6. **第 6 轮**：真实 MySQL 端到端通过——独立临时 MySQL 8.0.34（3307，无需管理员）跑 prod：Flyway 迁移成功 → `/actuator/health` UP → 创建/分页/支付接口 → 直连 MySQL 核对落库 → OpenAPI 3.1。踩坑：**Boot 4 的 Flyway 必须用 `spring-boot-starter-flyway`**（已回写 version-matrix）。workagent2 `58d1df1`、AgentSkills `b923ffa`。
7. **第 7 轮**：真实 LLM 链路打通——Spring AI 2.0.2 接本机 Ollama（qwen3.5:0.8b），`/api/v1/assistant/chat` 实测返回真实回答；测试 **15**（0 失败 / 2 跳过）；提供双击安装脚本 `install-redis-memurai.cmd` / `install-docker-desktop.cmd`（需 UAC）。workagent2 `3db07fc`、AgentSkills `22e59ea`。
8. **第 8 轮（阻塞确认）**：本机无法无管理员安装 Redis/Docker——Memurai MSI `exit 1603`、`winget --scope user` 报「无适用安装器」、当前进程非管理员；另 3 个低风险只读 DSH 插件待拍板。当时目标在此阻塞。
9. **第 9 轮**：Memurai 安装成功，`PING=PONG`；缓存联调通过——首次查询写 `java-demo:orderPage::…`（TTL=59s）、二次命中、创建订单后 `@CacheEvict` 清空、`/actuator/health` UP；测试 15（0 失败/2 跳过）。Docker 引擎不可达：**WSL2 未安装**。workagent2 `07ab77e`。
10. **第 10 轮（WSL2 根因）**：`wsl --install` 失败真因 = Windows 功能 `Microsoft-Windows-Subsystem-Linux` 与 `VirtualMachinePlatform` 未启用（Win32_OptionalFeature InstallState=1）；安装器改为提权后 DISM 启用两个功能 + `wsl --update` + `--set-default-version 2`，日志落 `tools/java-upkeep/logs/wsl-install-*.log`；新增 `check-java-env.cmd` 自检。workagent2 `53aba55`。
11. **第 11 轮**：WSL2 安装日志核验——DISM 两功能均「操作成功完成」、exit=3010（成功需重启）；重启前 `wsl --update` 报错属预期。RebootPending=True。
12. **第 12 轮（全链路闭环）**：WSL2 官方 MSI 2.7.14 安装成功（SHA256 校验、msiexec exit=0），Docker 引擎 29.9.2 启动；Testcontainers 真集成测试 **15 测试 / 0 失败 / 0 跳过**；`docker compose up` 一键部署通过——mysql/redis healthy、app `/actuator/health` UP、Flyway 迁移、创建/分页/支付、容器内 MySQL 落库核对、Redis 缓存命中、OpenAPI 3.1；验收后 `down -v` 清理。**目标验收标准达成**。

## 机制与脚本修补

- **安装脚本乱码**（第 8 轮补）：首版 UTF-8 无 BOM + 中文导致 cmd 按 GBK 解码乱码；改为「纯 ASCII `.cmd` 包装 + UTF-8 BOM `.ps1`（中文/错误处理/-DryRun 自检）」，`-DryRun` 端到端亲验。workagent2 `3105a35`。
- **实测踩坑（已回写 version-matrix）**：Boot 4 的 `@WebMvcTest` 换包到 `org.springframework.boot.webmvc.test.autoconfigure`；Boot 4 的 Flyway 必须用 `spring-boot-starter-flyway`。
- **未验项（如实记录）**：见月报「缺口与待办」。

## 验收命令（在 workagent2 / AgentSkills 执行）

```bash
mvn -B -ntp test          # 15 测试 / 0 失败 / 0 跳过（Docker 就绪后）
docker compose up -d      # mysql/redis healthy，app /actuator/health UP
```

> 说明：以上命令的仓库与路径都在 workagent2，班底仓无法直接复跑；月报只引用其结论并注明出处。
