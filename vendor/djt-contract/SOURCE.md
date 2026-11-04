# 来源：点将台派单总线契约（只读）

| 项 | 值 |
|---|---|
| 源仓 | `G:\Obsidian\点将台`（vault） |
| 源目录 | `团队\03-派单总线\`（制度包 `产品\制度包\template\03-派单总线\` 的镜像，SHA256 一致） |
| 源仓 commit | `c9c75d4`（2026-11-04；上一版 `dd2bc7a`） |
| 制度包版本 | 包版本 v0.1.0（**未变**：子文档改字段按 `README` §版本与升级 只记 CHANGELOG、不动包版本）· `派单规范 v0.5.0` · `派单模板 v0.2` |
| 文件数 | 3（`dispatch.schema.json` / `receipt.schema.json` / `派单规范.md`） |
| 升级入口 | `scripts/pull_contract.ps1 -Which djt` |
| 指纹 | `vendor/FREEZE.sha256` |

## 只读 + 扩展纪律

- **三键已收编进契约**（2026-11-04 · 老大拍「点将台收编进来」）：`dedup_key` / `group_key` / `m1_run_id`
  现在是 `dispatch.schema.json` 里**声明过的可选字段**（schema v0.2），不再是 V2 靠
  `additionalProperties: true` 私挂的野字段。V2 侧 `mapping.EXTENSION_KEYS` 会硬校验它们仍在契约里。
- `dispatch.schema.json` 的 `$id` **仍是 `dispatch-v0.1.json`**（故意不动：`$id` 是引用身份，改它会破坏
  已有消费者引用；版本变化记在 `$comment` 与 `派单规范.md` frontmatter）。
- `receipt.schema.json` 原样用，五项必填（时间/交付物/结果/证据/这次让系统/自己变强了什么）不动。
- `派单规范.md` 是**判据参考**，不是代码：状态机、窗口、死信五字段、三铁律的说明都在里面；
  **§2.1 是 V2 三键的语义权威**。

## 没 vendor 的东西

- `统帅视图.md`（只读展示件，V2 不消费）。
- 点将台的 **PowerShell 实现**不搬 —— 只搬契约与判据（见《2026-11-04-点将台资产复用清单-dsh.md》）。
