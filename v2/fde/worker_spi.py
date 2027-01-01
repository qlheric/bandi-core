"""标准化可插拔 Worker SPI（Phase 3 · 两代 AI 员工设计合龙）。

核心架构与安全硬门（零新增第三方依赖，严格 fail-closed）：
1. **统一 `WorkerAdapter` 协议**：声明 `capabilities`、`allowed_data_levels` 与
   `start() / poll() / cancel() / collect_receipt()` 生命周期接口，供 `worker_runtime.py`
   与外部私有外骨骼（Phase 4 `G:\\fde-workbench`）共享同一受控契约；
2. **数据密级 SPI 入口硬拒（D-007）**：
   - `LocalDeterministicAdapter` 与 `LocalModelReadonlyAdapter`：零出网本地执行，允许 `("L1", "L2", "L3")`；
   - `ExternalL1Adapter`：仅允许 `("L1",)`，任何 `L2 / L3`（或非法/未知密级）在 SPI 入口
     `enforce_spi_data_level` 直接 fail-closed 拒单（`data_level_blocked`）；
   - 同时检查 `BANDI_STRICT_CLOUD_DATA_LEVEL` 策略开关（若显式置为 `local_only` / `deny_all` / `L0`，
     连 L1 外部云端回执也一并阻断）；
3. **绝对只读工作区与跨步取消**：所有内置适配器默认 `readonly_only=True`，不改目标仓库，
   并在每个工具步骤前检查 `is_cancelled()`，确保随时可幂等中断；
4. **脱敏边界**：外部回执正文统一剥离宿主机绝对路径、邮箱与手机号，禁止原始密钥/PII 落入产物与事件流。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, runtime_checkable

from . import egress_guard, local_executor, local_readonly_tools, security_primitives

STRICT_CLOUD_DATA_LEVEL_ENV = "BANDI_STRICT_CLOUD_DATA_LEVEL"
VALID_DATA_LEVELS: frozenset[str] = frozenset({"L1", "L2", "L3"})
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_REL_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,239}$")
_ABS_PATH_OR_PII_RE = security_primitives.ABS_PATH_ANYWHERE_RE
_SECRET_LEAK_RE = security_primitives.SECRET_PATTERN_RE

EventEmitter = Callable[[dict[str, Any]], None]
CancelProbe = Callable[[], bool]


class WorkerSpiError(ValueError):
    """Worker SPI 路由、密级门禁、取消或回执校验错误。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        attempt_history: list[dict[str, Any]] | None = None,
        tdrl_stopped_reason: str = "",
        tier1_report: Mapping[str, Any] | None = None,
    ) -> None:
        self.code = str(code)
        self.attempt_history = list(attempt_history or [])
        self.tdrl_stopped_reason = str(tdrl_stopped_reason or "")
        self.tier1_report = dict(tier1_report) if isinstance(tier1_report, Mapping) else None
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sanitize_slice(text: str, *, max_len: int = 400) -> str:
    """剥离路径/PII/密钥（含中文紧贴手机号）并截断输出切片，确保安全落入 events.jsonl。"""
    return security_primitives.scrub_text_pii_and_secrets(str(text or ""), max_len=max_len)


PATCH_MAX_TOKENS_ENV = "BANDI_PATCH_MAX_TOKENS"
DEFAULT_PATCH_MAX_TOKENS = 3072
MIN_PATCH_MAX_TOKENS = 1024
MAX_PATCH_MAX_TOKENS = 8192


def resolve_patch_max_tokens(env: Mapping[str, str] | None = None) -> int:
    """解析补丁提案模型调用 max_tokens（默认 3072，可用 BANDI_PATCH_MAX_TOKENS 覆盖并钳制到 [1024, 8192]）。"""
    environ = os.environ if env is None else env
    raw = str(environ.get(PATCH_MAX_TOKENS_ENV, "") or "").strip()
    if not raw:
        return DEFAULT_PATCH_MAX_TOKENS
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_PATCH_MAX_TOKENS
    return max(MIN_PATCH_MAX_TOKENS, min(MAX_PATCH_MAX_TOKENS, value))


def _patch_llm_env(spec: "WorkerTaskSpec") -> Mapping[str, str] | None:
    """qwen3 模型且用户未显式配置 reasoning_effort 时，仅在本次补丁调用环境中注入 reasoning_effort=none。"""
    base = dict(os.environ if spec.env is None else spec.env)
    if str(base.get(local_executor.LOCAL_LLM_REASONING_EFFORT_ENV, "") or "").strip():
        return spec.env
    profile = local_executor._extract_local_profile(spec.executor or "")
    endpoint_cfg: Mapping[str, Any] = {}
    raw_eps = str(base.get(local_executor.LOCAL_LLM_ENDPOINTS_JSON_ENV, "") or "").strip()
    if raw_eps:
        try:
            parsed_eps = json.loads(raw_eps)
        except ValueError:
            parsed_eps = None
        if isinstance(parsed_eps, dict):
            entry = parsed_eps.get(profile) or parsed_eps.get(f"worker:{profile}")
            if isinstance(entry, dict):
                endpoint_cfg = entry
    if str(endpoint_cfg.get("reasoning_effort") or "").strip():
        return spec.env
    model = str(
        endpoint_cfg.get("model") or base.get(local_executor.LOCAL_LLM_MODEL_ENV, "") or profile
    ).strip()
    if "qwen3" not in model.lower():
        return spec.env
    base[local_executor.LOCAL_LLM_REASONING_EFFORT_ENV] = "none"
    return base


def _clean_list(values: Any, *, max_items: int = 20, max_len: int = 360, sanitize: bool = False) -> list[str]:
    if values is None:
        return []
    if isinstance(values, str):
        raw_items = [ln.strip() for ln in values.splitlines() if ln.strip()]
    elif isinstance(values, (list, tuple)):
        raw_items = [str(v or "").strip() for v in values if str(v or "").strip()]
    else:
        return []
    out: list[str] = []
    for item in raw_items[:max_items]:
        out.append(sanitize_slice(item, max_len=max_len) if sanitize else item[:max_len])
    return out


@dataclass(frozen=True)
class WorkerCapabilities:
    """适配器声明的能力与安全边界元数据。"""

    adapter_id: str
    adapter_kind: str  # local_deterministic | local_model_readonly | external_l1
    capabilities: tuple[str, ...]
    allowed_data_levels: tuple[str, ...]
    readonly_only: bool = True
    model_family: str = "deterministic"
    executor_ref: str = "worker:local-deterministic"


@dataclass(frozen=True)
class WorkerTaskSpec:
    """传入 WorkerAdapter.start 的标准化只读任务契约。"""

    run_id: str
    engagement_id: str
    ac_id: str
    data_level: str
    mode: str
    fde_role: str
    builder_agent_id: str
    builder_model_family: str
    executor: str
    instruction: str
    context_sha256: str
    context_prompt: str
    context_bundle: Mapping[str, Any]
    workspace: Path | None = None
    search_query: str = ""
    max_steps: int = 4
    external_receipt: Mapping[str, Any] | None = None
    env: Mapping[str, str] | None = None
    opener: Callable[..., Any] | None = None
    register_pid: Callable[[int], None] | None = None
    require_local_only: bool = False
    allowed_local_tools: tuple[str, ...] | None = None
    system_prompt: str = ""
    data_dir: Path | None = None
    enable_mcp_readonly_tools: bool = False
    stream_tokens: bool = False
    on_token: Callable[[str], None] | None = None
    patch_edits: tuple[Mapping[str, Any], ...] | None = None
    run_docker_tests: bool = False
    docker_runner: str = "unittest"
    docker_test_targets: tuple[str, ...] = ()
    max_repair_rounds: int = 2
    allow_test_file_edits: bool = False
    repo_map_sha256: str = ""
    patch_strategy: str = "auto"
    parent_run_context: str = ""


@dataclass
class WorkerHandle:
    """单个 SPI 作业执行的运行句柄。"""

    handle_id: str
    adapter_id: str
    status: str = "running"  # running | completed | failed | cancelled
    started_at: str = field(default_factory=_now_iso)
    finished_at: str = ""
    receipt: dict[str, Any] = field(default_factory=dict)
    error_code: str = ""
    error_message: str = ""
    cancelled: bool = False


@runtime_checkable
class WorkerAdapter(Protocol):
    """统一可插拔 Worker 适配器协议。"""

    capabilities: WorkerCapabilities
    allowed_data_levels: tuple[str, ...]

    def start(
        self,
        spec: WorkerTaskSpec,
        *,
        emit_event: EventEmitter | None = None,
        is_cancelled: CancelProbe | None = None,
    ) -> WorkerHandle: ...

    def poll(self, handle: WorkerHandle) -> dict[str, Any]: ...

    def cancel(self, handle: WorkerHandle) -> bool: ...

    def collect_receipt(self, handle: WorkerHandle) -> dict[str, Any]: ...


def enforce_spi_data_level(
    adapter: WorkerAdapter,
    data_level: str,
    *,
    require_local_only: bool = False,
    data_dir: Path | None = None,
    engagement_id: str = "",
    env: Mapping[str, str] | None = None,
) -> str:
    """SPI 入口强制密级与统一出口策略守卫：L2/L3、插件锁或显式 strict_local_only 时严拒外部适配器。"""
    level = str(data_level or "").strip().upper()
    if level not in VALID_DATA_LEVELS:
        raise WorkerSpiError("data_level_blocked", f"SPI 拒单：非法或缺失数据密级 {data_level!r}")

    allowed = tuple(str(x).strip().upper() for x in adapter.allowed_data_levels)
    if level not in allowed:
        raise WorkerSpiError(
            "data_level_blocked",
            f"SPI 硬门拒单：适配器 {adapter.capabilities.adapter_id} 仅允许密级 {allowed}，拒绝处理 {level} 项目数据",
        )

    if adapter.capabilities.adapter_kind == "external_l1":
        if require_local_only:
            raise WorkerSpiError(
                "data_level_blocked",
                "D-007 插件红线：项目已挂载 requires_local_only=True 插件，SPI 硬拒 ExternalL1Adapter",
            )
        if level != "L1":
            raise WorkerSpiError(
                "data_level_blocked",
                f"D-007 红线：ExternalL1Adapter 仅允许 L1 公开/合成数据，严禁处理 {level}",
            )
        try:
            egress_guard.enforce_egress(
                data_dir,
                engagement_id,
                channel="external_cli_receipt",
                data_level=level,
                require_local_only=require_local_only,
                env=env,
            )
        except egress_guard.EgressGuardError as exc:
            raise WorkerSpiError("data_level_blocked", str(exc)) from None
    return level


def _emit(cb: EventEmitter | None, payload: dict[str, Any]) -> None:
    if cb is not None:
        cb(payload)


def _check_cancel(probe: CancelProbe | None, handle: WorkerHandle) -> bool:
    if handle.cancelled or (probe is not None and probe()):
        handle.cancelled = True
        handle.status = "cancelled"
        handle.finished_at = _now_iso()
        return True
    return False


class LocalDeterministicAdapter:
    """内置零出网确定性工作区只读核查适配器（全密级 L1/L2/L3 放行）。"""

    def __init__(self) -> None:
        self.capabilities = WorkerCapabilities(
            adapter_id="local_deterministic",
            adapter_kind="local_deterministic",
            capabilities=("ac_execute", "repo_archaeology", "cross_family_review"),
            allowed_data_levels=("L1", "L2", "L3"),
            readonly_only=True,
            model_family="local-deterministic",
            executor_ref="worker:local-deterministic",
        )
        self.allowed_data_levels = self.capabilities.allowed_data_levels

    def start(
        self,
        spec: WorkerTaskSpec,
        *,
        emit_event: EventEmitter | None = None,
        is_cancelled: CancelProbe | None = None,
    ) -> WorkerHandle:
        enforce_spi_data_level(self, spec.data_level, env=spec.env)
        handle = WorkerHandle(handle_id=f"hdl_{uuid.uuid4().hex[:10]}", adapter_id=self.capabilities.adapter_id)
        if _check_cancel(is_cancelled, handle):
            return handle

        facts_cited: list[str] = []
        assumptions: list[str] = []
        open_questions: list[str] = []
        tool_trace: list[dict[str, Any]] = []
        md_lines = [
            f"# AC Worker Deterministic Check ({spec.run_id})",
            f"- engagement_id: {spec.engagement_id}",
            f"- ac_id: {spec.ac_id}",
            f"- context_sha256: {spec.context_sha256}",
            f"- builder_agent_id: {spec.builder_agent_id} ({spec.builder_model_family})",
            f"- executor: {spec.executor}",
        ]

        _emit(
            emit_event,
            {
                "type": "step.progress",
                "phase": "prepare_context",
                "step_index": 1,
                "step_total": 4,
                "title": "已校验四层上下文约束包",
                "detail": f"context_sha256={spec.context_sha256[:12]} · data_level={spec.data_level}",
            },
        )

        if spec.workspace is not None:
            ws = Path(spec.workspace)
            if not ws.is_dir():
                raise WorkerSpiError("not_found", f"workspace 目录不存在：{ws.name}")

            if _check_cancel(is_cancelled, handle):
                return handle
            _emit(
                emit_event,
                {
                    "type": "tool.call",
                    "phase": "workspace_scan",
                    "step_index": 2,
                    "step_total": 4,
                    "tool": "list_files",
                    "title": "只读列出白名单工作区文件",
                    "detail": "glob_pattern=* · max_results=40",
                },
            )
            listed = local_readonly_tools.execute_readonly_tool(ws, "list_files", {"glob_pattern": "*", "max_results": 40})
            if not listed.get("ok"):
                raise WorkerSpiError("unsafe_workspace", str(listed.get("error") or listed.get("error_code") or "工作区只读扫描被拒绝"))
            files = listed.get("files") or []
            total_matched = int(listed.get("total_matched") or len(files))
            tool_trace.append({"tool": "list_files", "count": len(files), "total_matched": total_matched})
            md_lines.append(f"- workspace_files_sampled: {len(files)}")
            facts_cited.append(f"[workspace] 囚禁只读扫描工作区安全文件 {len(files)} 项（零敏感文件泄露）")
            _emit(
                emit_event,
                {
                    "type": "tool.result",
                    "phase": "workspace_scan",
                    "step_index": 2,
                    "step_total": 4,
                    "tool": "list_files",
                    "title": f"已采样 {len(files)} 个只读文件（匹配总计 {total_matched}）",
                    "output_slice": sanitize_slice(", ".join(str(x) for x in files[:8])),
                },
            )

            if _check_cancel(is_cancelled, handle):
                return handle
            query_text = str(spec.search_query or "").strip()[:120] or spec.ac_id
            _emit(
                emit_event,
                {
                    "type": "tool.call",
                    "phase": "evidence_search",
                    "step_index": 3,
                    "step_total": 4,
                    "tool": "search_text",
                    "title": f"检索验收关键词：{query_text}",
                    "detail": "max_matches=10",
                },
            )
            searched = local_readonly_tools.execute_readonly_tool(
                ws, "search_text", {"query": query_text, "max_matches": 10}
            )
            if searched.get("ok"):
                matches = searched.get("matches") or []
                tool_trace.append({"tool": "search_text", "query": query_text, "matches": len(matches)})
                md_lines.append(f"- search_matches({query_text}): {len(matches)}")
                for m in matches[:5]:
                    preview = sanitize_slice(str(m.get("preview") or "").strip(), max_len=140)
                    facts_cited.append(f"[workspace:{m.get('path')}:{m.get('line')}] {preview}")
                if not matches:
                    open_questions.append(f"工作区中未检索到关键词 {query_text!r}，请确认验证目标路径或补充关键词")
                _emit(
                    emit_event,
                    {
                        "type": "tool.result",
                        "phase": "evidence_search",
                        "step_index": 3,
                        "step_total": 4,
                        "tool": "search_text",
                        "title": f"关键词检索命中 {len(matches)} 处",
                        "output_slice": sanitize_slice("; ".join(facts_cited[1:4])),
                    },
                )
        else:
            md_lines.append("- workspace: 未挂载工作区，仅完成上下文包装配核查")
            assumptions.append("本次未挂载代码工作区，仅基于四层上下文台账做静态契约核查")
            _emit(
                emit_event,
                {
                    "type": "step.progress",
                    "phase": "context_only_check",
                    "step_index": 3,
                    "step_total": 4,
                    "title": "未挂载外部工作区，已完成四层上下文静态核查",
                    "detail": f"facts={len(spec.context_bundle.get('active_business_facts') or [])}",
                },
            )

        if _check_cancel(is_cancelled, handle):
            return handle

        if spec.instruction:
            md_lines.append(f"- instruction: {sanitize_slice(spec.instruction, max_len=400)}")
        md_lines.extend(["", "## 本次实测发现", *(f"- {x}" for x in facts_cited[:15])])
        if open_questions:
            md_lines.extend(["", "## 本次新发现待确认问题", *(f"- {x}" for x in open_questions[:10])])
        content = "\n".join(md_lines) + "\n"

        handle.status = "completed"
        handle.finished_at = _now_iso()
        handle.receipt = {
            "status": "completed",
            "artifact_content": content,
            "artifact_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "artifact_verification": "local_disk_hashed",
            "summary": f"完成确定性囚禁只读核查（命中 {len(facts_cited)} 条实测依据，{len(tool_trace)} 步只读工具）",
            "findings": {
                "facts_cited": facts_cited[:20],
                "assumptions": assumptions[:20],
                "open_questions": open_questions[:20],
            },
            "tool_trace": tool_trace,
        }
        return handle

    def poll(self, handle: WorkerHandle) -> dict[str, Any]:
        return {
            "handle_id": handle.handle_id,
            "adapter_id": handle.adapter_id,
            "status": handle.status,
            "cancelled": handle.cancelled,
        }

    def cancel(self, handle: WorkerHandle) -> bool:
        handle.cancelled = True
        if handle.status == "running":
            handle.status = "cancelled"
            handle.finished_at = _now_iso()
        return True

    def collect_receipt(self, handle: WorkerHandle) -> dict[str, Any]:
        return dict(handle.receipt)


class LocalModelReadonlyAdapter:
    """内置私有化本地模型只读循环适配器（`worker:local-*`，零出网，允许 L1/L2/L3）。"""

    def __init__(self, *, executor_ref: str = "worker:local-vllm", model_family: str = "local-model") -> None:
        self.capabilities = WorkerCapabilities(
            adapter_id="local_model_readonly",
            adapter_kind="local_model_readonly",
            capabilities=("ac_execute", "repo_archaeology", "cross_family_review"),
            allowed_data_levels=("L1", "L2", "L3"),
            readonly_only=True,
            model_family=model_family or "local-model",
            executor_ref=executor_ref or "worker:local-vllm",
        )
        self.allowed_data_levels = self.capabilities.allowed_data_levels

    def start(
        self,
        spec: WorkerTaskSpec,
        *,
        emit_event: EventEmitter | None = None,
        is_cancelled: CancelProbe | None = None,
    ) -> WorkerHandle:
        enforce_spi_data_level(self, spec.data_level, env=spec.env)
        handle = WorkerHandle(handle_id=f"hdl_{uuid.uuid4().hex[:10]}", adapter_id=self.capabilities.adapter_id)
        if _check_cancel(is_cancelled, handle):
            return handle
        if spec.workspace is None or not Path(spec.workspace).is_dir():
            raise WorkerSpiError("invalid", "local_readonly_loop 必须提供合法只读 workspace 目录")

        _emit(
            emit_event,
            {
                "type": "tool.call",
                "phase": "local_model_loop",
                "step_index": 2,
                "step_total": 4,
                "tool": "local_readonly_tool_loop",
                "title": f"调用本地隔离模型 {spec.executor}（只读工具循环）",
                "detail": f"max_steps={spec.max_steps} · write_output_file=False",
            },
        )
        prompt_full = spec.context_prompt + (f"\n\n## 补充任务指令\n{spec.instruction}" if spec.instruction else "")
        try:
            res = local_executor.run_local_readonly_tool_loop(
                prompt_full,
                workspace=Path(spec.workspace),
                executor_or_profile=spec.executor,
                system_prompt=spec.system_prompt,
                allowed_tool_names=spec.allowed_local_tools,
                max_steps=spec.max_steps,
                write_output_file=False,
                data_dir=spec.data_dir,
                engagement_id=spec.engagement_id,
                enable_mcp_readonly_tools=bool(spec.enable_mcp_readonly_tools),
                stream=bool(spec.stream_tokens),
                on_token=spec.on_token if spec.stream_tokens else None,
                env=spec.env,
                opener=spec.opener,
            )
        except local_executor.LocalExecutorError as exc:
            raise WorkerSpiError(exc.code, str(exc)) from exc

        if _check_cancel(is_cancelled, handle):
            return handle

        raw_out = str(res.get("text") or res.get("error") or "").strip()
        tool_trace = list(res.get("tool_trace") or res.get("tool_calls") or [])[:30]
        for idx, tc in enumerate(tool_trace[:12], start=1):
            tname = str(tc.get("tool") or tc.get("name") or f"step-{idx}") if isinstance(tc, Mapping) else str(tc)
            _emit(
                emit_event,
                {
                    "type": "tool.result",
                    "phase": "local_model_loop",
                    "step_index": 3,
                    "step_total": 4,
                    "tool": tname[:64],
                    "title": f"本地模型只读调用 #{idx}：{tname[:48]}",
                    "output_slice": sanitize_slice(str(tc), max_len=240),
                },
            )

        status = "completed" if res.get("success") else "failed"
        content = (
            f"# AC Worker Local Readonly Loop ({spec.run_id})\n"
            f"- engagement_id: {spec.engagement_id}\n"
            f"- ac_id: {spec.ac_id}\n"
            f"- context_sha256: {spec.context_sha256}\n"
            f"- executor: {spec.executor}\n"
            f"- success: {bool(res.get('success'))}\n\n"
            f"{raw_out}\n"
        )
        handle.status = status
        handle.finished_at = _now_iso()
        handle.receipt = {
            "status": status,
            "raw_output": raw_out,
            "artifact_content": content,
            "artifact_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "artifact_verification": "local_disk_hashed",
            "summary": sanitize_slice(raw_out, max_len=300)
            or ("本地囚禁只读循环执行完成" if status == "completed" else "本地只读循环执行失败"),
            "tool_trace": tool_trace,
        }
        return handle

    def poll(self, handle: WorkerHandle) -> dict[str, Any]:
        return {
            "handle_id": handle.handle_id,
            "adapter_id": handle.adapter_id,
            "status": handle.status,
            "cancelled": handle.cancelled,
        }

    def cancel(self, handle: WorkerHandle) -> bool:
        handle.cancelled = True
        if handle.status == "running":
            handle.status = "cancelled"
            handle.finished_at = _now_iso()
        return True

    def collect_receipt(self, handle: WorkerHandle) -> dict[str, Any]:
        return dict(handle.receipt)


class ExternalL1Adapter:
    """标准化外部 L1 CLI/外骨骼受控回执适配器（仅 L1 放行，L2/L3 SPI 入口硬拒）。"""

    def __init__(self, *, adapter_id: str = "external_l1_receipt", model_family: str = "external-l1") -> None:
        self.capabilities = WorkerCapabilities(
            adapter_id=adapter_id,
            adapter_kind="external_l1",
            capabilities=("ac_execute", "cross_family_review"),
            allowed_data_levels=("L1",),
            readonly_only=True,
            model_family=model_family,
            executor_ref="external:l1-cli-receipt",
        )
        self.allowed_data_levels = self.capabilities.allowed_data_levels

    def start(
        self,
        spec: WorkerTaskSpec,
        *,
        emit_event: EventEmitter | None = None,
        is_cancelled: CancelProbe | None = None,
    ) -> WorkerHandle:
        # 必须在任何回执读取前先过密级红线（含挂载插件 requires_local_only 守卫）
        enforce_spi_data_level(
            self,
            spec.data_level,
            require_local_only=spec.require_local_only,
            data_dir=spec.data_dir,
            engagement_id=spec.engagement_id,
            env=spec.env,
        )
        handle = WorkerHandle(handle_id=f"hdl_{uuid.uuid4().hex[:10]}", adapter_id=self.capabilities.adapter_id)
        if _check_cancel(is_cancelled, handle):
            return handle
        receipt = spec.external_receipt
        if not isinstance(receipt, Mapping):
            raise WorkerSpiError("invalid", "external_cli_receipt 模式必须提供 external_receipt 对象")

        raw_summary = str(receipt.get("summary") or "").strip()
        if not raw_summary:
            raise WorkerSpiError("invalid", "external_receipt.summary 不能为空")
        summary_text = sanitize_slice(raw_summary, max_len=1000)

        raw_ref = str(receipt.get("artifact_ref") or "").strip().replace("\\", "/")
        if (
            not raw_ref
            or raw_ref.startswith("/")
            or ":" in raw_ref
            or ".." in raw_ref.split("/")
            or not _SAFE_REL_REF_RE.match(raw_ref)
        ):
            raise WorkerSpiError("invalid", "external_receipt.artifact_ref 必须是安全相对路径标识")

        art_sha = str(receipt.get("artifact_sha256") or "").strip().lower()
        if not _SHA256_RE.match(art_sha):
            raise WorkerSpiError("invalid", "external_receipt.artifact_sha256 必须是 64 位小写十六进制 SHA-256")

        cli_src = str(receipt.get("cli_source") or "external_cli").strip()[:80] or "external_cli"
        _emit(
            emit_event,
            {
                "type": "tool.result",
                "phase": "external_receipt_verify",
                "step_index": 3,
                "step_total": 4,
                "tool": "external_cli_receipt",
                "title": f"已核验 L1 外部回执（{cli_src}）",
                "output_slice": f"artifact_ref={raw_ref} · sha256={art_sha[:12]}…",
            },
        )

        handle.status = "completed"
        handle.finished_at = _now_iso()
        handle.receipt = {
            "status": "completed",
            "artifact_ref": raw_ref,
            "artifact_sha256": art_sha,
            "artifact_verification": "declared_external_unverified",
            "summary": summary_text,
            "findings": {
                "facts_cited": _clean_list(receipt.get("facts_cited"), sanitize=True),
                "assumptions": _clean_list(receipt.get("assumptions"), sanitize=True),
                "open_questions": _clean_list(receipt.get("open_questions"), sanitize=True),
            },
            "tool_trace": [{"tool": "external_cli_receipt", "cli_source": cli_src}],
        }
        return handle

    def poll(self, handle: WorkerHandle) -> dict[str, Any]:
        return {
            "handle_id": handle.handle_id,
            "adapter_id": handle.adapter_id,
            "status": handle.status,
            "cancelled": handle.cancelled,
        }

    def cancel(self, handle: WorkerHandle) -> bool:
        handle.cancelled = True
        if handle.status == "running":
            handle.status = "cancelled"
            handle.finished_at = _now_iso()
        return True

    def collect_receipt(self, handle: WorkerHandle) -> dict[str, Any]:
        return dict(handle.receipt)


class LocalPatchProposalAdapter:
    """沙箱化可验证代码补丁提案适配器（R3 铁律：原工作区 100% 只读，仅产出防篡改 unified.diff + 双层验真报告）。"""

    def __init__(self, *, adapter_id: str = "local_patch_proposal", model_family: str = "local-patch") -> None:
        self.capabilities = WorkerCapabilities(
            adapter_id=adapter_id,
            adapter_kind="local_patch_proposal",
            capabilities=("ac_execute", "patch_proposal", "tier0_verify", "tier1_docker_verify"),
            allowed_data_levels=("L1", "L2", "L3"),
            readonly_only=True,
            model_family=model_family,
            executor_ref="worker:local-patch",
        )
        self.allowed_data_levels = self.capabilities.allowed_data_levels

    def start(
        self,
        spec: WorkerTaskSpec,
        *,
        emit_event: EventEmitter | None = None,
        is_cancelled: CancelProbe | None = None,
    ) -> WorkerHandle:
        from . import patch_sandbox

        enforce_spi_data_level(self, spec.data_level, env=spec.env)
        handle = WorkerHandle(handle_id=f"hdl_{uuid.uuid4().hex[:10]}", adapter_id=self.capabilities.adapter_id)
        if _check_cancel(is_cancelled, handle):
            return handle
        if spec.workspace is None or not Path(spec.workspace).is_dir():
            raise WorkerSpiError("invalid", "local_patch_proposal 必须提供合法只读 workspace 目录")

        ws_path = Path(spec.workspace)
        tool_trace: list[dict[str, Any]] = []
        raw_model_out = ""
        edits_or_raw: Any = None
        multifile_focus_meta: dict[str, Any] | None = None

        if spec.patch_edits:
            edits_or_raw = list(spec.patch_edits)
            _emit(
                emit_event,
                {
                    "type": "tool.call",
                    "phase": "patch_sandbox_prepare",
                    "step_index": 2,
                    "step_total": 4,
                    "tool": "patch_sandbox",
                    "title": f"在 .git-stripped 洁净影子树中校验 {len(edits_or_raw)} 处结构化补丁编辑",
                    "detail": f"readonly_original_workspace=True · run_docker_tests={bool(spec.run_docker_tests)}",
                },
            )
            tool_trace.append({"tool": "patch_edits_direct", "count": len(edits_or_raw)})
        else:
            baseline_red_section = ""
            multifile_section = ""
            raw_red_for_focus = ""
            if (
                bool(spec.run_docker_tests)
                and max(0, min(2, int(spec.max_repair_rounds))) > 0
                and patch_sandbox.patch_docker_verifier_status(env=spec.env).get("enabled")
            ):
                import shutil as _shutil
                import tempfile as _tempfile

                base_tmp = Path(_tempfile.mkdtemp(prefix="bandi-tdrl-red-"))
                try:
                    base_shadow = base_tmp / "workspace"
                    patch_sandbox.create_clean_shadow_copy(ws_path, base_shadow)
                    base_t1 = patch_sandbox.verify_patch_tier1_docker(
                        base_shadow,
                        runner=spec.docker_runner,
                        test_targets=spec.docker_test_targets,
                        original_workspace=ws_path,
                        env=spec.env,
                    )
                    if isinstance(base_t1, dict) and base_t1.get("status") == "failed" and base_t1.get("output_excerpt"):
                        from . import edge_bridge as _eb

                        raw_red = str(base_t1.get("output_excerpt") or "")
                        raw_red_for_focus = raw_red
                        tail_red = raw_red[-1600:] if len(raw_red) > 1600 else raw_red
                        clean_red = _eb.neutralize_high_risk_text(
                            sanitize_slice(tail_red, max_len=1600)
                        )
                        baseline_red_section = (
                            "\n\n## TDRL 基线隔离单测失败诊断（Red 阶段 · 原仓只读）\n"
                            f"<baseline_test_failure runner=\"{spec.docker_runner}\">\n{clean_red}\n</baseline_test_failure>\n"
                            "请结合上述失败断言精准定位业务代码中的缺陷行，严禁修改测试文件。\n"
                        )
                        _emit(
                            emit_event,
                            {
                                "type": "tool.result",
                                "phase": "tdrl_baseline_red",
                                "step_index": 1,
                                "step_total": 4,
                                "tool": "patch_docker_runner",
                                "title": f"TDRL 基线隔离单测（Red 阶段）：{base_t1.get('tests_executed', 0)} 条测试发现真实失败，已脱敏注入定位上下文",
                                "output_slice": sanitize_slice(clean_red, max_len=200),
                            },
                        )
                except (patch_sandbox.PatchSandboxError, OSError):
                    pass
                finally:
                    _shutil.rmtree(base_tmp, ignore_errors=True)

            # 按需跨文件 1-Hop 聚焦切片（单文件默认 Fast-Path 0 开销；多文件失败或 planned_multifile 时注入精确原文）
            from . import patch_multifile as _pmf

            mf_ctx = _pmf.build_focused_multifile_context(
                ws_path,
                traceback_text=raw_red_for_focus + "\n" + str(spec.parent_run_context or ""),
                strategy=spec.patch_strategy,
            )
            if mf_ctx.get("triggered"):
                multifile_section = str(mf_ctx.get("prompt_section") or "")
                multifile_focus_meta = {
                    "triggered": True,
                    "reason": str(mf_ctx.get("reason") or ""),
                    "focus_files": list(mf_ctx.get("focus_files") or []),
                }
                _emit(
                    emit_event,
                    {
                        "type": "tool.result",
                        "phase": "multifile_1hop_focus",
                        "step_index": 1,
                        "step_total": 4,
                        "tool": "patch_multifile",
                        "title": f"跨文件 1-Hop 聚焦已提取 {len(multifile_focus_meta['focus_files'])} 个关联源码原文",
                        "output_slice": ", ".join(multifile_focus_meta["focus_files"]),
                    },
                )

            patch_protocol_guide = (
                "\n\n## 补丁提案输出协议（R3 严格只读原仓）\n"
                "请先用 read_file 核对需要修改的源码文件原文（不要对 .py/.mjs/.ts 源码调用 check_json_file），读完后立即按以下任一格式输出精准补丁（推荐 SEARCH/REPLACE 块格式，避免 JSON 转义错误；不要手写 unified diff 行号）：\n"
                "格式 A（推荐）：\n"
                "FILE: 相对文件路径\n"
                "<<<<<<< SEARCH\n"
                "文件中精确唯一存在的原代码片段（逐字符与缩进完全一致）\n"
                "=======\n"
                "替换后的新代码片段\n"
                ">>>>>>> REPLACE\n\n"
                "格式 B（JSON）：\n"
                "```json\n"
                '{"summary":"简述修复原因与范围","edits":[{"path":"相对文件路径","search":"文件中精确唯一存在的原片段","replace":"替换后的新片段","rationale":"改动理由"}]}\n'
                "```\n"
                "要求：每个 SEARCH 必须在原文件中精确出现且仅出现 1 次且必须与 REPLACE 不同；禁止修改 tests/ 等测试文件；禁止触碰 .git/.env/密钥文件；严禁引入 SQL 拼接或 except: pass。\n"
            )
            prompt_full = (
                spec.context_prompt
                + (f"\n\n## 补充任务指令\n{spec.instruction}" if spec.instruction else "")
                + (f"\n\n{spec.parent_run_context}" if spec.parent_run_context else "")
                + baseline_red_section
                + multifile_section
                + patch_protocol_guide
            )
            _emit(
                emit_event,
                {
                    "type": "tool.call",
                    "phase": "local_patch_generate",
                    "step_index": 2,
                    "step_total": 4,
                    "tool": "local_readonly_tool_loop",
                    "title": f"调用本地隔离模型 {spec.executor} 生成受控 SEARCH/REPLACE 补丁提案",
                    "detail": f"max_steps={spec.max_steps} · 原工作区严格只读",
                },
            )
            patch_max_tokens = resolve_patch_max_tokens(spec.env)
            patch_llm_env = _patch_llm_env(spec)
            try:
                res = local_executor.run_local_readonly_tool_loop(
                    prompt_full,
                    workspace=ws_path,
                    executor_or_profile=spec.executor,
                    system_prompt=spec.system_prompt,
                    allowed_tool_names=spec.allowed_local_tools,
                    max_steps=spec.max_steps,
                    write_output_file=False,
                    data_dir=spec.data_dir,
                    engagement_id=spec.engagement_id,
                    enable_mcp_readonly_tools=bool(spec.enable_mcp_readonly_tools),
                    stream=bool(spec.stream_tokens),
                    on_token=spec.on_token if spec.stream_tokens else None,
                    force_final_synthesis=True,
                    max_tokens=patch_max_tokens,
                    env=patch_llm_env,
                    opener=spec.opener,
                )
            except local_executor.LocalExecutorError as exc:
                raise WorkerSpiError(exc.code, str(exc)) from exc
            if _check_cancel(is_cancelled, handle):
                return handle
            raw_model_out = str(res.get("text") or res.get("error") or "").strip()
            tool_trace.extend(list(res.get("tool_trace") or res.get("tool_calls") or [])[:20])
            if not res.get("success") or not raw_model_out:
                from . import edge_bridge as fde_edge_bridge

                clean_fail_raw = fde_edge_bridge.neutralize_high_risk_text(
                    sanitize_slice(raw_model_out or "本地模型未返回补丁提案", max_len=1200)
                )
                fail_md = f"# Patch Proposal Failed ({spec.run_id})\n\n{clean_fail_raw}\n"
                handle.status = "failed"
                handle.finished_at = _now_iso()
                handle.receipt = {
                    "status": "failed",
                    "summary": clean_fail_raw[:300],
                    "artifact_content": fail_md,
                    "artifact_sha256": hashlib.sha256(fail_md.encode("utf-8")).hexdigest(),
                    "artifact_verification": "local_disk_hashed",
                    "tool_trace": tool_trace,
                }
                return handle
            edits_or_raw = raw_model_out

        # 在 .git-stripped 洁净影子树运行确定性 Diff + Tier-0（含反作弊）+ 可选多语言 Tier-1 Docker；
        # 有界测试驱动自修循环（TDRL）：支持解析/锚定失败、Tier-0 阻断与 Tier-1 单测失败回灌模型自修（上限 2 轮 + 重复 diff 早停 + 总时限墙）
        import re as _re
        import time as _time

        from . import edge_bridge as fde_edge_bridge

        def _safe_anchor_excerpt(err_text: str) -> str:
            """对 search_not_found/search_ambiguous 中提及的合法非敏感业务文件附带受限脱敏原文片段，减少本地小模型盲猜缩进。"""
            m = _re.search(r"文件\s+([^\s，,]+)\s+中", err_text)
            if not m:
                return ""
            rel = m.group(1).strip().replace("\\", "/")
            if not rel or rel.startswith("/") or ".." in rel.split("/"):
                return ""
            if patch_sandbox.is_test_file_relpath(rel):
                return ""
            cand = ws_path / rel
            if cand.is_symlink() or (hasattr(os.path, "isjunction") and os.path.isjunction(cand)):
                return ""
            try:
                resolved = cand.resolve()
                if not resolved.is_relative_to(ws_path) or not resolved.is_file():
                    return ""
                if patch_sandbox._is_sensitive_or_blocked_relpath(rel)[0]:
                    return ""
                raw_txt = resolved.read_text(encoding="utf-8", errors="replace")[:2600]
            except OSError:
                return ""
            clean_txt = fde_edge_bridge.neutralize_high_risk_text(
                security_primitives.scrub_text_pii_and_secrets(raw_txt, max_len=2600)
            )
            return f"\n<exact_file_content path=\"{rel}\">\n{clean_txt}\n</exact_file_content>"

        max_repairs = 0 if spec.patch_edits else max(0, min(int(spec.max_repair_rounds), 2))
        total_attempts = 1 + max_repairs
        tdrl_started = _time.monotonic()
        raw_deadline = str((spec.env or os.environ).get("BANDI_TDRL_DEADLINE_S") or "").strip()
        try:
            tdrl_deadline_s = max(30.0, min(1800.0, float(raw_deadline))) if raw_deadline else 600.0
        except ValueError:
            tdrl_deadline_s = 600.0
        proposal: dict[str, Any] | None = None
        last_valid_proposal: dict[str, Any] | None = None
        last_err: patch_sandbox.PatchSandboxError | None = None
        attempt_history: list[dict[str, Any]] = []
        seen_patch_shas: set[str] = set()
        stopped_reason = ""

        for attempt in range(total_attempts):
            if _check_cancel(is_cancelled, handle):
                return handle
            att_started = _time.monotonic()
            feedback_msg = ""
            feedback_phase = ""
            current_proposal: dict[str, Any] | None = None
            try:
                current_proposal = patch_sandbox.run_patch_proposal_pipeline(
                    ws_path,
                    edits_or_raw,
                    run_docker_tests=bool(spec.run_docker_tests),
                    docker_runner=spec.docker_runner,
                    docker_test_targets=spec.docker_test_targets,
                    allow_test_file_edits=bool(spec.allow_test_file_edits),
                    env=spec.env,
                )
            except patch_sandbox.PatchSandboxError as exc:
                last_err = exc
                attempt_history.append(
                    {
                        "attempt": attempt + 1,
                        "phase": "parse_or_anchor_error",
                        "error_code": exc.code,
                        "passed": False,
                        "patch_sha256": "",
                        "tier0_passed": False,
                        "tier1_status": "not_run",
                        "tests_executed": 0,
                        "duration_ms": int((_time.monotonic() - att_started) * 1000),
                        "failure_summary": sanitize_slice(str(exc), max_len=240),
                    }
                )
                retryable_noop = exc.code == "invalid" and "完全一致" in str(exc)
                if attempt < total_attempts - 1 and (
                    exc.code in ("invalid_patch_format", "search_not_found", "search_ambiguous") or retryable_noop
                ):
                    feedback_phase = "patch_anchor_repair"
                    snippet = _safe_anchor_excerpt(str(exc)) if exc.code in ("search_not_found", "search_ambiguous") else ""
                    if retryable_noop:
                        feedback_msg = (
                            f"上一轮补丁包含无效空改动（{sanitize_slice(str(exc), max_len=240)}）。"
                            "请删除 search 与 replace 完全一致的项，仅保留真正修改了缺陷代码行的 SEARCH/REPLACE 块。"
                        )
                    else:
                        feedback_msg = (
                            f"上一轮补丁解析/锚定失败（{exc.code}：{sanitize_slice(str(exc), max_len=320)}）。"
                            "请逐字逐空格复制目标文件原文构造 SEARCH 块（推荐直接使用 FILE: ... / <<<<<<< SEARCH ... ======= ... >>>>>>> REPLACE 格式）。"
                            + snippet
                        )
                else:
                    if attempt > 0:
                        stopped_reason = f"retry_{exc.code}"
                    break

            if current_proposal is not None:
                last_valid_proposal = current_proposal
                proposal = current_proposal
                t0_rep = current_proposal["tier0_report"]
                t1_rep = current_proposal.get("tier1_report")
                p_sha = str(current_proposal.get("patch_sha256") or "")
                t1_status = str(t1_rep.get("status") or "not_requested") if isinstance(t1_rep, dict) else "not_requested"
                t1_tests = int(t1_rep.get("tests_executed") or 0) if isinstance(t1_rep, dict) else 0
                fail_sum = ""
                if not t0_rep["passed"]:
                    b_lines = [
                        f"[{b.get('rule')}] {b.get('path')}:{b.get('line')} {b.get('message')}"
                        for b in (t0_rep.get("blockers") or [])[:6]
                    ]
                    fail_sum = sanitize_slice("; ".join(b_lines), max_len=400)
                elif isinstance(t1_rep, dict) and not t1_rep.get("passed") and t1_status != "disabled":
                    reason_txt = str(t1_rep.get("reason") or "").strip()
                    raw_t1_out = str(t1_rep.get("output_excerpt") or "")
                    tail_t1 = raw_t1_out[-360:] if len(raw_t1_out) > 360 else raw_t1_out
                    if reason_txt and tail_t1:
                        prefix_room = max(0, 400 - len(tail_t1) - 3)
                        combined_fail = (
                            f"{reason_txt[:prefix_room]} | {tail_t1}" if prefix_room else tail_t1
                        )
                    else:
                        combined_fail = reason_txt or tail_t1
                    fail_sum = sanitize_slice(combined_fail, max_len=400)
                attempt_history.append(
                    {
                        "attempt": attempt + 1,
                        "phase": "verified" if current_proposal["passed"] else ("tier0_blocked" if not t0_rep["passed"] else f"tier1_{t1_status}"),
                        "error_code": "" if current_proposal["passed"] else ("tier0_blocked" if not t0_rep["passed"] else f"tier1_{t1_status}"),
                        "passed": bool(current_proposal["passed"]),
                        "patch_sha256": p_sha[:16],
                        "tier0_passed": bool(t0_rep["passed"]),
                        "tier1_status": t1_status,
                        "tests_executed": t1_tests,
                        "duration_ms": int((_time.monotonic() - att_started) * 1000),
                        "failure_summary": fail_sum,
                    }
                )
                if current_proposal["passed"]:
                    break
                if p_sha and p_sha in seen_patch_shas:
                    stopped_reason = "stalled_duplicate_patch"
                    break
                if p_sha:
                    seen_patch_shas.add(p_sha)
                if attempt >= total_attempts - 1:
                    break
                # 仅对可修复的 Tier-0 阻断或 Tier-1 业务单测失败触发 TDRL；docker 不可用/环境问题不盲重跑
                if not t0_rep["passed"]:
                    feedback_phase = "tdrl_tier0_repair"
                    blocker_detail = fde_edge_bridge.neutralize_high_risk_text(
                        sanitize_slice(fail_sum or "Tier-0 静态/反作弊校验未通过", max_len=1400)
                    )
                    feedback_msg = (
                        f"上一轮补丁（patch={p_sha[:12]}）被 Tier-0 安全/静态门禁拦截：\n{blocker_detail}\n"
                        "请修正上述违规项（严禁修改测试文件、严禁 SQL 拼接/eval/except:pass），重新输出完整 JSON 补丁。"
                    )
                elif isinstance(t1_rep, dict) and t1_status in ("failed", "timeout", "no_tests"):
                    feedback_phase = "tdrl_tier1_test_repair"
                    raw_t1_out = str(t1_rep.get("output_excerpt") or "")
                    tail_t1_out = raw_t1_out[-1600:] if len(raw_t1_out) > 1600 else raw_t1_out
                    tb_clean = fde_edge_bridge.neutralize_high_risk_text(
                        sanitize_slice(
                            f"runner={t1_rep.get('runner')} exit_code={t1_rep.get('exit_code')} reason={t1_rep.get('reason')}\n"
                            f"{tail_t1_out}",
                            max_len=1800,
                        )
                    )
                    from . import patch_multifile as _pmf_retry

                    retry_mf = _pmf_retry.build_focused_multifile_context(
                        ws_path,
                        traceback_text=raw_t1_out,
                        strategy="planned_multifile",
                        force_focus=True,
                        seed_files=list(current_proposal.get("changed_files") or []),
                    )
                    retry_focus_block = str(retry_mf.get("prompt_section") or "")
                    if retry_mf.get("triggered"):
                        multifile_focus_meta = {
                            "triggered": True,
                            "reason": str(retry_mf.get("reason") or "tdrl_focus"),
                            "focus_files": list(retry_mf.get("focus_files") or []),
                        }
                    feedback_msg = (
                        f"上一轮补丁（patch={p_sha[:12]}）通过了 Tier-0，但在隔离 Docker 测试中失败：\n"
                        f"<test_failure_trace>\n{tb_clean}\n</test_failure_trace>\n"
                        + retry_focus_block
                        + "\n请结合失败堆栈与精确源码定位真正业务 Bug，严禁修改测试文件，重新输出完整修复后的 SEARCH/REPLACE 补丁。"
                    )
                else:
                    break

            if not feedback_msg:
                break

            # D-018：在发起下一轮 LLM 自修前检查总时限墙，绝不丢弃上一轮已经生成待验真的 edits_or_raw
            if (_time.monotonic() - tdrl_started) >= tdrl_deadline_s:
                stopped_reason = "tdrl_timeout_wall"
                break

            _emit(
                emit_event,
                {
                    "type": "tool.result",
                    "phase": feedback_phase or "patch_self_repair",
                    "step_index": 2,
                    "step_total": 4,
                    "tool": "patch_sandbox",
                    "title": f"第 {attempt + 1} 轮补丁未通过（{feedback_phase}），启动第 {attempt + 2}/{total_attempts} 轮 TDRL 自修",
                    "output_slice": sanitize_slice(feedback_msg, max_len=240),
                },
            )
            extra_focus = (
                multifile_section
                if (multifile_section and feedback_phase != "tdrl_tier1_test_repair")
                else ""
            )
            repair_prompt = (
                f"{spec.context_prompt}{extra_focus}\n\n"
                f"## TDRL 自修反馈（第 {attempt + 2}/{total_attempts} 轮）\n"
                f"{feedback_msg}\n\n"
                "请严格逐行逐空格照抄上方源码原文构造 SEARCH 块，输出修复后的补丁（推荐 FILE: <路径> + <<<<<<< SEARCH / ======= / >>>>>>> REPLACE 块）。"
            )
            retry_started = _time.monotonic()
            retry_err_code = ""
            retry_fail_summary = ""
            try:
                retry_res = local_executor.run_local_readonly_tool_loop(
                    repair_prompt,
                    workspace=ws_path,
                    executor_or_profile=spec.executor,
                    system_prompt=spec.system_prompt,
                    allowed_tool_names=spec.allowed_local_tools,
                    max_steps=max(3, min(spec.max_steps, 5)),
                    write_output_file=False,
                    data_dir=spec.data_dir,
                    engagement_id=spec.engagement_id,
                    enable_mcp_readonly_tools=bool(spec.enable_mcp_readonly_tools),
                    stream=bool(spec.stream_tokens),
                    on_token=spec.on_token if spec.stream_tokens else None,
                    force_final_synthesis=True,
                    max_tokens=patch_max_tokens,
                    env=patch_llm_env,
                    opener=spec.opener,
                )
                edits_or_raw = str(retry_res.get("text") or "").strip()
                tool_trace.extend(list(retry_res.get("tool_trace") or [])[:10])
                if retry_res.get("success") is False:
                    retry_err_code = "local_error"
                    retry_fail_summary = sanitize_slice(
                        str(retry_res.get("error") or edits_or_raw or "TDRL 自修轮本地模型调用失败"),
                        max_len=240,
                    )
                elif not edits_or_raw:
                    retry_err_code = "empty_output"
                    retry_fail_summary = "TDRL 自修轮本地模型返回空输出"
            except local_executor.LocalExecutorError as exc:
                retry_err_code = "local_error"
                retry_fail_summary = sanitize_slice(f"TDRL 自修轮本地执行器异常：{exc}", max_len=240)
            if retry_err_code:
                attempt_history.append(
                    {
                        "attempt": attempt + 2,
                        "phase": "llm_error" if retry_err_code == "local_error" else "empty_output",
                        "error_code": retry_err_code,
                        "passed": False,
                        "patch_sha256": "",
                        "tier0_passed": False,
                        "tier1_status": "not_run",
                        "tests_executed": 0,
                        "duration_ms": int((_time.monotonic() - retry_started) * 1000),
                        "failure_summary": retry_fail_summary,
                    }
                )
                stopped_reason = f"retry_{retry_err_code}"
                break

        if proposal is None:
            err_code = last_err.code if last_err is not None else "patch_failed"
            err_msg = str(last_err) if last_err is not None else "补丁提案生成失败"
            last_t1 = last_valid_proposal.get("tier1_report") if isinstance(last_valid_proposal, Mapping) else None
            raise WorkerSpiError(
                err_code,
                err_msg,
                attempt_history=attempt_history,
                tdrl_stopped_reason=stopped_reason,
                tier1_report=last_t1 if isinstance(last_t1, Mapping) else None,
            )

        tier0 = proposal["tier0_report"]
        tier1 = proposal.get("tier1_report")
        _emit(
            emit_event,
            {
                "type": "tool.result",
                "phase": "patch_verified",
                "step_index": 3,
                "step_total": 4,
                "tool": "patch_sandbox",
                "title": (
                    f"沙箱补丁验真完成：Tier-0 {'通过' if tier0['passed'] else '拦截'}"
                    + (f" · Tier-1 Docker {tier1.get('status')}" if isinstance(tier1, dict) else "")
                ),
                "output_slice": (
                    f"patch_sha256={proposal['patch_sha256'][:12]}… · "
                    f"files={len(proposal['changed_files'])} · "
                    f"+{proposal['diff_stats']['lines_added']}/-{proposal['diff_stats']['lines_removed']}"
                ),
            },
        )
        tool_trace.append(
            {
                "tool": "patch_sandbox",
                "ok": bool(proposal["passed"]),
                "patch_sha256": proposal["patch_sha256"][:16],
                "tier0_passed": bool(tier0["passed"]),
                "tier1_status": str(tier1.get("status") or "not_requested") if isinstance(tier1, dict) else "not_requested",
            }
        )

        patch_ref = f"ac-runs/{spec.run_id}.patch.diff"
        tier1_line = (
            f"- tier1_docker: status={tier1.get('status')} passed={tier1.get('passed')} exit_code={tier1.get('exit_code', 'n/a')}"
            if isinstance(tier1, dict)
            else "- tier1_docker: not_requested (仅运行 Tier-0 零宿主机 RCE 验证)"
        )
        from . import edge_bridge as fde_edge_bridge

        raw_note = str(proposal.get("summary_note") or "").strip()
        safe_summary_note = (
            fde_edge_bridge.neutralize_high_risk_text(sanitize_slice(raw_note, max_len=400))
            if raw_note
            else "已生成可独立验证的只读补丁提案（严禁自动写回原仓）。"
        )
        content = (
            f"# AC Worker Sandboxed Patch Proposal ({spec.run_id})\n"
            f"- engagement_id: {spec.engagement_id}\n"
            f"- ac_id: {spec.ac_id}\n"
            f"- context_sha256: {spec.context_sha256}\n"
            f"- patch_ref: {patch_ref}\n"
            f"- patch_sha256: {proposal['patch_sha256']}\n"
            f"- readonly_original_workspace: true\n"
            f"- auto_applied: false\n"
            f"- changed_files: {', '.join(proposal['changed_files'])}\n"
            f"- tier0_static_and_wasm: passed={tier0['passed']} blockers={tier0['blocker_count']} warnings={tier0['warning_count']}\n"
            f"{tier1_line}\n\n"
            f"## 补丁摘要\n{safe_summary_note}\n\n"
            f"## Unified Diff 预览\n```diff\n{proposal['unified_diff'][:12000]}\n```\n"
        )
        tier0_summary = (
            "通过" if tier0["passed"] else f"拦截 {tier0['blocker_count']} 项红线"
        )
        facts_cited = [
            f"[patch_sandbox] 洁净影子树生成补丁 {len(proposal['changed_files'])} 文件 (+{proposal['diff_stats']['lines_added']}/-{proposal['diff_stats']['lines_removed']})，patch_sha256={proposal['patch_sha256'][:12]}…",
            f"[tier0] 零宿主机 RCE 静态/AST/Rust 验真：{tier0_summary}",
        ]
        if isinstance(tier1, dict) and tier1.get("executed"):
            facts_cited.append(
                f"[tier1_docker] 隔离容器单测（--network=none --read-only）：status={tier1.get('status')} duration_ms={tier1.get('duration_ms')}"
            )
        assumptions = []
        if not (isinstance(tier1, dict) and tier1.get("executed")):
            assumptions.append("本次仅执行 Tier-0 静态/AST/Rust 验真，尚未在隔离容器中运行动态业务单测")
        open_questions = [
            f"[Tier-0 {b.get('rule')}] {b.get('path')}:{b.get('line')} {b.get('message')}"
            for b in (tier0.get("blockers") or [])[:8]
        ]

        patch_meta: dict[str, Any] = {
            "schema_version": "bandi-patch-proposal/1.1",
            "patch_ref": patch_ref,
            "patch_sha256": proposal["patch_sha256"],
            "changed_files": list(proposal["changed_files"]),
            "file_hashes": dict(proposal.get("file_hashes") or {}),
            "diff_stats": dict(proposal["diff_stats"]),
            "readonly_original_workspace": True,
            "auto_applied": False,
            "allow_test_file_edits": bool(spec.allow_test_file_edits),
            "passed": bool(proposal["passed"]),
            "tier0_report": tier0,
            "tier1_report": tier1,
            "attempt_history": attempt_history,
            "tdrl_attempts": len(attempt_history),
            "tdrl_stopped_reason": stopped_reason,
            "repo_map_sha256": str(spec.repo_map_sha256 or ""),
            "apply_command_hint": proposal["apply_command_hint"],
        }
        if multifile_focus_meta is not None:
            patch_meta["multifile_focus"] = multifile_focus_meta
        status = "completed" if proposal["passed"] else "failed"
        handle.status = status
        handle.finished_at = _now_iso()
        tier1_fail_detail = (
            f"Tier-1 Docker 拦截（status={tier1.get('status')}，"
            f"{tier1.get('reason') or ('exit=' + str(tier1.get('exit_code')))}）"
            if tier0["passed"] and isinstance(tier1, dict) and not tier1.get("passed")
            else f"Tier-0 blockers={tier0['blocker_count']}"
        )
        handle.receipt = {
            "status": status,
            "raw_output": raw_model_out,
            "artifact_content": content,
            "artifact_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "artifact_verification": "local_disk_hashed",
            "patch_diff": proposal["unified_diff"],
            "patch_proposal": patch_meta,
            "findings": {
                "facts_cited": facts_cited,
                "assumptions": assumptions,
                "open_questions": open_questions,
            },
            "summary": (
                f"沙箱补丁提案已生成并验真通过（{len(proposal['changed_files'])} 文件，patch={proposal['patch_sha256'][:12]}…）"
                if proposal["passed"]
                else f"沙箱补丁提案被安全/验证门禁拦截（{tier1_fail_detail}）"
            ),
            "tool_trace": tool_trace,
        }
        return handle

    def poll(self, handle: WorkerHandle) -> dict[str, Any]:
        return {
            "handle_id": handle.handle_id,
            "adapter_id": handle.adapter_id,
            "status": handle.status,
            "cancelled": handle.cancelled,
        }

    def cancel(self, handle: WorkerHandle) -> bool:
        handle.cancelled = True
        if handle.status == "running":
            handle.status = "cancelled"
            handle.finished_at = _now_iso()
        return True

    def collect_receipt(self, handle: WorkerHandle) -> dict[str, Any]:
        return dict(handle.receipt)


class WorkerAdapterRegistry:
    """线程安全的可插拔 SPI 适配器注册表（供 Phase 4 外骨骼注册扩展适配器）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._adapters: dict[str, WorkerAdapter] = {
            "deterministic_workspace_check": LocalDeterministicAdapter(),
            "local_readonly_loop": LocalModelReadonlyAdapter(),
            "local_patch_proposal": LocalPatchProposalAdapter(),
            "external_cli_receipt": ExternalL1Adapter(),
        }

    def register(self, mode: str, adapter: WorkerAdapter) -> None:
        key = str(mode or "").strip()
        if not key:
            raise WorkerSpiError("invalid", "mode 不能为空")
        with self._lock:
            self._adapters[key] = adapter

    def resolve(
        self,
        mode: str,
        *,
        data_level: str,
        require_local_only: bool = False,
        env: Mapping[str, str] | None = None,
    ) -> WorkerAdapter:
        key = str(mode or "").strip()
        with self._lock:
            adapter = self._adapters.get(key)
        if adapter is None:
            raise WorkerSpiError("unsupported_capability", f"未注册的 Worker SPI 模式：{key}")
        enforce_spi_data_level(adapter, data_level, require_local_only=require_local_only, env=env)
        return adapter

    def list_capabilities(self) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._adapters.items())
        return [
            {
                "mode": mode,
                "adapter_id": adapter.capabilities.adapter_id,
                "adapter_kind": adapter.capabilities.adapter_kind,
                "capabilities": list(adapter.capabilities.capabilities),
                "allowed_data_levels": list(adapter.allowed_data_levels),
                "readonly_only": adapter.capabilities.readonly_only,
                "executor_ref": adapter.capabilities.executor_ref,
            }
            for mode, adapter in items
        ]


_DEFAULT_REGISTRY = WorkerAdapterRegistry()


def resolve_worker_adapter(
    mode: str,
    *,
    data_level: str,
    require_local_only: bool = False,
    env: Mapping[str, str] | None = None,
) -> WorkerAdapter:
    """解析并强制通过密级门禁校验的 Worker 适配器。"""
    return _DEFAULT_REGISTRY.resolve(mode, data_level=data_level, require_local_only=require_local_only, env=env)


def list_worker_adapters() -> list[dict[str, Any]]:
    """列出当前内置/已注册 Worker SPI 适配器能力清单。"""
    return _DEFAULT_REGISTRY.list_capabilities()


__all__ = [
    "STRICT_CLOUD_DATA_LEVEL_ENV",
    "VALID_DATA_LEVELS",
    "WorkerSpiError",
    "WorkerCapabilities",
    "WorkerTaskSpec",
    "WorkerHandle",
    "WorkerAdapter",
    "LocalDeterministicAdapter",
    "LocalModelReadonlyAdapter",
    "LocalPatchProposalAdapter",
    "ExternalL1Adapter",
    "WorkerAdapterRegistry",
    "enforce_spi_data_level",
    "resolve_worker_adapter",
    "list_worker_adapters",
    "sanitize_slice",
]
