#!/usr/bin/env python
"""离线供应链与私有化部署安全基线核查脚本（v1.2.0 · D-045）。

零外部依赖（纯 Python 3.12 标准库 `tomllib` / `json` / `re` / `pathlib`），
可在离线气隙环境与 GitHub Actions CI 中确定性运行。

检查范围：
1. Python 依赖供应链：`pyproject.toml` 与 `uv.lock` 解析一致、核心依赖全锁定、无明文 `http://` 源或退役 `ollama` 依赖；
2. 前端依赖供应链：`fde-ui/package-lock.json` 与 `fde-portal/package-lock.json` 为 `lockfileVersion >= 2`，
   全部外部包使用 `https://` 且携带 `integrity` 校验和；
3. 容器安全基线：`deploy/Dockerfile` 非 root 运行、`deploy/docker-compose.yml` 强制 `read_only: true` /
   `cap_drop: ALL` / `no-new-privileges:true` / `healthcheck` / `BANDI_STRICT_CLOUD_DATA_LEVEL`；
4. Kubernetes / Helm PSS Restricted 安全基线：工作负载强制 `runAsNonRoot: true`、`readOnlyRootFilesystem: true`、
   `allowPrivilegeEscalation: false`、`drop: ALL`、`RuntimeDefault`、`automountServiceAccountToken: false`，
   存在 Default-Deny `NetworkPolicy`、`patrol-portfolio` 与 `backup-create` `CronJob`，默认启用严格云派发策略。

退出码：0 = 全绿；2 = 发现基线违规；1 = 参数或仓根错误。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path
from typing import Any, Sequence

_DEP_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_BANNED_PYTHON_PACKAGES: frozenset[str] = frozenset({"ollama"})
_K8S_REQUIRED_FILES: tuple[str, ...] = (
    "kustomization.yaml",
    "namespace.yaml",
    "configmap.yaml",
    "pvc.yaml",
    "deployment-console.yaml",
    "deployment-portal.yaml",
    "service.yaml",
    "networkpolicy.yaml",
    "cronjob-patrol.yaml",
    "cronjob-backup.yaml",
)
_K8S_WORKLOAD_FILES: tuple[str, ...] = (
    "deployment-console.yaml",
    "deployment-portal.yaml",
    "cronjob-patrol.yaml",
    "cronjob-backup.yaml",
)
_HELM_REQUIRED_FILES: tuple[str, ...] = (
    "Chart.yaml",
    "values.yaml",
    "templates/_helpers.tpl",
    "templates/configmap.yaml",
    "templates/pvc.yaml",
    "templates/deployment-console.yaml",
    "templates/deployment-portal.yaml",
    "templates/service.yaml",
    "templates/networkpolicy.yaml",
    "templates/cronjobs.yaml",
)


def _norm_pkg(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def _check_python_supply_chain(root: Path) -> tuple[bool, list[str], dict[str, Any]]:
    issues: list[str] = []
    pyproject_path = root / "pyproject.toml"
    lock_path = root / "uv.lock"
    if not pyproject_path.is_file():
        return False, ["缺少 pyproject.toml"], {}
    if not lock_path.is_file():
        return False, ["缺少 uv.lock"], {}

    try:
        pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        return False, [f"pyproject.toml 解析失败：{exc}"], {}
    try:
        lock_raw = lock_path.read_text(encoding="utf-8")
        lock_data = tomllib.loads(lock_raw)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        return False, [f"uv.lock 解析失败：{exc}"], {}

    declared_raw = list((pyproject.get("project") or {}).get("dependencies") or [])
    declared_pkgs: list[str] = []
    for spec in declared_raw:
        m = _DEP_NAME_RE.match(str(spec))
        if m:
            declared_pkgs.append(_norm_pkg(m.group(1)))

    locked_pkgs: set[str] = set()
    insecure_sources: list[str] = []
    for pkg in lock_data.get("package") or []:
        if not isinstance(pkg, dict):
            continue
        pname = _norm_pkg(str(pkg.get("name") or ""))
        if pname:
            locked_pkgs.add(pname)
        src = pkg.get("source")
        if isinstance(src, dict):
            for val in src.values():
                if isinstance(val, str) and val.lower().startswith("http://"):
                    insecure_sources.append(f"{pname}:{val}")

    for dep in declared_pkgs:
        if dep in _BANNED_PYTHON_PACKAGES:
            issues.append(f"pyproject.toml 含禁止依赖：{dep}")
        if dep not in locked_pkgs:
            issues.append(f"uv.lock 缺少已声明依赖：{dep}")
    for banned in _BANNED_PYTHON_PACKAGES:
        if banned in locked_pkgs:
            issues.append(f"uv.lock 含禁止依赖：{banned}")
    if insecure_sources:
        issues.append(f"uv.lock 存在非加密 http:// 包源（{len(insecure_sources)} 项）")

    return (
        len(issues) == 0,
        issues,
        {"declared_count": len(declared_pkgs), "locked_count": len(locked_pkgs)},
    )


def _check_npm_lockfile(lock_path: Path, label: str) -> tuple[bool, list[str], dict[str, Any]]:
    issues: list[str] = []
    if not lock_path.is_file():
        return False, [f"缺少 {label}"], {}
    try:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, [f"{label} JSON 解析失败：{exc}"], {}

    version = int(data.get("lockfileVersion") or 0)
    if version < 2:
        issues.append(f"{label} lockfileVersion={version}（要求 >= 2）")

    packages = data.get("packages")
    if not isinstance(packages, dict) or not packages:
        issues.append(f"{label} 缺少 packages 锁定表")
        return False, issues, {"lockfileVersion": version, "package_count": 0}

    checked = 0
    insecure_urls = 0
    missing_integrity = 0
    for key, meta in packages.items():
        if key == "" or not isinstance(meta, dict):
            continue
        if meta.get("link"):
            continue
        resolved = str(meta.get("resolved") or "").strip()
        if not resolved:
            continue
        checked += 1
        lower = resolved.lower()
        if lower.startswith("http://") or lower.startswith("git+"):
            insecure_urls += 1
        if not str(meta.get("integrity") or "").strip():
            missing_integrity += 1

    if insecure_urls > 0:
        issues.append(f"{label} 存在 {insecure_urls} 个非 HTTPS/未锁定远端包源")
    if missing_integrity > 0:
        issues.append(f"{label} 存在 {missing_integrity} 个缺少 integrity 哈希的依赖项")
    return (
        len(issues) == 0,
        issues,
        {"lockfileVersion": version, "checked_packages": checked},
    )


def _check_container_baseline(root: Path) -> tuple[bool, list[str], dict[str, Any]]:
    issues: list[str] = []
    dockerfile = root / "deploy" / "Dockerfile"
    compose = root / "deploy" / "docker-compose.yml"
    if not dockerfile.is_file():
        issues.append("缺少 deploy/Dockerfile")
    else:
        df_text = dockerfile.read_text(encoding="utf-8")
        if not re.search(r"(?m)^\s*USER\s+(?!root\b)\S+", df_text):
            issues.append("deploy/Dockerfile 缺少非 root USER 指令")
        if "rust-builder" not in df_text or "/app/bin/bandi-edge" not in df_text:
            issues.append("deploy/Dockerfile 缺少零依赖 Rust bandi-edge 多阶段构建产物")

    if not compose.is_file():
        issues.append("缺少 deploy/docker-compose.yml")
    else:
        cp_text = compose.read_text(encoding="utf-8")
        for token in (
            "read_only: true",
            "cap_drop:",
            "no-new-privileges:true",
            "healthcheck:",
            "BANDI_STRICT_CLOUD_DATA_LEVEL",
        ):
            if token not in cp_text:
                issues.append(f"deploy/docker-compose.yml 缺少安全基线项：{token}")

    compose_ha = root / "deploy" / "docker-compose.ha.yml"
    if compose_ha.is_file():
        ha_text = compose_ha.read_text(encoding="utf-8")
        for token in (
            "BANDI_STORAGE_BACKEND",
            "no-new-privileges:true",
            "healthcheck:",
        ):
            if token not in ha_text:
                issues.append(f"deploy/docker-compose.ha.yml 缺少安全/高可用基线项：{token}")
    return len(issues) == 0, issues, {}


def _check_k8s_and_helm_baseline(root: Path) -> tuple[bool, list[str], dict[str, Any]]:
    issues: list[str] = []
    k8s_dir = root / "deploy" / "k8s"
    helm_dir = root / "deploy" / "helm" / "bandi-fde"

    for rel in _K8S_REQUIRED_FILES:
        if not (k8s_dir / rel).is_file():
            issues.append(f"缺少 deploy/k8s/{rel}")

    for rel in _K8S_WORKLOAD_FILES:
        p = k8s_dir / rel
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8")
        if re.search(r"readOnlyRootFilesystem\s*:\s*false", text, flags=re.I):
            issues.append(f"deploy/k8s/{rel} 禁止 readOnlyRootFilesystem: false")
        if re.search(r"privileged\s*:\s*true", text, flags=re.I):
            issues.append(f"deploy/k8s/{rel} 禁止 privileged: true")
        if re.search(r"allowPrivilegeEscalation\s*:\s*true", text, flags=re.I):
            issues.append(f"deploy/k8s/{rel} 禁止 allowPrivilegeEscalation: true")
        for marker in (
            "runAsNonRoot: true",
            "readOnlyRootFilesystem: true",
            "allowPrivilegeEscalation: false",
            "automountServiceAccountToken: false",
            "type: RuntimeDefault",
            "- ALL",
        ):
            if marker not in text:
                issues.append(f"deploy/k8s/{rel} 缺少 PSS Restricted 项：{marker}")

    netpol = k8s_dir / "networkpolicy.yaml"
    if netpol.is_file():
        np_text = netpol.read_text(encoding="utf-8")
        if "podSelector: {}" not in np_text or "Ingress" not in np_text or "Egress" not in np_text:
            issues.append("deploy/k8s/networkpolicy.yaml 缺少 Default-Deny Ingress/Egress 策略")

    cfg = k8s_dir / "configmap.yaml"
    if cfg.is_file():
        cfg_text = cfg.read_text(encoding="utf-8")
        if 'BANDI_STRICT_CLOUD_DATA_LEVEL: "1"' not in cfg_text:
            issues.append("deploy/k8s/configmap.yaml 未默认开启 BANDI_STRICT_CLOUD_DATA_LEVEL=\"1\"")

    for rel in _HELM_REQUIRED_FILES:
        if not (helm_dir / rel).is_file():
            issues.append(f"缺少 deploy/helm/bandi-fde/{rel}")

    values_path = helm_dir / "values.yaml"
    if values_path.is_file():
        val_text = values_path.read_text(encoding="utf-8")
        for marker in (
            "runAsNonRoot: true",
            "readOnlyRootFilesystem: true",
            "allowPrivilegeEscalation: false",
            'strictCloudDataLevel: "1"',
        ):
            if marker not in val_text:
                issues.append(f"deploy/helm/bandi-fde/values.yaml 缺少安全默认值：{marker}")

    return len(issues) == 0, issues, {
        "k8s_files": len(_K8S_REQUIRED_FILES),
        "helm_files": len(_HELM_REQUIRED_FILES),
    }


def run_supply_chain_audit(root: Path) -> dict[str, Any]:
    """执行完整供应链与私有化部署安全基线离线核查。"""
    repo_root = Path(root).resolve()
    checks: list[dict[str, Any]] = []

    py_ok, py_issues, py_meta = _check_python_supply_chain(repo_root)
    checks.append({"id": "python_lock", "ok": py_ok, "issues": py_issues, "meta": py_meta})

    ui_ok, ui_issues, ui_meta = _check_npm_lockfile(
        repo_root / "fde-ui" / "package-lock.json", "fde-ui/package-lock.json"
    )
    checks.append({"id": "fde_ui_lock", "ok": ui_ok, "issues": ui_issues, "meta": ui_meta})

    portal_ok, portal_issues, portal_meta = _check_npm_lockfile(
        repo_root / "fde-portal" / "package-lock.json", "fde-portal/package-lock.json"
    )
    checks.append({"id": "fde_portal_lock", "ok": portal_ok, "issues": portal_issues, "meta": portal_meta})

    ct_ok, ct_issues, ct_meta = _check_container_baseline(repo_root)
    checks.append({"id": "container_baseline", "ok": ct_ok, "issues": ct_issues, "meta": ct_meta})

    k8s_ok, k8s_issues, k8s_meta = _check_k8s_and_helm_baseline(repo_root)
    checks.append({"id": "k8s_helm_baseline", "ok": k8s_ok, "issues": k8s_issues, "meta": k8s_meta})

    all_ok = all(item["ok"] for item in checks)
    return {
        "ok": all_ok,
        "passed": sum(1 for item in checks if item["ok"]),
        "total": len(checks),
        "checks": checks,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bandi FDE 离线供应链与私有化部署安全基线核查")
    parser.add_argument("--root", default=str(Path(__file__).resolve().parent.parent), help="仓库根目录")
    parser.add_argument("--json", action="store_true", default=False, help="输出 JSON 报告")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"错误：目录不存在 {root}", file=sys.stderr)
        return 1

    report = run_supply_chain_audit(root)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for item in report["checks"]:
            tag = "OK" if item["ok"] else "FAIL"
            detail = "pass" if item["ok"] else "; ".join(item["issues"])
            print(f"[{tag}] {item['id']}: {detail}")
        print(f"SUMMARY: {report['passed']}/{report['total']} passed")
    return 0 if report["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
