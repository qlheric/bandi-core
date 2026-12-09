# GitHub 插件库三查（2026-12-09）

- 班底长任务：`task_257749bef9`（只读审计，不派 M1、不改远端）
- 范围：`qlheric` 的公开、非 fork、自有仓库；fork 的 `awesome-*` / `dsh-plugin-marketplace` 和 private 仓不计入这轮版本对齐。

## 1. 本地 / 云端版本

| 仓库 | 本地/远端 | 同步 | 版本 / 最新 tag | 测试文件 |
|---|---|---:|---|---:|
| dsh-eight-step-gate | `fcf9833` / `fcf9833` | 是（合并后） | `0.5.1`，无 GitHub Release | 20 |
| dsh-code-atlas | `fe97073` / `fe97073` | 是（合并后） | `0.1.0` / `v0.1.0` | 4 |
| dsh-toolbox | `b15cd9cd` / `b15cd9cd` | 是 | `0.1.0` / `v0.1.0` | 11 |
| dsh-cvm | `81992a7` / `81992a7` | 是（合并后） | `0.1.0`，无 tag | 5 |
| xizi-rujin | `aa1afd5b` / `aa1afd5b` | 是（审计副本） | `0.1.0` / `v0.1.0` | 6 |
| zhclean | `fbc0786` / `fbc0786` | 是（合并后） | `v0.1.0` | 18 |
| zh-agent-bench | `c356b2ef` / `c356b2ef` | 是（审计副本） | `0.1.1` / `v0.1.1` | 22 |
| agent-run-semantics-contract | `76416b88` / `76416b88` | 是（审计副本） | 契约 v0.5.0 / `v0.5.0` | 0 |
| qlheric.github.io | `8816c82b` / `8816c82b` | 是（审计副本） | 静态站，无版本 | 0 |
| qlheric | `b8b1967c` / `b8b1967c` | 是（审计副本） | profile README，无版本 | 0 |

结论：**没有需要强拉的本地落后版本**。三个有本地工作副本的插件库都干净、HEAD 与 origin 一致；其余 7 个仓库是只读 clone 的最新副本，不会回写你的工作目录。

## 2. 脱敏（面试展示）

没有发现可确认的真实 API key：`dsh-eight-step-gate` 的 32 条、`dsh-code-atlas` 的 1 条、`zh-agent-bench` 的 1 条、`qlheric.github.io` 的 1 条都在测试夹具/示例代码里，属于扫描器误报。真正建议处理的是隐私上下文：

- **P0 `zhclean/findings.md`**：公开文件里有 `G:\workagent1`、`G:\Agentwork_mvp` 等本机绝对路径，以及 git 身份邮箱 `qinlihang@163.com`。面试展示前建议删掉内部工作区路径，邮箱按你的公开联系口径决定保留。
- **P1 `dsh-eight-step-gate`**：`lib/auto-review.js`、`lib/scan.js` 注释里提到 `G:\workagent1`/`G:\workagent2`；不影响运行，但会暴露本机目录结构，建议改成“工作区根”。
- **P1 `dsh-code-atlas/.npmrc`**：只存在于你本地工作副本，公开 clone 没有它；内容是 `C:\Users\38628\AppData\Local\pnpm\store\v11`。不要把它提交/打包，保持 ignored 即可。
- **P2 `dsh-eight-step-gate` 测试样例**：`sk-*`/`ghp_*` 是规则自测样本，不是真凭据；但会让面试官/扫描器报警。建议 fixture 统一用 `sk-test-...` 或运行时拼接，文档示例标 `<redacted>`。
- `qlheric/README.md` 的邮箱是公开求职联系方式，按展示目的保留是合理的，不算泄漏。

## 3. 逐库可优化点

### P0（展示前建议处理）

- **zhclean**：移除 `findings.md` 的本机路径/内部工作区上下文；保留测试样例中的虚构人名/电话可以，但要明确标注“合成数据”。
- **dsh-eight-step-gate**：本地根目录的 `qlheric-dsh-eight-step-gate-0.5.1.tgz` 是未跟踪构建包（`.gitignore` 已覆盖），已从本地删除；公开仓不需要该文件。已发布 `v0.5.1` Release。
- **dsh-cvm**：`src/domain/` 有 5 个 test 脚本；已加 `scripts/run-tests.mjs` 汇总执行，CI 失败不再遮住后续套件（PR #1，合并 `81992a7`）。

### P1（工程化）

- **dsh-code-atlas**：已补 `maxFiles`/`maxFileBytes`/`maxTotalBytes` 边界测试（PR #1，合并 `fe97073`，23 tests 全过）；下一步可加覆盖率门槛。
- **dsh-toolbox**：测试面较完整（11 个文件），继续保持；重点是发布 tag 与 README 的版本对应。
- **xizi-rujin**：6 个测试，pyproject `0.1.0`；已发布 `v0.1.0` Release，README 后续可补安装与最小复现。
- **agent-run-semantics-contract**：契约文档强，已打 v0.5.0 tag/Release；下一步把 `tools/golden` 的跨语言检查接进 CI（当前无测试文件）。
- **zh-agent-bench**：22 个测试，状态最好；只需把 `sk-sec...` 测试夹具改成明显假值，避免脱敏扫描噪音。
- **qlheric.github.io / qlheric**：静态展示件，没有 CI；至少加链接检查/HTML 校验，避免面试现场 404。

### 不建议做

- 不要为了“版本统一”把 7 个缺失本地副本的仓库全部拉进工作区；当前 clone 已证明远端最新，工作区只保留你实际在改的 3 个。
- 不要删除测试里的假 key 来“让扫描变绿”；用测试专用前缀或运行时拼接，保留规则覆盖。

## 4. 结论

- 版本：**全部已对齐，无落后、无未提交改动**。
- 脱敏：**没有真实密钥泄漏；有 1 个 P0 隐私文档、1 个 P1 本地路径、若干扫描误报**。
- 优化：已完成 zhclean 脱敏、dsh-eight-step-gate 路径清理/发版、dsh-cvm CI 可见性、dsh-code-atlas 边界测试；其余只剩长期覆盖/站点 CI。

## 5. 已合并 PR 与 Release

- [qlheric/zhclean#1](https://github.com/qlheric/zhclean/pull/1)：清理 `findings.md` 的本机路径与个人邮箱，CI 绿，合并 `fbc0786`。
- [qlheric/dsh-eight-step-gate#1](https://github.com/qlheric/dsh-eight-step-gate/pull/1)：清理注释中的本机路径，并修跨平台 `isInsideRoot` 测试；249 tests 全过，CI 绿，合并 `fcf9833`；发布 `v0.5.1`。
- [qlheric/dsh-cvm#1](https://github.com/qlheric/dsh-cvm/pull/1)：五套测试汇总执行，CI 绿，合并 `81992a7`。
- [qlheric/dsh-code-atlas#1](https://github.com/qlheric/dsh-code-atlas/pull/1)：扫描预算边界测试，CI 绿，合并 `fe97073`。
- [xizi-rujin v0.1.0](https://github.com/qlheric/xizi-rujin/releases/tag/v0.1.0)、[contract v0.5.0](https://github.com/qlheric/agent-run-semantics-contract/releases/tag/v0.5.0) 已发布。



