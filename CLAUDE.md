# V2 项目本机环境与专属纪律

> 2026-12-30（经老大明确指示）：原「手脑交接契约（`.handoff` 大脑/手单据流程）」已清除；多模型协作改为通过 `agent-cast` 直接协同，同时继续严格遵守以下本机环境与 V2 专属纪律。

## 本机环境（命令现查）

- 工作目录：`G:\Agentwork_v2`（git 仓，基线提交见 `git log`）。
- 运行测试：`.\.venv\Scripts\python.exe -m pytest tests/conformance -q`（先确认 `.venv` 存在；版本用 `python -V` / `git --version` 现查）。
- 契约 bytes 敏感：`vendor/**` 是 `-text`，**别对它跑格式化/换行转换**；git 版本/user.name 现查。
- shell：Git Bash（命令用 bash 语法）或 PowerShell 均可；**判据命令单独跑，别套多层 shell**。

## V2 项目专属纪律

- **真跑才算数**：mock 不算；回执的「我测过了」必须配可复制命令 + 真实输出。
- **反向验证**：要求变红的单子，必须贴「回退改动 + 变红输出 + 恢复后变绿输出」。
- **阴性对照**：契约校验类改动，必须给一个"删一个必填字段就应变红"的对照。
- **素材红线**：`G:\workagent1\stock-tool` 只读；M1 仓、点将台 vault 只读。
- 六条红线见 `README.md`；**R6**：判 Agent 成败只看 `turn_end.reason.kind`，**禁止**用「stderr 非空」判失败。

---
*V2 · T0 · 2026-11-04*
