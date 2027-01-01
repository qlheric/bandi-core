"""Tier-1 Opt-In 多语言离线隔离 Docker 容器单测验证模块（v4.2.0 从 patch_sandbox.py 拆分升级）。

支持 6 类严格离线只读容器运行器（严守 `--network=none --read-only --user 65534:65534 --cap-drop=ALL`）：
- Python: `unittest` / `pytest`
- Node/TS: `node_test`（Node 22+ 原生 `node --test`）/ `npm_test`（仅用仓内预置只读 `node_modules`，`--offline`）
- Go: `go_test`（`go test -mod=readonly` + `GOPROXY=off`）
- Rust: `cargo_test`（`cargo test --offline`）
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Mapping, Sequence
import uuid

from . import runtime_probe, security_primitives

DOCKER_VERIFIER_ENV = "BANDI_PATCH_DOCKER_VERIFIER"
DOCKER_IMAGE_ENV = "BANDI_PATCH_DOCKER_IMAGE"
DOCKER_ALLOWED_IMAGES_ENV = "BANDI_PATCH_DOCKER_ALLOWED_IMAGES"
DOCKER_TMP_ENV_VAR = "BANDI_PATCH_DOCKER_TMP_ENV"
DEFAULT_DOCKER_IMAGE = "python:3.14-slim"

_SAFE_TMP_ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
_SAFE_TMP_ENV_VAL_RE = re.compile(r"^/tmp(?:/[A-Za-z0-9._-]+){0,12}$")
_SAFE_SQLITE_TMP_URL_RE = re.compile(r"^sqlite:////tmp(?:/[A-Za-z0-9._-]+){1,12}$")
_FORBIDDEN_TMP_ENV_EXACT = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "SHELL",
        "LANG",
        "LC_ALL",
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONSTARTUP",
        "PYTHONUSERBASE",
        "PYTHONNOUSERSITE",
        "PYTHONDONTWRITEBYTECODE",
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "DYLD_INSERT_LIBRARIES",
        "NODE_OPTIONS",
        "NODE_ENV",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "GOPATH",
        "GOCACHE",
        "GOPROXY",
        "GOSUMDB",
        "CARGO_HOME",
        "CARGO_NET_OFFLINE",
    }
)
_FORBIDDEN_TMP_ENV_PREFIXES = ("BANDI_", "GIT_", "AWS_", "GCP_", "AZURE_", "OPENAI_", "ANTHROPIC_", "DEEPSEEK_")
_FORBIDDEN_TMP_ENV_SUBSTRS = ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "KEY", "AUTH", "CREDENTIAL", "COOKIE", "DSN")


def validate_container_tmp_env(
    raw: Mapping[str, Any] | None,
    *,
    error_cls: type[Exception] = ValueError,
) -> list[tuple[str, str]]:
    """校验容器只读根下的安全 `/tmp/*` 项目临时目录环境变量（D-009）：仅放行受控键名与 `/tmp` 子路径。"""
    if raw is None:
        return []
    if not isinstance(raw, Mapping):
        raise error_cls("invalid", "container_tmp_env 必须是对象（key -> /tmp/... 路径）")  # type: ignore[call-arg]
    if len(raw) > 16:
        raise error_cls("invalid", "container_tmp_env 最多允许 16 项")  # type: ignore[call-arg]
    out: list[tuple[str, str]] = []
    for k, v in sorted(raw.items(), key=lambda kv: str(kv[0])):
        key = str(k or "").strip()
        if not _SAFE_TMP_ENV_KEY_RE.match(key):
            raise error_cls("unsafe_env", f"container_tmp_env 键名非法（须大写字母/数字/下划线）：{key!r}")  # type: ignore[call-arg]
        if (
            key in _FORBIDDEN_TMP_ENV_EXACT
            or key.startswith(_FORBIDDEN_TMP_ENV_PREFIXES)
            or any(sub in key for sub in _FORBIDDEN_TMP_ENV_SUBSTRS)
        ):
            raise error_cls("unsafe_env", f"container_tmp_env 禁止覆盖系统/运行时或疑似凭据变量：{key}")  # type: ignore[call-arg]
        if not isinstance(v, str):
            raise error_cls("unsafe_env", f"container_tmp_env[{key}] 必须是字符串路径")  # type: ignore[call-arg]
        val = v.strip()
        is_safe_path = bool(_SAFE_TMP_ENV_VAL_RE.match(val))
        is_safe_sqlite_url = bool(_SAFE_SQLITE_TMP_URL_RE.match(val))
        path_parts = val[len("sqlite:///"):].split("/") if is_safe_sqlite_url else val.split("/")
        if len(val) > 160 or ".." in path_parts or not (is_safe_path or is_safe_sqlite_url):
            raise error_cls(
                "unsafe_env",
                f"container_tmp_env[{key}] 仅允许指向容器内 /tmp[/<safe-subdir>] 或 sqlite:////tmp/<safe-path>：{val!r}",
            )  # type: ignore[call-arg]
        out.append((key, val))
    return out


def _parse_env_tmp_overrides(
    environ: Mapping[str, str],
    *,
    error_cls: type[Exception] = ValueError,
) -> list[tuple[str, str]]:
    raw_txt = str(environ.get(DOCKER_TMP_ENV_VAR) or "").strip()
    if not raw_txt:
        return []
    try:
        parsed = json.loads(raw_txt)
    except ValueError as exc:
        raise error_cls("unsafe_env", f"{DOCKER_TMP_ENV_VAR} 必须是合法 JSON 对象：{exc}") from None  # type: ignore[call-arg]
    return validate_container_tmp_env(parsed, error_cls=error_cls)

SUPPORTED_DOCKER_RUNNERS: tuple[str, ...] = (
    "unittest",
    "pytest",
    "node_test",
    "npm_test",
    "go_test",
    "cargo_test",
)
RUNNER_DEFAULT_IMAGES: Mapping[str, str] = {
    "unittest": "python:3.14-slim",
    "pytest": "python:3.14-slim",
    "node_test": "node:22-alpine",
    "npm_test": "node:22-alpine",
    "go_test": "golang:1.23-alpine",
    "cargo_test": "rust:1.85-alpine",
}
RUNNER_IMAGE_ENV_OVERRIDES: Mapping[str, str] = {
    "unittest": "BANDI_PATCH_DOCKER_IMAGE_PYTHON",
    "pytest": "BANDI_PATCH_DOCKER_IMAGE_PYTHON",
    "node_test": "BANDI_PATCH_DOCKER_IMAGE_NODE",
    "npm_test": "BANDI_PATCH_DOCKER_IMAGE_NODE",
    "go_test": "BANDI_PATCH_DOCKER_IMAGE_GO",
    "cargo_test": "BANDI_PATCH_DOCKER_IMAGE_RUST",
}
DEFAULT_DOCKER_IMAGE_PREFIXES: tuple[str, ...] = (
    "python:3.",
    "node:2",
    "golang:1.",
    "rust:1.",
    "bandi-verifier:",
)

DEFAULT_DOCKER_TIMEOUT_S = 45.0
MAX_DOCKER_TIMEOUT_S = 120.0
MAX_DOCKER_OUTPUT_CHARS = 4_000

_LOGGER = logging.getLogger(__name__)
_SAFE_TEST_ARG_RE = re.compile(r"^[A-Za-z0-9._/@-]{1,160}$")
_SAFE_IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{1,127}$")
_UNITTEST_RAN_RE = re.compile(r"\bRan\s+(\d+)\s+tests?\b")
_PYTEST_EXECUTED_RE = re.compile(r"\b(\d+)\s+(?:passed|failed|errors?)\b")
_NODE_TESTS_RE = re.compile(r"(?:^|\n)\s*[#ℹi]\s*tests\s+(\d+)\b", re.IGNORECASE)
_NODE_PASS_RE = re.compile(r"(?:^|\n)\s*[#ℹi]\s*pass\s+(\d+)\b", re.IGNORECASE)
_NODE_FAIL_RE = re.compile(r"(?:^|\n)\s*[#ℹi]\s*fail\s+(\d+)\b", re.IGNORECASE)
_NODE_SKIP_RE = re.compile(r"(?:^|\n)\s*[#ℹi]\s*skipped\s+(\d+)\b", re.IGNORECASE)
_NPM_PASSED_RE = re.compile(r"(?:\b(\d+)\s+(?:passed|passing)\b|[#ℹi]\s*pass\s+(\d+)\b)", re.IGNORECASE)
_GO_PASS_LINE_RE = re.compile(r"^---\s+PASS:\s+", re.MULTILINE)
_CARGO_RESULT_RE = re.compile(r"test result:\s+ok\.\s+(\d+)\s+passed;")


def _env_truthy(environ: Mapping[str, str], name: str) -> bool:
    return str(environ.get(name, "") or "").strip().lower() in ("1", "true", "yes", "on")


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    is_junc = getattr(os.path, "isjunction", None)
    if callable(is_junc):
        try:
            if is_junc(path):
                return True
        except OSError:
            return True
    return False


def _resolve_allowed_docker_image(
    environ: Mapping[str, str],
    *,
    runner: str = "unittest",
    error_cls: type[Exception] = ValueError,
) -> str:
    clean_runner = str(runner or "unittest").strip().lower()
    runner_env_key = RUNNER_IMAGE_ENV_OVERRIDES.get(clean_runner, "")
    raw = (
        str(environ.get(runner_env_key, "") or "").strip()
        if runner_env_key
        else ""
    )
    if not raw:
        # 若设置了通用 BANDI_PATCH_DOCKER_IMAGE，Python runner 默认优先，非 Python runner 仅当镜像前缀兼容或管理员显式放行时沿用
        global_img = str(environ.get(DOCKER_IMAGE_ENV, "") or "").strip()
        if global_img and (
            clean_runner in ("unittest", "pytest")
            or not global_img.startswith("python:")
            or str(environ.get(DOCKER_ALLOWED_IMAGES_ENV, "") or "").strip()
        ):
            raw = global_img
        else:
            raw = RUNNER_DEFAULT_IMAGES.get(clean_runner, DEFAULT_DOCKER_IMAGE)
    if not raw or not _SAFE_IMAGE_RE.match(raw):
        raise error_cls("docker_image_blocked", f"非法 Docker 验证镜像名：{raw!r}")  # type: ignore[call-arg]
    custom_allowed_raw = str(environ.get(DOCKER_ALLOWED_IMAGES_ENV, "") or "").strip()
    if custom_allowed_raw:
        allowed_exact = {item.strip() for item in custom_allowed_raw.split(",") if item.strip()}
        if raw in allowed_exact:
            return raw
        raise error_cls(  # type: ignore[call-arg]
            "docker_image_blocked",
            f"镜像 {raw} 不在管理员配置的 {DOCKER_ALLOWED_IMAGES_ENV} 白名单内",
        )
    if any(raw.startswith(pfx) for pfx in DEFAULT_DOCKER_IMAGE_PREFIXES):
        return raw
    raise error_cls(  # type: ignore[call-arg]
        "docker_image_blocked",
        f"镜像 {raw} 不在默认安全白名单前缀（{', '.join(DEFAULT_DOCKER_IMAGE_PREFIXES)}）内",
    )


def _minimal_host_env_for_docker(
    environ: Mapping[str, str],
    *,
    runtime_info: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """构造零宿主机业务密钥透传的极简 docker CLI 启动环境（含 macOS Homebrew/OrbStack/Colima 探测）。"""
    keep_keys = (
        "PATH",
        "Path",
        "SYSTEMROOT",
        "SystemRoot",
        "WINDIR",
        "COMSPEC",
        "DOCKER_HOST",
        "DOCKER_TLS_VERIFY",
        "DOCKER_CERT_PATH",
        "HOME",
        "USERPROFILE",
        "LOCALAPPDATA",
    )
    out: dict[str, str] = {}
    for k in keep_keys:
        val = environ.get(k)
        if val:
            out[k] = val
    rt = runtime_info if runtime_info is not None else runtime_probe.discover_docker_runtime(environ)
    if rt.get("search_path"):
        out["PATH"] = str(rt["search_path"])
        if os.name == "nt":
            out["Path"] = str(rt["search_path"])
    if not out.get("DOCKER_HOST") and rt.get("docker_host"):
        out["DOCKER_HOST"] = str(rt["docker_host"])
    return out


def _stage_posix_ro_docker_mount(
    shadow_dir: Path,
    *,
    force_posix_stage: bool = False,
) -> tuple[Path, Path | None]:
    """在 POSIX（macOS / Linux）下构造供 `--user 65534:65534` 只读挂载的安全临时树。

    防两类坑：
    1) `tempfile.mkdtemp()` 在 POSIX 下默认 `0700`，导致容器 `nobody (65534)` 报 `Permission denied`；
    2) 绝不把目录直接做成 `/tmp` 下可被同机其他用户 `ls` 枚举的 `0755`：外层父目录严格设 `0711`
       （仅允许按不可猜测的 128-bit UUID 子目录精确穿越，禁止列目录），内层目录 `0755`、普通文件 `0644`，
       且规范解析 macOS `/var/folders` → `/private/var/folders`，容器退出后由 `finally` 立即销毁。
    """
    src_root = Path(shadow_dir).resolve()
    if os.name == "nt" and not force_posix_stage:
        return src_root, None
    parent = Path(tempfile.mkdtemp(prefix="bandi-dm-")).resolve()
    staged = (parent / uuid.uuid4().hex).resolve()
    try:
        staged.mkdir(mode=0o755, parents=False, exist_ok=False)
        for dirpath, dirnames, filenames in os.walk(src_root, followlinks=False):
            cur = Path(dirpath)
            if _is_reparse_or_symlink(cur):
                dirnames[:] = []
                continue
            rel_dir = cur.relative_to(src_root)
            dst_dir = (staged / rel_dir).resolve()
            if dst_dir != staged and not dst_dir.is_relative_to(staged):
                dirnames[:] = []
                continue
            dst_dir.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(dst_dir, 0o755)
            except OSError as exc:
                _LOGGER.debug("chmod staged dir skipped: %s", exc)
            safe_sub: list[str] = []
            for d in sorted(dirnames):
                cand = cur / d
                if not _is_reparse_or_symlink(cand):
                    safe_sub.append(d)
            dirnames[:] = safe_sub
            for fname in sorted(filenames):
                fsrc = cur / fname
                if _is_reparse_or_symlink(fsrc):
                    continue
                fdst = (dst_dir / fname).resolve()
                if not fdst.is_relative_to(staged):
                    continue
                shutil.copyfile(fsrc, fdst)
                try:
                    os.chmod(fdst, 0o644)
                except OSError as exc:
                    _LOGGER.debug("chmod staged file skipped: %s", exc)
        try:
            os.chmod(parent, 0o711)
        except OSError as exc:
            _LOGGER.debug("chmod staging parent skipped: %s", exc)
        return staged, parent
    except Exception:
        shutil.rmtree(parent, ignore_errors=True)
        raise


def _validate_safe_test_targets(
    targets: Sequence[str],
    *,
    error_cls: type[Exception] = ValueError,
) -> list[str]:
    clean: list[str] = []
    for raw in targets:
        item = str(raw or "").strip().replace("\\", "/")
        if not item:
            continue
        if (
            item.startswith(("/", "-"))
            or ":" in item
            or ".." in item.split("/")
            or not _SAFE_TEST_ARG_RE.match(item)
        ):
            raise error_cls("unsafe_path", f"非法测试目标路径：{raw!r}")  # type: ignore[call-arg]
        clean.append(item)
    return clean[:16]


def _resolve_monorepo_test_subdir(
    safe_targets: Sequence[str],
    workspace_root: Path | str | None,
) -> str:
    """若全部测试目标落在同一顶层子目录（如 backend/tests/...）且该目录含 pyproject.toml 或 app/，返回该子目录名。"""
    if workspace_root is None or not safe_targets:
        return ""
    tops: set[str] = set()
    for raw in safe_targets:
        parts = [p for p in str(raw or "").replace("\\", "/").split("/") if p and p != "."]
        if len(parts) < 2:
            return ""
        tops.add(parts[0])
    if len(tops) != 1:
        return ""
    subdir = next(iter(tops))
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$", subdir):
        return ""
    try:
        root = Path(workspace_root).resolve()
        cand = root / subdir
        if _is_reparse_or_symlink(cand) or not cand.is_dir():
            return ""
        resolved = cand.resolve()
        if not resolved.is_relative_to(root):
            return ""
    except OSError:
        return ""
    if (resolved / "pyproject.toml").is_file() or (resolved / "app").is_dir():
        return subdir
    return ""


def build_runner_command_and_env(
    runner: str,
    safe_targets: Sequence[str],
    workspace_root: Path | str | None = None,
) -> tuple[list[str], list[tuple[str, str]], str]:
    """构造参数化容器内测试命令、只读离线环境变量与 `/tmp` tmpfs 挂载参数。"""
    clean_runner = str(runner or "unittest").strip().lower()
    subdir = _resolve_monorepo_test_subdir(safe_targets, workspace_root) if clean_runner in ("pytest", "unittest") else ""
    extra_path_stmt = f"sys.path.append('/workspace/{subdir}')" if subdir else ""
    if clean_runner == "pytest":
        # 先在干净 /tmp 环境从系统 site-packages 加载真实 pytest，再切入 /workspace，物理免疫 workspace 内 sitecustomize.py/pytest.py 劫持
        bootstrap = (
            "import os, sys, pytest; "
            "os.chdir('/workspace'); sys.path.append('/workspace')"
            + (f"; {extra_path_stmt}" if extra_path_stmt else "")
            + "; "
            "raise SystemExit(pytest.main(['-q', '-o', 'cache_dir=/tmp/.pytest_cache', *sys.argv[1:]]))"
        )
        return (
            ["python", "-I", "-c", bootstrap, *safe_targets],
            [("PYTHONDONTWRITEBYTECODE", "1"), ("PYTHONNOUSERSITE", "1"), ("HOME", "/tmp")],
            "/tmp:rw,noexec,nosuid,size=64m,mode=1777",
        )
    if clean_runner == "unittest":
        # 先用 -I 隔离启动并加载标准库 unittest，再切入 /workspace 执行发现/指定单测，阻断 sitecustomize.py/unittest.py 遮蔽；
        # 兼容目录目标（如 tests）与无 __init__.py 的 PEP 420 目录发现，防止 unittest -v tests 报 Ran 0 tests
        bootstrap = (
            "import os, sys, unittest\n"
            "os.chdir('/workspace')\n"
            "sys.path.append('/workspace')\n"
            + (f"{extra_path_stmt}\n" if extra_path_stmt else "")
            +
            "args = sys.argv[1:]\n"
            "loader = unittest.TestLoader()\n"
            "suite = unittest.TestSuite()\n"
            "def _disc(d, pat='test_*.py'):\n"
            "  tl = '.' if (d != '.' and os.path.isfile(os.path.join(d, '__init__.py'))) else d\n"
            "  return loader.discover(d, pattern=pat, top_level_dir=tl)\n"
            "if not args:\n"
            "  suite.addTests(_disc('.'))\n"
            "  if suite.countTestCases() == 0 and os.path.isdir('tests'):\n"
            "    suite.addTests(_disc('tests'))\n"
            "else:\n"
            "  for tgt in args:\n"
            "    if os.path.isdir(tgt):\n"
            "      suite.addTests(_disc(tgt))\n"
            "    elif os.path.isfile(tgt) and tgt.endswith('.py'):\n"
            "      suite.addTests(_disc(os.path.dirname(tgt) or '.', os.path.basename(tgt)))\n"
            "    else:\n"
            "      suite.addTests(loader.loadTestsFromName(tgt))\n"
            "res = unittest.TextTestRunner(verbosity=2).run(suite)\n"
            "raise SystemExit(0 if res.wasSuccessful() else 1)\n"
        )
        return (
            ["python", "-I", "-c", bootstrap, *safe_targets],
            [("PYTHONDONTWRITEBYTECODE", "1"), ("PYTHONNOUSERSITE", "1"), ("HOME", "/tmp")],
            "/tmp:rw,noexec,nosuid,size=64m,mode=1777",
        )
    if clean_runner == "node_test":
        cmd = ["node", "--test", *safe_targets] if safe_targets else ["node", "--test"]
        return (
            cmd,
            [("HOME", "/tmp"), ("NODE_ENV", "test")],
            "/tmp:rw,noexec,nosuid,size=64m,mode=1777",
        )
    if clean_runner == "npm_test":
        cmd = ["npm", "test", "--offline", "--", *safe_targets] if safe_targets else ["npm", "test", "--offline"]
        return (
            cmd,
            [
                ("HOME", "/tmp"),
                ("NODE_ENV", "test"),
                ("npm_config_cache", "/tmp/.npm"),
                ("npm_config_offline", "true"),
                ("npm_config_update_notifier", "false"),
            ],
            "/tmp:rw,noexec,nosuid,size=128m,mode=1777",
        )
    if clean_runner == "go_test":
        targets = list(safe_targets) if safe_targets else ["./..."]
        return (
            ["go", "test", "-mod=readonly", "-v", *targets],
            [
                ("HOME", "/tmp"),
                ("GOCACHE", "/tmp/.go-cache"),
                ("GOPATH", "/tmp/go"),
                ("GOPROXY", "off"),
                ("GOSUMDB", "off"),
            ],
            # 编译型测试二进制在 /tmp 执行，保留 nosuid,nodev 与 --network=none --read-only --cap-drop=ALL
            "/tmp:rw,nosuid,nodev,size=256m,mode=1777",
        )
    if clean_runner == "cargo_test":
        cmd = ["cargo", "test", "--offline", "--target-dir", "/tmp/cargo-target", *safe_targets]
        return (
            cmd,
            [
                ("HOME", "/tmp"),
                ("CARGO_HOME", "/tmp/.cargo"),
                ("CARGO_NET_OFFLINE", "true"),
            ],
            "/tmp:rw,nosuid,nodev,size=256m,mode=1777",
        )
    raise ValueError(f"不支持的 runner: {clean_runner}")


def parse_tests_executed_count(runner: str, raw_output: str) -> int | None:
    """解析不同语言运行器的真实执行测试数，防 0 测试伪绿。"""
    clean_runner = str(runner or "unittest").strip().lower()
    text = str(raw_output or "")
    if clean_runner == "unittest":
        m = _UNITTEST_RAN_RE.search(text)
        return int(m.group(1)) if m else None
    if clean_runner == "pytest":
        counts = [int(m.group(1)) for m in _PYTEST_EXECUTED_RE.finditer(text)]
        return sum(counts) if counts else None
    if clean_runner == "node_test":
        pass_m = [int(m.group(1)) for m in _NODE_PASS_RE.finditer(text)]
        fail_m = [int(m.group(1)) for m in _NODE_FAIL_RE.finditer(text)]
        if pass_m or fail_m:
            # 仅统计真实执行（pass + fail），全部 skipped 时为 0 -> 拒绝伪绿
            return (pass_m[-1] if pass_m else 0) + (fail_m[-1] if fail_m else 0)
        tests_m = [int(m.group(1)) for m in _NODE_TESTS_RE.finditer(text)]
        skip_m = [int(m.group(1)) for m in _NODE_SKIP_RE.finditer(text)]
        if tests_m:
            return max(0, tests_m[-1] - (skip_m[-1] if skip_m else 0))
        return None
    if clean_runner == "npm_test":
        vals: list[int] = []
        for m in _NPM_PASSED_RE.finditer(text):
            g = m.group(1) or m.group(2)
            if g:
                vals.append(int(g))
        return max(vals) if vals else None
    if clean_runner == "go_test":
        if "[no test files]" in text and not _GO_PASS_LINE_RE.search(text):
            return 0
        cnt = len(_GO_PASS_LINE_RE.findall(text))
        return cnt if cnt > 0 else None
    if clean_runner == "cargo_test":
        counts = [int(m.group(1)) for m in _CARGO_RESULT_RE.finditer(text)]
        return sum(counts) if counts else None
    return None


def patch_docker_verifier_status(*, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """只读返回 Tier-1 Docker 容器单测验证器开关与多语言受控镜像配置状态（绝不泄露密钥）。"""
    environ = os.environ if env is None else env
    enabled = _env_truthy(environ, DOCKER_VERIFIER_ENV)
    image = str(environ.get(DOCKER_IMAGE_ENV, "") or DEFAULT_DOCKER_IMAGE).strip()
    rt = runtime_probe.discover_docker_runtime(environ)
    return {
        "enabled": enabled,
        "env_var": DOCKER_VERIFIER_ENV,
        "docker_binary_found": bool(rt["available"]),
        "runtime_kind": str(rt["runtime_kind"]),
        "configured_image": image,
        "runners": list(SUPPORTED_DOCKER_RUNNERS),
        "runner_default_images": dict(RUNNER_DEFAULT_IMAGES),
        "isolation": {
            "network": "none",
            "rootfs_read_only": True,
            "workspace_mount": "ro",
            "non_root_user": "65534:65534",
            "cap_drop": "ALL",
            "no_new_privileges": True,
            "pids_limit": 128,
            "memory": "512m",
            "host_secrets_passthrough": False,
        },
    }


def verify_patch_tier1_docker(
    shadow_dir: Path,
    *,
    runner: str = "unittest",
    test_targets: Sequence[str] = (),
    timeout_s: float = DEFAULT_DOCKER_TIMEOUT_S,
    original_workspace: Path | None = None,
    extra_tmp_env: Mapping[str, str] | None = None,
    env: Mapping[str, str] | None = None,
    error_cls: type[Exception] = ValueError,
) -> dict[str, Any]:
    """Tier-1 Opt-In 多语言隔离 Docker 容器单测验证（--network=none --read-only --cap-drop=ALL，零宿主机密钥透传）。"""
    environ = os.environ if env is None else env
    if not _env_truthy(environ, DOCKER_VERIFIER_ENV):
        return {
            "schema_version": "bandi-patch-tier1/1.1",
            "verification_tier": "tier1_docker_isolated",
            "status": "disabled",
            "executed": False,
            "passed": False,
            "reason": f"未启用 {DOCKER_VERIFIER_ENV}=1，已按默认安全策略跳过动态容器单测（仅使用 Tier-0）",
        }

    clean_runner = str(runner or "unittest").strip().lower()
    if clean_runner not in SUPPORTED_DOCKER_RUNNERS:
        raise error_cls(  # type: ignore[call-arg]
            "invalid",
            f"Tier-1 Docker runner 仅允许 {', '.join(SUPPORTED_DOCKER_RUNNERS)}",
        )
    image = _resolve_allowed_docker_image(environ, runner=clean_runner, error_cls=error_cls)
    safe_targets = _validate_safe_test_targets(test_targets, error_cls=error_cls)
    merged_tmp_env: dict[str, str] = dict(_parse_env_tmp_overrides(environ, error_cls=error_cls))
    merged_tmp_env.update(validate_container_tmp_env(extra_tmp_env, error_cls=error_cls))
    safe_extra_tmp_envs = sorted(merged_tmp_env.items())
    bounded_timeout = max(5.0, min(float(timeout_s), MAX_DOCKER_TIMEOUT_S))

    rt_info = runtime_probe.discover_docker_runtime(environ)
    host_env = _minimal_host_env_for_docker(environ, runtime_info=rt_info)
    docker_bin = str(rt_info.get("docker_bin") or "")
    if not docker_bin:
        return {
            "schema_version": "bandi-patch-tier1/1.1",
            "verification_tier": "tier1_docker_isolated",
            "status": "docker_unavailable",
            "executed": False,
            "passed": False,
            "image": image,
            "runner": clean_runner,
            "reason": "宿主机未找到 docker 可执行文件，无法执行 Tier-1 容器隔离验证",
        }

    def _is_linux_selinux_enforcing() -> bool:
        if not sys.platform.startswith("linux"):
            return False
        try:
            return Path("/sys/fs/selinux/enforce").read_text(encoding="ascii", errors="ignore").strip() == "1"
        except OSError:
            return False

    container_name = f"bandi-pv-{uuid.uuid4().hex[:12]}"
    staging_parent: Path | None = None
    started = time.monotonic()
    timed_out = False
    raw_output = ""
    exit_code = -1
    container_started = False

    def _force_remove_container() -> None:
        rm_proc: subprocess.Popen[bytes] | None = None
        try:
            rm_proc = subprocess.Popen(
                [docker_bin, "rm", "-f", container_name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                env=host_env,
            )
            rm_proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            if rm_proc is not None:
                rm_proc.kill()
            _LOGGER.warning("清理隔离容器超时 name=%s", container_name)
        except (OSError, subprocess.SubprocessError) as rm_exc:
            _LOGGER.warning("清理隔离容器失败 name=%s err=%s", container_name, type(rm_exc).__name__)

    try:
        staged_mount, staging_parent = _stage_posix_ro_docker_mount(shadow_dir)
        mount_src = str(staged_mount)
        test_cmd, container_envs, tmpfs_spec = build_runner_command_and_env(
            clean_runner, safe_targets, workspace_root=staged_mount
        )
        selinux_enforcing = _is_linux_selinux_enforcing()

        cmd = [
            docker_bin,
            "run",
            "--rm",
            "--name",
            container_name,
            "--user",
            "65534:65534",
            "--network=none",
            "--read-only",
            "--tmpfs",
            tmpfs_spec,
            "--cap-drop=ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--pids-limit=128",
            "--memory=512m",
            "--cpus=1.0",
        ]
        # npm_test 离线模式：仅当原仓存在合法非符号链接 node_modules 时追加独立只读挂载，绝不联网拉包
        nm_mount_arg: str | None = None
        if clean_runner == "npm_test" and original_workspace is not None:
            ws_root = Path(original_workspace).resolve()
            nm_dir = ws_root / "node_modules"
            if nm_dir.is_dir() and not _is_reparse_or_symlink(nm_dir):
                try:
                    nm_resolved = nm_dir.resolve()
                    if nm_resolved.is_relative_to(ws_root):
                        nm_mount_arg = f"{nm_resolved}:/workspace/node_modules:ro"
                except OSError:
                    nm_mount_arg = None
        if selinux_enforcing and nm_mount_arg is not None:
            # 避免对原仓只读 node_modules 改写 SELinux 标签，仅放行只读容器标签读取
            cmd.extend(["--security-opt", "label=disable"])
        for ek, ev in container_envs:
            cmd.extend(["-e", f"{ek}={ev}"])
        for ek, ev in safe_extra_tmp_envs:
            cmd.extend(["-e", f"{ek}={ev}"])
        ws_mount_opts = "ro,z" if (selinux_enforcing and nm_mount_arg is None) else "ro"
        cmd.extend(["-v", f"{mount_src}:/workspace:{ws_mount_opts}"])
        if nm_mount_arg is not None:
            cmd.extend(["-v", nm_mount_arg])
        container_workdir = "/tmp" if clean_runner in ("unittest", "pytest") else "/workspace"
        cmd.extend(["-w", container_workdir, image, *test_cmd])

        # 严格只读进程退出码判成败（R6 洁净），合并输出仅做脱敏留痕与防零测试伪绿核验
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=host_env,
        )
        container_started = True
        try:
            out_bytes, _ = proc.communicate(timeout=bounded_timeout)
            exit_code = int(proc.wait(timeout=2.0))
            raw_output = (out_bytes or b"").decode("utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            try:
                out_bytes, _ = proc.communicate(timeout=3.0)
                raw_output = (out_bytes or b"").decode("utf-8", errors="replace")
            except subprocess.TimeoutExpired:
                raw_output = ""
    except OSError as exc:
        _LOGGER.warning("Tier-1 容器准备或启动失败 runner=%s err=%s", clean_runner, type(exc).__name__)
        return {
            "schema_version": "bandi-patch-tier1/1.1",
            "verification_tier": "tier1_docker_isolated",
            "status": "docker_unavailable",
            "executed": False,
            "passed": False,
            "image": image,
            "runner": clean_runner,
            "reason": f"准备或启动隔离 Docker 容器失败（{type(exc).__name__}）",
        }
    finally:
        if container_started and (timed_out or exit_code != 0):
            _force_remove_container()
        if staging_parent is not None:
            shutil.rmtree(staging_parent, ignore_errors=True)

    duration_ms = int((time.monotonic() - started) * 1000)
    safe_excerpt = security_primitives.scrub_text_pii_and_secrets(
        raw_output[-MAX_DOCKER_OUTPUT_CHARS:],
        max_len=MAX_DOCKER_OUTPUT_CHARS,
    )
    tests_executed = parse_tests_executed_count(clean_runner, raw_output)
    reason = ""

    if timed_out:
        status = "timeout"
        passed = False
        reason = f"隔离容器单测超过 {bounded_timeout:.0f}s 上限已强杀清理"
    elif exit_code == 125 and (
        "Cannot connect to the Docker daemon" in raw_output
        or "Unable to find image" in raw_output
        or "pull access denied" in raw_output
        or "manifest unknown" in raw_output
    ):
        status = "docker_unavailable"
        passed = False
        reason = f"Docker 守护进程不可达或离线验证镜像 {image} 未预置"
    elif (exit_code in (0, 5)) and (tests_executed is None or tests_executed <= 0):
        status = "no_tests"
        passed = False
        reason = f"容器内未发现可执行测试用例（runner={clean_runner}，executed=0），拒绝伪绿通过"
    else:
        status = "passed" if exit_code == 0 else "failed"
        passed = exit_code == 0

    return {
        "schema_version": "bandi-patch-tier1/1.1",
        "verification_tier": "tier1_docker_isolated",
        "status": status,
        "executed": status in ("passed", "failed", "timeout", "no_tests"),
        "passed": passed,
        "tests_executed": tests_executed if tests_executed is not None else 0,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "duration_ms": duration_ms,
        "image": image,
        "runner": clean_runner,
        "test_targets": safe_targets,
        "reason": reason,
        "isolation": {
            "network": "none",
            "read_only_rootfs": True,
            "workspace_ro": True,
            "non_root_user": "65534:65534",
            "cap_drop_all": True,
            "host_secrets_stripped": True,
        },
        "output_excerpt": safe_excerpt,
    }


__all__ = [
    "DOCKER_VERIFIER_ENV",
    "DOCKER_IMAGE_ENV",
    "DOCKER_ALLOWED_IMAGES_ENV",
    "DEFAULT_DOCKER_IMAGE",
    "SUPPORTED_DOCKER_RUNNERS",
    "RUNNER_DEFAULT_IMAGES",
    "DEFAULT_DOCKER_IMAGE_PREFIXES",
    "DEFAULT_DOCKER_TIMEOUT_S",
    "MAX_DOCKER_TIMEOUT_S",
    "MAX_DOCKER_OUTPUT_CHARS",
    "build_runner_command_and_env",
    "parse_tests_executed_count",
    "patch_docker_verifier_status",
    "verify_patch_tier1_docker",
    "_resolve_allowed_docker_image",
    "_minimal_host_env_for_docker",
    "_stage_posix_ro_docker_mount",
    "_validate_safe_test_targets",
]
