# 来源：agent-autoloop 协议（只读，MIT）

| 项 | 值 |
|---|---|
| 上游 | https://github.com/KKKKhazix/agent-autoloop |
| 协议版本 | v1.0.0（schema `$id` = `urn:agent-autoloop:protocol:v1`） |
| 本地源 | `C:\Users\38628\AppData\Local\Temp\autoloop\repo`（临时目录，**可能被系统清理**） |
| 源仓 commit | `1542071`（2026-11-04，浅克隆） |
| 许可 | MIT |
| 升级入口 | `scripts/pull_contract.ps1 -Which autoloop`（临时目录没了就 `git clone --depth 1` 重新取，实测直连可通） |
| 指纹 | `vendor/FREEZE.sha256` |

## vendor 了什么

| 文件 | 大小 | 用途 |
|---|---|---|
| `schema.json` | 21323 B / 25 个 `$defs` | ④ 事件 / 回执 / 卡片 / 事实 / 上下文注入的格式真源 |
| `rules.ts` | 8848 B | ⑤ 规则校验逻辑（`window` / `precheck` / `mix`）—— **T1 移植成 Python** |
| `examples/recipes/feedback/*` | 5 个小文件 | conformance 用例：`event.json` 必须过 `$defs/event` |
| `examples/recipes/browser-handoff/*` | 4 个小文件 | 第二个 conformance 用例 |

## 什么没搬，为什么

- **代码不搬**（`handoff.ts` 等 `.ts` 示例、kernel、hub 一律不 vendor）：它不支持 Windows，
  我们也不跑它的实现，只照它的**协议**写 Python 版（B 路线，见《2026-11-04-B路线可行性验证报告-dsh.md》）。
- `rules.json` **不在 `schema.json` 里** ⇒ ⑤ `rules.ts` 是**独立契约**，T1 必须逐条移植，
  别以为"schema 过了就等于规则校验有了"。
