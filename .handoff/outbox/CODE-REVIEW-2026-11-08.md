# 全链路代码审查报告 · 2026-11-08 00:40

| 项 | 值 |
|---|---|
| 审查人 | DSH（脑）· 手工审 + 工具扫描（compileall / grep 危险模式 / verify --level all） |
| 范围 | V2（`v2/` + `scripts/`）与 M1（`java/control-plane`）全链路；约 198 个 Python 文件、M1 主/测 60+ 类 |
| 结论 | 发现 **6 处已修**（含 1 个越权漏洞、2 个正确性/真实性缺陷）+ **9 项待办**（性能/可维护/契约），见下 |

---

## 一、已修（本轮直接改并验证）

### 1. [P0 · 安全] 引导期任何人可点审批卡 ⇒ 越权批准

- **位置**：`v2/touch/gateway.py` `handle_card_action`（原 L620-625）
- **问题**：引导期（owner 白名单为空 + 引导会话已配置）只看 `bootstrap_open` 就放行**任何 open_id 的点击**。群里任何能看见审批卡的人都能点「继续」批掉一个危险动作（真实副作用）。
- **修复**：新增只读函数 `v2/touch/config.py:266 read_first_sender_open_id()`；点击时若已认领的发送者存在且不是本人 ⇒ 拒绝（`gateway.py:626-632`）。
- **测试**：`test_card_action_bootstrap_stranger_click_denied`（陌生人拒绝、resolver 不被调）+ `test_card_action_bootstrap_claimed_owner_can_click`（本人可点）。
- **残留风险**：引导期**第一次**点击时若尚无认领记录，仍会认领当前点击者（无法区分谁先谁后）；建议服务上线后尽快 `feishu_allow.py --confirm` 锁死白名单。

### 2. [P1 · 正确性] resolver 失败仍标记「已拍板」⇒ 审批被静默遗忘

- **位置**：`v2/touch/gateway.py`（原 L640-645）
- **问题**：先 `_record_approval_decided` 再检查 resolver 结果。resolver 失败时 M1 里那张审批卡仍是 `pending`，但本地状态账记了 approved/rejected ⇒ **超时提醒线程永远不再提醒** ⇒ 老板可能永远看不到还有一张卡等他。
- **修复**：把「记拍板」移到错误检查之后（`gateway.py:660` 起）。
- **测试**：`test_card_action_resolver_error_does_not_mark_decided` + `test_card_action_resolver_ok_marks_decided`。

### 3. [P1 · 真实性] 审批驳回伪造 `running` 中间态

- **位置**：M1 `RunApiService.java`（原 L1258-1266，现 L1251 起）
- **问题**：deny 时写两条转移 `waiting_approval→running→failed`，但 `running` **实际从未发生**（服务层直接落 failed）。审计链里出现不存在的历史 = 伪造记录。
- **修复**：权威表里 `waiting_approval→failed` 本就合法 ⇒ 只写**一步**。
- **真机证据**：`create(require_approval) → resume(deny)` 后审计恰为：
  `created→waiting_approval (policy/approval_required)`、`waiting_approval→failed (human/approval_denied)`，`verify ok entries=10`。

### 4. [P2 · 仓库卫生] 我自己把审查索引写进了仓里

- **问题**：`code_atlas` 生成的 `.dsh-code-atlas/index.json`（含源码片段）被凭据扫描与 touchstone 扫到 ⇒ `verify --level all` 红（CREDENTIALS + conformance）。
- **修复**：删除该目录 + `.gitignore` 加 `.dsh-code-atlas/`。
- **验证**：`verify --level all` ⇒ **制度层 5/5、运行层 4/4**。

### 5. [P3] `scripts/console.py` docstring 非法转义 `\c`（SyntaxWarning）

改 `r"""` 原始字符串。

### 6. [P3 · 卫生] `var/` 遗留 17 个手写备份/补丁/输出

`*_backup.py`、`*_patch.py`、`*.bak`、`*.out`、`t1x_*` 等挪到 `var/_archive/`（非删除），避免与现役文件混淆。

---

## 二、待办（未修，按优先级）

| # | 优先级 | 问题 | 位置/证据 | 建议 |
|---|---|---|---|---|
| 1 | **P1·性能** | `GET /runs` 列表每个元素带**完整 audit 数组** | `RunApiService.java:793`；真机 2 条 3335 B 已含 audit len=5 | 列表默认返回摘要（不含 audit），`?include=audit=1` 才带；500 条时否则可达数 MB 且逐 run 读审计 |
| 2 | P2·资源 | 控制台 `/api/health` 每次请求起 PowerShell 探进程（~10s），页面每 10s 轮询 | `console/server.py:106,144` | 30 秒缓存（时间源可注入，便于测试） |
| 3 | P2·可扩展 | 去重表/审批账/chain 日志只追加、整体读取 | `gateway.py:920 _seen_keys` 每消息读全文件；提醒线程每 60s 读审批账 | 按日轮转 + 上限压缩；`_seen_keys` 改内存集合 + 启动加载 |
| 4 | P2·契约 | `audit_payload.result` 自由字符串且参与哈希（评审 23 未解） | `contract`（v0.4.0） | 改 `result_digest`（sha256）或明确"原始字节"口径 |
| 5 | P2·契约 | `openWorldHint` 映射未落地（`outcome_unknown` 预测变量） | 工具分档仍用自造 tier/side_effect | 落一张 MCP ToolAnnotations 映射表 |
| 6 | P2·CI | 公开仓 CI 只跑 Python；"双实现逐字节一致"仍靠自述 | `.github/workflows/conformance.yml` | T13-2：Java 生成 golden 输出入仓 + CI diff |
| 7 | P2·测试 | 测试期间操作常驻进程 ⇒ 集成用例假红（我犯过两次） | 2026-11-07 两次 8 红假象 | 集成测试加 `pytest -m integration` 并文档声明"跑测试期间禁止启停常驻" |
| 8 | P3·可维护 | `gateway.py` 1215 行、`chain.py` 1411 行、`RunApiService.java` 2100 行 | — | 按职责拆（审批点击 / 结果卡 / 去重 / 派单编排） |
| 9 | P3·可维护 | `snapshot()` 每次从 store 重查 + 组装 | `RunApiService` | 列表/详情共用轻量 DTO，避免重复读 |

---

## 三、审查中确认"做对了"的（别在后续改坏）

1. **派单时序**：先鉴权 → 双键去重并 fsync → 建 run → **接单卡先行**（`on_dispatched`）→ worker → 结果卡；失败不向飞书抛。
2. **R6**：成败只由 worker 自述 `reason.kind` 判定，不读 stderr。
3. **脱敏**：`describe_config()` 输出的 `app_secret` 已打码（`mT***SK`），日志零凭据。
4. **降级守卫**：审计链坏 ⇒ 写通道 500、读通道放行（且 reconcile 拒绝往坏链补）。
5. **审计证据门**：离开 `outcome_unknown` 无 `evidence_ref` ⇒ 运行时直接拒写（`StateTransitionAudit`），与 `--replay` 同口径。
6. **测试纪律**：三处"假绿"被阴性对照钉死（链篡改、缺 tier、`transitions=0`）。

---

## 四、工具扫描结果（供复核）

- `python -m compileall v2 scripts` ⇒ exit 0（修复后无 SyntaxWarning）。
- 危险模式：`eval/exec` **0**、`shell=True` **0**、裸 `except:` **0**、`tempfile` **0**；`except Exception` 35 处（已抽查 2 处 worker 收尾路径，均为"先结案再抛"）。
- `verify --level all` ⇒ **制度层 5/5（R1/R2/R6/RECEIPTS/CREDENTIALS）+ 运行层 4/4（契约 46 文件一致/conformance/healthz/event-e2e 61ms）**。
- V2 全量测试：**758 passed + 4 skipped**；M1：`mvn -o test` **exit 0**（233 用例，含新增 7 条列表接口测试）。
