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
