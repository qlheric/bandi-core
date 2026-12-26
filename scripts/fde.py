#!/usr/bin/env python
"""FDE 统一交付主干 CLI 薄入口（v1.2.0 拆分至 scripts/fde_cli/ 模块包，保持 100% 命令与参数兼容）。

用法示例：
    python scripts/fde.py create --tenant t1 --engagement e1 --customer ACME --title 索引顾问 --data-level L2
    python scripts/fde.py activate e1 --nda NDA-1 --sow SOW-1 --dri zhang@acme --compliance 脱敏离线
    python scripts/fde.py index-rebuild --json
    python scripts/fde.py preflight --strict-privatization --json
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = Path(__file__).resolve().parent
for _p in (str(REPO_ROOT), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from fde_cli import common as cli_common  # noqa: E402
from fde_cli import core_cmds  # noqa: E402
from fde_cli import delivery_cmds  # noqa: E402
from fde_cli import ops_cmds  # noqa: E402
from fde_cli import v20_cmds  # noqa: E402

from v2.fde import ac_worker as fde_ac_worker  # noqa: E402
from v2.fde import agent_routing as fde_agent_routing  # noqa: E402
from v2.fde import airgap_ops as fde_airgap  # noqa: E402
from v2.fde import capability_packs as fde_cap_packs  # noqa: E402
from v2.fde import change_quota_realism as fde_quota_realism  # noqa: E402
from v2.fde import context_ledger as fde_ctx_ledger  # noqa: E402
from v2.fde import data_lifecycle as fde_lifecycle_ops  # noqa: E402
from v2.fde import data_opportunity as fde_data_opp  # noqa: E402
from v2.fde import dispatch_bridge as fde_dispatch  # noqa: E402
from v2.fde import eval_evidence as fde_eval_evidence  # noqa: E402
from v2.fde import handover_bundle as fde_bundle  # noqa: E402
from v2.fde import handover_report as fde_report  # noqa: E402
from v2.fde import index_cache as fde_index_cache  # noqa: E402
from v2.fde import local_executor as fde_local_exec  # noqa: E402
from v2.fde import operate_patrol as fde_patrol  # noqa: E402
from v2.fde import pg_readonly_intake as fde_pg_intake  # noqa: E402
from v2.fde import plugin_mount as fde_plugin_mount  # noqa: E402
from v2.fde import poc_shadow as fde_poc_shadow  # noqa: E402
from v2.fde import external_receipts as fde_ext_receipts  # noqa: E402
from v2.fde import repo_intake as fde_repo_intake  # noqa: E402
from v2.fde import shadow_dogfood as fde_dogfood  # noqa: E402
from v2.fde import sla_triage_accelerator as fde_sla_triage  # noqa: E402
from v2.fde import solution_manifest as fde_manifest  # noqa: E402
from v2.fde import team_auth as fde_team_auth  # noqa: E402
from v2.fde import template_extract as fde_tpl_extract  # noqa: E402
from v2.fde import template_lifecycle as fde_tpl_life  # noqa: E402
from v2.fde import value_operate as fde_value_op  # noqa: E402
from v2.fde import writer as fde_writer  # noqa: E402

_DOMAIN_ERRORS: tuple[type[BaseException], ...] = (
    fde_writer.FdeWriteError,
    fde_manifest.ManifestError,
    fde_bundle.BundleError,
    fde_pg_intake.PgIntakeError,
    fde_lifecycle_ops.LifecycleError,
    fde_tpl_extract.TemplateExtractError,
    fde_tpl_life.TemplateLifecycleError,
    fde_team_auth.TeamAuthError,
    fde_poc_shadow.PocShadowError,
    fde_data_opp.DataOpportunityError,
    fde_value_op.ValueOperateError,
    fde_quota_realism.QuotaRealismError,
    fde_airgap.AirgapOpsError,
    fde_agent_routing.AgentRoutingError,
    fde_cap_packs.CapabilityPackError,
    fde_dispatch.DispatchBridgeError,
    fde_eval_evidence.EvalEvidenceError,
    fde_patrol.OperatePatrolError,
    fde_local_exec.LocalExecutorError,
    fde_index_cache.IndexCacheError,
    fde_report.HandoverReportError,
    fde_sla_triage.SlaTriageError,
    fde_dogfood.DogfoodError,
    fde_ctx_ledger.ContextLedgerError,
    fde_repo_intake.RepoIntakeError,
    fde_ac_worker.AcWorkerError,
    fde_plugin_mount.PluginMountError,
    fde_ext_receipts.ExternalReceiptError,
    KeyError,
    OSError,
    ValueError,
)


def _default_data_dir() -> Path:
    return cli_common.default_data_dir()


def _emit(payload: dict[str, Any], as_json: bool, summary: str) -> None:
    cli_common.emit(payload, as_json, summary)


def _build_parser() -> argparse.ArgumentParser:
    root_common = argparse.ArgumentParser(add_help=False)
    root_common.add_argument("--data-dir", default=str(_default_data_dir()), help="数据目录（默认 <仓根>/var）")
    root_common.add_argument("--json", action="store_true", default=False, help="输出机器可读 JSON")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data-dir", default=argparse.SUPPRESS, help="数据目录（默认 <仓根>/var）")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="输出机器可读 JSON")

    parser = argparse.ArgumentParser(
        prog="fde.py",
        description="班底 FDE 统一交付主干 CLI（file-first，不自动对外发布）",
        parents=[root_common],
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    core_cmds.register_parsers(sub, common)
    delivery_cmds.register_parsers(sub, common)
    ops_cmds.register_parsers(sub, common)
    v20_cmds.register_parsers(sub, common)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    data_dir = Path(args.data_dir)
    as_json = bool(args.json)
    try:
        for module in (core_cmds, delivery_cmds, ops_cmds, v20_cmds):
            rc = module.dispatch(args, data_dir, as_json)
            if rc is not None:
                return rc
    except _DOMAIN_ERRORS as exc:
        code = getattr(exc, "code", "error")
        print(f"错误：{code}: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
