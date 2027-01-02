"""轨道 2 跨家族只读盲审 Evaluator（强制异构回避 + 剥离构建者身份 + 落 BlobStore）。"""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any, Callable, Mapping

from v2.fde import egress_guard
from v2.harness.abi import EngineSession, HarnessError, HarnessEvent, utc_now_iso
from v2.harness.loop import _build_pinned_context
from v2.harness.session_store import load_session_header, load_session_transcript, save_session_state

from .registry import build_engine_command, get_engine_spec, infer_builder_family
from .runner import build_track2_env, check_recursion_depth, execute_managed_cli

_JSON_BLOCK_RE = re.compile(r"\{[\s\S]*\}")


def _extract_review_json(raw_text: str) -> dict[str, Any]:
    text = str(raw_text or "").strip()
    for m in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE):
        try:
            obj = json.loads(m.group(1).strip())
            if isinstance(obj, dict) and "verdict" in obj:
                return obj
        except ValueError:
            continue
    # 从后往前扫描最内/最末 JSON 对象，避免跨段匹配失败
    dec = json.JSONDecoder()
    for pos in range(len(text) - 1, -1, -1):
        if text[pos] != "{":
            continue
        try:
            obj, _ = dec.raw_decode(text, pos)
            if isinstance(obj, dict) and "verdict" in obj:
                return obj
        except ValueError:
            continue
    m = _JSON_BLOCK_RE.search(text)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict) and "verdict" in obj:
                return obj
        except ValueError:
            pass
    return {"verdict": "needs_human", "summary": text[:500] or "未返回结构化评审结论，请由人类复核", "findings": []}


def run_track2_blind_review(
    data_dir: Path,
    engagement_id: str,
    session_id: str,
    *,
    reviewer_engine: str,
    actor: str = "reviewer@local",
    model: str = "",
    timeout_s: float = 180.0,
    allow_key_env: str = "",
    env: Mapping[str, str] | None = None,
    proc_runner: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """用异构只读轨道 2 引擎对洁净影子树 Diff 执行真跨家族盲审（彻底剥离 builder_id/builder_family）。"""
    spec = get_engine_spec(reviewer_engine)
    check_recursion_depth(env)
    header = load_session_header(Path(data_dir), engagement_id, session_id)
    if header is None:
        raise HarnessError("not_found", f"Harness 会话不存在：{session_id}")
    events = load_session_transcript(Path(data_dir), engagement_id, session_id)

    builder_family = infer_builder_family(str(header.get("provider_kind") or ""), str(header.get("model") or ""))
    if builder_family != "unknown" and spec.model_family == builder_family:
        raise HarnessError(
            "same_family_forbidden",
            f"四眼异构回避：构建模型家族为 {builder_family}，禁止使用同家族引擎 {spec.engine_id} 自审",
        )

    if spec.requires_cloud_egress:
        try:
            egress_guard.enforce_egress(Path(data_dir), engagement_id, channel="external_llm", target_url=spec.cloud_probe_url, env=env)
        except egress_guard.EgressGuardError as exc:
            raise HarnessError("egress_blocked", f"盲审引擎 {spec.engine_id} 被出口策略阻断：{exc}") from exc

    # 从 BlobStore 事件提取洁净影子树 Diff（绝不把 builder_agent_id / builder_family / session_id 喂给评审者）
    diff_text = ""
    for ev in reversed(events):
        d = (ev.get("data") or {}).get("unified_diff")
        if isinstance(d, str) and d.strip():
            diff_text = d
            break
    if not diff_text:
        raise HarnessError("no_artifact_to_review", "当前会话没有可供盲审的洁净影子树 Diff 产物")

    pinned = _build_pinned_context(Path(data_dir), engagement_id, str(header.get("ac_id") or "AC-1"))
    ver = header.get("verification_summary") if isinstance(header.get("verification_summary"), Mapping) else {}
    blind_brief = (
        f"你是独立代码盲审评审员（只读模式，严禁修改任何文件）。你不知道构建者身份，请仅根据以下验收标准与补丁差异客观评审。\n\n"
        f"{pinned}\n\n"
        f"## 客观验证摘要\n"
        f"- changed_files: {json.dumps(ver.get('changed_files') or [], ensure_ascii=False)}\n"
        f"- tier0_passed: {bool(ver.get('tier0_passed'))}, tier0_blockers: {int(ver.get('tier0_blockers') or 0)}\n\n"
        f"## 洁净补丁差异（diff.patch）\n```diff\n{diff_text[:16000]}\n```\n\n"
        f"请严格输出如下 JSON（不要修改任何文件）：\n"
        f'{{"verdict":"approved|changes_requested|needs_human","summary":"一句话客观结论","findings":["问题或确认点"]}}\n'
    )

    tmp_dir = Path(tempfile.mkdtemp(prefix="bandi-blind-review-")).resolve()
    try:
        (tmp_dir / "diff.patch").write_text(diff_text, encoding="utf-8")
        brief_name = "review_brief.md"
        (tmp_dir / brief_name).write_text(blind_brief, encoding="utf-8")
        argv, stdin_text = build_engine_command(
            spec.engine_id, mode="readonly", sandbox_dir=tmp_dir, prompt_text=blind_brief,
            task_rel_path=brief_name if spec.engine_id == "agy" else "",
            model=model, timeout_s=timeout_s, env=env,
        )
        t2_env = build_track2_env(env, allow_key_env=allow_key_env or spec.own_key_env)
        run_out = (proc_runner or execute_managed_cli)(
            argv, cwd=tmp_dir, env=t2_env, stdin_text=stdin_text, timeout_s=timeout_s, engine_id=spec.engine_id,
        )
        if run_out.get("saw_err_event"):
            raise HarnessError("provider_error", f"盲审引擎 {spec.engine_id} 协议错误：{run_out.get('error_detail') or 'unknown'}")
        if run_out.get("timed_out") or (int(run_out.get("exit_code", 1)) != 0 and not run_out.get("saw_done")):
            raise HarnessError("outcome_unknown", f"盲审引擎 {spec.engine_id} 超时或异常中断（R4 禁自动重试）")

        parsed = _extract_review_json(str(run_out.get("final_text") or ""))
        verdict = str(parsed.get("verdict") or "needs_human").strip().lower()
        if verdict not in ("approved", "changes_requested", "needs_human"):
            verdict = "needs_human"

        review_record = {
            "review_verification_tier": "cross_family_llm_blind",
            "cross_family_verified": True,
            "reviewer_engine": spec.engine_id,
            "reviewer_family": spec.model_family,
            "builder_family_excluded": True,
            "verdict": verdict,
            "summary": str(parsed.get("summary") or "")[:600],
            "findings": [str(x)[:300] for x in (parsed.get("findings") or [])[:12]],
            "requested_by": str(actor or "reviewer@local"),
            "auto_promoted": False,
        }
        events.append(HarnessEvent(seq=len(events) + 1, ts=utc_now_iso(), kind="verification_summary", turn_id="blind_review", data={"blind_review": review_record}).as_dict())
        session = EngineSession.from_header(header)
        saved_hdr = save_session_state(Path(data_dir), session, events)
        return {"session": saved_hdr, "blind_review": review_record, "events": events}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
