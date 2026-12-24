# 班底 Bandi FDE 交付 OS · 5 分钟零外部数据现场演示剧本（v1.4.0）

> **适用场景**：面向政企技术负责人、安全/合规架构师、交付总监或开源社区的 5 分钟快速实机演示。
> **铁律**：全程在独立空沙箱运行，**零外部客户数据、零云端付费调用、不触碰生产库**，始终保持 `zero_external_customer_data=true`、`l3_acceptance=false`、`dba_reviewed=false`、`l3_real_acceptance_count=0`。

---

## 0. 演示前检查（15 秒）

确认本机已就绪 `uv` 与仓库代码（如需展示双前端界面，确保已执行过 `npm run build`）：

```powershell
# 核验当前代码底座零漂移、零凭据泄露、策略全绿
uv run python scripts/verify.py --level policy
uv run python scripts/check_contract_drift.py
uv run python scripts/touchstone.py
```

**预期结果**：`verify` 5/5 通过、`check_contract_drift` 48/48 一致、`touchstone` 0 命中。

---

## 1. 第 1 分钟：一键生成隔离沙箱与 15 步全链路自举

执行单条命令，让 `bandi-core` 在独立空沙箱中对自己走通完整的 FDE 15 步交付闭环：

```powershell
$demoDir = Join-Path $env:TEMP ("bandi-demo-" + (Get-Date -Format "yyyyMMdd-HHmmss"))
uv run python scripts/fde.py demo-prepare --sandbox $demoDir --summary-out (Join-Path $demoDir "demo-summary.json") --json
```

**向观众指出 4 个关键事实**：
1. 返回 JSON 显示 `"steps_passed": 15, "steps_total": 15, "passed": true`；
2. 强制标明 `"zero_external_customer_data": true`、`"l3_acceptance": false`、`"dba_reviewed": false`；
3. 若故意再次对同一非空目录执行，系统会立即以 `sandbox_not_empty` fail-closed 拒绝覆盖（保护现场）；
4. 沙箱内同时落盘了通过 SHA-256 独立验真的**单文件离线 HTML 交付报告**与**离线 ZIP 交接包**。

---

## 2. 第 2 分钟：展示客户可直接双击审阅的离线交付报告与防篡改验真

在浏览器打开刚生成的离线报告并运行命令行离线验真：

```powershell
$reportPath = Join-Path $demoDir "artifacts\handover-report-bandi-core-internal-dogfood.html"
Start-Process $reportPath
uv run python scripts/fde.py handover-report-verify $reportPath --json
```

**向观众指出**：
- 该 HTML 文件**零外部链接、零内联 `<script>`、全量 HTML 转义**，断网环境双击即看；
- 内部证据、员工邮箱与宿主机路径已自动剥离，仅展示 `visibility="client"` 证据与三段门禁；
- 头部 `<meta name="bandi-report-sha256">` 锁定正文指纹，改任意一个字符再跑 `handover-report-verify` 即刻报 `integrity_error`。

---

## 3. 第 3 分钟：展示双面物理隔离（Console 18086 vs Portal-only 18087）

分别在两个终端拉起只绑本机回环的内部 Console 与客户 Portal-only 实例（指向刚建好的沙箱数据目录）：

```powershell
$dataDir = Join-Path $demoDir "data"

# 终端 A：内部 FDE 工作台（仅回环 127.0.0.1:18086）
uv run python scripts/console.py --data-dir $dataDir --no-open

# 终端 B：客户验收门户（仅回环 127.0.0.1:18087，严格 --portal-only）
uv run python scripts/console.py --data-dir $dataDir --portal-only --port 18087 --no-open
```

**现场证明隔离边界**（终端 C）：
- `GET http://127.0.0.1:18086/healthz` → `200 OK`（脱敏存活探针）；
- `GET http://127.0.0.1:18087/portal/healthz` → `200 OK`；
- `GET http://127.0.0.1:18087/api/fde/engagements` 与 `/metrics` → **`404 Not Found`**（物理进程级隔离，非前端隐藏按钮）。

---

## 4. 第 4 分钟：展示私有化上线预检与供应链/K8s 安全基线

```powershell
# 1) 沙箱项目级交付预检
uv run python scripts/fde.py --data-dir $dataDir preflight --engagement bandi-core-internal-dogfood --json

# 2) 严格私有化模式反例（演示缺少外部令牌文件/OIDC 时 fail-closed 返回退出码 2）
uv run python scripts/fde.py --data-dir $dataDir preflight --strict-privatization --json

# 3) 离线供应链与 K8s/Helm PSS Restricted 基线核查
uv run python scripts/check_supply_chain.py
```

**向观众指出**：`--strict-privatization` 绝不“假绿放行”——缺独立 Secret File/Vault 或未配置企业 OIDC 时立即返回退出码 `2` 并给出精确修复指引。

---

## 5. 第 5 分钟：打开离线产品展示页与可探索架构图 + 清理沙箱

打开仓库内零外链静态页面供架构师/管理层进一步交互探索（含策略模拟器与 15 步明细）：
- 产品交互展示页：`docs/showcase/index.html`
- 全屏可探索 SVG 架构图：`docs/showcase/architecture.html`

演示结束后删除临时沙箱目录即可完全复原，零残留：

```powershell
# 停止终端 A/B 后清理临时沙箱
Remove-Item -LiteralPath $demoDir -Recurse -Force
```

---

## 6. 客户高频安全质疑标准应答（QA 速查）

| 常见质疑 | 实证答复与落点 |
|---|---|
| “你们会不会偷偷把客户 L3 数据发给云端大模型？” | 不会。新建项目默认 `L3`；`L2/L3` 仅放行 `worker:local-*`；开启 `BANDI_STRICT_CLOUD_DATA_LEVEL=1` 后连未定级任务都硬拒云派发；K8s 清单内置 Default-Deny `NetworkPolicy` 物理断公网（`v2/console/policy.py`、`deploy/k8s/networkpolicy.yaml`）。 |
| “AI 自己写完代码自己审批，怎么防止自审假绿？” | `independent_reviewer` 岗位强制 `readonly_only=true` 且硬查产出方模型家族回避（同家族直接拦截）；模板升格与客户 Go-Live 均强制双人职责分离（SoD）。 |
| “SQL 优化建议会不会直接改动我们的生产数据库？” | 绝不。所有索引建议与反事实 `EXPLAIN` 仅限只读分析与隔离沙箱，硬拦截 5432/55432 端口，严禁系统自动执行 DDL/DML，且所有报告显式声明 `l3_acceptance=false, dba_reviewed=false`。 |
| “客户验收门户和内部台共用后端，会不会越权看到内部任务？” | 生产部署采用双独立非 root 容器，Portal 运行于 `--portal-only`，只读显式发布的不可变快照（`published.json`），内部接口在路由层全部返回 `404`。 |
| “上传病毒扫描每次冷启动十几秒怎么办？” | `v1.3.0` 已落地 `clamdscan --fdpass` 与纯标准库 TCP `clamd` `zINSTREAM` 直连（回环默认、私网显式授权、硬拒公网与 `169.254` 元数据 IP），消除病毒库冷启动且保持未配置 fail-closed。 |
| “为什么说现在 `l3_acceptance=false`？” | 因为系统坚守诚实交付底线——未在客户真实脱敏回放并获客户 DBA 独立签认前，绝不伪造 L3 通过。 |
