# TASK-001 · V2-T1 · 事件层 + 规则校验 + 调度与死信

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-04 脑验收：亲跑 112 绿 + 8/8 阴性对照 + 突变验证；脑侧补 tzdata 依赖后通过，见 `RESULT-003-verdict.md`） |
| _Boundary:_ | `G:\Agentwork_v2\v2\**`、`G:\Agentwork_v2\tests\**`、`G:\Agentwork_v2\.handoff\outbox\RESULT-003.md`、`G:\Agentwork_v2\pyproject.toml`（仅"如需新增 dev 依赖"时） |
| _Depends:_ | T0 全部（提交 `fcbb3b9`…`d31edf4`；契约指纹 `check_contract_drift.py` exit 0） |
| 手 | `subagent_claude_code`（模型/线路：claude-opus-5-5 @ LLMAPI Pro） |
| 依据 | 交接件 §五 T1；`vendor\autoloop-contract\rules.ts`；`vendor\djt-contract\派单规范.md` §2.1/§5/§6 |

## 1. 目标（一句话）

把 V2 自有的第一层做出来：**事件（照 autoloop event）进来 → 验签 → 去重/跳数熔断 → 按 rules 判窗口/前置 → 排队调度 → 失败进死信**，全部有可执行判据与阴性对照。

## 2. 范围（只许动这些）

- `G:\Agentwork_v2\v2\**`（新增模块在本目录下）
- `G:\Agentwork_v2\tests\**`（新增测试；**不得改** `tests/conformance/test_mapping.py` 里已有断言）
- `G:\Agentwork_v2\.handoff\outbox\RESULT-003.md`（回执）
- 只读：`vendor/**`（**一个字都不许改**）、`scripts/check_contract_drift.py`、`G:\Agentwork_v2\AGENTS.md`
- 禁区：M1 仓、点将台 vault、`G:\workagent1`；不改 `.claude/settings.json`；不装任何依赖到 `stock-tool\backend\.venv`

## 3. 要交付的模块（路径与职责，名字可微调但职责不许少）

```
v2/domain/event.py       Event 模型：id/type/subject/summary/detail/link/hops（字段语义 = vendor/autoloop-contract/schema.json $defs/event）
                         + 信封扩展三键 dedup_key/group_key/m1_run_id（契约已在 djt dispatch.schema.json；三键是可选）
                         + 从派单 frontmatter(dict) 构造 Event 的适配器
v2/domain/rules.py       rules.json 校验：**逐条移植 vendor/autoloop-contract/rules.ts（185 行）的校验规则与错误语义**
                         （sources/agents/channels/rules/scheduled；access ∈ read/edit/full；tells ∈ always/needed/never；
                           id 正则 ^[a-z][a-z0-9-]*$；type 正则 ^(\*|[a-z][a-z0-9_.-]{0,63}(\.\*)?)$；
                           askFirst 七类中文项原样保留；window/precheck/mix 与派单规范 §5/§2 对齐）
v2/domain/dedup.py       dedup_key 去重（同一事项非终态不得开第二单）+ group_key 归组 + hops 熔断
                         （父事件 hops+1；maxHops 默认 8，可被 rule.maxHops 覆盖；超限 ⇒ 拒绝并落显式原因）
v2/gate/signature.py     Standard Webhooks 风格验签：签名内容 "{id}.{timestamp}.{body}"，HMAC-SHA256，Base64，
                         常量时间比较，时间戳容差 300s；密钥来自环境变量 V2_WEBHOOK_SECRET（缺失 ⇒ **fail closed**，不许放行）
                         失败原因分类：missing_secret / bad_format / bad_signature / stale_timestamp
v2/scheduler/queue.py    调度与死信：按 window/due 排序、group_key 并发池（默认每池 2）、
                         终止性失败进死信（五字段：原始作业/停止原因分类/对端原始响应/尝试历史/进死信时间）
tests/…                  每个模块至少 1 个正样本 + 1 个**阴性对照**（见 §4）
```

**纪律**：R1（无第二个 run 状态机）、R2（不实现幂等/预算/审计链）、R4（outcome_unknown 禁自动重试）、R6（判成败只看 `turn_end.reason.kind`，**不许**用 stderr 判失败）——四条都适用于本单。

## 4. 验收判据（必须可执行，逐条回执证据）

1. `.\.venv\Scripts\python.exe -m pytest tests -q` **全绿**（现有 23 条不许变红，新增用例计入）。
2. **阴性对照必须逐条存在且真的能红**（每条写进回执）：
   - 事件删掉 `id` ⇒ `event` 校验必须拒绝；
   - `hops` 超 maxHops ⇒ 熔断拒绝，且原因可读到；
   - 同 `dedup_key` 的第二条事件（首条非终态）⇒ 判重、不产生第二事项；
   - 签名篡改一个字节 ⇒ `bad_signature`；时间戳超 300s ⇒ `stale_timestamp`；不设 `V2_WEBHOOK_SECRET` ⇒ `missing_secret`（**绝不放行**）；
   - rules.json 里 `id` 用大写 ⇒ 报错且错误信息指出位置（移植 rules.ts 的原语义）；
   - `window` 右端过期 ⇒ 不是"杀掉"，而是保持 + 标记需人工（对齐派单规范 §5）。
3. `python scripts/check_contract_drift.py` ⇒ **exit 0**（vendor 未被改）。
4. `python -c "from v2.domain.event import Event; from v2.domain.rules import parse_rules; from v2.gate.signature import verify; from v2.scheduler.queue import Scheduler; print('ok')"` ⇒ `ok`。
5. 全仓 grep 检查（把命令与输出写进回执）：`run.status` 只出现在 `v2/bridge/`；无 "stderr 非空即失败" 逻辑；无自写幂等/预算账。
6. 回执 `.handoff/outbox/RESULT-003.md` 按模板七节写全，含**真实命令输出**（可复制复跑）与「下次接着做什么」。

## 5. 约束与风格

- Python 3.14 本机可用；只许用标准库 + 已装的 `jsonschema`（**不要新增第三方依赖**，`pyproject.toml` 不用改）。
- 数据形状只认 `vendor/` 里的契约；**不许在代码里再抄一份枚举**（用 `v2/bridge/mapping.py` 的既有做法）。
- 中文注释：只写"为什么"，不写"做什么"；代码常量和测试名用英文。
- 一次只开一单：**不要**顺手做 T2/T3（真 HTTP、审批、门禁）。

## 6. 禁区

- 不改 `vendor/**`、不跑 `pull_contract.ps1`、不动 `AGENTS.md`/`CLAUDE.md`。
- 不改 `~/.claude/settings.json` 或任何全局配置。
- 不 commit、不 push（回执由脑侧验收后统一提交）。
- 不碰 `G:\workagent1\stock-tool`。

## 7. 回滚方式

本单只新增文件与新增测试。回滚 = `git -C G:\Agentwork_v2 reset --hard <本单开工前的提交>` + 删 `v2/domain/` `v2/gate/` `v2/scheduler/` 三个新目录（T0 面不受影响）。

## 8. 回执要求（写给手的最后一句）

干完先自检 §4 六条，再写 `RESULT-003.md`；**禁止**写「应该没问题」「已测试」这类无证据结论——每条都要有命令 + 真实输出。判据自己跑红了就修到绿，别把红的说成绿。
