# readonly-doctor-and-single-repo-consolidation Specification

## Purpose

定义 `bandi-edge doctor` 与 `edge_bridge.py` 默认真只读零写入体检（显式 `--probe-write` 才执行写探针）、退役遗留 PowerShell 自启脚本并扩展 `.ps1` 防回流扫描、严守 R2 规则不收窄，以及 `G:\fde-workbench` 10 份领域 Skill 无损收编与等价核验单仓收口契约。

## Requirements

### Requirement: Zero-Write Read-Only Default for Edge Doctor Across Rust and Python
`rust/bandi-edge`（`bandi-edge doctor`）与 `v2/fde/edge_bridge.py`（`run_edge_doctor`）SHALL 默认执行严格零写入只读体检（`probe_write=false`），校验目标 `--data-dir` 存在、为可读目录、权限只读状态与根目录敏感文件（`.env`/`id_rsa`/`id_ed25519`），绝不创建或删除任何临时探针文件且不改变目录 `mtime`；仅当显式传入 `--probe-write` / `probe_write=true` 时才执行临时文件写删回读探针，JSON 报告 MUST 显式标明 `read_only_probe` 字段且 Rust/Python 双引擎行为对齐。

#### Scenario: Default doctor inspects data directory without writing files or mutating mtime
- **WHEN** 对目标数据目录执行默认 `bandi-edge doctor --data-dir <dir>` 或 `run_edge_doctor(data_dir=<dir>)`（未传 `--probe-write`）
- **THEN** 检查 MUST 零文件写入、零残留文件、不修改目录 `mtime`，返回 `read_only_probe=true`；当目录根存在 `.env` 时双引擎均对 `data_dir_rw` 返回 `warn`

#### Scenario: Explicit probe-write executes atomic temp file write-read-delete check
- **WHEN** 调用方显式指定 `--probe-write` 或 `run_edge_doctor(data_dir=<dir>, probe_write=True)`
- **THEN** 系统 MUST 返回 `read_only_probe=false` 并完成临时探针写入、回读校验与彻底清理，可写目录返回 `pass`、不可写或缺失目录返回 `fail`

### Requirement: Legacy PowerShell Autostart Retirement, PS1 Anti-Regression Scan, and R2 Guard Preservation
仓库 SHALL 正式退役并移除指向已废弃 `feishu_gateway.py`/`m1_serve.ps1` 与硬编码路径的 `scripts/install_autostart.ps1` 及 `scripts/install_console_autostart.ps1`（统一由跨平台无管理员 `bandi autostart` 取代）；`scripts/audit_legacy_retirement.py --check-retired-clean` MUST 将两份脚本纳入 `RETIRED_LEGACY_PATHS` 并扩展活跃 `.ps1` 文本扫描拦截回流引用；同时 `scripts/verify.py` 的 R2 扫词规则（`idempot`/`budget`/`audit`）MUST 保持原样不可收窄。

#### Scenario: Retired PS1 scripts are absent and active PS1 scan catches regressions
- **WHEN** 运行 `python scripts/audit_legacy_retirement.py --check-retired-clean`
- **THEN** 仓库基线 MUST 返回 `ok=true`、`lingering_paths=[]` 与 `ps1_violations=[]`；在隔离测试目录放入引用 `feishu_gateway.py`、`console_watchdog.cmd` 或硬编码开发机路径的 `.ps1` 时 MUST 返回 `ok=false` 并报告违规项

#### Scenario: Verify policy preserves full R2 keyword guard without narrowing
- **WHEN** 运行 `python scripts/verify.py --level policy` 与 R2 防削弱回归测试
- **THEN** `R2_KEYWORDS` MUST 完整包含 `("idempot", "budget", "audit")` 且 5/5 制度门禁全部通过

### Requirement: Lossless Ten-Skill Consolidation and Single-Repo Equivalence Ledger
仓库 SHALL 将 `G:\fde-workbench\packs\` 下全部 4 个能力包共 10 份领域 `SKILL.md`（`disc.fde-core` 6 份、`disc.db-pg` 1 份、`disc.sre-sla` 1 份、`vert.pharma-gxp` 2 份）清洗后无损收编至 `skills/fde-playbooks/`（零明文 PII、零密钥、零宿主机绝对路径，附确定性 `MANIFEST.json` SHA-256 清单），并产出覆盖全部 10 份 Skill、5 大子系统与 18 份历史测试的迁移等价核验台账，作为 `G:\fde-workbench` 封存归档的前置门禁。

#### Scenario: All ten curated skills exist under skills/fde-playbooks with verified integrity and zero leaks
- **WHEN** 校验 `skills/fde-playbooks/MANIFEST.json` 及全部 10 份收编 `SKILL.md`
- **THEN** 10 份文件 MUST 全部存在、SHA-256 与清单逐字节一致、通过 `security_primitives` PII/密钥/绝对路径零命中扫描，且与 `G:\fde-workbench` 原件要点等价

#### Scenario: Migration equivalence ledger accounts for all ten skills, five subsystems, and eighteen tests
- **WHEN** 核对 `docs/fde-workbench-migration-equivalence-ledger.md`
- **THEN** 台账 MUST 逐项列明全部 10 份 Skill、5 大子系统及 18 份历史测试在 `bandi-core` 中的等价落点与验证状态，零遗漏项
