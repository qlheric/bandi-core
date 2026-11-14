# 跨 Agent 共享记忆（M0/M1）

## 一句话

所有适配 Agent 共用 **一套 MemoryStore + 一套协议**：仓库作用域记忆、任务 Brief、候选/签核、项目结束整理成全局工作流。不是“每个 Agent 各带一份记忆”。

## 分层

| 层 | 作用域 | 内容 | 生命周期 |
|---|---|---|---|
| L0 任务上下文 | `context_id` | Brief + 任务/结果/依赖 | 短命，按任务重建 |
| L1 仓库记忆 | `repo:<git remote|path hash>` | 决策、事实、playbook、结果摘要、产物指针 | 库内长期 |
| L2 全局记忆 | `global` | 跨库 playbook、偏好、稳定事实 | 签核后长期 |

写入默认是 **candidate**；Lead 签核后才 `active`；项目结束只生成**全局候选**，不会自动改全局库。

## 三种入口，同一份库

1. **CLI**（所有 CLI Agent 都能用）
   ```powershell
   python scripts/memory.py search "八步门"
   python scripts/memory.py remember --kind decision --title "..." --body "..."
   python scripts/memory.py brief --task task_xxx
   python scripts/memory.py promote mem_xxx --target global --actor lead
   python scripts/memory.py consolidate --project p1 --task task_1 --task task_2 --actor lead
   python scripts/memory.py audit --limit 20
   ```
2. **MCP**（Claude Code / Codex / Cursor / OpenCode 等）
   ```json
   {
     "mcpServers": {
       "bandi-memory": {
         "command": "python",
         "args": ["scripts/memory_mcp.py"],
         "env": {"BANDI_DATA_DIR": "G:\\Agentwork_v2\\var"}
       }
     }
   }
   ```
   工具：`memory_search` / `memory_remember` / `memory_list` / `memory_brief`。
3. **Context Pack 文件**（任何不会调 MCP 的 Agent）
   - job worktree 自动生成 `.bandi/context/context.md`；
   - 任务 prompt 追加“先读此文件，不要重读全量历史”；
   - 文件来源是仓库 Brief，非聊天记录。

## 任务流

```text
任务开始 → 编译 Brief（repo + global + task）
         → 写入 worktree/.bandi/context/context.md
         → Agent 只读 Brief / 按需检索
任务结束 → Result Envelope → 自动写 episodic candidate
         → Lead 在记忆页签核
项目结束 → consolidate(project_id) → 全局 candidate
         → 逐条签核为 active playbook/fact
```

## 为什么不会每个 Agent 重读一遍

- Brief 有 token 预算（默认 2500），只带相关决策/事实/playbook；
- Agent 拿到的是 `baseline + 本任务结果`，不是全量事件；
- 项目/全局记忆按 `repo_id` 隔离，检索只回本库 + 全局；
- 原生 `CLAUDE.md` / Kimi / Hermes 私有记忆不当共享事实，最多作为习惯。

## 安全/治理

- 每条有 `source`（owner/verified/agent/external）、`confidence`、`provenance`、`hash`；
- 候选默认不生效；晋升必须写 actor；
- 不存聊天记录/密钥；只存结论 + 出处；
- 跨库隔离；全局晋升需要显式签核。

## M2 已完成

- Result Envelope 支持结构化 `context_delta`：`decisions/facts/open_questions/files/next_actions`；决策/事实自动落候选，开放问题/文件进 episodic。
- 项目结束整理支持 `task_ids` 证据：
  - 生成项目档案候选（记忆 + 任务结果）；
  - ≥2 个完成任务时生成「观察到的流程」playbook 候选，必须 Lead 签核；
  - 不自动改全局 active。
- 检索排序：owner > verified > agent；playbook/decision 优先，再看更新时间。

## M3 已完成

- 检索：trigram FTS5（中文连续子串）+ LIKE 回退；owner/verified/agent、playbook/decision、更新时间排序；短查询自动回退。
- 审计：`memory_audit` 记录 remember/activate/promote/project.close/consolidate；`GET /api/memory/audit`、CLI `audit`。
- 项目生命周期：`close_project` 关闭项目并整理；`GET /api/memory/projects` 可核 active/closed。
- 端到端：任务 `context_delta` → 候选 → 项目关闭 → 项目档案/playbook 候选 → 签核 → Brief。
- 任务级 Context Pack：dispatch 可带 `task_id`，Brief 编译任务/依赖/项目；Task 已有 `project_id`，项目整理可自动收本项目的任务。

## 当前边界（M3）





- 检索是 SQLite `LIKE`（CJK 安全），不是向量检索；量大后再加 FTS/向量/rerank；
- playbook 候选是“从已完成任务账观察出的流程”，不是 LLM 自动归纳；
- 向量/rerank 检索未做（当前 lexical + trigram）。

## 文件

- 核心：`v2/memory/store.py`
- HTTP：`v2/console/server.py` 的 `/api/memory/*`
- CLI：`scripts/memory.py`
- MCP：`scripts/memory_mcp.py`
- 前端：控制台「记 · 记忆」
