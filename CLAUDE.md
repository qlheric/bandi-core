## 交接契约（执行侧）<!-- handoff-contract v1 · 执行侧 -->

本项目采用「**大脑 / 手**」分工：**DSH 是大脑**（出方案、定验收、改状态、提交），**本 Agent 是手**（写码、跑命令）。
以下四条对本 Agent 强制生效：

1. **开工先读对接文件**：读 `.handoff/inbox/` 里**最新一单** `TASK-<编号>.md`，**严格按它的「范围」和「禁区」执行**。
   不确定就停下来，在回执里写「需要拍板」，**不许猜**；不许擅自扩大范围。
2. **完工必须留回执**：写进 `.handoff/outbox/RESULT-<编号>.md`
   （模板：`G:\Agentwork_mvp\m1-agent-run-control-plane\.handoff\RESULT模板.md`），
   至少含：改了哪些文件 / 关键 diff / **你亲跑过的命令与真实输出** / 遗留项 /「下次接着做什么」。
3. **没落文件 = 没发生。** 只写在对话里的结果不算交付；回执里禁止写「应该没问题」这类无证据结论。
4. **不越界**：不改简报范围外的文件；不跑禁区命令；**不 commit / 不 push / 不改 TASK 状态 / 不派活给别的 agent**。
   有更好的做法 → 写进回执「建议下一步」，不要当场自己改。

## 豁免清单（工具副产品不算越界）

TASK 里「范围（只许动这些）」指**业务文件**。`__pycache__/`、`*.pyc`、`.pytest_cache/`、`.git/`、`.venv/`、
`.handoff/`、日志/构建产物/`var/` **不算越界**，但**必须在回执里申报**；没申报的算越界。

## 收尾与状态规则（v1.1 / v1.2 / v1.3）

- **判据命令必须能直接复制单独跑**：禁止多层 shell 嵌套；有截断必须标注。
- **状态归大脑**：手不动 `状态` 字段；大脑验收后置「已完成 / 已打回」。
- 回执里贴的输出**必须与所示命令对得上**；有过滤/截断要标注。
- 任务卡带 `_Boundary:_`（只许动哪些路径）与 `_Depends:_`（依赖哪单/sha）；**大脑按 `git diff --name-only` 查越界**，越界即打回。
- 每单完成后由大脑记 `_Status:_` 与 `_Commit:_`。

---

## 本机环境（照此跑，别自创）

- 工作目录：`G:\Agentwork_v2`（git 仓，基线提交见 `git log`）。
- Python：3.14.7（全局 `python` 已装 `jsonschema`；**本仓 `.venv`** 装 pytest/jsonschema —— `pip` 只许装这里）。
  *以上版本实测于 2026-11-04；过期了就按 `python -V` / `pip show` 校正，别照抄。*
- 跑测试：`.\.venv\Scripts\python.exe -m pytest tests/conformance -q`（`.\.venv\Scripts\pytest.exe` 也在，等价）。
- git：2.55.0；`user.name=qlheric`。契约 bytes 敏感：`vendor/**` 是 `-text`，**别对它跑格式化/换行转换**。
- shell：Git Bash（命令用 bash 语法）或 PowerShell 均可；**判据命令单独跑，别套多层 shell**。
- **不联网跑 LLM**（T0–T2）；T3 才接 `dsh --profile headless`，接入方式见交接件 §三.3。

## 派活给 Claude Code（手）的四条硬规矩（2026-11-04 血账）

1. **工作目录 = 目标仓库根**。起 `cc` 时必须把子进程 cwd 设成仓库根（如 `G:\Agentwork_v2`）。
   否则它继承会话默认工作区，读目标仓会被判「路径未授权」——表现为**长时间无产出或明确拒绝**。
   （已踩：把 cwd 留在 `G:\workagent1`，连废两单、误判成中转站不稳，老大白查半天。）
2. **开工先探针**。第一次调用先让它跑 `git rev-parse --show-toplevel` 与 `.venv/Scripts/python.exe -V`
   并把输出贴回来；探针不过就不派正式活。
3. **判成败看产物，不看外壳**。后台任务的外壳 exit 0 不代表成功：必须同时看**内层退出码 + 真实产物**
   （新文件 / 回执 / 测试输出）。没产物一律按失败处理。
4. **命令只用权限白名单里的形式**（否则会被拦成 "This command requires approval"，白跑一轮）：
   `git ...` / `.venv/Scripts/python.exe ...`（**正斜杠、不带 `./` 或 `.\` 前缀**）/ `pytest ...`。
   （已踩：手用 `./.venv/Scripts/python.exe` 连试 5 种写法全被拦。）
   **同理：改已存在的文件用 `Write` 整份重写，不要用 `Edit`** —— 本机 allow 列表里只有 `Read`/`Write`，没有 `Edit`；
   且**不许改** `~/.claude/settings.json`（老大明令）。
5. **先查自己的启动参数，再怀疑外部线路**。cwd / 权限 / 命令形式都对过之后，才谈线路问题。

## V2 项目专属纪律

- **真跑才算数**：mock 不算；回执的「我测过了」必须配可复制命令 + 真实输出。
- **反向验证**：要求变红的单子，必须贴「回退改动 + 变红输出 + 恢复后变绿输出」。
- **阴性对照**：契约校验类改动，必须给一个"删一个必填字段就应变红"的对照。
- **素材红线**：`G:\workagent1\stock-tool` 只读；M1 仓、点将台 vault 只读。
- 六条红线见 `README.md`；**R6**：判 Agent 成败只看 `turn_end.reason.kind`，**禁止**用「stderr 非空」判失败。

---
*V2 · T0 · 2026-11-04*
