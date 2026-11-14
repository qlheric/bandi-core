# Super Brain 只读知识源（S1）

Super Brain 是**能力/治理/岗位/工程/领域知识目录**，不是班底运行时记忆。
班底只读它；不回写。

## 入口

- CLI：`python scripts/superbrain.py list|search|read`
- HTTP：`GET /api/superbrain/catalog`、`/search?q=`、`/entries/{id}`、`/entries/{id}/read`
- MCP：`superbrain_catalog`、`superbrain_search`、`superbrain_read`
- 文件指针：`superbrain.mount_pointers(workspace, ids)` 写到 `.bandi/knowledge/`，只含 id/source/hash/version，不复制正文。

## 默认过滤

- 只扫 `10-岗位 / 20-能力域 / 30-工程 / 40-治理 / 90-来源与审查`；
- 只取 `status: live`；
- 默认排除 `reviewDue` 已过期；
- 跳过 `_模板`、`.obsidian`、`.aoci`。

## 用法

```bash
python scripts/superbrain.py search "测试体系"
python scripts/superbrain.py read eng.testing-system
```

MCP 客户端配置示例（Claude/Codex 等按各自格式接）：

```json
{
  "mcpServers": {
    "bandi-memory": {
      "command": "G:\\Agentwork_v2\\.venv\\Scripts\\python.exe",
      "args": ["G:\\Agentwork_v2\\scripts\\memory_mcp.py",
               "--data-dir", "G:\\Agentwork_v2\\var",
               "--superbrain-root", "G:\\Obsidian\\超级大脑"]
    }
  }
}
```

## 边界

- 不写 vault；
- 不把正文灌进 memory；
- 不把候选/草稿自动给 Agent；
- 任务结束的决策/结果进班底 memory，是否回灌 Super Brain 另行人工拍板。
