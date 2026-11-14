"""跨 Agent 共享记忆（M0）——仓库作用域、候选/晋升、Brief。

## 核心边界

- **一套协议，不是一套提示词**：所有 Agent 通过同一 MemoryStore 读写；
  CLI/HTTP/MCP 只是入口。
- 作用域三层：
  - `repo:<id>`：库内事实/决策/playbook，任务结束写候选；
  - `global`：跨库稳定 playbook/偏好，必须显式晋升；
  - brief：任务上下文，短命、按 token 预算编译。
- 默认 **agent 写入 = candidate**；`promote` 才进 active/global。
- 不存聊天记录；只存有出处、可复用的结论/流程/产物指针。
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

KINDS = ("fact", "decision", "playbook", "preference", "episodic", "artifact")
STATUSES = ("candidate", "active", "superseded", "rejected")
SOURCE_LEVELS = ("owner", "verified", "agent", "external")
SPACE_GLOBAL = "global"

_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)(password|passwd|secret|api[_-]?key|access[_-]?token)\s*[:=]\s*\S{8,}"),
)


class MemoryError(RuntimeError):
    """记忆库读写失败/参数不合法。"""


def repo_id_for(repo_root: Path) -> str:
    """库标识：优先 git remote；没有则用绝对路径哈希。"""
    import subprocess

    root = Path(repo_root).resolve()
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "config", "--get", "remote.origin.url"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        remote = (result.stdout or "").strip()
    except (OSError, subprocess.TimeoutExpired):
        remote = ""
    if remote:
        clean = re.sub(r"\.git$", "", remote).strip()
        clean = re.sub(r"^git@([^:]+):", r"\1/", clean)
        return "git:" + clean.lower()
    return "local:" + hashlib.sha256(str(root).lower().encode("utf-8")).hexdigest()[:16]


def repo_space(repo_id: str) -> str:
    return "repo:" + str(repo_id)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _contains_secret(text: str) -> bool:
    return any(pattern.search(str(text or "")) for pattern in _SECRET_PATTERNS)


def _hash(kind: str, title: str, body: str) -> str:
    raw = (str(kind) + "\n" + str(title) + "\n" + str(body)).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _loads(value: str, default: Any) -> Any:
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


class MemoryStore:
    def __init__(self, db_path: Path, *, repo_root: Path | None = None) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.repo_root = Path(repo_root).resolve() if repo_root else None
        self.repo_id = repo_id_for(self.repo_root) if self.repo_root else ""
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS entries (
                  id TEXT PRIMARY KEY,
                  space_id TEXT NOT NULL,
                  repo_id TEXT NOT NULL DEFAULT '',
                  project_id TEXT NOT NULL DEFAULT '',
                  kind TEXT NOT NULL,
                  title TEXT NOT NULL,
                  body TEXT NOT NULL,
                  status TEXT NOT NULL,
                  source TEXT NOT NULL DEFAULT 'agent',
                  provenance TEXT NOT NULL DEFAULT '{}',
                  tags TEXT NOT NULL DEFAULT '[]',
                  confidence REAL NOT NULL DEFAULT 0.5,
                  hash TEXT NOT NULL,
                  supersedes_id TEXT NOT NULL DEFAULT '',
                  created_at TEXT NOT NULL,
                  updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_entries_scope
                  ON entries(space_id, status, kind, updated_at);
                CREATE INDEX IF NOT EXISTS idx_entries_repo
                  ON entries(repo_id, project_id, status);
                CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(
                  entry_id UNINDEXED, title, body, tags
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS entries_trigram USING fts5(
                  entry_id UNINDEXED, title, body, tags, tokenize='trigram'
                );
                CREATE TABLE IF NOT EXISTS memory_audit (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  action TEXT NOT NULL,
                  entry_id TEXT NOT NULL DEFAULT '',
                  actor TEXT NOT NULL DEFAULT '',
                  detail TEXT NOT NULL DEFAULT '{}',
                  at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS projects (
                  id TEXT PRIMARY KEY,
                  repo_id TEXT NOT NULL,
                  name TEXT NOT NULL DEFAULT '',
                  status TEXT NOT NULL DEFAULT 'active',
                  created_at TEXT NOT NULL,
                  closed_at TEXT NOT NULL DEFAULT ''
                );
                """
            )

    def _row(self, row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        data = dict(row)
        for key in ("provenance", "tags"):
            data[key] = _loads(data.get(key) or "", {} if key == "provenance" else [])
        return data

    def _audit(self, conn: sqlite3.Connection, action: str, entry_id: str, actor: str, detail: Mapping[str, Any]) -> None:
        conn.execute(
            "INSERT INTO memory_audit(action, entry_id, actor, detail, at) VALUES (?,?,?,?,?)",
            (str(action), str(entry_id), str(actor), _json(dict(detail)), _now()),
        )

    def _fts_put(self, conn: sqlite3.Connection, entry_id: str, title: str, body: str, tags: list[str]) -> None:
        row = conn.execute("SELECT rowid FROM entries WHERE id=?", (entry_id,)).fetchone()
        if row is None:
            return
        conn.execute("DELETE FROM entries_fts WHERE rowid=?", (row[0],))
        conn.execute(
            "INSERT INTO entries_fts(rowid, entry_id, title, body, tags) VALUES (?,?,?,?,?)",
            (row[0], entry_id, title, body, " ".join(tags)),
        )
        conn.execute("DELETE FROM entries_trigram WHERE rowid=?", (row[0],))
        conn.execute(
            "INSERT INTO entries_trigram(rowid, entry_id, title, body, tags) VALUES (?,?,?,?,?)",
            (row[0], entry_id, title, body, " ".join(tags)),
        )

    def remember(
        self,
        *,
        title: str,
        body: str,
        kind: str = "fact",
        space_id: str | None = None,
        repo_id: str | None = None,
        project_id: str = "",
        source: str = "agent",
        provenance: Mapping[str, Any] | None = None,
        tags: Iterable[str] | None = None,
        confidence: float = 0.5,
        status: str = "candidate",
    ) -> dict[str, Any]:
        clean_title = str(title or "").strip()
        clean_body = str(body or "").strip()
        if not clean_title or not clean_body:
            raise MemoryError("title/body 不能为空")
        if _contains_secret(clean_title) or _contains_secret(clean_body):
            raise MemoryError("记忆里不允许写密钥/密码/token；请删除凭据后再记")
        if kind not in KINDS:
            raise MemoryError(f"kind 只能是 {' / '.join(KINDS)}")
        if status not in STATUSES:
            raise MemoryError(f"status 只能是 {' / '.join(STATUSES)}")
        if source not in SOURCE_LEVELS:
            raise MemoryError(f"source 只能是 {' / '.join(SOURCE_LEVELS)}")
        rid = str(repo_id if repo_id is not None else self.repo_id)
        sid = str(space_id or (repo_space(rid) if rid else SPACE_GLOBAL))
        if sid != SPACE_GLOBAL and not rid:
            raise MemoryError("repo 作用域必须带 repo_id")
        digest = _hash(kind, clean_title, clean_body)
        now = _now()
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM entries WHERE space_id=? AND hash=? AND status IN ('active','candidate') LIMIT 1",
                (sid, digest),
            ).fetchone()
            if existing is not None:
                return {**self._row(existing), "created": False}
            entry_id = "mem_" + hashlib.sha256((sid + digest + now).encode()).hexdigest()[:14]
            conn.execute(
                """INSERT INTO entries
                (id, space_id, repo_id, project_id, kind, title, body, status,
                 source, provenance, tags, confidence, hash, supersedes_id, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (entry_id, sid, rid, str(project_id or ""), kind, clean_title, clean_body,
                 status, source, _json(dict(provenance or {})), _json(list(tags or [])),
                 float(confidence), digest, "", now, now),
            )
            self._fts_put(conn, entry_id, clean_title, clean_body, list(tags or []))
            self._audit(conn, "remember", entry_id,
                        str((provenance or {}).get("created_by") or source),
                        {"kind": kind, "status": status, "space": sid, "project_id": project_id})
            row = conn.execute("SELECT * FROM entries WHERE id=?", (entry_id,)).fetchone()
            return {**self._row(row), "created": True}

    def get(self, entry_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            return self._row(conn.execute("SELECT * FROM entries WHERE id=?", (entry_id,)).fetchone())

    def list_entries(
        self,
        *,
        space_id: str | None = None,
        repo_id: str | None = None,
        project_id: str | None = None,
        status: str | None = None,
        kind: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        values: list[Any] = []
        if space_id:
            clauses.append("space_id=?")
            values.append(space_id)
        if repo_id is not None:
            clauses.append("repo_id=?")
            values.append(repo_id)
        if project_id is not None:
            clauses.append("project_id=?")
            values.append(project_id)
        if status:
            clauses.append("status=?")
            values.append(status)
        if kind:
            clauses.append("kind=?")
            values.append(kind)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM entries{where} ORDER BY updated_at DESC LIMIT ?",
                (*values, max(1, min(int(limit), 500))),
            ).fetchall()
            return [self._row(row) for row in rows]

    def search(
        self,
        query: str,
        *,
        repo_id: str | None = None,
        include_global: bool = True,
        status: str = "active",
        kind: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        text = str(query or "").strip()
        if not text:
            return self.list_entries(repo_id=repo_id, status=status, kind=kind, limit=limit)
        spaces = [repo_space(repo_id)] if repo_id else []
        if include_global:
            spaces.append(SPACE_GLOBAL)
        if not spaces:
            return []
        placeholders = ",".join("?" for _ in spaces)
        clauses = [f"e.space_id IN ({placeholders})", "e.status=?"]
        values: list[Any] = [*spaces, status]
        if kind:
            clauses.append("e.kind=?")
            values.append(kind)
        # trigram FTS 对中文连续子串有效；短查询/无命中回退 LIKE。
        if len(text) >= 3:
            try:
                sql = (
                    "SELECT e.* FROM entries e JOIN entries_trigram f ON f.rowid=e.rowid "
                    "WHERE entries_trigram MATCH ? AND {where} "
                    "ORDER BY CASE e.source WHEN 'owner' THEN 0 WHEN 'verified' THEN 1 ELSE 2 END, "
                    "CASE e.kind WHEN 'playbook' THEN 0 WHEN 'decision' THEN 1 ELSE 2 END, "
                    "e.updated_at DESC LIMIT ?"
                ).format(where=" AND ".join(clauses))
                with self._connect() as conn:
                    rows = conn.execute(sql, [text, *values, max(1, min(int(limit), 100))]).fetchall()
                    if rows:
                        return [self._row(row) for row in rows]
            except sqlite3.OperationalError:
                pass
        tokens = [part for part in re.split(r"\s+", text) if part]
        for token in tokens:
            clauses.append("(e.title LIKE ? OR e.body LIKE ? OR e.tags LIKE ?)")
            like = "%" + token.replace("%", "\\%").replace("_", "\\_") + "%"
            values.extend([like, like, like])
        sql = (
            "SELECT e.* FROM entries e WHERE {where} "
            "ORDER BY CASE e.source WHEN 'owner' THEN 0 WHEN 'verified' THEN 1 ELSE 2 END, "
            "CASE e.kind WHEN 'playbook' THEN 0 WHEN 'decision' THEN 1 ELSE 2 END, "
            "e.updated_at DESC LIMIT ?"
        ).format(where=" AND ".join(clauses))
        values.append(max(1, min(int(limit), 100)))
        with self._connect() as conn:
            rows = conn.execute(sql, values).fetchall()
            return [self._row(row) for row in rows]

    def promote(
        self,
        entry_id: str,
        *,
        target_space: str = SPACE_GLOBAL,
        actor: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        entry = self.get(entry_id)
        if entry is None:
            raise MemoryError(f"没有这条记忆：{entry_id}")
        if not str(actor or "").strip():
            raise MemoryError("晋升必须写 actor（谁签的）")
        if entry["status"] not in ("active", "candidate"):
            raise MemoryError("只有 active/candidate 记忆才能晋升")
        if entry["space_id"] == target_space:
            if entry["status"] == "candidate":
                return {**self.activate(entry_id, actor=actor), "created": False}
            return {**entry, "created": False}
        target_repo = entry.get("repo_id") or ""
        if target_space != SPACE_GLOBAL:
            target_repo = target_space.removeprefix("repo:")
        provenance = dict(entry.get("provenance") or {})
        provenance.update({"promoted_from": entry["id"], "promoted_by": actor, "promoted_note": note})
        result = self.remember(
            title=entry["title"], body=entry["body"], kind=entry["kind"],
            space_id=target_space, repo_id=target_repo, project_id=entry.get("project_id") or "",
            source=entry.get("source") or "agent", provenance=provenance,
            tags=entry.get("tags") or [], confidence=float(entry.get("confidence") or 0.5),
            status="active",
        )
        if result.get("status") != "active":
            result = self.activate(result["id"], actor=actor)
        with self._connect() as conn:
            self._audit(conn, "promote", result["id"], actor,
                        {"from": entry["id"], "target": target_space, "note": note})
        return result

    def activate(self, entry_id: str, *, actor: str = "") -> dict[str, Any]:
        if not str(actor or "").strip():
            raise MemoryError("激活必须写 actor")
        entry = self.get(entry_id)
        if entry is None:
            raise MemoryError(f"没有这条记忆：{entry_id}")
        with self._connect() as conn:
            conn.execute("UPDATE entries SET status='active', updated_at=? WHERE id=?", (_now(), entry_id))
            self._audit(conn, "activate", entry_id, actor, {})
            return self._row(conn.execute("SELECT * FROM entries WHERE id=?", (entry_id,)).fetchone())

    def brief(
        self,
        *,
        repo_id: str | None = None,
        task: Mapping[str, Any] | None = None,
        project_id: str = "",
        token_budget: int = 2500,
    ) -> dict[str, Any]:
        rid = str(repo_id if repo_id is not None else self.repo_id)
        spaces = [SPACE_GLOBAL] + ([repo_space(rid)] if rid else [])
        placeholders = ",".join("?" for _ in spaces)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM entries WHERE status='active' AND space_id IN ({placeholders}) "
                "AND kind IN ('fact','decision','playbook','preference') "
                "ORDER BY kind, updated_at DESC LIMIT 80",
                spaces,
            ).fetchall()
        entries = [self._row(row) for row in rows if not _contains_secret(str(row["body"]))]
        by_kind: dict[str, list[dict[str, Any]]] = {}
        for entry in entries:
            by_kind.setdefault(entry["kind"], []).append(entry)

        lines = ["# Bandi Context Brief", ""]
        if task:
            lines += [
                "## 当前任务", "",
                f"- id: {task.get('id','')}",
                f"- 标题: {task.get('title','')}",
                f"- 类型: {task.get('task_type','general')}",
                f"- 状态: {task.get('status','')}",
                f"- 项目: {task.get('project_id','') or '—'}",
                f"- 验收: {json.dumps(task.get('acceptance') or [], ensure_ascii=False)}",
                f"- 依赖: {', '.join(task.get('depends_on') or []) or '无'}",
                "",
            ]
            result = task.get("result") or {}
            if result:
                lines += ["## 最近结果", "", f"- {result.get('summary','')}", ""]
        cited: list[dict[str, Any]] = []
        titles = {"decision": "决策", "fact": "事实", "playbook": "工作流", "preference": "偏好"}
        for kind in ("decision", "fact", "playbook", "preference"):
            group = by_kind.get(kind) or []
            if not group:
                continue
            lines += [f"## {titles.get(kind, kind)}", ""]
            for entry in group:
                body = str(entry["body"]).strip().replace("\n", " ")
                if len(body) > 500:
                    body = body[:497] + "…"
                lines.append(f"- [{entry['id']}] {entry['title']}：{body}")
                cited.append({"id": entry["id"], "title": entry["title"], "kind": kind, "space": entry["space_id"]})
            lines.append("")
        markdown = "\n".join(lines).strip() + "\n"
        max_chars = max(800, int(token_budget) * 3)
        if len(markdown) > max_chars:
            markdown = markdown[:max_chars] + "\n…（Brief 已按 token 预算截断）\n"
        return {
            "markdown": markdown,
            "citations": cited,
            "token_estimate": max(1, len(markdown) // 3),
            "repo_id": rid,
            "entry_count": len(entries),
        }

    def consolidate_project(
        self,
        repo_id: str,
        project_id: str,
        *,
        actor: str = "",
        tasks: Iterable[Mapping[str, Any]] | None = None,
        project_name: str = "",
    ) -> dict[str, Any]:
        """项目结束：仓库记忆 → 全局候选；有任务证据时再生成项目档案/playbook 候选。"""
        if not str(actor or "").strip():
            raise MemoryError("整理项目必须写 actor")
        source_space = repo_space(repo_id)
        entries = self.list_entries(space_id=source_space, project_id=project_id, status="active", limit=500)
        created: list[dict[str, Any]] = []
        skipped: list[str] = []
        for entry in entries:
            result = self.remember(
                title=entry["title"], body=entry["body"], kind=entry["kind"],
                space_id=SPACE_GLOBAL, repo_id="", project_id=project_id,
                source=entry.get("source") or "agent",
                provenance={
                    "consolidated_from": entry["id"],
                    "consolidated_by": actor,
                    "source_repo": repo_id,
                },
                tags=entry.get("tags") or [], confidence=float(entry.get("confidence") or 0.5),
                status="candidate",
            )
            if result.get("created"):
                created.append(result)
            else:
                skipped.append(entry["id"])

        task_list = [dict(task) for task in (tasks or [])]
        archive_id = ""
        playbook_id = ""
        if entries or task_list:
            archive_lines = [
                "# 项目档案候选：%s" % (project_name or project_id),
                "",
                "- project_id: %s" % project_id,
                "- repo_id: %s" % repo_id,
                "- 记忆条目: %d" % len(entries),
                "- 任务: %d" % len(task_list),
                "",
                "## 记忆要点",
                "",
            ]
            archive_lines += ["- [%s] %s：%s" % (e["kind"], e["title"], str(e["body"])[:300]) for e in entries]
            if task_list:
                archive_lines += ["", "## 任务证据", ""]
                for task in task_list:
                    result = task.get("result") or {}
                    archive_lines.append(
                        "- %s [%s] %s" % (
                            task.get("title") or task.get("id") or "任务",
                            task.get("status") or "",
                            str(result.get("summary") or "")[:300],
                        )
                    )
            archive = self.remember(
                title="项目档案：" + (project_name or project_id),
                body="\n".join(archive_lines),
                kind="episodic", space_id=SPACE_GLOBAL, repo_id="", project_id=project_id,
                source="agent",
                provenance={"consolidated_by": actor, "source_repo": repo_id, "project_id": project_id},
                tags=["project_archive", "consolidation"], status="candidate",
            )
            archive_id = archive["id"]
            created.append(archive)

            completed = [task for task in task_list if str(task.get("status")) in ("done", "verified", "review")]
            if len(completed) >= 2:
                steps = []
                for index, task in enumerate(completed, 1):
                    result = task.get("result") or {}
                    steps.append(
                        "%d. %s（%s）— %s" % (
                            index, task.get("title") or task.get("id"), task.get("agent") or "未分配",
                            str(result.get("summary") or "")[:240],
                        )
                    )
                body = "\n".join([
                    "# 观察到的流程（候选，不是定论）",
                    "",
                    "- project_id: " + project_id,
                    "- 证据任务: " + ", ".join(str(task.get("id") or "") for task in completed),
                    "",
                    "## 步骤",
                    "",
                    *steps,
                    "",
                    "## 边界",
                    "",
                    "这是从已完成任务账自动整理的候选，需 Lead 审阅后晋升为全局 playbook。",
                ])
                playbook = self.remember(
                    title="工作流候选：" + (project_name or project_id),
                    body=body, kind="playbook", space_id=SPACE_GLOBAL, repo_id="",
                    project_id=project_id, source="agent",
                    provenance={"consolidated_by": actor, "source_repo": repo_id,
                                "task_ids": [str(task.get("id") or "") for task in completed]},
                    tags=["playbook", "consolidation"], status="candidate",
                )
                playbook_id = playbook["id"]
                created.append(playbook)
        with self._connect() as conn:
            self._audit(conn, "consolidate", archive_id or playbook_id, actor, {
                "project_id": project_id, "created": len(created),
                "archive_id": archive_id, "playbook_id": playbook_id,
            })
        return {
            "project_id": project_id,
            "created": created,
            "skipped": skipped,
            "count": len(created),
            "archive_id": archive_id,
            "playbook_id": playbook_id,
            "task_count": len(task_list),
        }


    def list_audit(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM memory_audit ORDER BY id DESC LIMIT ?",
                (max(1, min(int(limit), 500)),),
            ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item["detail"] = _loads(item.get("detail") or "", {})
                result.append(item)
            return result


    def list_projects(self, repo_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if repo_id is None:
                rows = conn.execute("SELECT * FROM projects ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM projects WHERE repo_id=? ORDER BY created_at DESC LIMIT ?",
                    (repo_id, limit),
                ).fetchall()
            return [dict(row) for row in rows]

    def close_project(
        self,
        repo_id: str,
        project_id: str,
        *,
        actor: str = "",
        tasks: Iterable[Mapping[str, Any]] | None = None,
        project_name: str = "",
    ) -> dict[str, Any]:
        if not str(actor or "").strip():
            raise MemoryError("关闭项目必须写 actor")
        result = self.consolidate_project(
            repo_id, project_id, actor=actor, tasks=tasks, project_name=project_name,
        )
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO projects(id, repo_id, name, status, created_at, closed_at)
                VALUES (?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                  name=excluded.name, status='closed', closed_at=excluded.closed_at""",
                (project_id, repo_id, project_name or project_id, "closed", now, now),
            )
            self._audit(conn, "project.close", project_id, actor, {"count": result.get("count")})
        result["project_status"] = "closed"
        return result


def default_store(data_dir: Path, repo_root: Path | None = None) -> "MemoryStore":
    """控制台/CLI/MCP 共用同一位置：`<data_dir>/memory/memory.db`。"""
    return MemoryStore(Path(data_dir) / "memory" / "memory.db", repo_root=repo_root)


def write_context_pack(workspace: Path, brief: Mapping[str, Any]) -> dict[str, Any]:
    """把 Brief 写进 worktree；所有 CLI 都能直接读这个文件。"""
    root = Path(workspace) / ".bandi" / "context"
    root.mkdir(parents=True, exist_ok=True)
    path = root / "context.md"
    path.write_text(str(brief.get("markdown") or ""), encoding="utf-8")
    manifest = {
        "repo_id": brief.get("repo_id", ""),
        "token_estimate": brief.get("token_estimate", 0),
        "citations": brief.get("citations", []),
    }
    (root / "manifest.json").write_text(_json(manifest), encoding="utf-8")
    return {"path": str(path), "manifest": str(root / "manifest.json"), **manifest}


__all__ = [
    "KINDS", "MemoryError", "MemoryStore", "default_store",
    "repo_id_for", "repo_space", "write_context_pack",
]
