# Orca Agent CLI 接入盘点（2026-11-17）

## 结论

Orca 1.4.261 已是当前最新版，**不需要重新下载/重装 Orca**。它识别的是 **CLI 可执行文件**，不是桌面应用本体。

Orca 的检测名（源码 `detectCmd`）包括：

`claude`、`codex`、`cursor-agent`、`opencode`、`opencode2`、`kimi`、`hermes`、`grok`、`qodercli`/`qoderclicn`、`dsh-tui`、`zcode`、`gemini`、`qwen`、`amp`、`aider`、`goose`、`cline`、`crush`、`droid`、`kilo`、`pi`、`omp`、`devin`、`auggie` 等（完整 47 项以 Orca 1.4.261 为准）。

## 本机现状（安装前）

| 应用/CLI | 本机情况 | Orca 检测名 | 结果 |
|---|---|---|---|
| Cursor IDE | 已装 `cursor`（IDE shim） | `cursor-agent` | 缺，未识别 |
| OpenCode 桌面 2.3.0 | 自带 `opencode-cli.exe`，未进 PATH | `opencode` / `opencode2` | 缺，未识别 |
| Qoder CN IDE | 只有 IDE 启动器 `qoder-cn` | `qodercli` / `qoderclicn` | 缺，未识别 |
| Grok Bot 桌面 | 只有桌面 app，无 `grok` | `grok` | 缺，未识别 |
| Claude Code | `claude` 可用 | `claude` | 已识别 |
| Codex | `codex` 可用 | `codex` | 已识别 |
| Kimi | `kimi` 2.6.1 可用 | `kimi` | 已识别 |
| Hermes | `hermes` 可用 | `hermes` | 已识别 |
| DSH | 已有 `dsh-tui` 启动器 | `dsh-tui` | 已识别 |

## 本次安装

- Cursor CLI：官方 PowerShell 脚本，`cursor-agent` **2026.11.13-eacade1**
  - `C:\Users\38628\AppData\Local\cursor-agent\cursor-agent.cmd`
  - 登录：`cursor-agent login`
- OpenCode CLI：`npm i -g opencode-ai`，`opencode` **1.19.5**
  - `C:\Users\38628\AppData\Roaming\npm\opencode.cmd`
- OpenCode 2：桌面自带 CLI **2.3.0**，补 `opencode2.cmd` 指向 `G:\opencode\resources\opencode-cli.exe`
  - Orca 启动日志：`opencode2 ... 2.3.0 is supported`
- Qoder CLI：官方安装脚本，`qodercli` **1.1.90**
  - `C:\Users\38628\.qoder\bin\qodercli\qodercli.exe`
  - 该目录已加入用户 PATH
- Grok CLI：官方安装脚本，`grok` **1.0.77**
  - `C:\Users\38628\.grok\bin\grok.exe`
  - 登录：`grok login`

## Orca 启动日志证据

重建 Orca 进程后，日志出现：

- `cursor-agent ... 2026.11.13-eacade1 is supported`
- `opencode ... 1.19.5 is supported`
- `opencode2 ... 2.3.0 is supported`
- `kimi ... 2.6.1 is supported`

Qoder/Grok 的 CLI 已安装并在 PATH 中，但 Orca 启动日志尚未打印它们；需要先完成各自登录，再重启/刷新 Orca。若登录后仍不出现，下一步查 Orca 的 agent 检测缓存，而不是重装 Orca。

## 使用边界

- Orca 的 **chat** 是它自己的原生会话界面；**CLI** 是 agent 的原始终端。两者都由 Orca 启动，不是两套安装。
- 桌面 IDE 应用不等于 CLI；这就是 Cursor/OpenCode/Qoder/Grok 之前“装了但 Orca 看不到”的原因。
- 未在本机安装的 agent（Pi、OMP、Copilot、Amp 等）Orca 会报 `did not start (spawn ENOENT)`；这是正常的“未安装”，不是 Orca 故障。

## 全量更新结果（2026-11-17 10:20）

| CLI | 更新后版本 | 结果 |
|---|---|---|
| `cursor-agent` | 2026.11.13-eacade1 | 已是最新 |
| `opencode` | 1.19.5 | npm 已是最新 |
| `opencode2`（桌面自带） | 2.3.0 | 不变，Orca 支持 |
| `qodercli` | 1.1.90 | 已是最新 |
| `grok` | 1.0.77 | 已是最新 |
| `kimi` | 2.6.1 | 已是最新 |
| `claude` | 2.1.326 | 用户级前缀已更新；需要 PATH 先命中用户前缀 |
| `codex` | 0.169.0 | 本地 CodexData 更新成功 |
| `hermes` | 0.23.1 | **未更新**：GitHub API 403 rate limit |
| `dsh` | 0.2.2-rc.3 | **故意不动**：npm 最新只有 0.2.2-rc.1，升级会降级 |
| Orca | 1.4.261 | 已是最新 |

- Orca 重新启动时把用户 npm 前缀放在 PATH 前面，因此 `claude` 2.1.326、`codex` 0.169.0 会优先生效。
- Hermes 更新前会停/重启 Windows gateway；两次均在下载前被 GitHub API 限流拦住，版本保持 0.23.1。约 23 分钟后或提供 `GITHUB_TOKEN` 后可重试。
- `claude update`/`codex update` 的机器级前缀 `G:\develop\node\node_global` 无写权限；Claude 用用户级 npm、Codex 用 `G:\CodexData\cli` 本地安装完成更新。
- 新增 `C:\Users\38628\bin\claude.cmd` 并前置到用户 PATH，新终端默认命中 2.1.326；未改动机器级旧安装。
