# 2026-12 月度能力报告 · Java/Spring 开发底座（第 2 期）

> 汇报人：DSH（大脑侧）｜生成 2026-12-01 09:05，补正 09:30（Asia/Shanghai）｜对象：老大
> 期次：第 2 期（定时任务自动出报首期）。数据窗口：2026-11-08 基线 → 2026-12-01 09:30。
> 证据口径：三项验收**命令实测**并附时间；版本基线只采官方 release notes，逐条附出处；插件结论为**两轮独立源码审查**（本会话 + 独立第二视角），逐条带 `file:line`。
> 纪律：查不到官方出处写「未核到」；失败写「未完成 + 原因 + 时间」，不编。

## 一句话

本月底座**零新增交付**（停在 11-08）；三项验收**全绿** —— 注入 18,604 字符（≤20,000）、`check-drift` exit 0、AgentSkills `8e3084c`。同一窗口停 2 个 Orca 系技能、装 2 个经过审查的插件、驳回 3 个。

## 本月交付

| 项 | 结果 | 验收 |
|---|---|---|
| 能力底座新增 | **无**。AgentSkills / workagent2 的底座提交停在 2026-11-08（11-09 → 12-01 共 23 天） | `git log --since=2026-11-09` 为空 |
| 版本矩阵（12-01 复核） | 9 行全部取到官方出处；4 项换线：Boot 4.1.2→**4.2.0**、Spring AI 2.0.2→**2.1.0**、MCP SDK 2.0.1→**2.2.0**（无状态 MCP 2026-07-28）、Redis 8.2→**8.12** | 见「版本基线」 |
| 注入预算（红→绿） | 09:03 初测 **22,994**（超红线）；现 **18,604 / 91 常驻**。变化来自：并行会话 `729821e` 停 11 个 + 本会话停 Orca 系 2 个 − 恢复 `planning-with-files` | `build-catalog.py --measure` |
| Orca 系停放 | `orchestration`、`orca-cli` 移入停放池（`skills-parked/D-dsh机制/`，仍可 `read` 到），提交 `0d21071` | 两个 junction 指向真源、SKILL.md 可读 |
| 误停回滚 | 并行提交把 `planning-with-files` 一并停放了（与老大 12-01 口径「最近没用≠不会用」冲突）⇒ 已恢复常驻，提交 `8e3084c` | 注入目录重新出现该技能 |
| Java 插件审查 + 安装 | 6 件逐个过四步口径：**装 2**（`dsh-leak-guard` 0.1.1、`dsh-refactor-insight` 0.2.0）、**已装 1**（`dsh-dep-vuln-scan` 0.1.2，上期就有）、**不装 3**（下节给原因） | 装后亲验：`leak_guard` 实际扫 `docs/reports`（10 文件 / 0 发现）；`refactor-insight` 已出现在注入技能表 |

## 插件审查结论（四步口径，逐条带证据）

| 插件 | 结论 | 依据（源码级） |
|---|---|---|
| `dsh-leak-guard` 0.1.1 | **已装** | 零依赖、无 spawn/无网络（`lib/` 内 `fetch`/`net` 0 命中）；只读传入路径、不跟符号链接（`scanner.js:225`）、跳过 `node_modules`/`.git`、单文件 ≤1MB；无 install 钩子。**注意**：它"不上传"成立，但脱敏后的前 6 字符+路径+行号会进模型上下文（`lib/index.js:60`），等于随会话出本机 |
| `dsh-refactor-insight` 0.2.0 | **已装** | 仅注册自带 `skills/`（`plugin/index.js:24-31`）；无 spawn、无服务、无下载；脚本无网络无写盘；仅一条 `prepublishOnly`。其静态 import 的 `FileSystemSkillProvider` 已在本机 app 包内核实存在 |
| `dsh-dep-vuln-scan` 0.1.2 | **上期已装** | 桌面 profile 里在列、`dep_vuln_scan` 工具可用（本期初稿误写"6 件均未装"，已勘误） |
| `dsh-lsp-java` 0.1.0 | **不装** | ① 包内**无 `lib/` 产物**（只有 `src/*.ts`，main 指向 `lib/index.js`）⇒ 装上也 `MODULE_NOT_FOUND`；② peer 与 `dsh.compatibility` 上限 `<0.2.0-0`，与 DSH 0.2.2-rc.5 不兼容（`package.json:47,71-78`）；③ 本机未装 `@deepseek-ai/dsh-lsp(-stdio)`，npm 上最高仅 0.0.1-rc.x |
| `dsh-spring-boot-launcher` 0.1.2 | **不装** | 起服务/停服务全程 `FULL_ACCESS_POLICY = { mode: "danger-full-access" }`（`index.js:45`，用于 1206/2002/2221/2314/2335 行）——**绕过会话沙箱**；`cmd.exe /d /s /c` 拼接路径与 `jvmArguments`（`index.js:816,663`）有注入面；`ws` 依赖只在 `profiles/desktop/node_modules`，其自探四个根全部失败 |
| `dsh-ide-database` 0.4.0 | **不装** | ① 数据库密码以 **base64**（可逆非加密）落 `secrets.json`（`secrets.js:77`），`0o600/0o700` 在 Windows 无效（`:51-56` 自承）；② 路由直接挂 DSH webServer 且 **handler 内无认证**（`lib/host/index.js:41`）；③ 下载 JRE 不验 hash/签名（`jre.js:227`）后落成 `bin/java.exe` |

**jdtls**：未装。它是 `dsh-lsp-java` 的消费者，而后者载入必败（见上），装了没有使用方 —— 等 lsp 插件适配 0.2 线再一并装。

## 版本基线（本月核对）

| 组件 | 基线 | 出处 |
|---|---|---|
| Spring Boot | **4.2.0**（2026-11-27 前后 GA，11-30 发布派对）；上一补丁 4.1.3（11-20）。3.5 线 OSS 收在 3.5.16（2026-06-25） | [4.2 发布派对公告](https://spring.io/blog/2026/11/30/spring-office-hours-podcast-S5E31)；[4.1.3 公告](https://spring.io/blog/2026/11/20/spring-boot-4-1-3-available-now/) |
| JDK | OpenJDK **25.0.5.1** GA（2026-11-17）；本机实装 25.0.4.1 / 21.0.11 / 17.0.20.1（**PATH 默认仍是 17**） | [OpenJDK 25u 发布页](https://wiki.openjdk.org/pages/diffpagesbyversion.action?pageId=170131468&originalVersion=16&revisedVersion=22)；本机 `java -version` |
| Spring AI | **2.1.0 GA** 与 2.0.3 GA（2026-11-20）；2.1 构建在 Boot 4.2 上 | [Spring AI 2.1.0 GA](https://spring.io/blog/2026/11/20/spring-ai-2-1-0-GA-available-now) |
| LangChain4j | **1.24.1** / 1.24.1-beta34（2026-11-26） | [1.24.1 release](https://newreleases.io/project/github/langchain4j/langchain4j/release/1.24.1#1) |
| MCP Java SDK | **2.2.0**（2026-11-16，支持无状态 MCP 2026-07-28；旧 2.0.x 线 2.0.1 不变） | [java-sdk v2.2.0](https://github.com/modelcontextprotocol/java-sdk/releases) |
| MySQL / PostgreSQL | MySQL **8.4.13 LTS**（2026-10）、9.7.4 LTS；PostgreSQL **19.0 GA**（2026-11-19），18.7 维护版（11-12） | [MySQL 2026-10 GA](https://blogs.oracle.com/mysql/mysql-october-2026-ga-releases-now-available)；[PG 19 Release Notes](https://www.postgresql.org/docs/current/release-19.html) |
| Redis | Open Source **8.12.0 GA**（2026-11-22，含安全修复：压缩位图、集合成员过期） | [Redis OS 8.12 release notes](https://redis.io/docs/latest/develop/whats-new/8-12/) |
| Maven / Gradle | Maven **3.10.2**（2026-11-18；本机 3.9.16）；Gradle **9.9.3**（2026-12-01 补丁，9.9.0 于 11-27；本机 9.8.0） | [Maven Releases History](https://maven.apache.org/docs/history.html)；[Gradle Release Notes](https://docs.gradle.org/current/release-notes.html) |
| Testcontainers | **2.0.5**（2026-04-21，本期未变） | [Maven Central 版本页](https://central.sonatype.com/artifact/org.testcontainers/testcontainers/versions) |

## 缺口与待办（需要老大或环境支持）

1. **三个被驳回的插件 —— 老大 2026-12-01 已拍板：都不装**（本轮按建议处理，未装；已核 profile 的 `dependencies` / `bundles` / `node_modules` 三处均无残留）：
   - `spring-boot-launcher`：要它就得接受**子进程绕过沙箱**（`danger-full-access` 写死在代码里，`index.js:45`）。将来若确实要"一键起服务"，只走"单件 + 打补丁收紧"路线，不整包装。
   - `ide-database`：DB 密码 base64 落盘 + 无认证路由 ⇒ 等于把库凭据交给任何能碰到 DSH 端口的人。
   - `lsp-java`：无解，等上游出 0.2 线产物；不是我们能修的。
2. **Docker 引擎未运行 —— 老大 2026-12-01 已定：暂时先不做**。`wsl -l -v` ⇒ `docker-desktop` Stopped；`docker version` 报 npipe 连不上 ⇒ compose 全链路本期未复验（上期"可跑"只在 11-08 当时成立）。不再列为待办，需要时再起。
3. **基线勘误 2 条**（上期报告不回改，在此勘误）：① Temurin 实装 **21.0.11**（非 21.0.13）；② 本机 `JAVA_HOME`/PATH 默认仍指 **17.0.20.1**，25/21 装了没上 PATH ⇒ 新进程默认跑 17，跑 Boot 4 前必须显式切。
4. **并行会话撞车 —— 已落成制度**（2026-12-01，AgentSkills `a21540d`）：新增 `scripts/check-parallel-writes.py`，动技能目录前必跑，**exit 0 才动手 / exit 2 有人在改先看清 / exit 3 未评估不许当安全**；配套"撞车不回滚对方决定""只 add 自己的文件"。README 已写进「并发写保护」一节。
5. **跨工作区证据**：三项验收与插件源码证据在 AgentSkills / workagent2，班底仓内不可直接复核（上期缺口的延续）。

## 下月（2027-01）增量动作

1. 版本矩阵复刷（本期 9 行口径，只采官方 release notes）。
2. 被驳回插件：**已定不装**（2026-12-01 拍板），只跟踪上游是否改：`spring-boot-launcher` 撤掉沙箱绕过、`ide-database` 加认证+真加密、`lsp-java` 出 0.2 线产物；三条都不再由本侧推动，出条件再走审查，不出就维持现状。
3. Docker 复验：**按老大 12-01 决定暂不做**；需要起服务/跑 compose 时再复验，届时起不来照旧写「未完成 + 原因 + 时间」。
4. 真源一致性口径收口：`check-drift` 目前对「目录有但 profile 无」仍判绿（本期 dsh 4 / claude 38 / agents 41），要不要升级为红属口径决策。
5. 决策矩阵按真实使用反馈补条目（MyBatis-Plus / JPA 取舍）。

## 验收（三个数 · 终值）

| 项 | 值 | 口径 |
|---|---|---|
| 技能注入预算 | **18,604 字符 ── 绿**（红线 20,000） | `python build-catalog.py --measure` ⇒ 常驻 91 / 18,604；09:26 实测（初测 09:03 为 22,994，见交付表） |
| 真源一致性 | **exit 0 ── 绿** | `python check-drift.py`；09:26 实测（library 516 技能 / 停放 440 全一致） |
| 落库 | **AgentSkills `8e3084c`**（本会话两笔：`0d21071` 停放 Orca 系、`8e3084c` 恢复 planning-with-files）；同日并行 `729821e`；workagent2 `f1c42d9` | `git log --oneline -3` |

## 失败记录（如有）

- **未装：`dsh-lsp-java` + jdtls** —— 时间 2026-12-01 09:30。原因：包内无构建产物（`lib/` 缺失）+ peer 上限 `<0.2.0-0` 与本机 DSH 0.2.2-rc.5 不兼容；jdtls 无消费者。
- **未装：`dsh-spring-boot-launcher`** —— 时间 09:30。原因：子进程固定 `danger-full-access` 绕过沙箱；`ws` 依赖解析失败；`cmd.exe` 拼接有注入面。
- **未装：`dsh-ide-database`** —— 时间 09:30。原因：密码以 base64（可逆）落盘、Windows 权限位无效、路由无认证、JRE 下载不验签。
- **未复验：Docker compose 全链路** —— 时间 09:06。原因：引擎未运行（`docker-desktop` Stopped），未擅自启动服务。

## 施工记录

本期无逐轮流水；上期基线期记录见 [changelog-2026-11.md](changelog-2026-11.md)。
