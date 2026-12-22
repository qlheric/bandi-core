# Bandi FDE 私有化部署与数据生命周期运维手册（D-045 / D-047）

> 适用版本：`v0.2.0+`
> 安全红线：**客户反代只能指向 `18087`（`bandi-portal --portal-only`）；绝不把 `18086`（`bandi-console`）暴露至公网。**

## 1. 架构与隔离边界

- **`bandi-console`（18086）**：内部 FDE 工作台与管理 API，固定绑定宿主机 `127.0.0.1`，开启 `--require-read-auth`，全部读写走 `X-Console-Token`。
- **`bandi-portal`（18087）**：独立 `--portal-only` 容器进程，仅放行 `/portal/*` 与 `/api/portal/*`，其余所有路径（即使带内部 token）一律 404。
- **双容器共享卷**：通过 `bandi_data` 持久化 `/var/lib/bandi`，跨进程写冲突由 `v2/fde/fs_lock.py` 跨进程文件锁 + UUID 原子写保护。
- **最小权限容器**：`read_only: true`、`cap_drop: [ALL]`、`no-new-privileges:true`、非 root `bandi` 用户运行、镜像零内置密钥。

## 2. 快速启动

```bash
cp deploy/.env.example deploy/.env
# 编辑 deploy/.env 填入高强度 BANDI_CONSOLE_TOKEN 与受控 SMTP/扫描器配置
docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d --build
```

### 离线气隙（Air-Gapped）交付

1. 在有网构建机执行 `docker compose -f deploy/docker-compose.yml build` 后导出镜像：`docker save bandi-fde:v0.2 -o bandi-fde-v0.2.tar`。
2. 校验镜像包 SHA-256，拷入客户离线环境后执行 `docker load -i bandi-fde-v0.2.tar`。
3. 在客户离线环境将 `PORTAL_FEISHU_WEBHOOK_URL` 留空（零公网外发），仅使用内网 SMTP 或离线人工审批流程。

## 3. 备份、交接包与回滚

- **单项目离线交接包**：
  ```bash
  python scripts/fde.py --data-dir /var/lib/bandi handover-export <eid> --out /backup/<eid>-handover.zip
  python scripts/fde.py handover-verify /backup/<eid>-handover.zip
  ```
- **全量卷备份与回滚**：先停止写入或利用文件优先目录快照备份 `bandi_data` 卷，恢复后执行 `scripts/fde.py manifest-show <eid>` 与 `handover-verify` 校验完整性。

## 4. 数据生命周期与 Legal Hold（D-047）

- **开启/解除法务保全（Legal Hold）**：
  ```bash
  python scripts/fde.py --data-dir /var/lib/bandi legal-hold <eid> --enable --reason "合规审计保全" --actor legal@acme
  python scripts/fde.py --data-dir /var/lib/bandi legal-hold <eid> --disable --reason "保全到期解除" --actor legal@acme
  ```
- **受控彻底删除**：必须显式传入 `--confirm <eid>` 且未处于 Legal Hold（否则 fail-closed 拒绝），删除后在 `/var/lib/bandi/fde/deletion-ledger.jsonl` 留存脱敏删除存证：
  ```bash
  python scripts/fde.py --data-dir /var/lib/bandi purge <eid> --confirm <eid> --reason "合同终止按约销毁" --actor fde@local
  ```

## 5. 企业 SSO / 受控密钥托管 / 气隙包与灾备演练（v0.5）

- **OIDC / SSO（默认 `BANDI_SSO_MODE=disabled` fail-closed）**：
  - 启用 `oidc_hs256` 模式后，内部 Console 支持 `Authorization: Bearer <jwt>`，强验 HS256 签名、`iss`/`aud`/`exp`/`nbf` 与角色/项目范围白名单；
  - 启用 `trusted_proxy` 模式时，反代须透传 `X-Bandi-Proxy-Secret` 共享密钥头防伪造。
- **受控秘密挂载 / Vault KV2**：支持 `BANDI_CONSOLE_TOKEN_FILE=/run/secrets/bandi_console_token` 及 `v2.fde.secret_provider.load_secret_from_vault_kv2`（异常绝不回显明文或 `VAULT_TOKEN`）。
- **离线气隙包构建与验真**：
  ```bash
  python scripts/fde.py airgap-build --out /tmp/bandi-airgap-v0.5.zip --version 0.5.0
  python scripts/fde.py airgap-verify /tmp/bandi-airgap-v0.5.zip
  ```
- **全量数据备份与独立沙箱恢复演练（D-047，禁止覆盖生产目录）**：
  ```bash
  python scripts/fde.py --data-dir /var/lib/bandi backup-create --out /backup/bandi-data.zip
  python scripts/fde.py backup-drill /backup/bandi-data.zip --sandbox /tmp/restore-drill-sandbox
  ```
