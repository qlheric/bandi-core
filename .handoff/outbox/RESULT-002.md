# RESULT-002　对应：老大口头单「推远端 + 系统项目建仓 + 装 claudecode 子智能体」

| 项 | 值 |
|---|---|
| 执行 | DSH（脑） |
| 日期 | 2026-11-04 |
| 结论 | **完成**（4 件事：点将台推送 / V2 建仓并推送 / 插件装好并配 cc14opus5.5 / 线路亲验） |
| 遗留 | 子智能体工具 `subagent_claude_code` **要下一个请求才进工具目录**（本 turn 开始时插件还没装完） |

## 1. 做了什么

### 1.1 点将台推远端（`github.com/qlheric/DJT`）

- 首次 push 被拒：远端有 12 个我没有的提交（`desktop/` Tauri 线，Cursor 动手）⇒ **先 fetch 再 merge**（库规「不改写历史」，不 rebase）。
- 核对：远端 12 提交全在 `desktop/**`，与我改的 7 个制度件**零重叠** ⇒ merge 无冲突。
- 结果：`c61eec0..c9adda2 master -> master`，`## master...origin/master` 已同步。

### 1.2 系统项目建 GitHub 仓

- `gh` 未装 ⇒ 走 REST API（凭据从 Git Credential Manager 取，**未回显**）。
- 建 `qlheric/agentwork-v2`（**private**），本地挂 `origin` 并推 `master`（4 提交）。
- 注意：`gh` 未安装，后续要 PR/issue 得先装。

### 1.3 claudecode 子智能体插件

| 项 | 值 |
|---|---|
| 包 | `@deepseek-ai/dsh-subagent-claude-code@0.2.1-rc.5`（官方，peer 与内核 0.2.1-rc.5 完全匹配） |
| 装法 | `dsh plugin --profile web add @deepseek-ai/dsh-subagent-claude-code@0.2.1-rc.5` |
| 装前审查 | 无 install/postinstall 生命周期脚本；不读会话/凭据（原生 Claude 设置仍权威）；按需起 CLI，**不回落 host `claude`**；一次性执行不留子会话 |
| 结果 | 已进 `dsh.profile.bundles`；`--dump-config` 可见 `subagent-claude-code` + `tool-subagent-claude-code` 两行；包与 `@anthropic-ai/claude-agent-sdk@0.3.263` 均已落 node_modules |

**踩到的坑（已解，写进交接件 §十一）**：profile 装在 junction 路径下 ——
`C:\Users\38628\.dsh` 是到 `G:\DSH-Home` 的 junction，而 pnpm 认 realpath：
`node_modules/.modules.yaml` 记的 `virtualStoreDir` 是 C:、pnpm 现在按 G: 比对 ⇒ `ERR_PNPM_UNEXPECTED_VIRTUAL_STORE`。
`--config.virtual-store-dir` / `.npmrc` / 环境变量在 pnpm 11 都不生效；**解**：把 `.modules.yaml` 里那条改成 G: 真身路径
（物理同一目录）⇒ 重跑即成功。**没有**清空/重装 node_modules（避免砸到正在跑的宿主）。

### 1.4 配置 cc14opus5.5

- 解码：`cc 14` = `G:\CodexData\claude-providers.json` 第 14 项 = **LLMAPI Pro · `claude-opus-5-5`**。
- 写进 profile `cordis.patch.yml` 的 `subagent-claude-code` 行：`model: claude-opus-5-5` +
  `env`（`ANTHROPIC_BASE_URL=https://llmapi.pro` + token + 四个模型槽）+ `permissionMode: auto`。
- 凭据位置：仅本机 profile 配置（`profiles/` 在 `.dsh` 的 git 白名单外，不入仓）；回滚 = 删该节 + 重启。
- **亲验线路**：`cc 14 -Prompt "只回复两个字符：OK"` ⇒ 输出 `OK`（exit 0），实际走 `claude-opus-5-5 @ llmapi.pro`。

## 2. 证据

```powershell
# 点将台
PS> git -C G:\Obsidian\点将台 push origin master
   c61eec0..c9adda2  master -> master
PS> git -C G:\Obsidian\点将台 status -sb
   ## master...origin/master

# V2
PS> git -C G:\Agentwork_v2 push -u origin master
   * [new branch]      master -> master
PS> (Invoke-RestMethod https://api.github.com/repos/qlheric/agentwork-v2)
   full_name=qlheric/agentwork-v2 private=True default_branch=master

# 插件
PS> dsh --dump-config --profile web | Select-String subagent
   - id: subagent-claude-code
   name: '@deepseek-ai/dsh-subagent-claude-code'
   - id: tool-subagent-claude-code
   toolName: subagent_claude_code

# 线路
PS> pwsh -File G:\CodexData\claude-choose.ps1 14 -Prompt '只回复两个字符：OK' -NoLocalSettingsCheck
   -> claude-opus-5-5   [LLMAPI Pro（订阅）]
      线路：https://llmapi.pro
   OK          [exit 0]

# 工具可见性（本 turn 实测）
PS> subagent_claude_code(...)
   Error: unknown tool "subagent_claude_code"   ← 本 turn 工具目录在插件装完前已定；下一请求应可见
```

## 3. 遗留 / 下一轮第一件事

1. **下一轮第一件事**：确认 `subagent_claude_code` 出现在工具目录；派一个只读小任务验证（跑 conformance 回报尾行）。
2. 若仍不可见：需要在 DSH 侧重启 web（会断当前会话）或用插件页开关一次 —— **先别自动重启**，问老大。
3. 派 T1 时注意：该工具**一次性**，简报必须自包含（见 `AGENTS.md` 新增「执行侧通道」节）。
