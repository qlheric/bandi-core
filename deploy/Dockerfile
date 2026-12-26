# Bandi FDE Self-Hosted Multi-Stage Image (D-045)
# - 前端产物在 builder 阶段构建，运行镜像不含 Node/源码构建工具链
# - 非 root 用户运行，不内置任何密钥/token/SMTP 凭据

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

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    BANDI_DATA_DIR=/var/lib/bandi \
    BANDI_ALLOW_CONTAINER_BIND=1
WORKDIR /app

RUN groupadd --system bandi \
 && useradd --system --gid bandi --home-dir /app --shell /usr/sbin/nologin bandi \
 && mkdir -p /var/lib/bandi \
 && chown -R bandi:bandi /var/lib/bandi

COPY pyproject.toml ./
COPY v2 ./v2
RUN pip install --no-cache-dir --no-build-isolation --disable-pip-version-check \
    "jsonschema>=4.20" "tzdata>=2024.1" "fastapi>=0.115" "uvicorn>=0.32" "python-multipart>=0.0.18" "cryptography>=44.0"
COPY scripts ./scripts
COPY docs ./docs
COPY vendor ./vendor
COPY openspec/contracts ./openspec/contracts
COPY openspec/specs ./openspec/specs
COPY --from=ui-builder /build/fde-ui/dist ./fde-ui/dist
COPY --from=ui-builder /build/fde-portal/dist ./fde-portal/dist

RUN chown -R bandi:bandi /app
USER bandi

EXPOSE 18086 18087
ENTRYPOINT ["python", "scripts/fde_server.py"]
CMD ["--host", "0.0.0.0", "--port", "18086", "--data-dir", "/var/lib/bandi", "--no-open"]
