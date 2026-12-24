## ADDED Requirements

### Requirement: 零外部数据一键 Demo 沙箱与离线展示契约（v1.4.0）
系统 MUST 提供独立的一键沙箱 Demo 准备脚本（`scripts/demo_v14_sandbox.py` 与 CLI `fde demo-prepare`），以及零外部网络依赖的静态交互展示页（`docs/showcase/index.html`）与可探索架构图（`docs/showcase/architecture.html`），确保对外展示与现场演示全程不依赖公网资源、不接触真实客户数据且诚实披露系统边界。

#### Scenario: 一键生成隔离沙箱 Demo 与脱敏摘要
- **WHEN** 运维或 FDE 执行 `fde demo-prepare --sandbox <EMPTY_DIR> --json` 或 `scripts/demo_v14_sandbox.py`
- **THEN** 系统 MUST 在独立空沙箱内运行 15 步零外部数据内部 Shadow Dogfooding，生成并通过独立验真的离线 HTML 报告与离线 ZIP 交接包，输出脱敏摘要（不含宿主机私有凭证，强制 `zero_external_customer_data=true`、`l3_acceptance=false`、`dba_reviewed=false`、`l3_real_acceptance_count=0`）；若目标沙箱非空 MUST fail-closed 报错拒绝覆盖。

#### Scenario: 离线展示页与架构图零外链及安全卫生
- **WHEN** 客户、评审员或社区开发者在断网/气隙环境打开 `docs/showcase/index.html` 或 `docs/showcase/architecture.html`
- **THEN** 页面 MUST 零外部脚本/样式/字体外链（无 `http://`/`https://` 资产加载）、零真实密钥与宿主机本地路径泄露、明确标注 `l3_acceptance=false` 与 `dba_reviewed=false` 诚实边界，并在桌面（1440px）与移动视口（320–768px）下保持无横向滚动溢出与完整交互可用。

#### Scenario: 开源安全与协作治理件完整在位
- **WHEN** 外部贡献者或安全评审员检查仓库根级治理文件
- **THEN** `SECURITY.md`、`CONTRIBUTING.md` 与 `docs/showcase/demo-playbook.md` MUST 在位且明确披露凭据零落仓纪律、数据密级 fail-closed 边界、OpenSpec SDD 变更流程与八步质量门禁命令。
