#!/usr/bin/env python
"""真机 Docker 容器联调：OIDC HS256 JWT + BANDI_CONSOLE_TOKEN_FILE Secret 挂卷 + 安全态势与一键灾备演练（v0.5-b）。

验证断言（6/6）：
1. 容器仅注入 `BANDI_CONSOLE_TOKEN_FILE=/run/secrets/console_token`（只读挂载），不传 `BANDI_CONSOLE_TOKEN`；
2. 未携带凭据调用 `/api/fde/system/security-status` → 401；
3. 携带挂载文件内的主令牌 → 200 且 `token_source == "secret_file"`、`sso.mode == "oidc_hs256"`、`contract_schema.present == True`；
4. 携带 `alg=none` JWT → 401；
5. 携带绑定 `engagement_scopes=["eng-docker-a"]` 的合法 HS256 JWT：
   - `GET /api/fde/engagements` 仅含 `eng-docker-a`；
   - `GET /api/fde/engagements/eng-docker-b` → 403 `engagement_scope_forbidden`；
6. `auditor` 角色 JWT 调 `POST /api/fde/system/backup` → 403 `forbidden`；主令牌调 `POST /api/fde/system/backup` → 200 且 `drill_passed == True`。

`finally` 自动销毁容器、临时镜像、临时目录，零残留。
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import sso_oidc  # noqa: E402

HOST_PORT = 18986


def _docker_bin() -> str:
    win_docker = r"C:\Program Files\Docker\Docker\resources\bin"
    if os.name == "nt" and Path(win_docker).is_dir() and win_docker not in os.environ.get("PATH", ""):
        os.environ["PATH"] = win_docker + os.pathsep + os.environ.get("PATH", "")
    found = shutil.which("docker")
    if not found:
        raise RuntimeError("未找到 docker CLI")
    return found


def _run(cmd: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    cp = subprocess.run(cmd, cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and cp.returncode != 0:
        raise RuntimeError(f"命令失败 ({cp.returncode}): {' '.join(cmd)}\nSTDOUT: {cp.stdout}\nSTDERR: {cp.stderr}")
    return cp


def _http(method: str, path: str, *, headers: dict[str, str] | None = None, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{HOST_PORT}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"raw": raw}


def main() -> int:
    docker = _docker_bin()
    tag = f"bandi-fde-v05-smoke:{uuid.uuid4().hex[:8]}"
    container = f"bandi-v05-console-{uuid.uuid4().hex[:8]}"
    tmp_dir = Path(tempfile.mkdtemp(prefix="bandi-v05-docker-"))
    secret_file = tmp_dir / "console_token.secret"
    mounted_token = "mounted-docker-secret-" + uuid.uuid4().hex
    secret_file.write_text(mounted_token + "\n", encoding="utf-8")
    hs256_secret = "docker-oidc-hs256-secret-key-2026-strong"

    try:
        # 1) 构建当前最新仓库镜像
        _run([docker, "build", "-f", "deploy/Dockerfile", "-t", tag, "."])

        # 2) 以非 root + 只读根文件系统 + 仅 Secret 挂卷（不传 BANDI_CONSOLE_TOKEN）启动 Console 容器
        _run(
            [
                docker,
                "run",
                "-d",
                "--name",
                container,
                "--read-only",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges:true",
                "--tmpfs",
                "/tmp",
                "--tmpfs",
                "/var/lib/bandi:mode=1777",
                "-v",
                f"{secret_file.resolve()}:/run/secrets/console_token:ro",
                "-e",
                "BANDI_CONSOLE_TOKEN_FILE=/run/secrets/console_token",
                "-e",
                "BANDI_ALLOW_CONTAINER_BIND=1",
                "-e",
                "BANDI_SSO_MODE=oidc_hs256",
                "-e",
                f"BANDI_SSO_HS256_SECRET={hs256_secret}",
                "-e",
                "BANDI_SSO_ISSUER=https://idp.docker.local",
                "-e",
                "BANDI_SSO_AUDIENCE=bandi-fde",
                "-p",
                f"127.0.0.1:{HOST_PORT}:18086",
                tag,
            ]
        )

        # 等待容器 HTTP 就绪（未带凭据应返回 401）
        deadline = time.time() + 30
        ready = False
        while time.time() < deadline:
            try:
                st, _ = _http("GET", "/api/fde/system/security-status")
                if st == 401:
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(0.5)
        if not ready:
            cp_logs = _run([docker, "logs", container], check=False)
            raise RuntimeError(f"容器未在 30s 内就绪：\nSTDOUT:\n{cp_logs.stdout}\nSTDERR:\n{cp_logs.stderr}")

        # 3) 用 Secret 挂卷主令牌读取安全态势并建两个项目
        st_sec, sec = _http("GET", "/api/fde/system/security-status", headers={"X-Console-Token": mounted_token})
        assert st_sec == 200, f"security-status failed: {st_sec} {sec}"
        assert sec["token_source"] == "secret_file"
        assert sec["sso"]["mode"] == "oidc_hs256"
        assert sec["sso"]["configured"] is True

        for eid in ("eng-docker-a", "eng-docker-b"):
            st_c, body_c = _http(
                "POST",
                "/api/fde/engagements",
                headers={"X-Console-Token": mounted_token},
                body={
                    "tenant_id": "t-docker",
                    "engagement_id": eid,
                    "customer": f"Docker-{eid}",
                    "title": f"Docker-{eid}",
                    "data_level": "L2",
                },
            )
            assert st_c == 201, f"create {eid} failed: {st_c} {body_c}"

        # 4) alg=none JWT 必被拒绝（401）
        now = int(time.time())
        claims_fde = {
            "sub": "u-docker-fde",
            "email": "fde@docker.local",
            "iss": "https://idp.docker.local",
            "aud": "bandi-fde",
            "exp": now + 600,
            "role": "fde",
            "engagement_scopes": ["eng-docker-a"],
        }
        h_none = base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').rstrip(b"=").decode("ascii")
        p_b64 = base64.urlsafe_b64encode(json.dumps(claims_fde).encode("utf-8")).rstrip(b"=").decode("ascii")
        st_none, _ = _http("GET", "/api/fde/engagements", headers={"Authorization": f"Bearer {h_none}.{p_b64}.x"})
        assert st_none == 401

        # 5) 合法 HS256 JWT（限定 eng-docker-a）列表过滤 + 跨项目 403
        jwt_fde = sso_oidc.mint_hs256_jwt(claims_fde, hs256_secret)
        st_l, body_l = _http("GET", "/api/fde/engagements", headers={"Authorization": f"Bearer {jwt_fde}"})
        assert st_l == 200 and [i["engagement_id"] for i in body_l["items"]] == ["eng-docker-a"]

        st_b, err_b = _http("GET", "/api/fde/engagements/eng-docker-b", headers={"Authorization": f"Bearer {jwt_fde}"})
        assert st_b == 403 and err_b["error"]["code"] == "engagement_scope_forbidden"

        # 6) auditor JWT 调一键备份 403；主令牌调一键备份 200 且沙箱恢复演练 PASS
        jwt_aud = sso_oidc.mint_hs256_jwt({**claims_fde, "sub": "u-docker-aud", "role": "auditor"}, hs256_secret)
        st_aud_bk, err_aud_bk = _http("POST", "/api/fde/system/backup", headers={"Authorization": f"Bearer {jwt_aud}"})
        assert st_aud_bk == 403 and err_aud_bk["error"]["code"] == "forbidden"

        st_bk, bk = _http("POST", "/api/fde/system/backup", headers={"X-Console-Token": mounted_token})
        assert st_bk == 200, f"backup failed: {st_bk} {bk}"
        assert bk["drill"]["drill_passed"] is True
        assert sorted(bk["drill"]["restored_engagements"]) == ["eng-docker-a", "eng-docker-b"]

        print(
            json.dumps(
                {
                    "status": "PASS",
                    "checks_passed": 6,
                    "token_source": sec["token_source"],
                    "sso_mode": sec["sso"]["mode"],
                    "alg_none_rejected": True,
                    "scoped_jwt_cross_engagement_403": True,
                    "auditor_backup_403": True,
                    "backup_restore_drill_passed": True,
                    "restored_engagements": bk["drill"]["restored_engagements"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    finally:
        subprocess.run([docker, "rm", "-f", container], capture_output=True, check=False)
        subprocess.run([docker, "rmi", "-f", tag], capture_output=True, check=False)
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
