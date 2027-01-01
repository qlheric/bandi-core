"""v2.0.0 上下文台账、只读仓库摄取与 AC 级 AI 员工执行闭环 HTTP 处理器（双审加固版）。

安全边界（对齐 Claude + DSH 跨家族复审清零要求）：
1. **HTTP 严格工作区路径囚禁（P0-1）**：绝不接受任意宿主机绝对路径！`intake-repo` 与
   `ac-runs/dispatch` 的目录参数仅允许：① `<data_dir>/fde/engagements/<eid>/` 内安全相对子目录；
   或 ② 显式配置环境变量 `BANDI_ALLOWED_INTAKE_ROOTS` 白名单内的只读目录；越界一律 `403 unsafe_workspace`；
2. **身份强绑定、禁主令牌自填伪造 SoD（P0-2）**：派单人、复核人、录账人一律绑定已鉴权操作员身份
   （`named_operator` / `sso` 取 `ctx.email`，`master_token` 绑定 `"master-token"`），拒绝请求体伪造；
   同时放行 `reviewer` 角色专用调用 `POST .../ac-runs/{rid}/review` 执行独立复核；
3. **布尔/整数参数安全解析（P2）**：`"false"` 正确解析为 `False`，非法整数返回 `400 invalid` 而非 500。
"""

from __future__ import annotations

import hashlib
import os
import re
import urllib.parse
from pathlib import Path
from typing import Any, Mapping

from v2.fde import ac_worker as fde_ac_worker_mod
from v2.fde import context_ledger as fde_ctx_mod
from v2.fde import repo_intake as fde_repo_intake_mod
from v2.fde import store as fde_store_mod
from v2.fde import worker_runtime as fde_worker_rt_mod
from v2.fde import worker_spi as fde_worker_spi_mod

from .fde_routes_common import (
    FDE_WRITE_HTTP_STATUS,
    _WRITE_LOG_MODULE,
    _actor_context,
    _check_engagement_scope,
    run_logged_write,
)

ALLOWED_INTAKE_ROOTS_ENV = "BANDI_ALLOWED_INTAKE_ROOTS"
_SAFE_SUBDIR_RE = re.compile(r"^[A-Za-z0-9._/-]{1,160}$")
_ALLOWED_TOKEN_RE = re.compile(r"^allowed:([1-9][0-9]*):([0-9a-f]{8})(?:/(.+))?$")
_RESERVED_ENGAGEMENT_DIRS = frozenset({
    "ac-runs",
    "ards",
    "capability",
    "discovery",
    "eval-runs",
    "events",
    "evidence",
    "exports",
    "external-receipts",
    "handover",
    "patrol",
    "portal",
    "post-launch-reviews",
    "shadow-runs",
    "vendor-governance",
})


def _is_safe_segment(seg: str) -> bool:
    text = str(seg or "").strip()
    return bool(text) and len(text) <= 128 and not any(bad in text for bad in ("/", "\\", "..", ":"))


def _parse_bool(raw: Any, *, default: bool = False) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)) and raw in (0, 1):
        return bool(raw)
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off", ""):
            return False
    return default


def _parse_int(raw: Any, label: str, *, default: int, low: int, high: int, err_cls: type[Exception]) -> int:
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        raise err_cls("invalid", f"{label} 必须是整数")
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise err_cls("invalid", f"{label} 必须是整数") from exc
    return max(low, min(val, high))


def _authenticated_actor(ctx: Any) -> str:
    """严格绑定已鉴权操作员身份（绝不信任请求体 actor 覆盖，杜绝主令牌单人伪造 SoD）。"""
    email = str(getattr(ctx, "email", "") or "").strip()
    if email:
        return email
    return str(getattr(ctx, "actor_label", "") or "master-token").strip() or "master-token"


def _allowed_intake_roots() -> list[Path]:
    raw = str(os.environ.get(ALLOWED_INTAKE_ROOTS_ENV, "") or "").strip()
    if not raw:
        return []
    roots: list[Path] = []
    seen: set[str] = set()
    for chunk in raw.split(os.pathsep):
        item = chunk.strip()
        if not item:
            continue
        try:
            p = Path(item).resolve()
            key = os.path.normcase(str(p))
            if p.is_dir() and key not in seen:
                seen.add(key)
                roots.append(p)
        except OSError:
            continue
    return roots


def _workspace_token_for_root(index: int, root: Path) -> str:
    """生成不含宿主机路径信息的稳定不透明白名单工作区标识。"""
    digest = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:8]
    return f"allowed:{index}:{digest}"


def _desensitized_workspace_name(root: Path, index: int) -> str:
    """仅取末级目录名并脱敏，绝不暴露盘符、用户名或父目录路径。"""
    raw = str(root.name or "").strip()
    cleaned = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "_", raw).strip("._-")
    if not cleaned or ":" in raw or "\\" in raw or "/" in raw:
        return f"workspace-{index}"
    return cleaned[:64]


def list_allowed_workspaces(data_dir: Path, *, engagement_id: str = "") -> dict[str, Any]:
    """返回脱敏后的只读白名单工作区列表（不泄露宿主机绝对路径）。"""
    roots = _allowed_intake_roots()
    workspaces: list[dict[str, Any]] = [
        {
            "workspace_id": ".",
            "name": "engagement-root",
            "label": "当前项目受管目录（.）",
            "scope": "engagement_relative",
            "readonly": True,
        }
    ]
    if engagement_id:
        try:
            eng_dir = fde_store_mod.engagement_dir(Path(data_dir), engagement_id).resolve()
            if eng_dir.is_dir():
                sub_count = 0
                for child in sorted(eng_dir.iterdir(), key=lambda p: p.name.lower()):
                    if sub_count >= 20:
                        break
                    name = child.name
                    if (
                        not name
                        or name.startswith(".")
                        or name in _RESERVED_ENGAGEMENT_DIRS
                        or not _SAFE_SUBDIR_RE.match(name)
                    ):
                        continue
                    try:
                        if child.is_symlink() or not child.is_dir():
                            continue
                        resolved = child.resolve()
                        if not resolved.is_relative_to(eng_dir):
                            continue
                    except OSError:
                        continue
                    workspaces.append(
                        {
                            "workspace_id": name,
                            "name": name,
                            "label": f"项目子目录：{name}",
                            "scope": "engagement_relative",
                            "readonly": True,
                        }
                    )
                    sub_count += 1
        except (OSError, ValueError):
            pass

    for idx, root in enumerate(roots, start=1):
        name = _desensitized_workspace_name(root, idx)
        workspaces.append(
            {
                "workspace_id": _workspace_token_for_root(idx, root),
                "name": name,
                "label": f"{name}（白名单只读目录 #{idx}）",
                "scope": "allowed_root",
                "readonly": True,
            }
        )

    return {
        "env_var": ALLOWED_INTAKE_ROOTS_ENV,
        "configured": len(roots) > 0,
        "allowed_roots_count": len(roots),
        "allow_engagement_relative": True,
        "workspaces": workspaces,
    }


def _resolve_allowed_token(text: str, allow_roots: list[Path], err_cls: type[Exception]) -> Path:
    """解析 `allowed:<idx>:<hash8>[/<safe_rel>]` 不透明标识并强校验边界。"""
    m = _ALLOWED_TOKEN_RE.match(text.replace("\\", "/"))
    if not m:
        raise err_cls("unsafe_workspace", "白名单工作区标识非法或未授权")
    idx = int(m.group(1))
    digest = m.group(2)
    rel = (m.group(3) or "").strip()
    if idx < 1 or idx > len(allow_roots):
        raise err_cls("unsafe_workspace", "白名单工作区标识无效或未配置 BANDI_ALLOWED_INTAKE_ROOTS")
    root = allow_roots[idx - 1]
    expected = _workspace_token_for_root(idx, root)
    if expected != f"allowed:{idx}:{digest}":
        raise err_cls("unsafe_workspace", "白名单工作区指纹不匹配，请刷新可用工作区列表")
    if not rel:
        if not root.is_dir():
            raise err_cls("not_found", "目标白名单目录不存在")
        return root
    if ":" in rel or "\\" in rel or rel.startswith("/") or ".." in rel.split("/") or not _SAFE_SUBDIR_RE.match(rel):
        raise err_cls("unsafe_workspace", "白名单工作区子路径非法")
    target = (root / rel).resolve()
    if not (target == root or target.is_relative_to(root)):
        raise err_cls("unsafe_workspace", "白名单工作区子路径越界")
    if not target.is_dir():
        raise err_cls("not_found", f"白名单工作区子目录不存在：{rel}")
    return target


def _resolve_http_jailed_dir(
    data_dir: Path,
    eid: str,
    raw_path: Any,
    *,
    allow_empty: bool,
    err_cls: type[Exception],
) -> Path | None:
    """HTTP 入口严格目录囚禁：仅允许当前 Engagement 内相对子目录，或 BANDI_ALLOWED_INTAKE_ROOTS 白名单内目录。"""
    text = str(raw_path or "").strip()
    if not text:
        if allow_empty:
            return None
        raise err_cls("invalid", "目录路径不能为空")

    eng_dir = fde_store_mod.engagement_dir(Path(data_dir), eid).resolve()
    allow_roots = _allowed_intake_roots()

    # 0) 优先解析脱敏不透明白名单标识 `allowed:<idx>:<hash8>[/<safe_rel>]`
    if text.startswith("allowed:"):
        return _resolve_allowed_token(text, allow_roots, err_cls)

    # 1) 若命中服务端显式白名单根（BANDI_ALLOWED_INTAKE_ROOTS），仅允许白名单根及其内部目录
    if allow_roots:
        try:
            cand = Path(text).resolve()
        except OSError as exc:
            raise err_cls("unsafe_workspace", "非法目录路径") from exc
        for root in allow_roots:
            if cand == root or cand.is_relative_to(root):
                if not cand.is_dir():
                    raise err_cls("not_found", f"目标目录不存在：{text}")
                return cand

    # 2) 默认仅允许当前 Engagement 目录内安全相对子目录（拒绝盘符、UNC、绝对路径与 ..）
    norm = text.replace("\\", "/")
    if norm == ".":
        if not eng_dir.is_dir():
            raise err_cls("not_found", f"Engagement 目录不存在：{eid}")
        return eng_dir
    if (
        ":" in text
        or text.startswith(("/", "\\"))
        or ".." in norm.split("/")
        or not _SAFE_SUBDIR_RE.match(norm)
    ):
        raise err_cls(
            "unsafe_workspace",
            "HTTP 入口禁止访问任意宿主机绝对路径：请传入项目目录内安全相对子目录，或由管理员配置 BANDI_ALLOWED_INTAKE_ROOTS 白名单（本机任意路径请使用 CLI scripts/fde.py）",
        )
    target = (eng_dir / norm).resolve()
    if not target.is_relative_to(eng_dir):
        raise err_cls("unsafe_workspace", "目录解析后越出当前 Engagement 边界")
    if not target.is_dir():
        raise err_cls("not_found", f"项目内子目录不存在：{norm}")
    return target


def _get_worker_runtime(handler: Any) -> fde_worker_rt_mod.WorkerRuntime:
    app = getattr(handler, "app", None)
    getter = getattr(app, "get_worker_runtime", None)
    if callable(getter):
        return getter()
    rt = getattr(app, "_fallback_worker_runtime", None)
    if rt is None:
        rt = fde_worker_rt_mod.WorkerRuntime(Path(handler.app.data_dir))
        rt.recover_orphaned_jobs()
        if app is not None:
            setattr(app, "_fallback_worker_runtime", rt)
    return rt


def handle_v20_get(
    handler: Any,
    parts: list[str],
    query: Mapping[str, list[str]] | None = None,
) -> bool:
    """分派 v2.0 / Phase 3 只读 GET 路由（`allowed-workspaces`、`worker-adapters`、`context-ledger`、原型安全预览、`ac-runs` 及异步作业事件流）。"""
    if parts == ["fde", "allowed-workspaces"]:
        _actor_context(handler)
        eid = (((query or {}).get("engagement_id") or [""])[0] or "").strip()
        if eid:
            if not _is_safe_segment(eid):
                handler._send_coded_error(400, "invalid", "engagement_id 非法")
                return True
            if not _check_engagement_scope(handler, eid):
                return True
        payload = list_allowed_workspaces(Path(handler.app.data_dir), engagement_id=eid)
        handler._send_json(200, payload)
        return True

    if parts == ["fde", "worker-adapters"]:
        _actor_context(handler)
        handler._send_json(200, {"adapters": fde_worker_spi_mod.list_worker_adapters()})
        return True

    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "context-ledger":
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        summary = fde_ctx_mod.summarize_context_ledger(Path(handler.app.data_dir), eid)
        handler._send_json(200, {"context_ledger": summary})
        return True

    if (
        len(parts) == 7
        and parts[:2] == ["fde", "engagements"]
        and parts[3:5] == ["context-ledger", "prototypes"]
        and parts[6] == "preview"
    ):
        eid = urllib.parse.unquote(parts[2])
        pid = urllib.parse.unquote(parts[5])
        if not _is_safe_segment(eid) or not _is_safe_segment(pid):
            handler._send_coded_error(400, "invalid", "engagement_id 或 prototype_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        try:
            preview = fde_ctx_mod.load_safe_prototype_preview(
                Path(handler.app.data_dir),
                eid,
                pid,
                allowed_roots=_allowed_intake_roots(),
            )
        except fde_ctx_mod.ContextLedgerError as exc:
            status_map = {
                "not_found": 404,
                "unsafe_prototype_path": 403,
                "unsafe_prototype_html": 403,
                "prototype_too_large": 413,
                "integrity_error": 409,
                "unsupported_prototype_type": 400,
            }
            handler._send_coded_error(status_map.get(exc.code, 400), exc.code, str(exc))
            return True
        handler._send_json(200, {"preview": preview})
        return True

    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "ac-runs":
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        summary = fde_ac_worker_mod.summarize_ac_runs(Path(handler.app.data_dir), eid)
        handler._send_json(200, {"ac_runs_summary": summary})
        return True

    if (
        len(parts) == 6
        and parts[:2] == ["fde", "engagements"]
        and parts[3] == "ac-runs"
        and parts[5] == "patch"
    ):
        eid = urllib.parse.unquote(parts[2])
        rid = urllib.parse.unquote(parts[4])
        if not _is_safe_segment(eid) or not _is_safe_segment(rid):
            handler._send_coded_error(400, "invalid", "engagement_id 或 run_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        try:
            patch_doc = fde_ac_worker_mod.get_ac_run_patch(Path(handler.app.data_dir), eid, rid)
        except fde_ac_worker_mod.AcWorkerError as exc:
            status = 404 if exc.code == "not_found" else (409 if exc.code in ("integrity_error", "corrupt") else 400)
            handler._send_coded_error(status, exc.code, str(exc))
            return True
        handler._send_json(200, {"patch": patch_doc})
        return True

    if (
        len(parts) == 5
        and parts[:2] == ["fde", "engagements"]
        and parts[3:] == ["ac-runs", "jobs"]
    ):
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        rt = _get_worker_runtime(handler)
        handler._send_json(200, {"jobs": rt.list_jobs(eid)})
        return True

    if (
        len(parts) == 7
        and parts[:2] == ["fde", "engagements"]
        and parts[3:5] == ["ac-runs", "jobs"]
        and parts[6] == "events"
    ):
        eid = urllib.parse.unquote(parts[2])
        rid = urllib.parse.unquote(parts[5])
        if not _is_safe_segment(eid) or not _is_safe_segment(rid):
            handler._send_coded_error(400, "invalid", "engagement_id 或 run_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        q = query or {}
        try:
            after_seq = _parse_int(
                (q.get("after_seq") or ["0"])[0],
                "after_seq",
                default=0,
                low=0,
                high=10_000_000,
                err_cls=fde_worker_rt_mod.WorkerRuntimeError,
            )
            wait_ms = _parse_int(
                (q.get("wait_ms") or ["0"])[0],
                "wait_ms",
                default=0,
                low=0,
                high=fde_worker_rt_mod.MAX_POLL_WAIT_MS,
                err_cls=fde_worker_rt_mod.WorkerRuntimeError,
            )
            srv = getattr(handler, "server", None)
            rt = _get_worker_runtime(handler)
            res = rt.poll_job_events(
                eid,
                rid,
                after_seq=after_seq,
                wait_ms=wait_ms,
                draining_fn=lambda: bool(getattr(srv, "draining", False)),
                drain_event=getattr(srv, "drain_event", None),
            )
        except fde_worker_rt_mod.WorkerRuntimeError as exc:
            status = 404 if exc.code == "not_found" else 400
            handler._send_coded_error(status, exc.code, str(exc))
            return True
        handler._send_json(200, res)
        return True

    if (
        len(parts) == 5
        and parts[:2] == ["fde", "engagements"]
        and parts[3:] == ["ac-runs", "context-preview"]
    ):
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        ac_id = (((query or {}).get("ac_id") or [""])[0] or "").strip()
        try:
            pack = fde_ac_worker_mod.build_ac_context_bundle(Path(handler.app.data_dir), eid, ac_id)
        except fde_ac_worker_mod.AcWorkerError as exc:
            status = 404 if exc.code in ("not_found", "ac_not_found") else (409 if exc.code in ("ard_missing", "corrupt") else 400)
            handler._send_coded_error(status, exc.code, str(exc))
            return True
        handler._send_json(200, {"context_preview": pack})
        return True

    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "golden-cases":
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        from v2.fde import golden_eval as fde_golden_mod

        try:
            cases = fde_golden_mod.list_golden_cases(Path(handler.app.data_dir), eid)
        except fde_golden_mod.GoldenEvalError as exc:
            handler._send_coded_error(FDE_WRITE_HTTP_STATUS.get(exc.code, 400), exc.code, str(exc))
            return True
        handler._send_json(200, {"golden_cases": cases, "count": len(cases)})
        return True

    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "shadow-diffs":
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        from v2.fde import golden_eval as fde_golden_mod

        try:
            diffs = fde_golden_mod.list_shadow_diffs(Path(handler.app.data_dir), eid)
        except fde_golden_mod.GoldenEvalError as exc:
            handler._send_coded_error(FDE_WRITE_HTTP_STATUS.get(exc.code, 400), exc.code, str(exc))
            return True
        handler._send_json(200, {"shadow_diffs": diffs, "count": len(diffs)})
        return True

    return False


def handle_v20_write(handler: Any, parts: list[str], body: Mapping[str, Any]) -> bool:
    """分派 v2.0 POST 写路由（`intake-repo`、`context-ledger/*`、`ac-runs/*`）。"""
    if len(parts) < 4 or parts[:2] != ["fde", "engagements"]:
        return False
    eid = urllib.parse.unquote(parts[2])
    tail = parts[3:]

    if tail == ["intake-repo"]:
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        _serve_intake_repo(handler, eid, body)
        return True

    if tail == ["archaeology"]:
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        _serve_archaeology(handler, eid, body)
        return True

    if tail and tail[0] == "context-ledger":
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        return _dispatch_context_write(handler, eid, tail[1:], body)

    if tail and tail[0] == "ac-runs":
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        return _dispatch_ac_run_write(handler, eid, tail[1:], body)

    if tail == ["golden-cases"]:
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        from v2.fde import golden_eval as fde_golden_mod

        data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
        run_logged_write(
            handler,
            "fde.golden_case.create",
            {"engagement_id": eid[:120]},
            domain_errors=(fde_golden_mod.GoldenEvalError,),
            fn=lambda ctx: fde_golden_mod.create_golden_case(
                Path(handler.app.data_dir),
                eid,
                title=data.get("title", ""),
                assertions=data.get("assertions") or (),
                case_id=data.get("case_id", ""),
                description=data.get("description", ""),
                source_type=data.get("source_type", "manual"),
                source_ref=data.get("source_ref", ""),
                ac_ids=data.get("ac_ids") or (),
                artifacts=data.get("artifacts") if isinstance(data.get("artifacts"), Mapping) else None,
                actor=_authenticated_actor(ctx),
            ),
            after_fn=lambda res: {
                "case_id": res["golden_case"]["case_id"],
                "idempotent": bool(res.get("idempotent")),
            },
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    if tail == ["golden-cases", "compile"]:
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        from v2.fde import golden_eval as fde_golden_mod

        data = body if isinstance(body, Mapping) else {}
        run_logged_write(
            handler,
            "fde.golden_case.compile",
            {"engagement_id": eid[:120], "source_type": str(data.get("source_type") or "")[:48]},
            domain_errors=(fde_golden_mod.GoldenEvalError,),
            fn=lambda ctx: fde_golden_mod.compile_golden_case_from_failure(
                Path(handler.app.data_dir),
                eid,
                source_type=data.get("source_type", ""),
                source_id=data.get("source_id", ""),
                target_path=data.get("target_path", ""),
                forbidden_text=data.get("forbidden_text", ""),
                forbidden_pattern=data.get("forbidden_pattern", ""),
                metric_path=data.get("metric_path", ""),
                max_threshold=data.get("max_threshold"),
                min_threshold=data.get("min_threshold"),
                title=data.get("title", ""),
                description=data.get("description", ""),
                actor=_authenticated_actor(ctx),
            ),
            after_fn=lambda res: {
                "case_id": res["golden_case"]["case_id"],
                "source_type": res["golden_case"]["source_type"],
                "idempotent": bool(res.get("idempotent")),
            },
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    if tail == ["shadow-diffs"]:
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        from v2.fde import golden_eval as fde_golden_mod

        data = body if isinstance(body, Mapping) else {}
        run_logged_write(
            handler,
            "fde.shadow_diff.run",
            {"engagement_id": eid[:120], "baseline_run_id": str(data.get("baseline_run_id") or "")[:64]},
            domain_errors=(fde_golden_mod.GoldenEvalError,),
            fn=lambda ctx: fde_golden_mod.run_shadow_diff(
                Path(handler.app.data_dir),
                eid,
                baseline_run_id=data.get("baseline_run_id", ""),
                candidate_run_id=data.get("candidate_run_id", ""),
                candidate_workspace=_resolve_http_jailed_dir(
                    Path(handler.app.data_dir),
                    eid,
                    data.get("candidate_workspace") or data.get("workspace"),
                    allow_empty=True,
                    err_cls=fde_golden_mod.GoldenEvalError,
                ),
                suite_name=str(data.get("suite_name") or "golden-shadow-diff"),
                diff_id=str(data.get("diff_id") or ""),
                actor=_authenticated_actor(ctx),
            ),
            after_fn=lambda res: {
                "diff_id": res["shadow_diff"]["diff_id"],
                "verdict": res["shadow_diff"]["verdict"],
                "regression_blocked": bool(res["shadow_diff"]["regression_blocked"]),
            },
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    return False


def _serve_intake_repo(handler: Any, eid: str, body: Mapping[str, Any]) -> None:
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    apply_flag = _parse_bool(data.get("apply"), default=False)
    run_logged_write(
        handler,
        "fde.repo.intake",
        {"engagement_id": eid[:120], "apply": apply_flag},
        domain_errors=(fde_repo_intake_mod.RepoIntakeError, fde_ctx_mod.ContextLedgerError),
        fn=lambda ctx: fde_repo_intake_mod.intake_repo(
            Path(handler.app.data_dir),
            eid,
            _resolve_http_jailed_dir(
                Path(handler.app.data_dir),
                eid,
                data.get("repo_path", ""),
                allow_empty=False,
                err_cls=fde_repo_intake_mod.RepoIntakeError,
            ),
            apply=apply_flag,
            actor=_authenticated_actor(ctx),
            max_files=_parse_int(
                data.get("max_files"),
                "max_files",
                default=fde_repo_intake_mod.MAX_SCAN_FILES,
                low=10,
                high=10_000,
                err_cls=fde_repo_intake_mod.RepoIntakeError,
            ),
        ),
        after_fn=lambda res: {
            "engagement_id": eid[:120],
            "scanned_files_count": res["scanned_files_count"],
            "applied": res["applied"],
        },
        response_fn=lambda res: {"intake_result": res},
    )


def _serve_archaeology(handler: Any, eid: str, body: Mapping[str, Any]) -> None:
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    apply_flag = _parse_bool(data.get("apply"), default=True)
    gen_ard = _parse_bool(data.get("generate_ard_draft"), default=False)
    run_logged_write(
        handler,
        "fde.repo.archaeology",
        {"engagement_id": eid[:120], "apply": apply_flag, "generate_ard_draft": gen_ard},
        domain_errors=(fde_repo_intake_mod.RepoIntakeError, fde_ctx_mod.ContextLedgerError),
        fn=lambda ctx: fde_repo_intake_mod.archaeology_intake_and_ard_draft(
            Path(handler.app.data_dir),
            eid,
            _resolve_http_jailed_dir(
                Path(handler.app.data_dir),
                eid,
                data.get("repo_path", ""),
                allow_empty=False,
                err_cls=fde_repo_intake_mod.RepoIntakeError,
            ),
            apply=apply_flag,
            generate_ard_draft=gen_ard,
            actor=_authenticated_actor(ctx),
            max_files=_parse_int(
                data.get("max_files"),
                "max_files",
                default=fde_repo_intake_mod.MAX_SCAN_FILES,
                low=10,
                high=10_000,
                err_cls=fde_repo_intake_mod.RepoIntakeError,
            ),
        ),
        after_fn=lambda res: {
            "engagement_id": eid[:120],
            "structure_state": res["structure_state"],
            "evidence_state": res["evidence_state"],
            "created_ard": bool(res.get("created_ard")),
        },
        response_fn=lambda res: {"archaeology": res},
    )


def _dispatch_context_write(handler: Any, eid: str, sub: list[str], body: Mapping[str, Any]) -> bool:
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    errs = (fde_ctx_mod.ContextLedgerError,)

    if sub == ["sources"]:
        run_logged_write(
            handler,
            "fde.context.source.add",
            {"engagement_id": eid[:120]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.add_raw_source(
                Path(handler.app.data_dir),
                eid,
                kind=data.get("kind", "repo_doc"),
                title=data.get("title", ""),
                ref=data.get("ref", ""),
                sha256=data.get("sha256", ""),
                bytes_size=_parse_int(
                    data.get("bytes_size"), "bytes_size", default=0, low=0, high=50_000_000, err_cls=fde_ctx_mod.ContextLedgerError
                ),
                excerpt=data.get("excerpt", ""),
                actor=_authenticated_actor(ctx),
            ),
            after_fn=lambda res: {"source_id": res["raw_source"]["source_id"]},
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    if sub == ["facts"]:
        run_logged_write(
            handler,
            "fde.context.fact.add",
            {"engagement_id": eid[:120]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.add_business_fact(
                Path(handler.app.data_dir),
                eid,
                category=data.get("category", "business_rule"),
                statement=data.get("statement", ""),
                source_refs=data.get("source_refs") or (),
                linked_ac_ids=data.get("linked_ac_ids") or (),
                semantic_meta=data.get("semantic_meta"),
                actor=_authenticated_actor(ctx),
            ),
            after_fn=lambda res: {"fact_id": res["business_fact"]["fact_id"]},
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    if len(sub) == 3 and sub[0] == "facts" and sub[2] == "revise":
        fid = urllib.parse.unquote(sub[1])
        run_logged_write(
            handler,
            "fde.context.fact.revise",
            {"engagement_id": eid[:120], "fact_id": fid[:64]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.revise_business_fact(
                Path(handler.app.data_dir),
                eid,
                fid,
                new_statement=data.get("new_statement", ""),
                reason=data.get("reason", ""),
                source_refs=data.get("source_refs"),
                linked_ac_ids=data.get("linked_ac_ids"),
                semantic_meta=data.get("semantic_meta"),
                actor=_authenticated_actor(ctx),
            ),
            after_fn=lambda res: {"fact_id": res["business_fact"]["fact_id"], "has_alert": bool(res.get("impact_alert"))},
            response_fn=lambda res: res,
        )
        return True

    if sub == ["assumptions"]:
        run_logged_write(
            handler,
            "fde.context.assumption.add",
            {"engagement_id": eid[:120]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.add_assumption(
                Path(handler.app.data_dir),
                eid,
                statement=data.get("statement", ""),
                verification_plan=data.get("verification_plan", ""),
                linked_ac_ids=data.get("linked_ac_ids") or (),
                actor=_authenticated_actor(ctx),
            ),
            after_fn=lambda res: {"assumption_id": res["assumption"]["assumption_id"]},
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    if len(sub) == 3 and sub[0] == "assumptions" and sub[2] == "resolve":
        aid = urllib.parse.unquote(sub[1])
        run_logged_write(
            handler,
            "fde.context.assumption.resolve",
            {"engagement_id": eid[:120], "assumption_id": aid[:64]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.resolve_assumption(
                Path(handler.app.data_dir),
                eid,
                aid,
                action=data.get("action", "promote"),
                note=data.get("note", ""),
                fact_category=data.get("fact_category", "business_rule"),
                source_refs=data.get("source_refs") or (),
                actor=_authenticated_actor(ctx),
            ),
            after_fn=lambda res: {"status": res["assumption"]["status"]},
            response_fn=lambda res: res,
        )
        return True

    if sub == ["questions"]:
        run_logged_write(
            handler,
            "fde.context.question.add",
            {"engagement_id": eid[:120]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.add_open_question(
                Path(handler.app.data_dir),
                eid,
                question=data.get("question", ""),
                owner=data.get("owner", "client_dri"),
                severity=data.get("severity", "normal"),
                linked_ac_ids=data.get("linked_ac_ids") or (),
                actor=_authenticated_actor(ctx),
            ),
            after_fn=lambda res: {"question_id": res["open_question"]["question_id"]},
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    if len(sub) == 3 and sub[0] == "questions" and sub[2] == "resolve":
        qid = urllib.parse.unquote(sub[1])
        run_logged_write(
            handler,
            "fde.context.question.resolve",
            {"engagement_id": eid[:120], "question_id": qid[:64]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.resolve_open_question(
                Path(handler.app.data_dir),
                eid,
                qid,
                resolution=data.get("resolution", ""),
                promote_to_fact=_parse_bool(data.get("promote_to_fact"), default=True),
                record_confirmed=_parse_bool(data.get("record_confirmed"), default=False),
                fact_category=data.get("fact_category", "business_rule"),
                source_refs=data.get("source_refs") or (),
                actor=_authenticated_actor(ctx),
            ),
            after_fn=lambda res: {"status": res["open_question"]["status"]},
            response_fn=lambda res: res,
        )
        return True

    if sub == ["confirmed"]:
        run_logged_write(
            handler,
            "fde.context.confirmed.add",
            {"engagement_id": eid[:120]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.add_confirmed_record(
                Path(handler.app.data_dir),
                eid,
                title=data.get("title", ""),
                decision=data.get("decision", ""),
                scope_impact=data.get("scope_impact", ""),
                confirmed_by=data.get("confirmed_by") or _authenticated_actor(ctx),
                recorded_by=_authenticated_actor(ctx),
                source_refs=data.get("source_refs") or (),
                linked_ac_ids=data.get("linked_ac_ids") or (),
            ),
            after_fn=lambda res: {"record_id": res["confirmed_record"]["record_id"]},
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    if sub == ["interfaces"]:
        run_logged_write(
            handler,
            "fde.context.interface.add",
            {"engagement_id": eid[:120]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.add_system_interface(
                Path(handler.app.data_dir),
                eid,
                system_name=data.get("system_name", ""),
                interface_ref=data.get("interface_ref", ""),
                protocol=data.get("protocol", "rest"),
                access_mode=data.get("access_mode", "read_only"),
                data_level=data.get("data_level", "L2"),
                approval_policy=data.get("approval_policy", ""),
                notes=data.get("notes", ""),
                contract_meta=data.get("contract_meta"),
                actor=_authenticated_actor(ctx),
            ),
            after_fn=lambda res: {"interface_id": res["system_interface"]["interface_id"]},
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    if sub == ["prototypes"]:
        run_logged_write(
            handler,
            "fde.context.prototype.add",
            {"engagement_id": eid[:120]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.add_prototype(
                Path(handler.app.data_dir),
                eid,
                title=data.get("title", ""),
                artifact_ref=data.get("artifact_ref", ""),
                artifact_sha256=data.get("artifact_sha256", ""),
                notes=data.get("notes", ""),
                actor=_authenticated_actor(ctx),
            ),
            after_fn=lambda res: {"prototype_id": res["prototype"]["prototype_id"]},
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    if len(sub) == 3 and sub[0] == "prototypes" and sub[2] == "feedback":
        pid = urllib.parse.unquote(sub[1])
        run_logged_write(
            handler,
            "fde.context.prototype.feedback",
            {"engagement_id": eid[:120], "prototype_id": pid[:64]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.add_prototype_feedback(
                Path(handler.app.data_dir),
                eid,
                pid,
                reviewer=data.get("reviewer") or _authenticated_actor(ctx),
                recorded_by=_authenticated_actor(ctx),
                summary=data.get("summary", ""),
                decision_impact=data.get("decision_impact", ""),
                promote_to_confirmed=_parse_bool(data.get("promote_to_confirmed"), default=False),
                linked_ac_ids=data.get("linked_ac_ids") or (),
            ),
            after_fn=lambda res: {"note_id": res["feedback"]["note_id"]},
            response_fn=lambda res: res,
        )
        return True

    if len(sub) == 3 and sub[0] == "impacts" and sub[2] == "clear":
        aid = urllib.parse.unquote(sub[1])
        run_logged_write(
            handler,
            "fde.context.impact.clear",
            {"engagement_id": eid[:120], "alert_id": aid[:64]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.clear_impact_alert(
                Path(handler.app.data_dir),
                eid,
                aid,
                actor=_authenticated_actor(ctx),
                note=data.get("note", ""),
            ),
            after_fn=lambda res: {"status": res["impact_alert"]["status"]},
            response_fn=lambda res: res,
        )
        return True

    return False


def _dispatch_ac_run_write(handler: Any, eid: str, sub: list[str], body: Mapping[str, Any]) -> bool:
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    errs = (
        fde_ac_worker_mod.AcWorkerError,
        fde_ctx_mod.ContextLedgerError,
        fde_worker_rt_mod.WorkerRuntimeError,
        fde_worker_spi_mod.WorkerSpiError,
    )

    if sub == ["batch"]:
        run_logged_write(
            handler,
            "fde.ac_run.job.batch_start",
            {
                "engagement_id": eid[:120],
                "ac_count": len(data.get("ac_ids")) if isinstance(data.get("ac_ids"), list) else 0,
            },
            domain_errors=errs,
            fn=lambda ctx: _get_worker_runtime(handler).start_ac_batch_jobs(
                eid,
                ac_ids=data.get("ac_ids") if isinstance(data.get("ac_ids"), list) else None,
                depends_on=data.get("depends_on") if isinstance(data.get("depends_on"), Mapping) else None,
                mode=data.get("mode", "deterministic_workspace_check"),
                fde_role=data.get("fde_role", "builder"),
                instruction=data.get("instruction", ""),
                workspace=_resolve_http_jailed_dir(
                    Path(handler.app.data_dir),
                    eid,
                    data.get("workspace"),
                    allow_empty=True,
                    err_cls=fde_worker_rt_mod.WorkerRuntimeError,
                ),
                search_query=data.get("search_query", ""),
                pinned_agent_id=data.get("pinned_agent_id", ""),
                auto_ai_review=_parse_bool(data.get("auto_ai_review"), default=True),
                actor=_authenticated_actor(ctx),
                max_steps=_parse_int(
                    data.get("max_steps"), "max_steps", default=4, low=1, high=12, err_cls=fde_worker_rt_mod.WorkerRuntimeError
                ),
                max_concurrency=_parse_int(
                    data.get("max_concurrency"), "max_concurrency", default=4, low=1, high=8, err_cls=fde_worker_rt_mod.WorkerRuntimeError
                ),
                enable_mcp_readonly_tools=_parse_bool(data.get("enable_mcp_readonly_tools"), default=False),
                stream_tokens=_parse_bool(data.get("stream_tokens"), default=False),
                run_docker_tests=_parse_bool(data.get("run_docker_tests"), default=False),
                docker_runner=str(data.get("docker_runner") or "unittest"),
                docker_test_targets=(
                    [str(x) for x in data.get("docker_test_targets")]
                    if isinstance(data.get("docker_test_targets"), list)
                    else ()
                ),
                max_repair_rounds=_parse_int(
                    data.get("max_repair_rounds"), "max_repair_rounds", default=2, low=0, high=2, err_cls=fde_worker_rt_mod.WorkerRuntimeError
                ),
                allow_test_file_edits=_resolve_allow_test_file_edits(
                    ctx, data.get("allow_test_file_edits"), fde_worker_rt_mod.WorkerRuntimeError
                ),
            ),
            after_fn=lambda res: {"batch_id": res["batch_id"], "count": res["count"], "layers": len(res["layers"])},
            response_fn=lambda res: res,
            ok_status=202,
        )
        return True

    if sub == ["jobs"]:
        run_logged_write(
            handler,
            "fde.ac_run.job.start",
            {"engagement_id": eid[:120], "ac_id": str(data.get("ac_id") or "")[:64]},
            domain_errors=errs,
            fn=lambda ctx: _get_worker_runtime(handler).start_ac_job(
                eid,
                ac_id=data.get("ac_id", ""),
                mode=data.get("mode", "deterministic_workspace_check"),
                fde_role=data.get("fde_role", "builder"),
                instruction=data.get("instruction", ""),
                workspace=_resolve_http_jailed_dir(
                    Path(handler.app.data_dir),
                    eid,
                    data.get("workspace"),
                    allow_empty=True,
                    err_cls=fde_worker_rt_mod.WorkerRuntimeError,
                ),
                search_query=data.get("search_query", ""),
                pinned_agent_id=data.get("pinned_agent_id", ""),
                external_receipt=data.get("external_receipt") if isinstance(data.get("external_receipt"), Mapping) else None,
                auto_ai_review=_parse_bool(data.get("auto_ai_review"), default=True),
                actor=_authenticated_actor(ctx),
                max_steps=_parse_int(
                    data.get("max_steps"), "max_steps", default=4, low=1, high=12, err_cls=fde_worker_rt_mod.WorkerRuntimeError
                ),
                enable_mcp_readonly_tools=_parse_bool(data.get("enable_mcp_readonly_tools"), default=False),
                stream_tokens=_parse_bool(data.get("stream_tokens"), default=False),
                patch_edits=data.get("patch_edits"),
                run_docker_tests=_parse_bool(data.get("run_docker_tests"), default=False),
                docker_runner=str(data.get("docker_runner") or "unittest"),
                docker_test_targets=(
                    [str(x) for x in data.get("docker_test_targets")]
                    if isinstance(data.get("docker_test_targets"), list)
                    else ()
                ),
                max_repair_rounds=_parse_int(
                    data.get("max_repair_rounds"), "max_repair_rounds", default=2, low=0, high=2, err_cls=fde_worker_rt_mod.WorkerRuntimeError
                ),
                allow_test_file_edits=_resolve_allow_test_file_edits(
                    ctx, data.get("allow_test_file_edits"), fde_worker_rt_mod.WorkerRuntimeError
                ),
            ),
            after_fn=lambda job: {"run_id": job["run_id"], "status": job["status"]},
            response_fn=lambda job: {"job": job, "run_id": job["run_id"]},
            ok_status=202,
        )
        return True

    if len(sub) == 3 and sub[0] == "jobs" and sub[2] == "cancel":
        rid = urllib.parse.unquote(sub[1])
        if not _is_safe_segment(rid):
            handler._send_coded_error(400, "invalid", "run_id 非法")
            return True
        run_logged_write(
            handler,
            "fde.ac_run.job.cancel",
            {"engagement_id": eid[:120], "run_id": rid[:64]},
            domain_errors=errs,
            fn=lambda ctx: _get_worker_runtime(handler).cancel_job(
                eid,
                rid,
                actor=_authenticated_actor(ctx),
            ),
            after_fn=lambda res: {"run_id": rid[:64], "status": res["job"]["status"], "idempotent": res["idempotent"]},
            response_fn=lambda res: res,
        )
        return True

    if len(sub) == 2 and sub[1] == "ai-review":
        rid = urllib.parse.unquote(sub[0])
        if not _is_safe_segment(rid):
            handler._send_coded_error(400, "invalid", "run_id 非法")
            return True
        run_logged_write(
            handler,
            "fde.ac_run.ai_review",
            {"engagement_id": eid[:120], "run_id": rid[:64]},
            domain_errors=errs,
            fn=lambda ctx: fde_ac_worker_mod.run_cross_family_ai_review(
                Path(handler.app.data_dir),
                eid,
                rid,
                reviewer_agent_id=data.get("reviewer_agent_id", ""),
                actor=_authenticated_actor(ctx),
            ),
            after_fn=lambda res: {
                "run_id": rid[:64],
                "verdict": res["ai_review"]["verdict"],
                "verifier_model_family": res["ai_review"]["verifier_model_family"],
            },
            response_fn=lambda res: {"ac_run": res["ac_run"], "ai_review": res["ai_review"]},
        )
        return True

    if sub == ["dispatch"]:
        def _resolve_dispatch_patch_edits(raw_data: Mapping[str, Any]) -> Any:
            edits = raw_data.get("patch_edits")
            if edits:
                return edits
            raw_text = str(raw_data.get("raw_patch_text") or "").strip()
            if not raw_text:
                return None
            from v2.bandi_cli_harness import parse_patch_edits_input

            try:
                return parse_patch_edits_input(raw_text)
            except ValueError as exc:
                raise fde_ac_worker_mod.AcWorkerError("invalid", f"补丁文本解析失败：{exc}") from None

        run_logged_write(
            handler,
            "fde.ac_run.dispatch",
            {"engagement_id": eid[:120], "ac_id": str(data.get("ac_id") or "")[:64]},
            domain_errors=errs,
            fn=lambda ctx: fde_ac_worker_mod.dispatch_ac_run(
                Path(handler.app.data_dir),
                eid,
                ac_id=data.get("ac_id", ""),
                mode=data.get("mode", "deterministic_workspace_check"),
                fde_role=data.get("fde_role", "builder"),
                instruction=data.get("instruction", ""),
                workspace=_resolve_http_jailed_dir(
                    Path(handler.app.data_dir),
                    eid,
                    data.get("workspace"),
                    allow_empty=True,
                    err_cls=fde_ac_worker_mod.AcWorkerError,
                ),
                search_query=data.get("search_query", ""),
                pinned_agent_id=data.get("pinned_agent_id", ""),
                external_receipt=data.get("external_receipt") if isinstance(data.get("external_receipt"), Mapping) else None,
                actor=_authenticated_actor(ctx),
                max_steps=_parse_int(
                    data.get("max_steps"), "max_steps", default=4, low=1, high=12, err_cls=fde_ac_worker_mod.AcWorkerError
                ),
                enable_mcp_readonly_tools=_parse_bool(data.get("enable_mcp_readonly_tools"), default=False),
                patch_edits=_resolve_dispatch_patch_edits(data),
                run_docker_tests=_parse_bool(data.get("run_docker_tests"), default=False),
                docker_runner=str(data.get("docker_runner") or "unittest"),
                docker_test_targets=(
                    [str(x) for x in data.get("docker_test_targets")]
                    if isinstance(data.get("docker_test_targets"), list)
                    else ()
                ),
                max_repair_rounds=_parse_int(
                    data.get("max_repair_rounds"), "max_repair_rounds", default=2, low=0, high=2, err_cls=fde_ac_worker_mod.AcWorkerError
                ),
                allow_test_file_edits=_resolve_allow_test_file_edits(
                    ctx, data.get("allow_test_file_edits"), fde_ac_worker_mod.AcWorkerError
                ),
            ),
            after_fn=lambda res: {
                "run_id": res["ac_run"]["run_id"],
                "status": res["ac_run"]["status"],
            },
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    if len(sub) == 2 and sub[1] == "review":
        rid = urllib.parse.unquote(sub[0])
        if not _is_safe_segment(rid):
            handler._send_coded_error(400, "invalid", "run_id 非法")
            return True
        run_logged_write(
            handler,
            "fde.ac_run.review",
            {"engagement_id": eid[:120], "run_id": rid[:64]},
            domain_errors=errs,
            allow_reviewer=True,
            fn=lambda ctx: _checked_review(handler, ctx, eid, rid, data),
            after_fn=lambda res: {
                "run_id": rid[:64],
                "decision": res["review"]["decision"],
                "event_id": res["review"]["event_id"],
            },
            response_fn=lambda res: res,
        )
        return True

    if len(sub) == 3 and sub[1] == "patch" and sub[2] == "handoff-pack":
        rid = urllib.parse.unquote(sub[0])
        if not _is_safe_segment(rid):
            handler._send_coded_error(400, "invalid", "run_id 非法")
            return True
        from v2.fde import patch_sandbox as fde_patch_sb_mod
        import base64
        import time as _time

        actor_ctx = _actor_context(handler, require_write=True)
        write_log = handler.app.get_write_log()
        action = "fde.ac_run.patch_handoff_pack"
        entry_id = write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"engagement_id": eid[:120], "run_id": rid[:64]},
            result=_WRITE_LOG_MODULE.RESULT_STARTED,
        )
        started = _time.monotonic()
        try:
            res = fde_patch_sb_mod.build_patch_handoff_pack(
                Path(handler.app.data_dir),
                eid,
                rid,
            )
        except (fde_patch_sb_mod.PatchSandboxError, fde_ac_worker_mod.AcWorkerError) as exc:
            code = str(getattr(exc, "code", "invalid") or "invalid")
            handler._finish_write_log(write_log, entry_id, action, started, "error", code)
            handler._send_coded_error(FDE_WRITE_HTTP_STATUS.get(code, 400), code, str(exc))
            return True
        except OSError:
            handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
            handler._send_coded_error(500, "io_error", "生成补丁交接包失败")
            return True
        except Exception as exc:
            handler._finish_write_log(write_log, entry_id, action, started, "error", type(exc).__name__)
            raise

        handler._finish_write_log(
            write_log,
            entry_id,
            action,
            started,
            _WRITE_LOG_MODULE.RESULT_OK,
            None,
            after={"zip_sha256": res["zip_sha256"][:16], "patch_sha256": res["patch_sha256"][:16]},
        )
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(getattr(handler, "path", "")).query)
        fmt = ((qs.get("format") or [""])[0] or "").strip().lower()
        accept = str(handler.headers.get("Accept") or "").lower()
        if fmt == "binary" or "application/zip" in accept:
            handler._send(
                200,
                res["zip_bytes"],
                "application/zip",
                cache=False,
                extra_headers=[
                    ("Content-Disposition", f'attachment; filename="{res["filename"]}"'),
                    ("X-Bandi-Zip-Sha256", res["zip_sha256"]),
                    ("X-Bandi-Patch-Sha256", res["patch_sha256"]),
                ],
            )
            return True
        handler._send_json(
            200,
            {
                "handoff_pack": {
                    "schema_version": res["schema_version"],
                    "filename": res["filename"],
                    "zip_sha256": res["zip_sha256"],
                    "zip_bytes_len": res["zip_bytes_len"],
                    "patch_sha256": res["patch_sha256"],
                    "changed_files": res["changed_files"],
                    "manifest": res["manifest"],
                    "zip_base64": base64.b64encode(res["zip_bytes"]).decode("ascii"),
                }
            },
        )
        return True

    if len(sub) == 3 and sub[1] == "patch" and sub[2] == "takeover":
        rid = urllib.parse.unquote(sub[0])
        if not _is_safe_segment(rid):
            handler._send_coded_error(400, "invalid", "run_id 非法")
            return True
        from v2.fde import patch_takeover as fde_takeover_mod

        run_logged_write(
            handler,
            "fde.ac_run.patch.takeover",
            {"engagement_id": eid[:120], "parent_run_id": rid[:64]},
            domain_errors=errs,
            fn=lambda ctx: fde_takeover_mod.takeover_ac_run_patch(
                Path(handler.app.data_dir),
                eid,
                rid,
                workspace=_resolve_http_jailed_dir(
                    Path(handler.app.data_dir),
                    eid,
                    data.get("workspace"),
                    allow_empty=False,
                    err_cls=fde_ac_worker_mod.AcWorkerError,
                ),  # type: ignore[arg-type]
                actor=_authenticated_actor(ctx),
                patch_edits=data.get("patch_edits"),
                raw_patch_text=str(data.get("raw_patch_text") or ""),
                instruction=str(data.get("instruction") or ""),
                run_docker_tests=_parse_bool(data.get("run_docker_tests"), default=False),
                docker_runner=str(data.get("docker_runner") or "unittest"),
                docker_test_targets=(
                    [str(x) for x in data.get("docker_test_targets")]
                    if isinstance(data.get("docker_test_targets"), list)
                    else ()
                ),
                allow_test_file_edits=_resolve_allow_test_file_edits(
                    ctx, data.get("allow_test_file_edits"), fde_ac_worker_mod.AcWorkerError
                ),
            ),
            after_fn=lambda res: {"run_id": res["ac_run"]["run_id"], "parent_run_id": rid[:64], "status": res["ac_run"]["status"]},
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    if len(sub) == 3 and sub[1] == "patch" and sub[2] == "escalate":
        rid = urllib.parse.unquote(sub[0])
        if not _is_safe_segment(rid):
            handler._send_coded_error(400, "invalid", "run_id 非法")
            return True
        from v2.fde import patch_takeover as fde_takeover_mod

        run_logged_write(
            handler,
            "fde.ac_run.patch.escalate",
            {"engagement_id": eid[:120], "parent_run_id": rid[:64]},
            domain_errors=errs,
            fn=lambda ctx: fde_takeover_mod.escalate_ac_run_patch(
                Path(handler.app.data_dir),
                eid,
                rid,
                workspace=_resolve_http_jailed_dir(
                    Path(handler.app.data_dir),
                    eid,
                    data.get("workspace"),
                    allow_empty=False,
                    err_cls=fde_ac_worker_mod.AcWorkerError,
                ),  # type: ignore[arg-type]
                actor=_authenticated_actor(ctx),
                target_executor=str(data.get("target_executor") or ""),
                pinned_agent_id=str(data.get("pinned_agent_id") or ""),
                instruction=str(data.get("instruction") or ""),
                patch_strategy=str(data.get("patch_strategy") or "planned_multifile"),
                run_docker_tests=_parse_bool(data.get("run_docker_tests"), default=False),
                docker_runner=str(data.get("docker_runner") or "unittest"),
                docker_test_targets=(
                    [str(x) for x in data.get("docker_test_targets")]
                    if isinstance(data.get("docker_test_targets"), list)
                    else ()
                ),
                max_repair_rounds=_parse_int(
                    data.get("max_repair_rounds"), "max_repair_rounds", default=2, low=0, high=2, err_cls=fde_ac_worker_mod.AcWorkerError
                ),
                max_steps=_parse_int(
                    data.get("max_steps"), "max_steps", default=6, low=2, high=12, err_cls=fde_ac_worker_mod.AcWorkerError
                ),
                allow_test_file_edits=_resolve_allow_test_file_edits(
                    ctx, data.get("allow_test_file_edits"), fde_ac_worker_mod.AcWorkerError
                ),
            ),
            after_fn=lambda res: {"run_id": res["ac_run"]["run_id"], "parent_run_id": rid[:64], "status": res["ac_run"]["status"]},
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    if len(sub) == 2 and sub[1] == "promote":
        rid = urllib.parse.unquote(sub[0])
        if not _is_safe_segment(rid):
            handler._send_coded_error(400, "invalid", "run_id 非法")
            return True
        run_logged_write(
            handler,
            "fde.ac_run.promote",
            {"engagement_id": eid[:120], "run_id": rid[:64]},
            domain_errors=errs,
            fn=lambda ctx: fde_ac_worker_mod.promote_ac_run_to_evidence(
                Path(handler.app.data_dir),
                eid,
                rid,
                actor=_authenticated_actor(ctx),
                evidence_id=data.get("evidence_id", ""),
                kind=data.get("kind", "report"),
                fidelity=data.get("fidelity") if "fidelity" in data else None,
            ),
            after_fn=lambda res: {
                "run_id": rid[:64],
                "evidence_id": res["evidence"]["evidence_id"],
            },
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    return False


def _resolve_allow_test_file_edits(
    actor_ctx: Any,
    raw_val: Any,
    err_cls: type[Exception],
) -> bool:
    """反作弊 RBAC 门禁：普通写操作员不可通过请求体关闭 TEST-FILE-LOCK，仅 admin/lead/主令牌允许。"""
    requested = _parse_bool(raw_val, default=False)
    if not requested:
        return False
    if not getattr(actor_ctx, "can_emergency_lead", False):
        raise err_cls(  # type: ignore[call-arg]
            "forbidden",
            "反作弊红线：仅 admin / lead 角色允许临时解除测试文件编辑锁 allow_test_file_edits",
        )
    return True


def _checked_review(
    handler: Any,
    ctx: Any,
    eid: str,
    rid: str,
    data: Mapping[str, Any],
) -> dict[str, Any]:
    """强制仅 reviewer / fde_lead / tenant_admin 可签认独立复核，且复核人身份强绑定已鉴权上下文。"""
    role = str(getattr(ctx, "role", "") or "").strip()
    if role not in ("reviewer", "fde_lead", "tenant_admin"):
        raise fde_ac_worker_mod.AcWorkerError(
            "forbidden",
            f"独立复核仅限 reviewer / fde_lead / tenant_admin 角色执行，当前角色 {role} 无权批复",
        )
    return fde_ac_worker_mod.review_ac_run(
        Path(handler.app.data_dir),
        eid,
        rid,
        decision=data.get("decision", ""),
        review_note=data.get("review_note", ""),
        reviewer_actor=_authenticated_actor(ctx),
        reviewer_agent_id=data.get("reviewer_agent_id", ""),
        new_open_questions=data.get("new_open_questions") or (),
        sync_questions=_parse_bool(data.get("sync_questions"), default=True),
    )
