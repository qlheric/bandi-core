"""v4.3.0 Wave 1 跨平台三端真兼容（macOS Apple Silicon / Linux / Windows）与一键安装测试。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

import pytest

from v2.fde import local_executor, patch_docker_runner, runtime_probe

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_posix_0711_docker_ro_mount_staging_isolation_and_symlink_skip(tmp_path: Path) -> None:
    """验证 POSIX 容器只读挂载暂存：外层 0711 防同机列举 + 128-bit UUID 子目录 0755/0644 + 跳符号链接 + 可完整清理。"""
    src = tmp_path / "shadow_src"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "mod.py").write_text("VALUE = 42\n", encoding="utf-8")
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("TOP_SECRET_LEAK\n", encoding="utf-8")
    symlink_created = False
    try:
        os.symlink(outside, src / "pkg" / "escape_link.py")
        symlink_created = True
    except OSError:
        symlink_created = False

    staged, parent = patch_docker_runner._stage_posix_ro_docker_mount(src, force_posix_stage=True)
    assert parent is not None
    try:
        assert staged.parent == parent
        assert len(staged.name) == 32
        assert (staged / "pkg" / "mod.py").read_text(encoding="utf-8") == "VALUE = 42\n"
        if symlink_created:
            assert not (staged / "pkg" / "escape_link.py").exists()
        if os.name != "nt":
            parent_mode = stat.S_IMODE(parent.stat().st_mode)
            staged_mode = stat.S_IMODE(staged.stat().st_mode)
            file_mode = stat.S_IMODE((staged / "pkg" / "mod.py").stat().st_mode)
            assert parent_mode == 0o711, f"父暂存目录必须 0711 防同机 ls 枚举，实测 {oct(parent_mode)}"
            assert staged_mode == 0o755
            assert file_mode == 0o644
    finally:
        shutil.rmtree(parent, ignore_errors=True)
    assert not parent.exists()


def test_crossplatform_docker_orbstack_colima_and_local_llm_probe(tmp_path: Path) -> None:
    """验证 macOS Apple Silicon Homebrew / OrbStack / Colima 自动发现、业务密钥剥离与本地回环 MLX/Ollama 探活。"""
    fake_home = str(tmp_path / "mac_home")
    orb_sock = str(Path(fake_home) / ".orbstack" / "run" / "docker.sock")
    colima_sock = str(Path(fake_home) / ".colima" / "default" / "docker.sock")

    # 1) macOS OrbStack 自动发现 + /opt/homebrew/bin PATH 补齐
    rt_orb = runtime_probe.discover_docker_runtime(
        {"HOME": fake_home, "PATH": "/usr/bin:/bin", "OPENAI_API_KEY": "sk-must-strip"},
        platform_name="darwin",
        which_fn=lambda name, path="": "/opt/homebrew/bin/docker" if "/opt/homebrew/bin" in str(path) else None,
        path_exists_fn=lambda p: str(p) == orb_sock,
    )
    assert rt_orb["available"] is True
    assert rt_orb["docker_bin"] == "/opt/homebrew/bin/docker"
    assert rt_orb["runtime_kind"] == "orbstack"
    assert rt_orb["docker_host"] == f"unix://{orb_sock}"

    host_env = patch_docker_runner._minimal_host_env_for_docker(
        {"HOME": fake_home, "PATH": "/usr/bin", "OPENAI_API_KEY": "sk-must-strip", "BANDI_POSTGRES_DSN": "pg://x"},
        runtime_info=rt_orb,
    )
    assert host_env["DOCKER_HOST"] == f"unix://{orb_sock}"
    assert "/opt/homebrew/bin" in host_env["PATH"]
    assert "OPENAI_API_KEY" not in host_env
    assert "BANDI_POSTGRES_DSN" not in host_env

    # 2) macOS Colima 回退发现
    rt_colima = runtime_probe.discover_docker_runtime(
        {"HOME": fake_home, "PATH": "/usr/bin"},
        platform_name="darwin",
        which_fn=lambda name, path="": "/usr/local/bin/docker",
        path_exists_fn=lambda p: str(p) == colima_sock,
    )
    assert rt_colima["runtime_kind"] == "colima"
    assert rt_colima["docker_host"] == f"unix://{colima_sock}"

    # 3) 本地回环推理引擎探测（Ollama + Apple Silicon MLX）绝不泄密
    llm_res = runtime_probe.probe_local_llm_endpoints(
        {"BANDI_LOCAL_LLM_BASE_URL": "http://127.0.0.1:8080/v1", "BANDI_LOCAL_LLM_MODEL": "qwen3-30b-mlx"},
        probe_network=True,
        tcp_probe_fn=lambda port, _t: port in (8080, 11434),
    )
    assert llm_res["configured"] is True
    assert llm_res["configured_host"] == "127.0.0.1:8080"
    engine_ids = [e["engine"] for e in llm_res["detected_engines"]]
    assert engine_ids == ["ollama", "mlx_lm"]


def test_container_host_bridge_ssrf_and_imds_fail_closed() -> None:
    """验证 host.docker.internal / host.orb.internal 仅在容器环境且 DNS 解析私网/回环时放行，严拒公网与云元数据 IMDS。"""
    # 1) 非容器宿主机（无 BANDI_ALLOW_CONTAINER_HOST_BRIDGE 且非 /.dockerenv）：硬拒
    if not Path("/.dockerenv").exists():
        with pytest.raises(local_executor.LocalExecutorError) as exc_bare:
            local_executor.validate_local_base_url(
                "http://host.docker.internal:11434/v1",
                env={},
                host_resolver=lambda _h: ["192.168.65.254"],
            )
        assert exc_bare.value.code == "unsafe_endpoint"

    # 2) 容器环境 + 私网/回环解析：放行 host.docker.internal 与 host.orb.internal
    c_env = {"BANDI_ALLOW_CONTAINER_HOST_BRIDGE": "1"}
    assert (
        local_executor.validate_local_base_url(
            "http://host.docker.internal:11434/v1/",
            env=c_env,
            host_resolver=lambda _h: ["192.168.65.254"],
        )
        == "http://host.docker.internal:11434/v1"
    )
    assert (
        local_executor.validate_local_base_url(
            "http://host.orb.internal:8080/v1",
            env=c_env,
            host_resolver=lambda _h: ["127.0.0.1"],
        )
        == "http://host.orb.internal:8080/v1"
    )

    # 3) 阴性对照：DNS 劫持指向公网 IP / 云元数据 IMDS / IPv4-mapped IMDS / 空解析 -> 全部 fail-closed 拦截
    for bad_ips in (["8.8.8.8"], ["169.254.169.254"], ["::ffff:169.254.169.254"], ["192.168.65.254", "1.1.1.1"], []):
        with pytest.raises(local_executor.LocalExecutorError) as exc_bad:
            local_executor.validate_local_base_url(
                "http://host.orb.internal:8080/v1",
                env=c_env,
                host_resolver=lambda _h, ips=bad_ips: ips,
            )
        assert exc_bad.value.code == "unsafe_endpoint"


def test_bandi_cli_packaged_non_editable_and_zero_eager_v2_imports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """验证包内 v2.bandi_cli 支持脱离 scripts/ 独立运行、bandi doctor 含跨平台运行时报告，且 scripts/bandi.py --help 仍零急切导入 v2.*。"""
    # 1) scripts/bandi.py --help 严格零 v2.* 急切导入
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import contextlib, io, json, runpy, sys\n"
                "sys.argv = ['scripts/bandi.py', '--help']\n"
                "with contextlib.redirect_stdout(io.StringIO()):\n"
                "    try:\n"
                "        runpy.run_path('scripts/bandi.py', run_name='__main__')\n"
                "    except SystemExit:\n"
                "        pass\n"
                "print(json.dumps(sorted(m for m in sys.modules if m == 'v2' or m.startswith('v2.'))))\n"
            ),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(probe.stdout.strip().splitlines()[-1]) == []

    # 2) v2.fde.cli_entry.main 在脱离源码仓（_detect_repo_root -> None）时仍能运行 doctor 与 up --dry-run
    from v2 import bandi_cli
    from v2.fde import cli_entry

    monkeypatch.setattr(bandi_cli, "_detect_repo_root", lambda: None)
    for pv in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(pv, raising=False)
    monkeypatch.setenv("BANDI_EDGE_BIN", "__force_python_fallback_for_pkg_test__")
    data_dir = tmp_path / "pkg_data"
    data_dir.mkdir()

    rc_doc = cli_entry.main(["doctor", "--data-dir", str(data_dir), "--airgap", "--no-probe-llm", "--json"])
    assert rc_doc == 0
    doc_payload = json.loads(capsys.readouterr().out)
    assert doc_payload["ok"] is True
    assert doc_payload["runtime_environment"]["schema_version"] == "bandi-runtime-probe/1.0"
    assert "os" in doc_payload["runtime_environment"]
    assert "container_runtime" in doc_payload["runtime_environment"]

    rc_up = cli_entry.main(["up", "--profile", "solo", "--data-dir", str(data_dir), "--dry-run", "--json"])
    assert rc_up == 0
    up_payload = json.loads(capsys.readouterr().out)
    assert up_payload["ok"] is True
    assert "-m" in up_payload["command"] and "v2.fde.server_entry" in up_payload["command"]


def test_install_scripts_dockerfile_locked_cdp_macos_paths_and_ci_macos_job() -> None:
    """验证跨平台一键安装脚本、Dockerfile 锁定 uv.lock、CDP macOS Chrome 路径与 CI macos-latest 门禁在位。"""
    install_sh = REPO_ROOT / "scripts" / "install.sh"
    install_ps1 = REPO_ROOT / "scripts" / "install.ps1"
    assert install_sh.is_file() and install_ps1.is_file()
    sh_bytes = install_sh.read_bytes()
    assert b"\r\n" not in sh_bytes, "scripts/install.sh 必须保持 LF 换行以兼容 macOS/Linux bash"
    sh_text = sh_bytes.decode("utf-8")
    assert "set -euo pipefail" in sh_text and "/opt/homebrew/bin" in sh_text and "uv sync --locked" in sh_text
    ps1_text = install_ps1.read_text(encoding="utf-8")
    assert "-LiteralPath" in ps1_text and "uv sync --locked" in ps1_text

    df_text = (REPO_ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    assert "uv.lock" in df_text and "uv sync --locked" in df_text
    assert "USER bandi" in df_text and "rust-builder" in df_text

    for cdp_rel in (
        "scripts/v36_visual_cdp_audit.mjs",
        "scripts/async_worker_prototype_e2e.mjs",
        "scripts/motion_perf_cdp_e2e.mjs",
        "scripts/portal_e2e_smoke.mjs",
    ):
        txt = (REPO_ROOT / cdp_rel).read_text(encoding="utf-8")
        assert "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" in txt, cdp_rel
        assert "/usr/bin/chromium" in txt, cdp_rel

    ci_text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "runs-on: macos-latest" in ci_text
    assert "test_v43_wave1_crossplatform_macos_install.py" in ci_text
    assert "bandi-edge repo-map" in ci_text
    assert "mkdir -p \"${REPO_ROOT}/var/bandi-solo\"" in sh_text
    assert "var\\bandi-solo" in ps1_text


def test_trireview_wave1_hardening_userinfo_cwd_ipv6_imds_unittest_dir_and_server_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """三方终审 Wave 1 行为回归锁：凭据脱敏、拒信 CWD、IPv6 IMDS/ULA 阻断+桥接 IP 钉死、unittest 目录发现与 staging try/finally、server_entry 统一入口。"""
    from v2 import bandi_cli
    from v2.fde import local_executor, patch_docker_runner, runtime_probe, server_entry

    # 1) runtime_probe 严禁回显 BANDI_LOCAL_LLM_BASE_URL 内嵌 user:pass@ 凭据
    probe = runtime_probe.probe_local_llm_endpoints(
        {
            "BANDI_LOCAL_LLM_BASE_URL": "http://admin:SuperSecretPass123@127.0.0.1:11434/v1",
            "BANDI_LOCAL_LLM_MODEL": "qwen3:8b",
        },
        probe_network=False,
    )
    assert probe["configured_host"] == "127.0.0.1:11434"
    assert "SuperSecretPass123" not in probe["configured_host"]
    assert "admin" not in probe["configured_host"]

    # 非源码安装缺失前端产物时给出 BANDI_UI_DIST/BANDI_REPO_ROOT 提示而非不存在的 scripts/install.sh
    rep_no_repo = runtime_probe.build_cross_platform_runtime_report(
        None, tmp_path, probe_network=False, environ={}
    )
    joined_hints = "\n".join(rep_no_repo["hints"])
    assert "BANDI_UI_DIST" in joined_hints and "scripts/install.sh" not in joined_hints

    # 2) bandi_cli._detect_repo_root 绝不信任任意工作目录里的伪造 scripts/fde_server.py
    fake_cwd = tmp_path / "untrusted_repo"
    (fake_cwd / "scripts").mkdir(parents=True)
    (fake_cwd / "scripts" / "fde_server.py").write_text("raise RuntimeError('PWNED')\n", encoding="utf-8")
    (fake_cwd / "pyproject.toml").write_text("[project]\nname='evil'\n", encoding="utf-8")
    monkeypatch.delenv("BANDI_REPO_ROOT", raising=False)
    monkeypatch.chdir(fake_cwd)
    # 模拟脱离源码仓的 site-packages 布局
    monkeypatch.setattr(bandi_cli, "__file__", str(tmp_path / "site-packages" / "v2" / "bandi_cli.py"))
    assert bandi_cli._detect_repo_root() is None

    # 3) local_executor 阻断 AWS IPv6 IMDS (fd00:ec2::254) 与容器桥接 IPv6 ULA，并对 HTTP 容器桥接钉死已校验 IP + Host 头
    with pytest.raises(local_executor.LocalExecutorError) as exc_v6:
        local_executor.validate_local_base_url(
            "http://[fd00:ec2::254]:80/v1",
            env={"BANDI_LOCAL_LLM_ALLOW_PRIVATE_NET": "1"},
        )
    assert exc_v6.value.code == "unsafe_endpoint"

    with pytest.raises(local_executor.LocalExecutorError) as exc_ula:
        local_executor.validate_local_base_url(
            "http://host.docker.internal:11434/v1",
            env={"BANDI_ALLOW_CONTAINER_HOST_BRIDGE": "1"},
            host_resolver=lambda _h: ["fd00:ec2::254"],
        )
    assert exc_ula.value.code == "unsafe_endpoint"

    monkeypatch.setattr(local_executor, "_resolve_host_ips", lambda _h: ["192.168.65.254"])
    resolved_ep = local_executor.resolve_local_endpoint(
        "worker:local-qwen-airgap",
        env={
            "BANDI_ALLOW_CONTAINER_HOST_BRIDGE": "1",
            "BANDI_LOCAL_LLM_BASE_URL": "http://host.docker.internal:11434/v1",
            "BANDI_LOCAL_LLM_MODEL": "qwen3:8b",
        },
    )
    assert resolved_ep["base_url"] == "http://host.docker.internal:11434/v1"
    assert resolved_ep["connect_base_url"] == "http://192.168.65.254:11434/v1"
    assert resolved_ep["pinned_host_header"] == "host.docker.internal:11434"

    # 4) patch_docker_runner: unittest 目录目标与无 __init__.py 的 PEP 420 tests/ 均可真实发现运行（拒绝 0 tests 假死）
    cmd_ut, _, _ = patch_docker_runner.build_runner_command_and_env("unittest", ["tests"])
    assert "loader.discover" in cmd_ut[3] and "os.path.isdir(tgt)" in cmd_ut[3]
    # 实跑 bootstrap 脚本验证 PEP 420 tests/（无 __init__.py）在传入目录 'tests' 与空参数两种模式下均真跑 1 条单测
    ut_ws = tmp_path / "ut_pep420"
    (ut_ws / "tests").mkdir(parents=True)
    (ut_ws / "tests" / "test_demo.py").write_text(
        "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(2 + 2, 4)\n",
        encoding="utf-8",
    )
    for tgt_args in (["tests"], []):
        local_boot = cmd_ut[3].replace("'/workspace'", repr(str(ut_ws)))
        res_ut = subprocess.run([sys.executable, "-I", "-c", local_boot, *tgt_args], capture_output=True, text=True)
        assert res_ut.returncode == 0, res_ut.stdout + res_ut.stderr
        assert patch_docker_runner.parse_tests_executed_count("unittest", res_ut.stdout + res_ut.stderr) == 1

    # staging 阶段抛 OSError 时被 try/finally 捕获返回结构化 passed=False，不冒泡崩溃
    monkeypatch.setattr(
        runtime_probe,
        "discover_docker_runtime",
        lambda _env=None: {"available": True, "binary": "docker", "host": "", "runtime_kind": "docker_desktop"},
    )
    monkeypatch.setattr(
        patch_docker_runner,
        "_stage_posix_ro_docker_mount",
        lambda _p: (_ for _ in ()).throw(OSError("simulated disk full")),
    )
    t1_err = patch_docker_runner.verify_patch_tier1_docker(
        ut_ws,
        runner="unittest",
        env={"BANDI_PATCH_DOCKER_VERIFIER": "1"},
    )
    assert t1_err["passed"] is False and t1_err["status"] == "docker_unavailable"

    # 5) server_entry 统一入口：拒绝 M1 保留端口 18080/18085 且正确解析 BANDI_UI_DIST / BANDI_PORTAL_DIST
    assert server_entry.main(["--port", "18080", "--no-open"]) == 1
    assert server_entry.main(["--port", "18085", "--no-open"]) == 1
    ui_custom = tmp_path / "custom-ui"
    portal_custom = tmp_path / "custom-portal"
    assets = server_entry.resolve_static_asset_dirs(
        env={"BANDI_UI_DIST": str(ui_custom), "BANDI_PORTAL_DIST": str(portal_custom)}
    )
    assert assets["fde_ui_dist"] == ui_custom.resolve()
    assert assets["portal_dist"] == portal_custom.resolve()

