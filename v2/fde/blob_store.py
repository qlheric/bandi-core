"""极薄大文件对象存储层（BlobStore · v3.1.0）。

架构职责（落实红队反例 1 · 绝不把 25 MiB 客户上传件或交接 ZIP 塞进 PostgreSQL WAL）：
1. **默认 `local` 模式**：写入 `<data_dir>/fde/blobs/<namespace>/<blob_key>`（或共享 RWX PVC），
   强路径囚禁 + 原子落盘 + SHA-256 完整性校验；
2. **可选 `s3` 模式（零外部 SDK / 零 `boto3` 依赖）**：
   纯 Python 标准库 `hmac` + `hashlib` + `urllib.request` 实现标准 AWS Signature Version 4，
   支持内网 MinIO / Ceph RGW / 企业 S3 兼容对象存储；
3. **企业安全边界**：
   - `s3` 端点默认仅允许内网/私有地址或 `https://`（且可通过 `security_primitives` 校验防 SSRF 与企业自签 CA）；
   - 状态摘要绝不泄露 `secret_access_key` 或 `access_key_id` 原文。
"""

from __future__ import annotations

import atexit
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import http.client
import ipaddress
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Mapping, Protocol, runtime_checkable
import urllib.error
import urllib.parse
import urllib.request
import uuid

from . import otel_genai_metrics
from . import secret_provider
from . import security_primitives

BLOB_BACKEND_ENV = "BANDI_BLOB_BACKEND"
S3_ENDPOINT_ENV = "BANDI_S3_ENDPOINT"
S3_BUCKET_ENV = "BANDI_S3_BUCKET"
S3_REGION_ENV = "BANDI_S3_REGION"
S3_PREFIX_ENV = "BANDI_S3_PREFIX"
S3_ACCESS_KEY_ENV = "BANDI_S3_ACCESS_KEY"
S3_SECRET_KEY_ENV = "BANDI_S3_SECRET_KEY"
S3_SECRET_KEY_FILE_ENV = "BANDI_S3_SECRET_KEY_FILE"
S3_ALLOW_PUBLIC_ENV = "BANDI_S3_ALLOW_PUBLIC"

_SAFE_NS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SAFE_KEY_SEG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_S3_TIMEOUT_S = 15.0
_S3_STREAM_CHUNK_BYTES = 64 * 1024
_S3_POOL_MAX_PER_KEY = 8
_S3_POOL_IDLE_TTL_S = 45.0
_S3_TRANSIENT_HTTP_CODES: frozenset[int] = frozenset({502, 503, 504})


class _S3KeepAlivePool:
    """有界标准库 http.client Keep-Alive 连接池（消除每请求 TCP/TLS 握手，按 (scheme, host, port, ssl_ctx_id) 隔离）。"""

    def __init__(self, max_per_key: int = _S3_POOL_MAX_PER_KEY, idle_ttl_s: float = _S3_POOL_IDLE_TTL_S) -> None:
        self._max_per_key = max(1, int(max_per_key))
        self._idle_ttl_s = max(5.0, float(idle_ttl_s))
        self._lock = threading.Lock()
        self._idle: dict[tuple[str, str, int, int], list[tuple[float, http.client.HTTPConnection]]] = {}
        self._reused_count: int = 0
        self._created_count: int = 0

    def acquire(
        self,
        scheme: str,
        host: str,
        port: int,
        *,
        ssl_ctx: Any = None,
        timeout_s: float = _S3_TIMEOUT_S,
    ) -> tuple[http.client.HTTPConnection, bool]:
        key = (scheme, host, int(port), id(ssl_ctx) if ssl_ctx is not None else 0)
        now = time.monotonic()
        stale: list[http.client.HTTPConnection] = []
        chosen: http.client.HTTPConnection | None = None
        with self._lock:
            bucket = self._idle.get(key)
            while bucket:
                last_used, conn = bucket.pop()
                if (now - last_used) <= self._idle_ttl_s and conn.sock is not None:
                    chosen = conn
                    self._reused_count += 1
                    break
                stale.append(conn)
            if chosen is None:
                self._created_count += 1
        for dead in stale:
            try:
                dead.close()
            except OSError as exc:
                _ = exc
        if chosen is not None:
            return chosen, True
        if scheme == "https":
            return http.client.HTTPSConnection(host, int(port), timeout=timeout_s, context=ssl_ctx), False
        return http.client.HTTPConnection(host, int(port), timeout=timeout_s), False

    def release(
        self,
        scheme: str,
        host: str,
        port: int,
        conn: http.client.HTTPConnection,
        *,
        ssl_ctx: Any = None,
        reusable: bool = True,
    ) -> None:
        if not reusable or conn.sock is None:
            try:
                conn.close()
            except OSError as exc:
                _ = exc
            return
        key = (scheme, host, int(port), id(ssl_ctx) if ssl_ctx is not None else 0)
        now = time.monotonic()
        evicted: http.client.HTTPConnection | None = None
        with self._lock:
            bucket = self._idle.setdefault(key, [])
            if len(bucket) >= self._max_per_key:
                evicted = bucket.pop(0)[1]
            bucket.append((now, conn))
        if evicted is not None:
            try:
                evicted.close()
            except OSError as exc:
                _ = exc

    def stats(self) -> dict[str, int]:
        with self._lock:
            idle_total = sum(len(v) for v in self._idle.values())
            return {
                "idle_connections": idle_total,
                "created_connections": self._created_count,
                "reused_connections": self._reused_count,
            }

    def close_all(self) -> None:
        with self._lock:
            all_conns = [c for bucket in self._idle.values() for _ts, c in bucket]
            self._idle.clear()
        for conn in all_conns:
            try:
                conn.close()
            except OSError as exc:
                _ = exc


_S3_KEEPALIVE_POOL = _S3KeepAlivePool()


def close_s3_connection_pools() -> None:
    """优雅关闭 S3 Keep-Alive 连接池中所有空闲套接字。"""
    _S3_KEEPALIVE_POOL.close_all()


def s3_pool_stats() -> dict[str, int]:
    """返回 S3 Keep-Alive 连接池统计（创建数/复用数/空闲数）。"""
    return _S3_KEEPALIVE_POOL.stats()


atexit.register(close_s3_connection_pools)


def _sha256_file_stream(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(_S3_STREAM_CHUNK_BYTES)
            if not chunk:
                break
            h.update(chunk)
            total += len(chunk)
    return h.hexdigest(), total


class BlobStoreError(RuntimeError):
    """对象存储读写、校验或配置错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


@dataclass(frozen=True)
class BlobMetadata:
    backend: str
    namespace: str
    blob_key: str
    sha256: str
    size_bytes: int
    locator: str


def _validate_namespace(namespace: str) -> str:
    clean = str(namespace or "").strip()
    if not clean or not _SAFE_NS_RE.match(clean) or ".." in clean:
        raise BlobStoreError("invalid_namespace", f"Blob 命名空间非法：{namespace!r}")
    return clean


def _validate_blob_key(blob_key: str) -> tuple[str, ...]:
    raw = str(blob_key or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or ".." in raw or ":" in raw:
        raise BlobStoreError("invalid_key", f"Blob 键非法：{blob_key!r}")
    parts = tuple(seg for seg in raw.split("/") if seg)
    if not parts or len(parts) > 6:
        raise BlobStoreError("invalid_key", "Blob 键分段数量非法")
    for seg in parts:
        if not _SAFE_KEY_SEG_RE.match(seg):
            raise BlobStoreError("invalid_key", f"Blob 键分段含非法字符：{seg!r}")
    return parts


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@runtime_checkable
class BlobStore(Protocol):
    def put_bytes(self, namespace: str, blob_key: str, data: bytes, *, content_type: str = "application/octet-stream") -> BlobMetadata: ...
    def put_file(self, namespace: str, blob_key: str, src_path: Path, *, content_type: str = "application/octet-stream") -> BlobMetadata: ...
    def get_bytes(self, namespace: str, blob_key: str) -> bytes: ...
    def exists(self, namespace: str, blob_key: str) -> bool: ...
    def delete(self, namespace: str, blob_key: str) -> bool: ...
    def status(self) -> dict[str, Any]: ...


class LocalBlobStore:
    """本地目录 / Shared RWX PVC 大文件对象存储（原子写入 + 路径囚禁）。"""

    def __init__(self, root_dir: Path | str) -> None:
        self.root_dir = Path(root_dir).resolve()

    def _resolve_target(self, namespace: str, blob_key: str) -> tuple[str, str, Path]:
        ns = _validate_namespace(namespace)
        parts = _validate_blob_key(blob_key)
        clean_key = "/".join(parts)
        target = (self.root_dir / ns / Path(*parts)).resolve()
        if not target.is_relative_to(self.root_dir) or target == self.root_dir:
            raise BlobStoreError("unsafe_path", "Blob 目标路径越界")
        return ns, clean_key, target

    def put_bytes(
        self,
        namespace: str,
        blob_key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
    ) -> BlobMetadata:
        _ = content_type
        ns, clean_key, target = self._resolve_target(namespace, blob_key)
        raw = bytes(data)
        digest = _sha256_bytes(raw)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
        try:
            with tmp.open("wb") as fh:
                fh.write(raw)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, target)
            otel_genai_metrics.METRICS.record_storage_op(backend="local_blob", operation="put", status="ok")
        except OSError as exc:
            tmp.unlink(missing_ok=True)
            otel_genai_metrics.METRICS.record_storage_op(backend="local_blob", operation="put", status="error")
            raise BlobStoreError("io_error", f"写入本地 Blob 失败：{exc}") from None
        return BlobMetadata(
            backend="local",
            namespace=ns,
            blob_key=clean_key,
            sha256=digest,
            size_bytes=len(raw),
            locator=f"local://{ns}/{clean_key}",
        )

    def put_file(
        self,
        namespace: str,
        blob_key: str,
        src_path: Path,
        *,
        content_type: str = "application/octet-stream",
    ) -> BlobMetadata:
        p = Path(src_path)
        if not p.is_file():
            raise BlobStoreError("not_found", "源大文件不存在")
        return self.put_bytes(namespace, blob_key, p.read_bytes(), content_type=content_type)

    def get_bytes(self, namespace: str, blob_key: str) -> bytes:
        _, _, target = self._resolve_target(namespace, blob_key)
        if not target.is_file():
            otel_genai_metrics.METRICS.record_storage_op(backend="local_blob", operation="get", status="error")
            raise BlobStoreError("not_found", f"Blob 不存在：{namespace}/{blob_key}")
        try:
            data = target.read_bytes()
            otel_genai_metrics.METRICS.record_storage_op(backend="local_blob", operation="get", status="ok")
            return data
        except OSError as exc:
            otel_genai_metrics.METRICS.record_storage_op(backend="local_blob", operation="get", status="error")
            raise BlobStoreError("io_error", f"读取本地 Blob 失败：{exc}") from None

    def exists(self, namespace: str, blob_key: str) -> bool:
        _, _, target = self._resolve_target(namespace, blob_key)
        return target.is_file()

    def delete(self, namespace: str, blob_key: str) -> bool:
        _, _, target = self._resolve_target(namespace, blob_key)
        if not target.is_file():
            return False
        target.unlink(missing_ok=True)
        otel_genai_metrics.METRICS.record_storage_op(backend="local_blob", operation="delete", status="ok")
        return True

    def status(self) -> dict[str, Any]:
        return {
            "backend": "local",
            "ready": True,
            "multi_replica_mode": "shared_rwx_pvc_or_single_node",
            "s3_configured": False,
        }


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _sigv4_signing_key(secret_key: str, date_stamp: str, region: str, service: str = "s3") -> bytes:
    k_date = _hmac_sha256(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    return _hmac_sha256(k_service, "aws4_request")


def _is_private_or_loopback_host(host: str) -> bool:
    clean = str(host or "").strip().lower().strip("[]")
    if not clean:
        return False
    if clean in ("localhost", "minio", "s3", "bandi-minio") or clean.endswith((".local", ".internal", ".svc", ".cluster.local")):
        return True
    try:
        ip = ipaddress.ip_address(clean)
        return ip.is_loopback or ip.is_private
    except ValueError:
        return False


def _validate_s3_endpoint(endpoint: str, *, allow_public: bool = False) -> urllib.parse.SplitResult:
    raw = str(endpoint or "").strip().rstrip("/")
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise BlobStoreError("invalid_endpoint", "S3 端点必须是合法的 http/https URL")
    if parsed.scheme == "http" and not _is_private_or_loopback_host(parsed.hostname):
        raise BlobStoreError("insecure_endpoint", "公网 S3 端点禁止明文 http://，必须使用 https://")
    if not allow_public and not _is_private_or_loopback_host(parsed.hostname):
        raise BlobStoreError(
            "public_endpoint_blocked",
            "默认禁止公网 S3 端点以防涉密数据外发（私有化请指向内网 MinIO/S3 或显式设置 BANDI_S3_ALLOW_PUBLIC=1）",
        )
    return parsed


def build_sigv4_headers(
    *,
    method: str,
    endpoint: str,
    canonical_uri: str,
    payload_sha256: str,
    access_key: str,
    secret_key: str,
    region: str = "us-east-1",
    content_type: str = "",
    now_utc: datetime | None = None,
) -> dict[str, str]:
    """构造标准 AWS Signature Version 4 请求头（纯标准库，零 boto3 依赖）。"""
    parsed = urllib.parse.urlsplit(endpoint)
    host_hdr = parsed.netloc
    dt = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = dt.strftime("%Y%m%d")

    headers_lower: dict[str, str] = {
        "host": host_hdr,
        "x-amz-content-sha256": payload_sha256,
        "x-amz-date": amz_date,
    }
    if content_type:
        headers_lower["content-type"] = content_type
    sorted_keys = sorted(headers_lower.keys())
    canonical_headers = "".join(f"{k}:{headers_lower[k].strip()}\n" for k in sorted_keys)
    signed_headers = ";".join(sorted_keys)

    canonical_request = "\n".join(
        [
            method.upper(),
            canonical_uri,
            "",
            canonical_headers,
            signed_headers,
            payload_sha256,
        ]
    )
    credential_scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    signing_key = _sigv4_signing_key(secret_key, date_stamp, region, "s3")
    signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    auth_header = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    out = {
        "Host": host_hdr,
        "x-amz-content-sha256": payload_sha256,
        "x-amz-date": amz_date,
        "Authorization": auth_header,
    }
    if content_type:
        out["Content-Type"] = content_type
    return out


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """禁止 S3 请求自动跟随 3xx 重定向，防止 SigV4 授权头外泄或重定向 SSRF。"""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        raise BlobStoreError("s3_redirect_blocked", f"安全拦截：S3 端点返回非法重定向 HTTP {code}")


class S3CompatBlobStore:
    """零依赖 S3 / MinIO Path-Style AWS SigV4 对象存储适配器。"""

    def __init__(
        self,
        *,
        endpoint: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        region: str = "us-east-1",
        prefix: str = "bandi",
        allow_public_endpoint: bool = False,
        opener: Callable[..., Any] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        parsed = _validate_s3_endpoint(endpoint, allow_public=allow_public_endpoint)
        clean_bucket = str(bucket or "").strip()
        if not clean_bucket or not _SAFE_NS_RE.match(clean_bucket):
            raise BlobStoreError("invalid_bucket", "S3 bucket 名称非法")
        if not str(access_key or "").strip() or not str(secret_key or "").strip():
            raise BlobStoreError("missing_credentials", "S3 模式缺少 access_key 或 secret_key")
        self._endpoint = f"{parsed.scheme}://{parsed.netloc}"
        self._scheme = parsed.scheme
        self._host = str(parsed.hostname or "")
        self._port = int(parsed.port or (443 if parsed.scheme == "https" else 80))
        self._bucket = clean_bucket
        self._region = str(region or "us-east-1").strip() or "us-east-1"
        self._prefix = str(prefix or "bandi").strip().strip("/")
        self._access_key = str(access_key).strip()
        self._secret_key = str(secret_key).strip()
        self._opener = opener
        self._env = env

    def _object_uri(self, namespace: str, blob_key: str) -> tuple[str, str, str]:
        ns = _validate_namespace(namespace)
        parts = _validate_blob_key(blob_key)
        clean_key = "/".join(parts)
        rel_parts = [p for p in (self._prefix, ns, *parts) if p]
        quoted = "/".join(urllib.parse.quote(seg, safe="-_.~") for seg in rel_parts)
        canonical_uri = f"/{urllib.parse.quote(self._bucket, safe='-_.~')}/{quoted}"
        return ns, clean_key, canonical_uri

    def _should_use_keepalive_pool(self, url: str) -> bool:
        if self._opener is not None:
            return False
        environ = os.environ if self._env is None else self._env
        env_allow_proxy = str(
            environ.get(security_primitives.ALLOW_HTTP_PROXY_ENV, "") or ""
        ).strip().lower() in ("1", "true", "yes", "on")
        if security_primitives.is_loopback_or_private_url(url) and not env_allow_proxy:
            return True
        has_proxy = any(
            str(environ.get(k, "") or "").strip()
            for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
        )
        return not has_proxy

    def _request_keepalive(
        self,
        method: str,
        canonical_uri: str,
        *,
        headers: dict[str, str],
        data: bytes | None = None,
        file_path: Path | None = None,
        file_size: int = 0,
    ) -> tuple[int, bytes]:
        upper_m = method.upper()
        environ = os.environ if self._env is None else self._env
        ssl_ctx = security_primitives.resolve_ssl_context(env=environ) if self._scheme == "https" else None
        req_headers = dict(headers)
        req_headers["Connection"] = "keep-alive"
        if file_path is not None:
            req_headers["Content-Length"] = str(int(file_size))
        elif data is not None:
            req_headers["Content-Length"] = str(len(data))

        can_retry_transport = upper_m in ("GET", "HEAD", "PUT")
        max_attempts = 3 if can_retry_transport else 1

        for attempt in range(max_attempts):
            conn, was_reused = _S3_KEEPALIVE_POOL.acquire(
                self._scheme,
                self._host,
                self._port,
                ssl_ctx=ssl_ctx,
                timeout_s=_S3_TIMEOUT_S,
            )
            reusable = False
            try:
                if file_path is not None:
                    conn.putrequest(upper_m, canonical_uri, skip_host=True, skip_accept_encoding=True)
                    for hk, hv in req_headers.items():
                        conn.putheader(hk, hv)
                    conn.endheaders()
                    with file_path.open("rb") as fh:
                        while True:
                            chunk = fh.read(_S3_STREAM_CHUNK_BYTES)
                            if not chunk:
                                break
                            conn.send(chunk)
                else:
                    conn.request(upper_m, canonical_uri, body=data, headers=req_headers)
                resp = conn.getresponse()
                status = int(resp.status)
                body = resp.read() if upper_m != "HEAD" else b""
                if upper_m == "HEAD":
                    resp.read()
                conn_hdr = str(resp.getheader("Connection") or "").lower()
                reusable = (not resp.will_close) and ("close" not in conn_hdr)
                if 300 <= status < 400:
                    raise BlobStoreError("s3_redirect_blocked", f"安全拦截：S3 端点返回非法重定向 HTTP {status}")
                if status == 404:
                    return 404, b""
                if status in _S3_TRANSIENT_HTTP_CODES and can_retry_transport and attempt + 1 < max_attempts:
                    reusable = False
                    time.sleep(0.05 * (attempt + 1))
                    continue
                if status >= 400:
                    raise BlobStoreError("s3_http_error", f"S3 对象存储返回 HTTP {status}")
                return status, body
            except BlobStoreError:
                raise
            except (http.client.HTTPException, TimeoutError, OSError) as exc:
                reusable = False
                if attempt + 1 < max_attempts and (was_reused or can_retry_transport):
                    if not was_reused:
                        time.sleep(0.05 * (attempt + 1))
                    continue
                raise BlobStoreError("s3_network_error", f"连接 S3 对象存储失败：{type(exc).__name__}") from None
            finally:
                _S3_KEEPALIVE_POOL.release(
                    self._scheme,
                    self._host,
                    self._port,
                    conn,
                    ssl_ctx=ssl_ctx,
                    reusable=reusable,
                )
        raise BlobStoreError("s3_network_error", "连接 S3 对象存储重试耗尽")

    def _request(
        self,
        method: str,
        canonical_uri: str,
        *,
        data: bytes | None = None,
        content_type: str = "",
        payload_sha256: str = "",
        file_path: Path | None = None,
        file_size: int = 0,
    ) -> tuple[int, bytes]:
        if payload_sha256:
            payload_hash = payload_sha256
        else:
            payload = b"" if data is None else bytes(data)
            payload_hash = _sha256_bytes(payload)
        headers = build_sigv4_headers(
            method=method,
            endpoint=self._endpoint,
            canonical_uri=canonical_uri,
            payload_sha256=payload_hash,
            access_key=self._access_key,
            secret_key=self._secret_key,
            region=self._region,
            content_type=content_type,
        )
        url = f"{self._endpoint}{canonical_uri}"
        if self._should_use_keepalive_pool(url):
            return self._request_keepalive(
                method,
                canonical_uri,
                headers=headers,
                data=data,
                file_path=file_path,
                file_size=file_size,
            )
        req_data = file_path.read_bytes() if (file_path is not None and data is None) else data
        req = urllib.request.Request(url, data=req_data, method=method.upper(), headers=headers)
        if self._opener is not None:
            open_fn = self._opener
        else:
            environ = os.environ if self._env is None else self._env
            ssl_ctx = security_primitives.resolve_ssl_context(env=environ)
            env_allow_proxy = str(
                environ.get(security_primitives.ALLOW_HTTP_PROXY_ENV, "") or ""
            ).strip().lower() in ("1", "true", "yes", "on")
            handlers: list[Any] = [_NoRedirectHandler()]
            if security_primitives.is_loopback_or_private_url(url) and not env_allow_proxy:
                handlers.append(urllib.request.ProxyHandler({}))
            if ssl_ctx is not None:
                handlers.append(urllib.request.HTTPSHandler(context=ssl_ctx))
            opener = urllib.request.build_opener(*handlers)
            open_fn = opener.open
        try:
            with open_fn(req, timeout=_S3_TIMEOUT_S) as resp:
                status = int(getattr(resp, "status", 200))
                body = resp.read() if method.upper() != "HEAD" else b""
                return status, body
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return 404, b""
            raise BlobStoreError("s3_http_error", f"S3 对象存储返回 HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise BlobStoreError("s3_network_error", f"连接 S3 对象存储失败：{type(exc).__name__}") from None

    def put_bytes(
        self,
        namespace: str,
        blob_key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
    ) -> BlobMetadata:
        ns, clean_key, uri = self._object_uri(namespace, blob_key)
        raw = bytes(data)
        digest = _sha256_bytes(raw)
        try:
            status, _ = self._request("PUT", uri, data=raw, content_type=content_type, payload_sha256=digest)
            if status not in (200, 201, 204):
                raise BlobStoreError("s3_put_failed", f"S3 PUT 返回异常状态 {status}")
            otel_genai_metrics.METRICS.record_storage_op(backend="s3_blob", operation="put", status="ok")
        except BlobStoreError:
            otel_genai_metrics.METRICS.record_storage_op(backend="s3_blob", operation="put", status="error")
            raise
        return BlobMetadata(
            backend="s3",
            namespace=ns,
            blob_key=clean_key,
            sha256=digest,
            size_bytes=len(raw),
            locator=f"s3://{self._bucket}/{self._prefix}/{ns}/{clean_key}",
        )

    def put_file(
        self,
        namespace: str,
        blob_key: str,
        src_path: Path,
        *,
        content_type: str = "application/octet-stream",
    ) -> BlobMetadata:
        p = Path(src_path)
        if not p.is_file():
            raise BlobStoreError("not_found", "源大文件不存在")
        ns, clean_key, uri = self._object_uri(namespace, blob_key)
        digest, size_bytes = _sha256_file_stream(p)
        try:
            status, _ = self._request(
                "PUT",
                uri,
                content_type=content_type,
                payload_sha256=digest,
                file_path=p,
                file_size=size_bytes,
            )
            if status not in (200, 201, 204):
                raise BlobStoreError("s3_put_failed", f"S3 PUT 返回异常状态 {status}")
            otel_genai_metrics.METRICS.record_storage_op(backend="s3_blob", operation="put", status="ok")
        except BlobStoreError:
            otel_genai_metrics.METRICS.record_storage_op(backend="s3_blob", operation="put", status="error")
            raise
        return BlobMetadata(
            backend="s3",
            namespace=ns,
            blob_key=clean_key,
            sha256=digest,
            size_bytes=size_bytes,
            locator=f"s3://{self._bucket}/{self._prefix}/{ns}/{clean_key}",
        )

    def get_bytes(self, namespace: str, blob_key: str) -> bytes:
        _, _, uri = self._object_uri(namespace, blob_key)
        status, body = self._request("GET", uri)
        if status == 404:
            otel_genai_metrics.METRICS.record_storage_op(backend="s3_blob", operation="get", status="error")
            raise BlobStoreError("not_found", f"S3 Blob 不存在：{namespace}/{blob_key}")
        otel_genai_metrics.METRICS.record_storage_op(backend="s3_blob", operation="get", status="ok")
        return body

    def exists(self, namespace: str, blob_key: str) -> bool:
        _, _, uri = self._object_uri(namespace, blob_key)
        status, _ = self._request("HEAD", uri)
        return status == 200

    def delete(self, namespace: str, blob_key: str) -> bool:
        _, _, uri = self._object_uri(namespace, blob_key)
        status, _ = self._request("DELETE", uri)
        ok = status in (200, 202, 204)
        otel_genai_metrics.METRICS.record_storage_op(
            backend="s3_blob", operation="delete", status="ok" if ok else "error"
        )
        return ok

    def status(self) -> dict[str, Any]:
        return {
            "backend": "s3",
            "ready": True,
            "multi_replica_mode": "object_storage_sigv4",
            "s3_configured": True,
            "endpoint_host": self._host,
            "bucket": self._bucket,
            "region": self._region,
        }


def resolve_blob_store(
    data_dir: Path | str,
    *,
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> BlobStore:
    """按环境变量解析 BlobStore（默认本地 `<data_dir>/fde/blobs`，可选 S3/MinIO SigV4）。"""
    environ = os.environ if env is None else env
    backend = str(environ.get(BLOB_BACKEND_ENV, "local") or "local").strip().lower()
    if backend == "local":
        return LocalBlobStore(Path(data_dir) / "fde" / "blobs")
    if backend == "s3":
        endpoint = str(environ.get(S3_ENDPOINT_ENV, "") or "").strip()
        bucket = str(environ.get(S3_BUCKET_ENV, "") or "").strip()
        region = str(environ.get(S3_REGION_ENV, "us-east-1") or "us-east-1").strip()
        prefix = str(environ.get(S3_PREFIX_ENV, "bandi") or "bandi").strip()
        access_key = str(environ.get(S3_ACCESS_KEY_ENV, "") or "").strip()
        secret_key = str(environ.get(S3_SECRET_KEY_ENV, "") or "").strip()
        if not secret_key:
            secret_file = str(environ.get(S3_SECRET_KEY_FILE_ENV, "") or "").strip()
            if secret_file:
                try:
                    secret_key = secret_provider.load_secret_from_file(secret_file)
                except secret_provider.SecretProviderError as exc:
                    raise BlobStoreError("missing_credentials", f"加载 S3 密钥文件失败（{exc.code}）") from None
        allow_pub = str(environ.get(S3_ALLOW_PUBLIC_ENV, "") or "").strip().lower() in ("1", "true", "yes")
        return S3CompatBlobStore(
            endpoint=endpoint,
            bucket=bucket,
            access_key=access_key,
            secret_key=secret_key,
            region=region,
            prefix=prefix,
            allow_public_endpoint=allow_pub,
            opener=opener,
            env=environ,
        )
    raise BlobStoreError("invalid_backend", f"不支持的 {BLOB_BACKEND_ENV}={backend!r}（仅支持 local 或 s3）")


def blob_store_status(
    data_dir: Path | str,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """返回脱敏对象存储态势（绝不回显凭据）。"""
    environ = os.environ if env is None else env
    backend = str(environ.get(BLOB_BACKEND_ENV, "local") or "local").strip().lower()
    if backend != "s3":
        return LocalBlobStore(Path(data_dir) / "fde" / "blobs").status()
    endpoint = str(environ.get(S3_ENDPOINT_ENV, "") or "").strip()
    bucket = str(environ.get(S3_BUCKET_ENV, "") or "").strip()
    parsed = urllib.parse.urlsplit(endpoint) if endpoint else None
    return {
        "backend": "s3",
        "ready": bool(endpoint and bucket),
        "multi_replica_mode": "object_storage_sigv4",
        "s3_configured": bool(endpoint and bucket),
        "endpoint_host": str(parsed.hostname or "") if parsed else "",
        "bucket": bucket,
        "region": str(environ.get(S3_REGION_ENV, "us-east-1") or "us-east-1").strip(),
    }


__all__ = [
    "BLOB_BACKEND_ENV",
    "BlobMetadata",
    "BlobStore",
    "BlobStoreError",
    "LocalBlobStore",
    "S3CompatBlobStore",
    "S3_ACCESS_KEY_ENV",
    "S3_ALLOW_PUBLIC_ENV",
    "S3_BUCKET_ENV",
    "S3_ENDPOINT_ENV",
    "S3_PREFIX_ENV",
    "S3_REGION_ENV",
    "S3_SECRET_KEY_ENV",
    "S3_SECRET_KEY_FILE_ENV",
    "blob_store_status",
    "build_sigv4_headers",
    "close_s3_connection_pools",
    "resolve_blob_store",
    "s3_pool_stats",
]
