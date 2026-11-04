# 来源：点将台派单总线契约（只读）

| 项 | 值 |
|---|---|
| 源仓 | `G:\Obsidian\点将台`（vault） |
| 源目录 | `团队\03-派单总线\` |
| 源仓 commit | `dd2bc7a`（2026-10-23） |
| 制度包版本 | v0.1.0 |
| 文件数 | 3（`dispatch.schema.json` / `receipt.schema.json` / `派单规范.md`） |
| 升级入口 | `scripts/pull_contract.ps1 -Which djt` |
| 指纹 | `vendor/FREEZE.sha256` |

## 只读 + 扩展纪律

- `dispatch.schema.json` 是 `additionalProperties: true` ⇒ **V2 需要的三个键 `dedup_key` / `group_key` /
  `m1_run_id` 可以先带在派单上，而不改点将台契约**（P7：V2 不定义第六份契约）。
  点将台 schema 何时正式收编这三个键，由**点将台侧**决定，V2 不替它改。
- `receipt.schema.json` 原样用，五项必填（时间/交付物/结果/证据/这次让系统/自己变强了什么）不动。
- `派单规范.md` 是**判据参考**，不是代码：状态机、窗口、死信五字段、三铁律的说明都在里面。

## 没 vendor 的东西

- `统帅视图.md`（只读展示件，V2 不消费）。
- 点将台的 **PowerShell 实现**不搬 —— 只搬契约与判据（见《2026-11-04-点将台资产复用清单-dsh.md》）。
