"""原生 FastAPI Engagements / Portfolio / AC Runs / DAG Batch 路由（v4.0 Wave 2）。"""

from __future__ import annotations

from pathlib import Path
import time
from typing import Any, Mapping

import anyio
from fastapi import APIRouter, Depends, Query, Request, Response

from v2.console import fde_routes_common as common_mod
from v2.console import fde_routes_v20 as fde_v20
from v2.fde import ac_worker as fde_ac_worker_mod
from v2.fde import api as fde_api_mod
from v2.fde import context_ledger as fde_ctx_mod
from v2.fde import copilot_engine as fde_copilot_mod
from v2.fde import governance_tier as fde_tier_mod
from v2.fde import plugin_mount as fde_plugin_mount_mod
from v2.fde import portfolio as fde_portfolio_mod
from v2.fde import repository as fde_repo_mod
from v2.fde import team_auth as team_auth_mod
from v2.fde import worker_runtime as fde_worker_rt_mod
from v2.fde import worker_spi as fde_worker_spi_mod

from . import deps

router = APIRouter(prefix="/api/fde", tags=["fde-core"])


def collect_bootstrap_payload(
    data_dir: Path,
    actor: team_auth_mod.ActorContext,
    *,
    selected_eid: str = "",
) -> dict[str, Any]:
    """构建单次往返首屏初始化响应（支持 HA 3 表全量批读，供 FastAPI 与 stdlib 路由共用）。"""
    ha_repo = fde_repo_mod.active_ha_repository(data_dir)
    if ha_repo is not None:
        with ha_repo.scoped_read_batch(all_engagements=True):
            items = fde_api_mod.list_engagements(data_dir)
            if actor.engagement_scopes:
                items = [row for row in items if actor.allows_engagement(str(row.get("engagement_id") or ""))]
            selected_detail: dict[str, Any] | None = None
            if selected_eid:
                try:
                    selected_detail = fde_api_mod.engagement_detail(data_dir, selected_eid)
                except (KeyError, ValueError):
                    selected_detail = None
    else:
        items = fde_api_mod.list_engagements(data_dir)
        if actor.engagement_scopes:
            items = [row for row in items if actor.allows_engagement(str(row.get("engagement_id") or ""))]
        selected_detail = None
        if selected_eid:
            try:
                selected_detail = fde_api_mod.engagement_detail(data_dir, selected_eid)
            except (KeyError, ValueError):
                selected_detail = None

    return {
        "schema_version": "bandi-bootstrap/1.0",
        "actor": {
            "operator_id": actor.operator_id,
            "email": actor.email,
            "role": actor.role,
            "can_write": actor.can_write,
            "can_emergency_lead": actor.can_emergency_lead,
            "auth_kind": actor.auth_kind,
        },
        "items": items,
        "count": len(items),
        "selected_detail": selected_detail,
        "allowed_workspaces": fde_v20.list_allowed_workspaces(data_dir, engagement_id=selected_eid),
        "worker_adapters": fde_worker_spi_mod.list_worker_adapters(),
    }


def collect_engagement_authority(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """构建轻量项目权威治理快照（含密级、ARD/AC、门禁与已挂载能力包摘要，供 workbench/CLI 零冗余单跳读取）。"""
    ha_repo = fde_repo_mod.active_ha_repository(data_dir)
    if ha_repo is not None:
        with ha_repo.scoped_read_batch(engagement_id=engagement_id):
            detail = fde_api_mod.engagement_detail(data_dir, engagement_id)
            tier = fde_tier_mod.get_governance_tier(data_dir, engagement_id)
            mount = fde_plugin_mount_mod.load_active_mount(data_dir, engagement_id)
    else:
        detail = fde_api_mod.engagement_detail(data_dir, engagement_id)
        tier = fde_tier_mod.get_governance_tier(data_dir, engagement_id)
        mount = fde_plugin_mount_mod.load_active_mount(data_dir, engagement_id)

    eng = detail.get("engagement") or {}
    ard = detail.get("ard") or {}
    dg = detail.get("delivery_gates") or {}
    acc = list(detail.get("acceptance") or [])
    mount_dict = mount if isinstance(mount, dict) else {}
    msnap = mount_dict.get("snapshot") if isinstance(mount_dict.get("snapshot"), dict) else {}
    raw_plugins = list(msnap.get("plugins") or mount_dict.get("plugins") or [])
    mounted_plugins: list[dict[str, Any]] = []
    mounted_rubric_ids: list[str] = []
    for p in raw_plugins:
        if not isinstance(p, dict):
            continue
        rids = [
            str(r.get("rubric_id") or r)
            for r in (p.get("rubrics") or p.get("rubric_ids") or [])
            if (isinstance(r, dict) and r.get("rubric_id")) or isinstance(r, str)
        ]
        for rid in rids:
            if rid and rid not in mounted_rubric_ids:
                mounted_rubric_ids.append(rid)
        mounted_plugins.append(
            {
                "plugin_id": str(p.get("plugin_id") or ""),
                "version": str(p.get("version") or ""),
                "plugin_kind": str(p.get("plugin_kind") or ""),
                "content_sha256": str(p.get("content_sha256") or ""),
                "requires_local_only": bool(p.get("requires_local_only", False)),
                "rubric_ids": rids,
            }
        )
    return {
        "schema_version": "bandi-authority/1.0",
        "engagement_id": str(eng.get("engagement_id") or engagement_id),
        "tenant_id": str(eng.get("tenant_id") or ""),
        "customer": str(eng.get("customer") or ""),
        "title": str(eng.get("title") or ""),
        "stage": str(eng.get("stage") or ""),
        "data_level": str(eng.get("data_level") or "L3"),
        "ard_version": ard.get("version"),
        "ard_status": str(ard.get("status") or ""),
        "ac_ids": [str(a.get("ac_id") or "") for a in acc if a.get("ac_id")],
        "covered_ac_ids": [str(a.get("ac_id") or "") for a in acc if a.get("covered") and a.get("ac_id")],
        "open_ac_ids": [str(a.get("ac_id") or "") for a in acc if not a.get("covered") and a.get("ac_id")],
        "release_ready": bool(dg.get("release_ready", False)),
        "release_blockers": list(dg.get("release_blockers") or []),
        "governance_tier_mode": str(tier.get("mode") or "enterprise_strict"),
        "plugin_mount_status": str(mount_dict.get("status") or "unmounted"),
        "requires_local_only": bool(msnap.get("effective_requires_local_only", False)),
        "active_plugin_bundle_sha256": str(mount_dict.get("active_bundle_sha256") or ""),
        "mounted_plugins": mounted_plugins,
        "mounted_rubric_ids": mounted_rubric_ids,
        "legal_hold_active": bool(((detail.get("legal_hold") or {}).get("active")) or False),
    }


@router.get(
    "/bootstrap",
    summary="单次往返首屏初始化（合并操作员身份、项目列表、可选当前项目详情、白名单工作区与 Worker 适配器）",
)
async def bootstrap_route(
    request: Request,
    engagement_id: str = Query(default=""),
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    app = deps.get_fde_app(request)
    data_dir = Path(app.data_dir)
    selected_eid = engagement_id.strip()
    if selected_eid:
        if not fde_v20._is_safe_segment(selected_eid):
            return deps.fde_error_response(request, 400, "invalid", "engagement_id 非法")
        deps.check_engagement_scope(actor, selected_eid)

    try:
        payload = await anyio.to_thread.run_sync(
            lambda: collect_bootstrap_payload(data_dir, actor, selected_eid=selected_eid)
        )
    except (OSError, ValueError):
        return deps.fde_error_response(request, 500, "fde_read_error", "读取首屏初始化数据失败")
    return deps.fde_json_response(request, 200, payload)


@router.get(
    "/engagements/{engagement_id}/authority",
    summary="轻量项目权威治理真相端点（< 2ms 决策字段，供 workbench/CLI/Agent 零冗余读取）",
)
async def engagement_authority_route(
    engagement_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    if not fde_v20._is_safe_segment(engagement_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    app = deps.get_fde_app(request)
    data_dir = Path(app.data_dir)

    try:
        payload = await anyio.to_thread.run_sync(
            lambda: collect_engagement_authority(data_dir, engagement_id)
        )
    except KeyError:
        return deps.fde_error_response(request, 404, "not_found", f"没有这个 Engagement：{engagement_id}")
    except ValueError as exc:
        return deps.fde_error_response(request, 400, "invalid", str(exc))
    except OSError:
        return deps.fde_error_response(request, 500, "fde_read_error", "读取项目权威状态失败")
    return deps.fde_json_response(request, 200, {"authority": payload})


@router.post(
    "/portfolio/copilot/ask",
    summary="跨项目组合级离线只读 FDE 副驾诊断（铁守 R3 零直写，可选本地隔离模型润色）",
)
async def portfolio_copilot_ask_route(
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    app = deps.get_fde_app(request)
    data = await deps.read_json_body_bounded(request, max_bytes=64 * 1024)
    question = str(data.get("question") or "").strip()
    use_local_llm = fde_v20._parse_bool(data.get("use_local_llm"), default=False)
    scopes = list(actor.engagement_scopes) if actor.engagement_scopes else None
    try:
        res = await anyio.to_thread.run_sync(
            lambda: fde_copilot_mod.ask_portfolio_copilot(
                Path(app.data_dir),
                question,
                allowed_engagements=scopes,
                actor=deps.authenticated_actor_identity(actor),
                use_local_llm=use_local_llm,
            )
        )
    except fde_copilot_mod.CopilotError as exc:
        status = 404 if exc.code == "not_found" else 400
        return deps.fde_error_response(request, status, exc.code, str(exc))
    return deps.fde_json_response(request, 200, {"copilot": res})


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


@router.get(
    "/engagements/{engagement_id}/ac-runs/{run_id}/patch",
    summary="只读获取沙箱化可验证补丁提案 unified.diff 与双层验真报告（每次读时强制重算 patch_sha256）",
)
async def get_ac_run_patch_route(
    engagement_id: str,
    run_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    if not fde_v20._is_safe_segment(engagement_id) or not fde_v20._is_safe_segment(run_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 或 run_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    app = deps.get_fde_app(request)
    try:
        patch_doc = await anyio.to_thread.run_sync(
            lambda: fde_ac_worker_mod.get_ac_run_patch(Path(app.data_dir), engagement_id, run_id)
        )
    except fde_ac_worker_mod.AcWorkerError as exc:
        status = common_mod.FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
        return deps.fde_error_response(request, status, exc.code, str(exc))
    return deps.fde_json_response(request, 200, {"patch": patch_doc})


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
                enable_mcp_readonly_tools=fde_v20._parse_bool(data.get("enable_mcp_readonly_tools"), default=False),
                stream_tokens=fde_v20._parse_bool(data.get("stream_tokens"), default=False),
                run_docker_tests=fde_v20._parse_bool(data.get("run_docker_tests"), default=False),
                docker_runner=str(data.get("docker_runner") or "unittest"),
                docker_test_targets=(
                    [str(x) for x in data.get("docker_test_targets")]
                    if isinstance(data.get("docker_test_targets"), list)
                    else ()
                ),
                max_repair_rounds=fde_v20._parse_int(
                    data.get("max_repair_rounds"),
                    "max_repair_rounds",
                    default=2,
                    low=0,
                    high=2,
                    err_cls=fde_worker_rt_mod.WorkerRuntimeError,
                ),
                allow_test_file_edits=fde_v20._resolve_allow_test_file_edits(
                    actor, data.get("allow_test_file_edits"), fde_worker_rt_mod.WorkerRuntimeError
                ),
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


@router.post(
    "/engagements/{engagement_id}/field-discovery",
    summary="Day-1 多源混合现场摸底（代码+5,000文件Rust符号+SOP冲突+脏CSV/JSONL+只读SQLite结构+防注入预警）",
)
async def field_discovery_route(
    engagement_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_write_actor),
) -> Response:
    if not fde_v20._is_safe_segment(engagement_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    data = await deps.read_json_body_bounded(request, max_bytes=256 * 1024)
    app = deps.get_fde_app(request)
    action = "fde.field_discovery.run"
    started = time.monotonic()

    def _run_discovery() -> dict[str, Any]:
        from v2.fde import field_discovery as fde_field_disc_mod

        wlog = app.get_write_log()
        apply_flag = fde_v20._parse_bool(data.get("apply"), default=False)
        entry_id = wlog.append(
            action,
            actor=actor.actor_label,
            target={"engagement_id": engagement_id[:120], "apply": apply_flag},
            result=deps._WRITE_LOG_MODULE.RESULT_STARTED,
        )
        try:
            ws = fde_v20._resolve_http_jailed_dir(
                Path(app.data_dir),
                engagement_id,
                data.get("workspace") or data.get("repo_path") or ".",
                allow_empty=False,
                err_cls=fde_field_disc_mod.FieldDiscoveryError,
            )
            max_files = fde_v20._parse_int(
                data.get("max_files"),
                "max_files",
                default=fde_field_disc_mod.MAX_DISCOVERY_FILES,
                low=10,
                high=10_000,
                err_cls=fde_field_disc_mod.FieldDiscoveryError,
            )
            res = fde_field_disc_mod.run_field_discovery(
                ws,
                data_dir=Path(app.data_dir),
                engagement_id=engagement_id,
                apply=apply_flag,
                include_sqlite_schema=fde_v20._parse_bool(data.get("include_sqlite_schema"), default=True),
                max_files=max_files,
                actor=deps.authenticated_actor_identity(actor),
            )
        except fde_field_disc_mod.FieldDiscoveryError as exc:
            deps.finish_write_log_sync(app, entry_id, action, actor, started, "error", exc.code)
            status = common_mod.FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
            raise deps.NativeHttpError(status, exc.code, str(exc)) from None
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
                "discovery_sha256": res["discovery_sha256"][:16],
                "sop_conflicts": len(res["sop_conflicts"]),
                "injection_alerts": len(res["injection_alerts"]),
                "applied": bool(res["applied"]),
            },
        )
        return res

    result = await anyio.to_thread.run_sync(_run_discovery)
    return deps.fde_json_response(request, 200, {"discovery": result})


@router.post(
    "/engagements/{engagement_id}/ac-runs/{run_id}/patch/handoff-pack",
    summary="导出已通过独立四眼签收的离线可回滚补丁交接包 ZIP（支持 ?format=binary 流式 ZIP 或 JSON Base64）",
)
async def export_patch_handoff_pack_route(
    engagement_id: str,
    run_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_write_actor),
) -> Response:
    import base64
    from fastapi.responses import StreamingResponse
    from v2.fde import patch_sandbox as fde_patch_sb_mod

    if not fde_v20._is_safe_segment(engagement_id) or not fde_v20._is_safe_segment(run_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 或 run_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    app = deps.get_fde_app(request)
    action = "fde.ac_run.patch_handoff_pack"
    started = time.monotonic()

    def _build() -> dict[str, Any]:
        wlog = app.get_write_log()
        entry_id = wlog.append(
            action,
            actor=actor.actor_label,
            target={"engagement_id": engagement_id[:120], "run_id": run_id[:64]},
            result=deps._WRITE_LOG_MODULE.RESULT_STARTED,
        )
        try:
            res = fde_patch_sb_mod.build_patch_handoff_pack(Path(app.data_dir), engagement_id, run_id)
        except (fde_patch_sb_mod.PatchSandboxError, fde_ac_worker_mod.AcWorkerError) as exc:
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
            after={"zip_sha256": res["zip_sha256"][:16], "patch_sha256": res["patch_sha256"][:16]},
        )
        return res

    res = await anyio.to_thread.run_sync(_build)
    fmt = str(request.query_params.get("format") or "").strip().lower()
    accept = str(request.headers.get("accept") or "").lower()
    if fmt == "binary" or "application/zip" in accept:
        raw_zip: bytes = res["zip_bytes"]

        async def _stream_zip() -> Any:
            chunk_sz = 64 * 1024
            for off in range(0, len(raw_zip), chunk_sz):
                yield raw_zip[off : off + chunk_sz]

        return StreamingResponse(
            _stream_zip(),
            status_code=200,
            media_type="application/zip",
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Disposition": f'attachment; filename="{res["filename"]}"',
                "X-Bandi-Zip-Sha256": res["zip_sha256"],
                "X-Bandi-Patch-Sha256": res["patch_sha256"],
            },
        )

    return deps.fde_json_response(
        request,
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


@router.post(
    "/engagements/{engagement_id}/ac-runs/{run_id}/patch/takeover",
    summary="人工 FDE 接管失败/半成品补丁（不可变子 run + 强制重走双层验真 + 绑定 patch_author_actor 防自批）",
)
async def takeover_ac_run_patch_route(
    engagement_id: str,
    run_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_write_actor),
) -> Response:
    from v2.fde import ac_worker as fde_ac_worker_mod, patch_takeover as fde_takeover_mod

    if not fde_v20._is_safe_segment(engagement_id) or not fde_v20._is_safe_segment(run_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 或 run_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    data = await deps.read_json_body_bounded(request, max_bytes=2 * 1024 * 1024)
    app = deps.get_fde_app(request)
    action = "fde.ac_run.patch.takeover"
    started = time.monotonic()

    def _run() -> dict[str, Any]:
        wlog = app.get_write_log()
        entry_id = wlog.append(
            action,
            actor=actor.actor_label,
            target={"engagement_id": engagement_id[:120], "parent_run_id": run_id[:64]},
            result=deps._WRITE_LOG_MODULE.RESULT_STARTED,
        )
        try:
            allow_test_edits = fde_v20._resolve_allow_test_file_edits(
                actor, data.get("allow_test_file_edits"), fde_ac_worker_mod.AcWorkerError
            )
            ws = fde_v20._resolve_http_jailed_dir(
                Path(app.data_dir),
                engagement_id,
                data.get("workspace"),
                allow_empty=False,
                err_cls=fde_ac_worker_mod.AcWorkerError,
            )
            res = fde_takeover_mod.takeover_ac_run_patch(
                Path(app.data_dir),
                engagement_id,
                run_id,
                workspace=ws,  # type: ignore[arg-type]
                actor=deps.authenticated_actor_identity(actor),
                patch_edits=data.get("patch_edits"),
                raw_patch_text=str(data.get("raw_patch_text") or ""),
                instruction=str(data.get("instruction") or ""),
                run_docker_tests=fde_v20._parse_bool(data.get("run_docker_tests"), default=False),
                docker_runner=str(data.get("docker_runner") or "unittest"),
                docker_test_targets=(
                    [str(x) for x in data.get("docker_test_targets")]
                    if isinstance(data.get("docker_test_targets"), list)
                    else ()
                ),
                allow_test_file_edits=allow_test_edits,
            )
        except fde_ac_worker_mod.AcWorkerError as exc:
            deps.finish_write_log_sync(app, entry_id, action, actor, started, "error", exc.code)
            status = common_mod.FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
            raise deps.NativeHttpError(status, exc.code, str(exc)) from None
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
            after={"run_id": res["ac_run"]["run_id"], "parent_run_id": run_id[:64], "status": res["ac_run"]["status"]},
        )
        return res

    result = await anyio.to_thread.run_sync(_run)
    return deps.fde_json_response(request, 201, result)


@router.post(
    "/engagements/{engagement_id}/ac-runs/{run_id}/patch/escalate",
    summary="切换更强本地隔离模型续跑失败补丁（继承父 run 诊断与 1-hop 跨文件聚焦，严守 L2/L3 本地隔离）",
)
async def escalate_ac_run_patch_route(
    engagement_id: str,
    run_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_write_actor),
) -> Response:
    from v2.fde import ac_worker as fde_ac_worker_mod, patch_takeover as fde_takeover_mod

    if not fde_v20._is_safe_segment(engagement_id) or not fde_v20._is_safe_segment(run_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 或 run_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    data = await deps.read_json_body_bounded(request, max_bytes=1024 * 1024)
    app = deps.get_fde_app(request)
    action = "fde.ac_run.patch.escalate"
    started = time.monotonic()

    def _run() -> dict[str, Any]:
        wlog = app.get_write_log()
        entry_id = wlog.append(
            action,
            actor=actor.actor_label,
            target={"engagement_id": engagement_id[:120], "parent_run_id": run_id[:64]},
            result=deps._WRITE_LOG_MODULE.RESULT_STARTED,
        )
        try:
            allow_test_edits = fde_v20._resolve_allow_test_file_edits(
                actor, data.get("allow_test_file_edits"), fde_ac_worker_mod.AcWorkerError
            )
            ws = fde_v20._resolve_http_jailed_dir(
                Path(app.data_dir),
                engagement_id,
                data.get("workspace"),
                allow_empty=False,
                err_cls=fde_ac_worker_mod.AcWorkerError,
            )
            res = fde_takeover_mod.escalate_ac_run_patch(
                Path(app.data_dir),
                engagement_id,
                run_id,
                workspace=ws,  # type: ignore[arg-type]
                actor=deps.authenticated_actor_identity(actor),
                target_executor=str(data.get("target_executor") or ""),
                pinned_agent_id=str(data.get("pinned_agent_id") or ""),
                instruction=str(data.get("instruction") or ""),
                patch_strategy=str(data.get("patch_strategy") or "planned_multifile"),
                run_docker_tests=fde_v20._parse_bool(data.get("run_docker_tests"), default=False),
                docker_runner=str(data.get("docker_runner") or "unittest"),
                docker_test_targets=(
                    [str(x) for x in data.get("docker_test_targets")]
                    if isinstance(data.get("docker_test_targets"), list)
                    else ()
                ),
                max_repair_rounds=fde_v20._parse_int(
                    data.get("max_repair_rounds"), "max_repair_rounds", default=2, low=0, high=2, err_cls=fde_ac_worker_mod.AcWorkerError
                ),
                max_steps=fde_v20._parse_int(
                    data.get("max_steps"), "max_steps", default=6, low=2, high=12, err_cls=fde_ac_worker_mod.AcWorkerError
                ),
                allow_test_file_edits=allow_test_edits,
            )
        except fde_ac_worker_mod.AcWorkerError as exc:
            deps.finish_write_log_sync(app, entry_id, action, actor, started, "error", exc.code)
            status = common_mod.FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
            raise deps.NativeHttpError(status, exc.code, str(exc)) from None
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
            after={"run_id": res["ac_run"]["run_id"], "parent_run_id": run_id[:64], "status": res["ac_run"]["status"]},
        )
        return res

    result = await anyio.to_thread.run_sync(_run)
    return deps.fde_json_response(request, 201, result)


@router.get(
    "/engagements/{engagement_id}/golden-cases",
    summary="列出并密码学验真项目的全部黄金回归用例（v4.2.0 Wave 2）",
)
async def list_golden_cases_route(
    engagement_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    from v2.fde import golden_eval as fde_golden_mod

    if not fde_v20._is_safe_segment(engagement_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    app = deps.get_fde_app(request)
    try:
        cases = await anyio.to_thread.run_sync(
            lambda: fde_golden_mod.list_golden_cases(Path(app.data_dir), engagement_id)
        )
    except fde_golden_mod.GoldenEvalError as exc:
        status = common_mod.FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
        return deps.fde_error_response(request, status, exc.code, str(exc))
    return deps.fde_json_response(request, 200, {"golden_cases": cases, "count": len(cases)})


@router.post(
    "/engagements/{engagement_id}/golden-cases",
    summary="手工登记一条富确定性黄金回归用例（带脱敏、幂等指纹与 compiled_sha256）",
)
async def create_golden_case_route(
    engagement_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_write_actor),
) -> Response:
    from v2.fde import golden_eval as fde_golden_mod

    if not fde_v20._is_safe_segment(engagement_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    data = await deps.read_json_body_bounded(request, max_bytes=1024 * 1024)
    app = deps.get_fde_app(request)
    action = "fde.golden_case.create"
    started = time.monotonic()

    def _create() -> dict[str, Any]:
        wlog = app.get_write_log()
        entry_id = wlog.append(
            action,
            actor=actor.actor_label,
            target={"engagement_id": engagement_id[:120]},
            result=deps._WRITE_LOG_MODULE.RESULT_STARTED,
        )
        try:
            res = fde_golden_mod.create_golden_case(
                Path(app.data_dir),
                engagement_id,
                title=data.get("title", ""),
                assertions=data.get("assertions") or (),
                case_id=data.get("case_id", ""),
                description=data.get("description", ""),
                source_type=data.get("source_type", "manual"),
                source_ref=data.get("source_ref", ""),
                ac_ids=data.get("ac_ids") or (),
                artifacts=data.get("artifacts") if isinstance(data.get("artifacts"), Mapping) else None,
                actor=deps.authenticated_actor_identity(actor),
            )
        except fde_golden_mod.GoldenEvalError as exc:
            deps.finish_write_log_sync(app, entry_id, action, actor, started, "error", exc.code)
            status = common_mod.FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
            raise deps.NativeHttpError(status, exc.code, str(exc)) from None
        except OSError:
            deps.finish_write_log_sync(app, entry_id, action, actor, started, "error", "io_error")
            raise deps.NativeHttpError(500, "io_error", "写入失败") from None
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
            after={"case_id": res["golden_case"]["case_id"], "idempotent": bool(res.get("idempotent"))},
        )
        return res

    result = await anyio.to_thread.run_sync(_create)
    return deps.fde_json_response(request, 201, result)


@router.post(
    "/engagements/{engagement_id}/golden-cases/compile",
    summary="从 4 类真实失败来源一键自动编译脱敏黄金回归用例（ac_run_failure / portal_cr_rejection / field_discovery_conflict / sla_log_anomaly）",
)
async def compile_golden_case_route(
    engagement_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_write_actor),
) -> Response:
    from v2.fde import golden_eval as fde_golden_mod

    if not fde_v20._is_safe_segment(engagement_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    data = await deps.read_json_body_bounded(request, max_bytes=1024 * 1024)
    app = deps.get_fde_app(request)
    action = "fde.golden_case.compile"
    started = time.monotonic()

    def _compile() -> dict[str, Any]:
        wlog = app.get_write_log()
        entry_id = wlog.append(
            action,
            actor=actor.actor_label,
            target={"engagement_id": engagement_id[:120], "source_type": str(data.get("source_type") or "")[:48]},
            result=deps._WRITE_LOG_MODULE.RESULT_STARTED,
        )
        try:
            res = fde_golden_mod.compile_golden_case_from_failure(
                Path(app.data_dir),
                engagement_id,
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
                actor=deps.authenticated_actor_identity(actor),
            )
        except fde_golden_mod.GoldenEvalError as exc:
            deps.finish_write_log_sync(app, entry_id, action, actor, started, "error", exc.code)
            status = common_mod.FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
            raise deps.NativeHttpError(status, exc.code, str(exc)) from None
        except OSError:
            deps.finish_write_log_sync(app, entry_id, action, actor, started, "error", "io_error")
            raise deps.NativeHttpError(500, "io_error", "写入失败") from None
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
                "case_id": res["golden_case"]["case_id"],
                "source_type": res["golden_case"]["source_type"],
                "idempotent": bool(res.get("idempotent")),
            },
        )
        return res

    result = await anyio.to_thread.run_sync(_compile)
    return deps.fde_json_response(request, 201, result)


@router.get(
    "/engagements/{engagement_id}/shadow-diffs",
    summary="列出并密码学验真项目的全部盲态影子对比（Shadow-Diff）报告",
)
async def list_shadow_diffs_route(
    engagement_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    from v2.fde import golden_eval as fde_golden_mod

    if not fde_v20._is_safe_segment(engagement_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    app = deps.get_fde_app(request)
    try:
        diffs = await anyio.to_thread.run_sync(
            lambda: fde_golden_mod.list_shadow_diffs(Path(app.data_dir), engagement_id)
        )
    except fde_golden_mod.GoldenEvalError as exc:
        status = common_mod.FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
        return deps.fde_error_response(request, status, exc.code, str(exc))
    return deps.fde_json_response(request, 200, {"shadow_diffs": diffs, "count": len(diffs)})


@router.post(
    "/engagements/{engagement_id}/shadow-diffs",
    summary="执行盲态影子回归对比（5 维账本：通过率/新增失败阻断/耗时/Token/轨迹漂移）",
)
async def run_shadow_diff_route(
    engagement_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_write_actor),
) -> Response:
    from v2.fde import golden_eval as fde_golden_mod

    if not fde_v20._is_safe_segment(engagement_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    data = await deps.read_json_body_bounded(request, max_bytes=1024 * 1024)
    app = deps.get_fde_app(request)
    action = "fde.shadow_diff.run"
    started = time.monotonic()

    def _run_diff() -> dict[str, Any]:
        wlog = app.get_write_log()
        entry_id = wlog.append(
            action,
            actor=actor.actor_label,
            target={"engagement_id": engagement_id[:120], "baseline_run_id": str(data.get("baseline_run_id") or "")[:64]},
            result=deps._WRITE_LOG_MODULE.RESULT_STARTED,
        )
        try:
            ws = fde_v20._resolve_http_jailed_dir(
                Path(app.data_dir),
                engagement_id,
                data.get("candidate_workspace") or data.get("workspace"),
                allow_empty=True,
                err_cls=fde_golden_mod.GoldenEvalError,
            )
            res = fde_golden_mod.run_shadow_diff(
                Path(app.data_dir),
                engagement_id,
                baseline_run_id=data.get("baseline_run_id", ""),
                candidate_run_id=data.get("candidate_run_id", ""),
                candidate_workspace=ws,
                suite_name=str(data.get("suite_name") or "golden-shadow-diff"),
                diff_id=str(data.get("diff_id") or ""),
                actor=deps.authenticated_actor_identity(actor),
            )
        except fde_golden_mod.GoldenEvalError as exc:
            deps.finish_write_log_sync(app, entry_id, action, actor, started, "error", exc.code)
            status = common_mod.FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
            raise deps.NativeHttpError(status, exc.code, str(exc)) from None
        except OSError:
            deps.finish_write_log_sync(app, entry_id, action, actor, started, "error", "io_error")
            raise deps.NativeHttpError(500, "io_error", "写入失败") from None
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
                "diff_id": res["shadow_diff"]["diff_id"],
                "verdict": res["shadow_diff"]["verdict"],
                "regression_blocked": bool(res["shadow_diff"]["regression_blocked"]),
            },
        )
        return res

    result = await anyio.to_thread.run_sync(_run_diff)
    return deps.fde_json_response(request, 201, result)


__all__ = ["router"]
