## ADDED Requirements

### Requirement: Automatic Track-2 Engine Discovery API, CLI Subcommands, and Zero-Bloat Studio Selector
后端 SHALL 提供只读探针 `GET /api/fde/engagements/{eid}/harness/engines` 自动探测本机已安装的轨道 2 引擎（`agy`/`claude`/`codex`/`dsh`）并结合项目密级与出口策略返回逐项可用性与中文阻断原因；顶层 `bandi harness` SHALL 支持 `engines`、`run --engine <builtin|agy|claude|codex|dsh>` 与 `review`（跨家族盲审）子命令；`fde-ui` 懒加载 `HarnessStudioPanel` SHALL 仅增加单一极简引擎选择胶囊（禁用项置灰并展示人话原因），复用既有轨迹、Diff 预览与四眼复核界面且保持首包 gzip 零增量。

#### Scenario: Engine probe surfaces availability and L2 policy lock in plain Chinese without adding initial bundle bloat
- **WHEN** FDE 打开 `HarnessStudioPanel` 或运行 `bandi harness engines --engagement <eid> --json`
- **THEN** 系统 MUST 自动列出内置核与本机 4 个轨道 2 引擎的可用状态及密级阻断人话原因，且 `fde-ui` 首包 gzip 体积 MUST 继续满足既有预算上限
