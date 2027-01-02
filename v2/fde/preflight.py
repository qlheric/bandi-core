"""FDE 一键交付与私有化上线预检引擎（v1.0.0 · D-038 / D-045 / D-047）。

设计边界：
1. **确定性、只读、fail-closed**：绝不修改任何业务文件、绝不回显明文令牌/密钥；
2. **双模式分级**：
   - 常规模式（`strict_privatization=False`）：本地/预演环境，SSO 或本地令牌文件提示 `warn`，
     数据损坏/契约缺失/越权配置/事件链篡改一律判 `fail`；
   - 严格私有化模式（`strict_privatization=True`）：客户现场上线硬门，要求
     主令牌来自环境变量或 Secret 挂载文件（禁止 `local_file`）且 SSO 已启用配置完整，否则判 `fail`；
3. **严格权限隔离（D-012）**：支持传入 `allowed_engagements`（操作员 `engagement_scopes`），
   组合健康检查与单项目发布检查均受其约束，绝不泄露越权项目信息；
4. **诚实度量（D-019）**：绝不将未完成真 L3 回放的项目伪造为 `l3_acceptance=true`。
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from v2.console import auth as console_auth_mod
from v2.console import policy as console_policy_mod

from . import (
    agent_routing,
    api as fde_api,
    capability_packs,
    dispatch_bridge,
    edge_bridge,
    events as fde_events,
    index_cache,
    local_executor,
    portfolio,
    pre_cutover,
    secret_provider,
    sso_oidc,
    store,
    template_store,
)

PREFLIGHT_SCHEMA_VERSION = "1.2.0"
CONTRACT_VERSION = "v1.0"
CONTRACT_FILENAME = "fde-api-v1.0.schema.json"
_KNOWN_SSO_MODES: frozenset[str] = frozenset({"disabled", "oidc_rs256", "oidc_hs256", "trusted_proxy"})
_KNOWN_SECRET_PROVIDERS: frozenset[str] = frozenset({"env", "file", "vault_kv2"})


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _check(name: str, status: str, detail: str, remediation: str = "") -> dict[str, Any]:
    return {
        "name": name,
        "status": status,  # pass | warn | fail
        "detail": detail,
        "remediation": remediation,
    }


def _check_contract_schema(repo_root: Path) -> dict[str, Any]:
    schema_path = Path(repo_root) / "openspec" / "contracts" / CONTRACT_FILENAME
    if not schema_path.is_file():
        return _check(
            "contract_schema",
            "fail",
            f"缺少 SDD 契约文件 openspec/contracts/{CONTRACT_FILENAME}",
            "补齐并校验最新 FDE API JSON Schema 契约文件",
        )
    try:
        raw = schema_path.read_bytes()
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("schema root must be object")
        req_fields = parsed.get("required")
        props = parsed.get("properties")
        if (
            not isinstance(req_fields, list)
            or not req_fields
            or not all(isinstance(k, str) and k.strip() for k in req_fields)
            or not isinstance(props, dict)
            or not all(k in props for k in req_fields)
        ):
            raise ValueError("schema required/properties structure invalid")
        schema_id = str(parsed.get("$id") or "")
        schema_title = str(parsed.get("title") or "")
        if CONTRACT_VERSION not in schema_id and CONTRACT_VERSION not in schema_title:
            raise ValueError("schema version mismatch")
        try:
            import jsonschema  # type: ignore[import-untyped]
            jsonschema.Draft202012Validator.check_schema(parsed)
        except ImportError:
            pass
        sha12 = hashlib.sha256(raw).hexdigest()[:12]
    except Exception as exc:  # noqa: BLE001 - schema 语法/元校验异常一律 fail-closed
        return _check(
            "contract_schema",
            "fail",
            f"契约文件校验失败：{type(exc).__name__}",
            "修复 openspec/contracts 下的 JSON Schema 语法与版本声明",
        )
    return _check(
        "contract_schema",
        "pass",
        f"{CONTRACT_VERSION} 契约结构验真通过（sha256={sha12}，required={len(req_fields)} 项）",
    )


def _check_sso_and_secrets(strict_privatization: bool) -> dict[str, Any]:
    token_env = os.environ.get(console_auth_mod.TOKEN_ENV, "").strip()
    token_file_env = os.environ.get(console_auth_mod.TOKEN_FILE_ENV, "").strip()
    token_vault_env = os.environ.get(console_auth_mod.TOKEN_VAULT_PATH_ENV, "").strip()
    sec = secret_provider.provider_health_summary()
    if token_env:
        token_source = "env"
    elif token_file_env:
        # v1.0.0 GA P0-2：真实校验 BANDI_CONSOLE_TOKEN_FILE 存在、可读且非空（绝不回显内容）
        try:
            secret_provider.load_secret_from_file(token_file_env)
        except secret_provider.SecretProviderError as exc:
            return _check(
                "sso_and_secrets",
                "fail",
                f"BANDI_CONSOLE_TOKEN_FILE 无法加载或为空（{exc.code}）",
                "检查 BANDI_CONSOLE_TOKEN_FILE 指向的绝对路径文件存在、权限可读且非空",
            )
        token_source = "secret_file"
    elif token_vault_env:
        if not sec.get("vault_configured"):
            return _check(
                "sso_and_secrets",
                "fail",
                "已配置 BANDI_CONSOLE_TOKEN_VAULT_PATH 但 VAULT_ADDR / VAULT_TOKEN 缺失",
                "补齐 VAULT_ADDR / VAULT_TOKEN 环境变量或切换至受控 secret_file",
            )
        token_source = "vault_kv2"
    else:
        token_source = "local_file"

    sso = sso_oidc.sso_status_summary()
    raw_mode = str(sso.get("mode") or "disabled").strip().lower()
    safe_mode = raw_mode if raw_mode in _KNOWN_SSO_MODES else "custom"
    raw_prov = str(sec.get("provider") or "env").strip().lower()
    safe_prov = raw_prov if raw_prov in _KNOWN_SECRET_PROVIDERS else "custom"

    # 若显式配置了 BANDI_SSO_JWKS_FILE 但无法解析出合法 RSA 公钥，立即 fail-closed
    if raw_mode == "oidc_rs256" and sso.get("jwks_source") == "file" and int(sso.get("jwks_key_count") or 0) <= 0:
        return _check(
            "sso_and_secrets",
            "fail",
            "BANDI_SSO_MODE=oidc_rs256 但 BANDI_SSO_JWKS_FILE 不可读或不含合法 >=2048 位 RSA 公钥",
            "检查 BANDI_SSO_JWKS_FILE 绝对路径与 RSA JWKS 内容",
        )

    issues: list[str] = []
    if token_source == "local_file":
        issues.append("主令牌仍落本机文件（local_file）")
    if not sso.get("configured"):
        issues.append(f"SSO 未启用或未配齐（mode={safe_mode}）")
    # Vault KV2 显式启用但配置残缺时，无论常规或严格模式均属配置故障，fail-closed
    if raw_prov == "vault_kv2" and not sec.get("vault_configured"):
        return _check(
            "sso_and_secrets",
            "fail",
            "secret_provider=vault_kv2 但 Vault 地址或令牌未配置完整",
            "补齐 VAULT_ADDR / VAULT_TOKEN 环境变量或切换至受控 secret_file",
        )
    if issues:
        status = "fail" if strict_privatization else "warn"
        return _check(
            "sso_and_secrets",
            status,
            "；".join(issues),
            "私有化上线请通过 BANDI_CONSOLE_TOKEN_FILE/Vault/环境变量注入主令牌并启用 OIDC/SSO（支持 RS256 JWKS 或 HS256，配齐 issuer 与 audience）",
        )
    return _check(
        "sso_and_secrets",
        "pass",
        f"token_source={token_source}，sso={safe_mode}，secret_provider={safe_prov}",
    )


def _check_agent_routing(data_dir: Path) -> dict[str, Any]:
    listing = agent_routing.list_agent_cards(Path(data_dir))
    if listing.get("status") != "valid":
        return _check(
            "agent_routing_integrity",
            "fail",
            "AI 员工卡注册表损坏（fail-closed）",
            "排查 var/fde/agent-cards.json 或从备份恢复",
        )
    agents = list(listing.get("agents") or [])
    bad_local: list[str] = []
    ollama_hits: list[str] = []
    for ag in agents:
        ref = str(ag.get("executor_ref") or "").strip()
        if ref.lower().startswith("ollama:"):
            ollama_hits.append(str(ag.get("agent_id") or ""))
        if ag.get("deployment") == "local" and not dispatch_bridge.is_local_executor(ref):
            bad_local.append(str(ag.get("agent_id") or ""))
    if ollama_hits:
        return _check(
            "agent_routing_integrity",
            "fail",
            f"检测到已退役的 ollama:* 执行器：{', '.join(ollama_hits)}",
            "遵守 TASK-059 将本地隔离执行器迁移为 worker:local-*",
        )
    if bad_local:
        return _check(
            "agent_routing_integrity",
            "fail",
            f"本地员工卡缺少合法 worker:local-* 执行器：{', '.join(bad_local)}",
            "为所有 deployment=local 员工卡配置 worker:local-* 执行器",
        )
    active_local = [a for a in agents if a.get("status") == "active" and a.get("deployment") == "local"]
    if not active_local:
        return _check(
            "agent_routing_integrity",
            "warn",
            f"员工卡有效（共 {len(agents)} 张），但尚无 active 本地隔离员工处理 L2/L3 任务",
            "审批激活至少 1 位 deployment=local 的 L2/L3 员工卡",
        )
    return _check(
        "agent_routing_integrity",
        "pass",
        f"员工卡注册表完整（共 {len(agents)} 张，active 本地隔离 {len(active_local)} 张，零 ollama 残留）",
    )


def _check_capability_packs() -> dict[str, Any]:
    listing = capability_packs.list_capability_packs(include_knowledge=False)
    packs = list(listing.get("packs") or [])
    expected_roles = set(agent_routing.FDE_ROLES)
    actual_roles = {str(p.get("role") or "") for p in packs}
    if len(packs) != len(expected_roles) or actual_roles != expected_roles:
        return _check(
            "capability_packs",
            "fail",
            f"D-023 岗位能力包集合异常（缺失：{sorted(expected_roles - actual_roles)}）",
            "核查 v2/fde/capability_packs.py 固定五岗位定义",
        )
    rev = next((p for p in packs if p.get("role") == "independent_reviewer"), None)
    if not rev or not rev.get("readonly_only") or not rev.get("requires_cross_family_review"):
        return _check(
            "capability_packs",
            "fail",
            "independent_reviewer 能力包未强制只读或跨家族评审边界",
            "恢复 independent_reviewer 的 readonly_only=True 与 requires_cross_family_review=True",
        )
    return _check(
        "capability_packs",
        "pass",
        "D-023 五岗位能力包集合完整，independent_reviewer 强制只读与跨家族回避",
    )


def _check_template_catalog(data_dir: Path) -> dict[str, Any]:
    try:
        items = template_store.list_templates(Path(data_dir))
    except template_store.TemplateStoreError as exc:
        return _check(
            "template_catalog_integrity",
            "fail",
            f"Template Catalog 存在损坏文件：{exc.code}",
            "排查 var/fde/template-catalog 损坏条目并从不可变备份恢复",
        )
    except Exception as exc:  # noqa: BLE001
        return _check(
            "template_catalog_integrity",
            "fail",
            f"Template Catalog 检查异常（{type(exc).__name__}）",
            "排查 var/fde/template-catalog 目录权限与完整性",
        )
    eligible_cnt = sum(1 for item in items if item.get("eligible"))
    return _check(
        "template_catalog_integrity",
        "pass",
        f"模板目录完整（共 {len(items)} 个版本，契约合格 {eligible_cnt} 个）",
    )


def _check_portfolio(
    data_dir: Path,
    allowed_engagements: Sequence[str] | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    pf = portfolio.build_portfolio_summary(Path(data_dir), allowed_engagements=allowed_engagements)
    rc = pf["risk_counters"]
    fail_reasons: list[str] = []
    warn_reasons: list[str] = []
    if pf["corrupt_count"] > 0:
        fail_reasons.append(f"损坏项目 {pf['corrupt_count']} 个")
    if rc["emergency_overdue_count"] > 0:
        fail_reasons.append(f"紧急复盘逾期 {rc['emergency_overdue_count']} 个")
    if rc["patrol_alert_count"] > 0:
        fail_reasons.append(f"巡检告警 {rc['patrol_alert_count']} 个")
    if rc["eval_regression_count"] > 0:
        fail_reasons.append(f"EvalRun 回归 {rc['eval_regression_count']} 个")
    if rc["quota_renegotiation_count"] > 0:
        warn_reasons.append(f"变更配额待重谈 {rc['quota_renegotiation_count']} 个")
    if rc["stale_evidence_engagements"] > 0:
        warn_reasons.append(f"ARD 修订后存在过时证据 {rc['stale_evidence_engagements']} 个")

    if fail_reasons:
        chk = _check(
            "portfolio_integrity",
            "fail",
            "；".join(fail_reasons),
            "先在经营驾驶舱优先行动队列处理全部 P0 阻断项",
        )
    elif warn_reasons:
        chk = _check(
            "portfolio_integrity",
            "warn",
            f"授权项目 {pf['total_engagements']} 个（" + "；".join(warn_reasons) + "）",
            "上线前建议清零配额重谈与过时证据提醒",
        )
    else:
        chk = _check(
            "portfolio_integrity",
            "pass",
            f"授权项目 {pf['total_engagements']} 个无损坏、无逾期、无回归告警（L3 真实回放签认 {pf['l3_real_acceptance_count']} 个）",
        )
    return chk, pf


def _check_deploy_artifacts(repo_root: Path) -> dict[str, Any]:
    required_paths = (
        "deploy/Dockerfile",
        "deploy/docker-compose.yml",
        "deploy/k8s/kustomization.yaml",
        "deploy/k8s/networkpolicy.yaml",
        "deploy/helm/bandi-fde/Chart.yaml",
        "docs/fde-privatization-operations-handbook.md",
    )
    missing: list[str] = []
    empty_files: list[str] = []
    for rel in required_paths:
        p = Path(repo_root) / rel
        if not p.is_file():
            missing.append(rel)
        else:
            try:
                if p.stat().st_size <= 0:
                    empty_files.append(rel)
            except OSError:
                missing.append(rel)
    if missing or empty_files:
        parts = []
        if missing:
            parts.append(f"缺失：{', '.join(missing)}")
        if empty_files:
            parts.append(f"空文件：{', '.join(empty_files)}")
        return _check(
            "deploy_artifacts",
            "fail",
            "部署或运维交付件不完整（" + "；".join(parts) + "）",
            "补齐非空 Dockerfile、docker-compose.yml、K8s/Helm 基线与私有化运维总册",
        )
    return _check(
        "deploy_artifacts",
        "pass",
        "私有化容器编排件（Dockerfile / Compose / K8s / Helm）与运维总册齐全且非空",
    )


def _check_cloud_data_level_policy(
    strict_privatization: bool,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """v4.5.1：核查单义严格私有化开关 BANDI_REQUIRE_LOCAL_ONLY_STRICT（兼容旧 BANDI_STRICT_CLOUD_DATA_LEVEL 并提示迁移）。"""
    environ = os.environ if env is None else env
    raw_new = str(environ.get(console_policy_mod.REQUIRE_LOCAL_ONLY_STRICT_ENV, "")).strip()
    raw_legacy = str(environ.get(console_policy_mod.STRICT_CLOUD_DATA_LEVEL_ENV, "")).strip()
    if console_policy_mod.is_strict_cloud_policy_enabled(environ):
        if raw_new:
            return _check(
                "cloud_data_level_policy",
                "pass",
                f"已启用 {console_policy_mod.REQUIRE_LOCAL_ONLY_STRICT_ENV}=1（未定级遗留任务按 L3 fail-closed 禁止派云）",
            )
        return _check(
            "cloud_data_level_policy",
            "pass",
            f"已通过兼容变量 {console_policy_mod.STRICT_CLOUD_DATA_LEVEL_ENV}=1 启用严格分级策略（建议迁移为 {console_policy_mod.REQUIRE_LOCAL_ONLY_STRICT_ENV}=1）",
        )
    explicit_off = raw_new or raw_legacy
    if explicit_off and explicit_off.lower() in ("0", "false", "no", "off") and strict_privatization:
        return _check(
            "cloud_data_level_policy",
            "fail",
            f"严格私有化模式下禁止显式关闭 {console_policy_mod.REQUIRE_LOCAL_ONLY_STRICT_ENV}",
            f"将环境变量 {console_policy_mod.REQUIRE_LOCAL_ONLY_STRICT_ENV} 设为 1",
        )
    return _check(
        "cloud_data_level_policy",
        "warn",
        f"未启用 {console_policy_mod.REQUIRE_LOCAL_ONLY_STRICT_ENV}=1（无客户归属的遗留空任务仍沿用兼容豁免）",
        f"私有化生产建议配置 {console_policy_mod.REQUIRE_LOCAL_ONLY_STRICT_ENV}=1（并按需配 BANDI_ALLOW_APPROVED_CLOUD_L1=0）",
    )


def _check_index_projection(data_dir: Path) -> dict[str, Any]:
    """v1.2.0：只读核查 D-031 可丢弃 SQLite 只读索引投影新鲜度与完整性（绝不写盘）。"""
    st = index_cache.index_status(Path(data_dir))
    if not st["exists"]:
        return _check(
            "index_projection",
            "pass",
            "未启用 D-031 可丢弃 SQLite 索引（直读文件真源；可按需运行 fde index-rebuild 启用只读加速）",
        )
    if st["corrupt"]:
        return _check(
            "index_projection",
            "warn",
            "可丢弃 SQLite 索引文件已损坏（系统已自动安全回退文件真源）",
            "运行 fde index-rebuild 重建索引或 fde index-drop 清除损坏缓存",
        )
    if not st["fresh"]:
        return _check(
            "index_projection",
            "warn",
            "可丢弃 SQLite 索引与最新文件真源存在指纹漂移（系统已自动安全回退文件真源）",
            "运行 fde index-rebuild 刷新索引或设置 BANDI_FDE_INDEX_AUTO_REFRESH=1",
        )
    return _check(
        "index_projection",
        "pass",
        f"D-031 可丢弃 SQLite 只读索引新鲜有效（engagements={st['engagement_count']}, sha={st['source_fingerprint'][:12]}）",
    )


def _check_single_engagement(
    data_dir: Path,
    engagement_id: str,
    *,
    strict_privatization: bool = False,
    allowed_engagements: Sequence[str] | None = None,
) -> dict[str, Any]:
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        return _check("engagement_release_readiness", "fail", f"engagement_id 非法：{exc}")

    # v1.0.0 GA P0-3：在内核层直接校验 allowed_engagements（防直接调用时越权探测项目信息）
    if allowed_engagements is not None:
        allowed_set = {str(x).strip() for x in allowed_engagements if str(x).strip()}
        if eid not in allowed_set:
            return _check(
                "engagement_release_readiness",
                "fail",
                f"当前授权范围无权预检 Engagement {eid}",
                "请使用具备该项目授权的操作员凭据重试",
            )

    try:
        detail = fde_api.engagement_detail(Path(data_dir), eid)
    except Exception as exc:  # noqa: BLE001
        return _check(
            "engagement_release_readiness",
            "fail",
            f"Engagement {eid} 不存在或数据损坏（{type(exc).__name__}）",
            "确认项目 ID 正确并核查磁盘数据完整性",
        )

    # v1.0.0 GA P0-1：事件哈希链诚实核验——缺失时绝不报告“事件哈希链完好”
    ev_path = fde_events.event_log_path(Path(data_dir), eid)
    events_verified = False
    if ev_path.is_file():
        try:
            loaded = fde_events.load_events(Path(data_dir), eid)
            if not fde_events.verify_events(loaded, engagement_id=eid):
                raise ValueError("hash chain mismatch")
            events_verified = True
        except Exception:  # noqa: BLE001
            return _check(
                "engagement_release_readiness",
                "fail",
                f"Engagement {eid} 的 events.jsonl 哈希链校验失败（可能被篡改或截断）",
                "立即停用并从一致性备份恢复",
            )
    elif strict_privatization:
        return _check(
            "engagement_release_readiness",
            "fail",
            f"Engagement {eid} 缺少 events.jsonl 事件哈希链（严格私有化模式禁止跳过验链）",
            "先完成带事件账的交付闭环或排查数据目录是否遗漏 events.jsonl",
        )

    dg = detail.get("delivery_gates")
    eval_sum = detail.get("eval_summary")
    patrol_sum = detail.get("patrol_summary")
    ladder = detail.get("realism_ladder") or {}

    if not isinstance(dg, dict) or not isinstance(eval_sum, dict) or not isinstance(patrol_sum, dict):
        return _check(
            "engagement_release_readiness",
            "fail",
            f"Engagement {eid} 缺少关键交付门禁/评测/巡检摘要字段",
            "核查项目结构完整性并重跑校验",
        )
    if eval_sum.get("status") == "corrupt" or eval_sum.get("regression_detected"):
        return _check(
            "engagement_release_readiness",
            "fail",
            f"Engagement {eid} 存在 EvalRun 损坏或回归告警",
            "修复回归并重新跑通确定性 EvalRun",
        )
    if patrol_sum.get("status") == "corrupt" or patrol_sum.get("alert_active"):
        return _check(
            "engagement_release_readiness",
            "fail",
            f"Engagement {eid} 的 Operate 巡检处于告警或损坏状态",
            "止血漂移并重新跑通 patrol-run",
        )
    if not dg.get("release_ready"):
        blockers = list(dg.get("release_blockers") or [])
        return _check(
            "engagement_release_readiness",
            "fail",
            f"Engagement {eid} 未达到 release_ready（阻塞项：{', '.join(blockers)}；l3_acceptance={ladder.get('l3_acceptance')}）",
            "按 release_blockers 逐项补齐 ARD/证据/客户双签/ShadowRun/交接演练",
        )
    if not events_verified:
        return _check(
            "engagement_release_readiness",
            "warn",
            f"Engagement {eid} 已满足 release_ready，但未建立 events.jsonl 事件哈希链（尚未验链；l3_acceptance={ladder.get('l3_acceptance')}）",
            "客户私有化上线前请确保存在可验真的 events.jsonl 事件哈希链",
        )
    if not dg.get("operate_ready"):
        op_blockers = list(dg.get("operate_blockers") or [])
        return _check(
            "engagement_release_readiness",
            "warn",
            f"Engagement {eid} 已满足 release_ready 且事件哈希链完好，但 operate_ready 尚缺：{', '.join(op_blockers)}（l3_acceptance={ladder.get('l3_acceptance')}）",
            "补齐七维记分卡与 Operate 监控/回归/漂移/回滚配置",
        )
    return _check(
        "engagement_release_readiness",
        "pass",
        f"Engagement {eid} 已同时满足 release_ready 与 operate_ready，事件哈希链验真完好（l3_acceptance={ladder.get('l3_acceptance')}）",
    )


def _safe_run_check(name: str, fn: Any) -> dict[str, Any]:
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - 单项预检异常 fail-closed 记为 fail，绝不拖垮整份报告
        return _check(
            name,
            "fail",
            f"预检项执行异常（{type(exc).__name__}）",
            "排查对应子系统目录权限、配置与数据完整性",
        )


def _check_local_llm_runtime(strict_privatization: bool) -> dict[str, Any]:
    """v1.1.0 可选只读本地模型运行时连通探针（GET /v1/models，不发送业务数据）。"""
    probe = local_executor.probe_local_endpoint()
    if probe.get("reachable"):
        return _check(
            "local_llm_runtime",
            "pass",
            f"本地隔离模型端点可达（host={probe['base_url_host']}，model={probe['model']}，暴露模型数={probe['models_count']}）",
        )
    if not probe.get("configured"):
        return _check(
            "local_llm_runtime",
            "fail" if strict_privatization else "warn",
            "未配置本地隔离模型端点（BANDI_LOCAL_LLM_BASE_URL）",
            "私有化 L2/L3 本地推理请配置回环或受控私网 OpenAI-compatible 服务地址",
        )
    return _check(
        "local_llm_runtime",
        "fail",
        f"本地隔离模型端点不可用（code={probe.get('error_code')}，{probe.get('error')}）",
        "检查本地 vLLM/llama.cpp 服务运行状态与端点安全白名单",
    )


def _check_edge_host_doctor(repo_root: Path, strict_privatization: bool) -> dict[str, Any]:
    """只读聚合 Rust bandi-edge doctor 宿主机/气隙前置体检（绝不写探针文件破坏只读预检纪律）。"""
    _ = strict_privatization
    airgap_mode = str(os.environ.get("BANDI_AIRGAP_MODE", "") or "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    rep = edge_bridge.run_edge_doctor(
        data_dir=None,
        ports=(),
        airgap=airgap_mode,
        prefer_rust=True,
        repo_root=repo_root,
    )
    eng = str(rep.get("engine") or "python_fallback")
    if int(rep.get("failed") or 0) > 0:
        first_fail = next((c for c in rep.get("checks") or [] if c.get("status") == "fail"), {})
        return _check(
            "edge_host_doctor",
            "fail",
            f"宿主机/气隙前置体检未通过（engine={eng}，{first_fail.get('name')}: {first_fail.get('detail')}）",
            str(first_fail.get("remediation") or "运行 bandi-edge doctor --airgap --format text 排查阻塞项"),
        )
    if int(rep.get("warned") or 0) > 0:
        first_warn = next((c for c in rep.get("checks") or [] if c.get("status") == "warn"), {})
        return _check(
            "edge_host_doctor",
            "warn",
            f"宿主机前置体检存在告警（engine={eng}，{first_warn.get('name')}: {first_warn.get('detail')}）",
            str(first_warn.get("remediation") or ""),
        )
    return _check(
        "edge_host_doctor",
        "pass",
        f"宿主机/气隙前置体检全绿（engine={eng}，passed={rep.get('passed', 0)}）",
    )


def _check_portal_exposure_security(strict_privatization: bool) -> dict[str, Any]:
    """v4.4 Change 4：只读核查 --portal-only 非回环暴露安全前提（默认本地回环放行，开启公网暴露缺项必 fail）。"""
    from v2.portal import exposure_guard as portal_exposure_guard

    non_loopback_env = portal_exposure_guard.env_truthy(
        os.environ, portal_exposure_guard.PORTAL_ALLOW_NON_LOOPBACK_ENV
    )
    pub_url = (
        str(os.environ.get(portal_exposure_guard.PORTAL_PUBLIC_BASE_URL_ENV, "") or "").strip()
        or str(os.environ.get(portal_exposure_guard.BANDI_PORTAL_BASE_URL_ENV, "") or "").strip()
    )
    pub_non_loopback = False
    if pub_url:
        import urllib.parse as _up

        try:
            parsed = _up.urlsplit(pub_url)
            if parsed.hostname and not portal_exposure_guard.is_loopback_host(parsed.hostname):
                pub_non_loopback = True
        except ValueError:
            return _check(
                "portal_exposure_security",
                "fail",
                "PORTAL_PUBLIC_BASE_URL 格式非法",
                "修正 PORTAL_PUBLIC_BASE_URL 为合法 https:// 公开基址或清空恢复本地回环模式",
            )

    if not non_loopback_env and not pub_non_loopback:
        return _check(
            "portal_exposure_security",
            "pass",
            "客户门户处于默认本地回环模式（未启用非回环公网暴露）",
        )

    rep = portal_exposure_guard.validate_portal_exposure_config(
        "0.0.0.0",
        portal_only=True,
        allow_portal_non_loopback_flag=True,
    )
    if not rep["ok"]:
        return _check(
            "portal_exposure_security",
            "fail",
            "客户门户公网暴露安全门禁未通过：" + "；".join(rep["errors"]),
            "补齐原生 TLS 或受信代理 HTTPS + PORTAL_TRUSTED_PROXIES、PORTAL_COOKIE_SECURE=1、PORTAL_ALLOWED_HOSTS 与 https:// PORTAL_ALLOWED_ORIGINS",
        )
    _ = strict_privatization
    return _check(
        "portal_exposure_security",
        "pass",
        f"客户门户非回环暴露基线齐全（tls_mode={rep['tls_mode']}，hosts={len(rep['allowed_hosts'])}，origins={len(rep['allowed_origins'])}）",
    )


def _check_pre_cutover_readiness(
    data_dir: Path,
    engagement_id: str,
    *,
    strict_privatization: bool = False,
    allowed_engagements: Sequence[str] | None = None,
) -> dict[str, Any]:
    """v4.4 Change 4：只读核查项目切服前必答门禁卡（D-075/D-078/D-073/D-066），严格遵守 allowed_engagements 隔离。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        return _check("pre_cutover_checklist", "fail", f"engagement_id 非法：{exc}")
    if allowed_engagements is not None:
        allowed_set = {str(x).strip() for x in allowed_engagements if str(x).strip()}
        if eid not in allowed_set:
            return _check(
                "pre_cutover_checklist",
                "fail",
                f"当前授权范围无权预检 Engagement {eid} 的切服前门禁卡",
                "请使用具备该项目授权的操作员凭据重试",
            )
    doc = pre_cutover.load_pre_cutover_checklist(Path(data_dir), eid)
    if doc.get("status") == "corrupt":
        return _check(
            "pre_cutover_checklist",
            "fail",
            f"Engagement {eid} 的 pre-cutover-checklist.json 已损坏：{doc.get('error', '')}",
            "排查并恢复或重新由 fde_lead 签认切服前必答门禁卡",
        )
    if doc.get("ready_for_cutover"):
        waived = list(doc.get("waived_items") or [])
        extra = f"（含显式豁免：{', '.join(waived)}）" if waived else ""
        return _check(
            "pre_cutover_checklist",
            "pass",
            f"Engagement {eid} 切服前必答门禁卡已全部闭环（{doc['completed_count']}/{doc['required_count']}）{extra}",
        )
    missing = list(doc.get("missing_items") or [])
    status = "fail" if strict_privatization else "warn"
    return _check(
        "pre_cutover_checklist",
        status,
        f"Engagement {eid} 切服前必答门禁卡尚未完成（{doc['completed_count']}/{doc['required_count']}，缺：{', '.join(missing)}）",
        "上线切服前请由 fde_lead/tenant_admin 完成 D-075/D-078/D-073/D-066 必答项确认与证据关联",
    )


def run_preflight(
    repo_root: Path,
    data_dir: Path,
    *,
    engagement_id: str = "",
    strict_privatization: bool = False,
    allowed_engagements: Sequence[str] | None = None,
    probe_local_llm: bool = False,
) -> dict[str, Any]:
    """执行全仓/私有化上线一键预检，返回机器可读报告（除 checked_at 外其余判定确定性；ready=True 仅当 0 fail）。"""
    checks: list[dict[str, Any]] = [
        _safe_run_check("contract_schema", lambda: _check_contract_schema(Path(repo_root))),
        _safe_run_check("sso_and_secrets", lambda: _check_sso_and_secrets(bool(strict_privatization))),
        _safe_run_check("agent_routing_integrity", lambda: _check_agent_routing(Path(data_dir))),
        _safe_run_check("capability_packs", _check_capability_packs),
        _safe_run_check("template_catalog_integrity", lambda: _check_template_catalog(Path(data_dir))),
        _safe_run_check("deploy_artifacts", lambda: _check_deploy_artifacts(Path(repo_root))),
        _safe_run_check(
            "cloud_data_level_policy",
            lambda: _check_cloud_data_level_policy(bool(strict_privatization)),
        ),
        _safe_run_check("index_projection", lambda: _check_index_projection(Path(data_dir))),
        _safe_run_check(
            "edge_host_doctor",
            lambda: _check_edge_host_doctor(Path(repo_root), bool(strict_privatization)),
        ),
        _safe_run_check(
            "portal_exposure_security",
            lambda: _check_portal_exposure_security(bool(strict_privatization)),
        ),
    ]
    if probe_local_llm:
        checks.append(
            _safe_run_check("local_llm_runtime", lambda: _check_local_llm_runtime(bool(strict_privatization)))
        )
    l3_count = 0
    try:
        pf_check, pf_summary = _check_portfolio(Path(data_dir), allowed_engagements)
        l3_count = int(pf_summary.get("l3_real_acceptance_count") or 0)
    except Exception as exc:  # noqa: BLE001
        pf_check = _check(
            "portfolio_integrity",
            "fail",
            f"多项目经营汇总执行异常（{type(exc).__name__}）",
            "排查 var/fde/engagements 目录完整性",
        )
    checks.append(pf_check)

    clean_eid = str(engagement_id or "").strip()
    if clean_eid:
        checks.append(
            _safe_run_check(
                "engagement_release_readiness",
                lambda: _check_single_engagement(
                    Path(data_dir),
                    clean_eid,
                    strict_privatization=bool(strict_privatization),
                    allowed_engagements=allowed_engagements,
                ),
            )
        )
        checks.append(
            _safe_run_check(
                "pre_cutover_checklist",
                lambda: _check_pre_cutover_readiness(
                    Path(data_dir),
                    clean_eid,
                    strict_privatization=bool(strict_privatization),
                    allowed_engagements=allowed_engagements,
                ),
            )
        )

    pass_count = sum(1 for c in checks if c["status"] == "pass")
    warn_count = sum(1 for c in checks if c["status"] == "warn")
    fail_count = sum(1 for c in checks if c["status"] == "fail")

    return {
        "schema_version": PREFLIGHT_SCHEMA_VERSION,
        "contract_version": CONTRACT_VERSION,
        "checked_at": _now_iso(),
        "strict_privatization": bool(strict_privatization),
        "engagement_id": clean_eid,
        "ready": fail_count == 0,
        "summary": {
            "total": len(checks),
            "pass": pass_count,
            "warn": warn_count,
            "fail": fail_count,
        },
        "l3_real_acceptance_count": l3_count,
        "checks": checks,
    }


__all__ = [
    "PREFLIGHT_SCHEMA_VERSION",
    "CONTRACT_VERSION",
    "CONTRACT_FILENAME",
    "run_preflight",
]
