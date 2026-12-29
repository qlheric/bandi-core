# Bandi FDE Self-Hosted Multi-Stage Image (D-045 · v4.3.0 · linux/amd64 + linux/arm64 Apple Silicon)
# - 前端产物在 ui-builder 阶段构建；零外部 crate 的原生 Rust bandi-edge 在 rust-builder 阶段离线编译；
# - Python 依赖严格锁定自 pyproject.toml + uv.lock（零浮动 pip 版本漂移）；
# - 运行镜像不含 Node / Rust 工具链，非 root 用户运行，不内置任何密钥/token/SMTP 凭据。

FROM node:22-alpine AS ui-builder
WORKDIR /build
COPY fde-ui/package*.json ./fde-ui/
COPY fde-portal/package*.json ./fde-portal/
RUN cd fde-ui && npm ci --no-audit --no-fund \
 && cd ../fde-portal && npm ci --no-audit --no-fund
COPY fde-ui ./fde-ui
COPY fde-portal ./fde-portal
RUN cd fde-ui && npm run build \
 && cd ../fde-portal && npm run build

FROM rust:1.85-slim AS rust-builder
WORKDIR /build
COPY rust/bandi-edge ./rust/bandi-edge
RUN cd rust/bandi-edge \
 && cargo test --offline \
 && cargo build --release --offline \
 && ./target/release/bandi-edge version

FROM ghcr.io/astral-sh/uv:0.7.12 AS uv-bin

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    BANDI_DATA_DIR=/var/lib/bandi \
    BANDI_ALLOW_CONTAINER_BIND=1 \
    BANDI_ALLOW_CONTAINER_HOST_BRIDGE=1 \
    BANDI_EDGE_BIN=/app/bin/bandi-edge \
    VIRTUAL_ENV=/app/.venv \
    PATH="/app/.venv/bin:/usr/local/bin:/usr/bin:/bin"
WORKDIR /app

COPY --from=uv-bin /uv /usr/local/bin/uv

RUN groupadd --system bandi \
 && useradd --system --gid bandi --home-dir /app --shell /usr/sbin/nologin bandi \
 && mkdir -p /var/lib/bandi /app/bin \
 && chown -R bandi:bandi /var/lib/bandi /app/bin

COPY pyproject.toml uv.lock ./
COPY v2 ./v2
RUN uv sync --locked --no-dev --extra postgres --no-editable \
 && rm -rf /root/.cache/uv
COPY scripts ./scripts
COPY docs ./docs
COPY vendor ./vendor
COPY openspec/contracts ./openspec/contracts
COPY openspec/specs ./openspec/specs
COPY --from=ui-builder /build/fde-ui/dist ./fde-ui/dist
COPY --from=ui-builder /build/fde-portal/dist ./fde-portal/dist
COPY --from=rust-builder /build/rust/bandi-edge/target/release/bandi-edge /app/bin/bandi-edge

RUN chmod 0755 /app/bin/bandi-edge \
 && chown -R bandi:bandi /app
USER bandi

EXPOSE 18086 18087
ENTRYPOINT ["python", "scripts/fde_server.py"]
CMD ["--host", "0.0.0.0", "--port", "18086", "--data-dir", "/var/lib/bandi", "--no-open"]
