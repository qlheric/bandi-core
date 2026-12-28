"""原生 FastAPI Engagements / Portfolio / AC Runs / DAG Batch 路由（v4.0 Wave 2）。"""

from __future__ import annotations

from pathlib import Path
import time
from typing import Any

import anyio
from fastapi import APIRouter, Depends, Query, Request, Response

from v2.console import fde_routes_common as common_mod
from v2.console import fde_routes_v20 as fde_v20
from v2.fde import ac_worker as fde_ac_worker_mod
from v2.fde import api as fde_api_mod
from v2.fde import context_ledger as fde_ctx_mod
from v2.fde import portfolio as fde_portfolio_mod
from v2.fde import team_auth as team_auth_mod
from v2.fde import worker_runtime as fde_worker_rt_mod
from v2.fde import worker_spi as fde_worker_spi_mod

from . import deps

router = APIRouter(prefix="/api/fde", tags=["fde-core"])


@router.get(
    "/engagements",
    summary="查询 FDE 项目列表（原生 FastAPI 路由，支持 HA 3 表批量读与操作员 Scope 隔离）",
)
async def list_engagements_route(
    request: Request,
    tenant_id: str = Query(default=""),
    stage: str = Query(default=""),
    data_level: str = Query(default=""),
    customer: str = Query(default=""),
    q: str = Query(default=""),
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    app = deps.get_fde_app(request)

    def _load() -> list[dict[str, Any]]:
        items = fde_api_mod.list_engagements(
            Path(app.data_dir),
            tenant_id=tenant_id.strip(),
            stage=stage.strip(),
            data_level=data_level.strip(),
            customer=customer.strip(),
            q=q.strip(),
        )
        if actor.engagement_scopes:
            items = [row for row in items if actor.allows_engagement(str(row.get("engagement_id") or ""))]
        return items

    try:
        items = await anyio.to_thread.run_sync(_load)
    except (OSError, ValueError):
        return deps.fde_error_response(request, 500, "fde_read_error", "读取 Engagement 列表失败")
    return deps.fde_json_response(request, 200, {"items": items, "count": len(items)})


@router.get(
    "/engagements/{engagement_id}",
    summary="查询单个 FDE 项目完整投影（原生 FastAPI 路由，HA 3 表批量读）",
)
async def get_engagement_route(
    engagement_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    deps.check_engagement_scope(actor, engagement_id)
    app = deps.get_fde_app(request)
    try:
        payload = await anyio.to_thread.run_sync(
            lambda: fde_api_mod.engagement_detail(Path(app.data_dir), engagement_id)
        )
    except KeyError:
        return deps.fde_error_response(request, 404, "not_found", f"没有这个 Engagement：{engagement_id}")
    except ValueError as exc:
        return deps.fde_error_response(request, 400, "invalid", str(exc))
    except OSError:
        return deps.fde_error_response(request, 500, "fde_read_error", "读取 Engagement 失败")
    return deps.fde_json_response(request, 200, payload)


@router.get(
    "/portfolio",
    summary="查询多项目经营驾驶舱汇总（原生 FastAPI 路由，HA 3 表全量批量读）",
)
async def get_portfolio_route(
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    app = deps.get_fde_app(request)
    scopes = list(actor.engagement_scopes) if actor.engagement_scopes else None
    try:
        summary = await anyio.to_thread.run_sync(
            lambda: fde_portfolio_mod.build_portfolio_summary(
                Path(app.data_dir),
                allowed_engagements=scopes,
            )
        )
    except OSError:
        return deps.fde_error_response(request, 500, "fde_read_error", "读取多项目经营态势失败")
    return deps.fde_json_response(request, 200, {"portfolio": summary})


@router.get(
    "/allowed-workspaces",
    summary="查询脱敏后的允许只读工作区列表（不暴露宿主机绝对路径）",
)
async def get_allowed_workspaces_route(
    request: Request,
    engagement_id: str = Query(default=""),
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    eid = engagement_id.strip()
    if eid:
        if not fde_v20._is_safe_segment(eid):
            return deps.fde_error_response(request, 400, "invalid", "engagement_id 非法")
        deps.check_engagement_scope(actor, eid)
    app = deps.get_fde_app(request)
    payload = await anyio.to_thread.run_sync(
        lambda: fde_v20.list_allowed_workspaces(Path(app.data_dir), engagement_id=eid)
    )
    return deps.fde_json_response(request, 200, payload)


@router.get(
    "/worker-adapters",
    summary="列出受控可插拔 Worker SPI 适配器及其允许数据密级",
)
async def get_worker_adapters_route(
    request: Request,
    _actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    adapters = await anyio.to_thread.run_sync(fde_worker_spi_mod.list_worker_adapters)
    return deps.fde_json_response(request, 200, {"adapters": adapters})


@router.get(
    "/engagements/{engagement_id}/ac-runs",
    summary="查询单项目 AC 级 AI 员工执行汇总",
)
async def get_ac_runs_route(
    engagement_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    if not fde_v20._is_safe_segment(engagement_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    app = deps.get_fde_app(request)
    summary = await anyio.to_thread.run_sync(
        lambda: fde_ac_worker_mod.summarize_ac_runs(Path(app.data_dir), engagement_id)
    )
    return deps.fde_json_response(request, 200, {"ac_runs_summary": summary})


@router.get(
    "/engagements/{engagement_id}/ac-runs/jobs",
    summary="查询单项目异步 AC Worker 作业列表",
)
async def list_ac_jobs_route(
    engagement_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    if not fde_v20._is_safe_segment(engagement_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    app = deps.get_fde_app(request)
    jobs = await anyio.to_thread.run_sync(lambda: app.get_worker_runtime().list_jobs(engagement_id))
    return deps.fde_json_response(request, 200, {"jobs": jobs})


@router.post(
    "/engagements/{engagement_id}/ac-runs/batch",
    summary="批量/DAG 并行派发多个 AC Worker 异步作业（v4.0 Wave 2，支持依赖分层扇出与跨家族自动实审）",
)
async def start_ac_batch_route(
    engagement_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_write_actor),
) -> Response:
    if not fde_v20._is_safe_segment(engagement_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    data = await deps.read_json_body_bounded(request, max_bytes=1024 * 1024)
    app = deps.get_fde_app(request)
    action = "fde.ac_run.job.batch_start"
    started = time.monotonic()

    def _run_batch() -> dict[str, Any]:
        wlog = app.get_write_log()
        raw_ac_ids = data.get("ac_ids")
        target_meta = {
            "engagement_id": engagement_id[:120],
            "ac_count": len(raw_ac_ids) if isinstance(raw_ac_ids, list) else 0,
        }
        entry_id = wlog.append(
            action,
            actor=actor.actor_label,
            target=target_meta,
            result=deps._WRITE_LOG_MODULE.RESULT_STARTED,
        )
        try:
            ws = fde_v20._resolve_http_jailed_dir(
                Path(app.data_dir),
                engagement_id,
                data.get("workspace"),
                allow_empty=True,
                err_cls=fde_worker_rt_mod.WorkerRuntimeError,
            )
            max_steps = fde_v20._parse_int(
                data.get("max_steps"),
                "max_steps",
                default=4,
                low=1,
                high=12,
                err_cls=fde_worker_rt_mod.WorkerRuntimeError,
            )
            max_conc = fde_v20._parse_int(
                data.get("max_concurrency"),
                "max_concurrency",
                default=4,
                low=1,
                high=8,
                err_cls=fde_worker_rt_mod.WorkerRuntimeError,
            )
            depends_on = data.get("depends_on") if isinstance(data.get("depends_on"), dict) else None
            res = app.get_worker_runtime().start_ac_batch_jobs(
                engagement_id,
                ac_ids=raw_ac_ids if isinstance(raw_ac_ids, list) else None,
                depends_on=depends_on,
                mode=str(data.get("mode") or "deterministic_workspace_check"),
                fde_role=str(data.get("fde_role") or "builder"),
                instruction=str(data.get("instruction") or ""),
                workspace=ws,
                search_query=str(data.get("search_query") or ""),
                pinned_agent_id=str(data.get("pinned_agent_id") or ""),
                auto_ai_review=fde_v20._parse_bool(data.get("auto_ai_review"), default=True),
                actor=deps.authenticated_actor_identity(actor),
                max_steps=max_steps,
                max_concurrency=max_conc,
            )
        except (
            fde_ac_worker_mod.AcWorkerError,
            fde_ctx_mod.ContextLedgerError,
            fde_worker_rt_mod.WorkerRuntimeError,
            fde_worker_spi_mod.WorkerSpiError,
        ) as exc:
            code = str(getattr(exc, "code", "invalid") or "invalid")
            deps.finish_write_log_sync(app, entry_id, action, actor, started, "error", code)
            status = common_mod.FDE_WRITE_HTTP_STATUS.get(code, 400)
            raise deps.NativeHttpError(status, code, str(exc)) from None
        except Exception:
            deps.finish_write_log_sync(app, entry_id, action, actor, started, "error", "internal_error")
            raise

        deps.finish_write_log_sync(
            app,
            entry_id,
            action,
            actor,
            started,
            deps._WRITE_LOG_MODULE.RESULT_OK,
            None,
            after={
                "batch_id": res["batch_id"],
                "count": res["count"],
                "layers": len(res["layers"]),
            },
        )
        return res

    result = await anyio.to_thread.run_sync(_run_batch)
    return deps.fde_json_response(request, 202, result)


__all__ = ["router"]
