# 班底验收端 · Windows 双击桌面客户端（`portal-desktop/` · Tauri 2）

面向「零开发、零运维、习惯桌面软件」外部客户老板的独立验收客户端：
- 直接复用仓库 `../fde-portal/dist` 构建产物，物理不含任何内部工作台（`/fde/`）代码、API 密钥或后台管理路由；
- **模式一（离线验收包 · 零服务器）**：打开顾问发来的 `.bandi-review.zip` → 自动校验全文件 SHA-256 防篡改清单 → 断网高清看成品图并逐条确认 → 保存防篡改签收回执 `.bandi-receipt.json` 发回顾问入账；
- **模式二（在线直连）**：输入顾问提供的在线验收网址（或读取同目录 `portal-target.json`），客户端仅记住服务端地址、不落盘明文密码。

## 本地构建

```powershell
pwsh -NoProfile -File scripts/build_portal_desktop.ps1
```
