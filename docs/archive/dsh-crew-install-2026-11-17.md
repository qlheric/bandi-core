# DSH Crew 安装与验证记录（2026-11-17）

## 1. 来源与安全审查

- 包：`@ran-sh/dsh-crew@2.2.19`，来源 `https://github.com/Ran-sh/dsh-crew`，MIT。
- 依赖：`@modelcontextprotocol/sdk`、`zod`；无 `preinstall/postinstall/prepare` 脚本。
- 安装动作（已执行）：
  - 全局安装到用户级 prefix `C:\Users\38628\AppData\Roaming\npm`（机器级 `G:\develop\node\node_global` 只读，EPERM）。
  - `dsh-crew install`：建独立 `C:\Users\38628\.config\dsh-crew\harness`、注册 `dsh-crew` profile、3210 hub。
  - 写 Codex Desktop / ZCode / Claude Code 集成、Windows 登录启动。
  - 官方 `web` profile 未改；`desktop attach` 未执行。
- 备份：`G:\DSH-Home\backups\dsh-crew-preinstall-20261117-065941`（codex config / claude settings / desktop patch / startup）。
- 观察：源码未发现凭据外发；网络调用只见 `127.0.0.1:3210`；本地 CLI/git 操作有白名单式路径。
- 结论：装前审查未发现明显恶意行为；它是高权限编排器，已按高风险件记录。

## 2. 安装过程中两个真实问题

1. **首次 install 失败**：Crew 自有 runtime bootstrap 失败；手动执行其等价 `pnpm add --dir ... --ignore-scripts @deepseek-ai/dsh@0.2.0-rc.2` 成功，重跑 `dsh-crew install` 后通过。首轮失败原因未在日志中给出 stderr 尾部，未继续猜。
2. **3080 启动器 LF-only**：`start-dsh-crew.cmd` 是 LF 行尾，cmd.exe 每行吃字；转 CRLF 后 3080 启动。已备份原文件为 `start-dsh-crew.cmd.bak-lf`；这是上游 packaging 缺陷，更新可能复发。

## 3. 运行与 job 验证

- `dsh-crew status`：payload 2.2.19 installed；3210 / 3080 均在监听；Windows startup installed。
- `dsh-crew inspect`：runtime 2.2.19 / DSH 0.2.0-rc.2；health `AVAILABLE`；readiness PASS 5 / NOT_RUN 11。
- Job 1（隔离 worktree，`hub-1-mwjviykq`）：`completed/PASS`，但 `candidate_available=false`、目标仓未改动；说明隔离 job 的结果需要 candidate 回流，当前未验证回流。
- Job 2（shared，`hub-2-mwjvmfgo`）：`completed/PASS`，目标仓实际改动；独立复跑 `node --test` **3 pass / 0 fail**；diff 仅 `math.js`、`math.test.js`。
- 模型选择：两条均为 `deepseek-official / deepseek-v4-flash / legacy-strict`，不是 Opus；需要在 3210 Settings 里配 Worker/Reviewer model priority。

## 4. 凭证与启动

- Crew 自有 runtime 不读取官方 `~/.dsh` 的凭据；首次 job 因缺 `DEEPSEEK_API_KEY` 失败。
- 已把 `DEEPSEEK_API_KEY` 写入**用户级环境变量**（长度 35，未回显），供登录启动项继承；当前 watcher 也已注入。
- 这不是 Crew 面板的 credential store；如要更干净的凭据管理，应在 3210 Settings 配 provider，而不是依赖用户环境变量。

## 5. 卸载 / 回滚

```powershell
dsh-crew uninstall
# 恢复宿主配置备份（Codex / Claude / desktop patch / startup）：
# G:\DSH-Home\backups\dsh-crew-preinstall-20261117-065941
```

卸载保留 `~/.config/dsh-crew` 的 config/credentials；如需全清再用 `dsh-crew uninstall --purge`（会删配置，慎用）。

## 6. 结论

dsh-crew 已可用：3210 hub、3080 前端、Worker job、shared 改动与测试均验证。**默认隔离 job 的 candidate 回流仍是未验证项**；正式接管班底前，先在隔离 profile 用 shared/显式 candidate 跑一条真实任务，并把 Worker 模型改成期望的 Opus。 


## 7. 卸载（2026-11-17 07:30）

按“Orca 只做执行/监控看板，班底掌握任务真源”的决定，dsh-crew 不承担班底看板职责，已卸载：

- `dsh-crew desktop detach`：移除桌面 bridge。
- `dsh-crew uninstall --purge`：移除 3210 profile/payload、Codex/ZCode/Claude 集成、Windows 登录启动、Crew 配置。
- `npm uninstall -g --prefix C:\Users\38628\AppData\Roaming\npm @ran-sh/dsh-crew`：移除全局 CLI。
- 停止 3210/3080 进程，删除 `C:\Users\38628\.config\dsh-crew` 残留、用户级 `DEEPSEEK_API_KEY`（本条安装时临时写入）、临时 review 副本。
- 宿主配置备份仍保留：`G:\DSH-Home\backups\dsh-crew-preinstall-20261117-065941`；Codex/Claude 配置中已无 dsh-crew/ds-worker/ds-reviewer 命中。
- 当前 3210/3080 无监听，`dsh-crew` 命令不存在。

后续按 A 方案评估 Orca；在未完成装前审查前不安装。
