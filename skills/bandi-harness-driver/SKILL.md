---
name: bandi-harness-driver
description: 外部强编码 Agent（Claude Code / Codex / Antigravity / DSH）接入班底（Bandi）主动式 Harness 状态机的标准反向驱动协议。用于按班底权威阶段门禁拉取下一步动作、经原生 bandi CLI 提交沙箱补丁与证据，并诚实披露环境真伪标签。
---

# Bandi Active Harness 反向驱动协议（Portable Skill）

> **定位**：你（外部强 Agent）负责高质量的分析、测试与业务代码实现；**班底（Bandi）持有唯一的交付状态机、安全隔离沙箱、四眼复核账本与客户门户发布权**。绝不绕过班底状态机“野跑”，也绝不写临时 Python 胶水脚本直调 `v2.fde.*` 内部模块。

## 四步闭环作业流

### 1. 先问班底下一步（唯一权威入口）

每次开始新阶段、完成一次提交或收到客户打回时，先拉取班底纯只读派生计划（二选一，输出 100% 同构）：

- **CLI 方式（零网络依赖）**：
  ```bash
  bandi next --engagement <eid> --data-dir <data_dir> --workspace <target_repo> --json
  ```
- **MCP 方式（Streamable HTTP `POST /mcp`）**：
  调用只读工具 `bandi_next_action`，入参 `{"engagement_id": "<eid>", "workspace": "<target_repo>"}`。

重点读取返回字段：
- `phase` / `priority` / `headline` / `why`：当前所处 10 阶段位置与首要阻塞原因；
- `target_ac_ids` / `pending_run_ids` / `client_rejections`：待处理 AC、待复核运行及客户驳回原文；
- `required_artifacts` / `recommended_commands`：本阶段必须产出的产物契约与可直接执行的原生 `bandi` 命令；
- `fidelity_gaps` / `honesty_banner_required`：尚未覆盖的生产环境真实度维度（如 `missing_full_scale`、`missing_cold_browser`、`missing_dep_lock`、`self_declared_only`）。

### 2. 在受限本地工作区完成分析与实现

- 严格遵守 `data_level`（`L2`/`L3` 禁止把客户敏感数据外发公有云模型）；
- 客户打回（`phase == "client_rework"`）压倒一切常规阶段：先执行 `bandi rework` 作废旧证据，再按客户驳回原文先写红灯回归测试，再实施修复；
- 产出结构化补丁文件（JSON 数组 `[{"path","search","replace"}]` 或 `FILE: ... <<<<<<< SEARCH ... ======= ... >>>>>>> REPLACE` 文本），绝不未经隔离验真直接污染目标仓主分支。

### 3. 仅通过原生 `bandi` CLI 提交产物与推进阶段

禁止编写一次性 Python 脚本直调 `v2.fde.*`；全部动作统一走原生 CLI：

| 动作 | 原生命令 |
| --- | --- |
| 查询下一步 | `bandi next --data-dir <data_dir> --engagement <eid> --workspace <repo> --json` |
| Day-1 摸底 | `bandi discover --data-dir <data_dir> --workspace <repo> --engagement <eid> --apply --json` |
| 投递补丁/AC | `bandi deliver --data-dir <data_dir> --engagement <eid> --ac <ac_id> --mode local_patch_proposal --patch-file <patch> --workspace <repo> --docker --docker-runner pytest --test-target <target> --json` |
| 失败接管/升级 | `bandi takeover --data-dir <data_dir> --engagement <eid> --run-id <parent_rid> --workspace <repo> --patch-file <patch> --docker --docker-runner pytest --json` |
| 晋升带真伪标签证据 | `bandi fde ac-promote <eid> <approved_rid> --data-dir <data_dir> --kind report --fidelity-scale <scale> --fidelity-surface <surface> --json` |
| 手动补证带真伪标签 | `bandi fde evidence-add <eid> --data-dir <data_dir> --id <ev_id> --ac <ac_id> --kind report --ref <ref> --fidelity-scale <scale> --fidelity-surface <surface> --unverified-gap "<gap>" --json` |
| 导出交接包 | `bandi pack-export --data-dir <data_dir> --engagement <eid> --run-id <approved_rid> --out <pack.zip> --verify --json` |
| 预检/落地分支 | `bandi apply-pack <pack.zip> --target-repo <repo> --git-branch <new_branch> --worktree <wt_dir> --dry-run --json`（预检通过后去 `--dry-run` 落地隔离 worktree/新分支） |
| 驳回重修 | `bandi rework --data-dir <data_dir> --engagement <eid> --ac <ac_id> --json` |
| 切换可见性与发布门户 | `python scripts/fde_portal_admin.py --data-dir <data_dir> evidence set-visibility <eid> <ev_id> --visibility client` 与 `python scripts/fde_portal_admin.py --data-dir <data_dir> release publish <eid> --published-by <fde@local>` |

### 4. 诚实声明环境真伪标签并循环复核

- 登记或晋升证据时，必须按真实执行环境如实填写 `fidelity`（`data_scale` / `surface` / `time_regime` / `dep_lock_verified` / `unverified_gaps`）；
- 未实际跑过全量镜像库、真机清缓存冷开浏览器或依赖锁核对时，必须保留对应缺口供 `honesty_banner_required` 诚实披露，严禁夸大为 `full_prod_mirror` 或 `cold_browser`；
- 每次提交后重新执行 `bandi next --engagement <eid> --json` 直到进入四眼人工复核与客户门户发布。

## 五条硬红线

1. **禁止写胶水脚本绕过原生 CLI**：不得临时写 `bandi_deliver_ac.py` / `export_pack.py` / `run_hitl_takeover.py` 直调内部 Python API。
2. **禁止自改自批（四眼 SoD）**：派单人或补丁接管作者不得以同一身份完成独立复核签认。
3. **禁止伪造运行器实证与环境标签**：`verified_by_runner` 由服务端客观派生，严禁把演示小库/局部单测谎报为全量生产验证。
4. **禁止越权外发与破坏隔离**：严守 `L2`/`L3` 数据密级、禁止 `bandi apply-pack` 覆盖已有分支、禁止自动执行 `git push`。
5. **禁止篡改只读契约与测试锁**：不得修改 `vendor/**` 五份只读契约，不得未经授权关闭测试文件防作弊锁。
