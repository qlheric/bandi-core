# fde-portal — Bandi Client Portal 前端

独立的客户门户前端（React 19 + TypeScript + Vite 7），构建产物由 Bandi 控制台的 `/portal/` 静态入口提供
（`v2/portal/http_api.py::serve_static`，读取 `fde-portal/dist`）。只调用客户命名空间 `/api/portal/*`，
从不使用内部 `X-Console-Token`。

## 四页

| hash | 页面 | 内容 |
|---|---|---|
| `#overview` | Overview | 阶段条、当前下一步、AC 覆盖 / 有效证据数、Go-Live 双签（business → risk）状态、待办提示 |
| `#requirements` | Requirements | ARD 问题 / 范围 / 非目标 / 假设；AC 列表与批准状态（Approver 可批准 / 驳回，Reviewer 只读） |
| `#evidence` | Evidence | 只显示 API 返回的客户可见证据：kind / ref / ac_ids / sha 前 12 位；显式 invalidated 灰显 |
| `#requests` | Requests & Approvals | CR 列表与决定、CR 提交表单、文件上传与上传记录、Go-Live 区（OTP 未配置时按钮禁用） |

## 认证流程

1. FDE 发送邀请链接 `/portal/?token=<raw>`。
2. 页面加载即用 `history.replaceState` 把 `token` 从地址栏移除，再 `POST /api/portal/auth/redeem {token}`。
3. 成功后会话 Cookie（HttpOnly, Path=/api/portal）由浏览器保存；响应里的 `csrf_token` 存 `sessionStorage['portal_csrf']`。
4. 无 token 时 `GET /api/portal/session`；401 显示“邀请链接无效/已过期，请联系 FDE 重发”。
5. 写请求统一带 `X-Portal-CSRF` 头、`credentials: 'same-origin'`。

安全约定：raw token / OTP 不写 localStorage、不写 console；无 CDN、无外链字体。

## 构建与运行

```powershell
# 1) 安装依赖并构建（产物：fde-portal/dist/index.html + assets/）
cd G:\Agentwork_v2\fde-portal
npm install --no-audit --no-fund
npm run build

# 2) 启动 Bandi 控制台后访问：http://127.0.0.1:18086/portal/?token=<FDE 发送的邀请令牌>
```

开发模式（热更新，`/api` 代理到控制台；目标可用 `VITE_API_TARGET` 覆盖）：

```powershell
cd G:\Agentwork_v2\fde-portal
$env:VITE_API_TARGET = 'http://127.0.0.1:18086'   # 可选
npm run dev    # http://127.0.0.1:5175/portal/
```

注意：开发态 Cookie 的 Path=/api/portal 经代理同源转发，行为与生产一致。

## 已知限制

- 后端暂不暴露“OTP / SMTP 是否就绪”，前端一律按未配置处理：Go-Live 批准按钮禁用并提示“OTP 通道未配置”，不发请求。
- 不做评论（comments）、通知、法律电子签。
- `node_modules/`、`dist/` 不入库（见本目录 `.gitignore`）。
