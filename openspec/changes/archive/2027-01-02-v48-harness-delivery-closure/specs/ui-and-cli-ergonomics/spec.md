## ADDED Requirements

### Requirement: Delivery-Closure CLI Commands, Docker Tier-1 Flag, Non-Code Scaffold, and Studio Actions
顶层 `bandi harness` SHALL 扩展支持 `run --docker --docker-runner`、`promote`（独立四眼晋升正式证据）与 `export-pack`（导出并可选验签离线补丁交接包），顶层 `bandi` SHALL 新增 `init-noncode-suite` 脚手架生成五大行业 24 条确定性试点套件；懒加载 `HarnessStudioPanel` SHALL 在右栏提供同屏独立四眼晋升按钮、离线补丁包下载按钮、自动发现的非代码套件选择器与三层红线明细，同时保持 `fde-ui` 首包 gzip 零增量。

#### Scenario: CLI supports non-code scaffolding, Docker Tier-1 verification, promotion, and pack export
- **WHEN** 操作员依次执行 `bandi init-noncode-suite --domain sop_qa --workspace <dir>`、`bandi harness run --docker ...`、`bandi harness promote ...` 与 `bandi harness export-pack ... --verify`
- **THEN** 各子命令 MUST 按契约产出合法试点套件、显式执行 Tier-1 断网容器或 fail-closed 报错、完成四眼证据晋升并导出离线验签通过的补丁交接包

#### Scenario: HarnessStudioPanel surfaces promotion and patch-pack controls without initial gzip bloat
- **WHEN** 构建 `fde-ui` 并在工作台打开 `HarnessStudioPanel` 检视 `awaiting_review` / `promoted` 会话
- **THEN** `fde-ui` 首包 gzip MUST 继续保持 `<= 105,000 B`，且面板右栏清晰提供独立复核晋升、已晋升证据编号与补丁包下载入口
