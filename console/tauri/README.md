# 班底控制台 · Tauri 只读壳

> 目的：把本地控制台（`python scripts\console.py`，http://127.0.0.1:18086）装进一个**独立窗口**，
> 不用开浏览器标签。**壳里没有任何业务逻辑**：不读账本、不连飞书、不持有凭据。

## 它做什么

- 打开一个 1280×840 窗口，加载 `http://127.0.0.1:18086`；
- 控制台服务没起时，显示一页「先起服务」的提示并自动重试。

## 前置

1. 控制台服务：在班底工作区执行 `python scripts\console.py`（或 `.venv\Scripts\python.exe scripts\console.py`）。
2. 构建壳：Rust（`cargo` 在 PATH）+ Node（npm）。

## 构建 / 运行

```powershell
cd G:\Agentwork_v2\console\tauri
npm install
$env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"
npm run build                     # 产出 src-tauri\target\release\bandi-console.exe（不打包安装器）
.\src-tauri\target\release\bandi-console.exe
```

## 卸载

删掉 `G:\Agentwork_v2\console\tauri` 目录即可（没有安装器、没有注册表项、没有服务）。

## 说明

- `bundle.active=false`：只出 exe，不打 MSI/NSIS（打包需额外下载 WiX/NSIS）。
- 图标是占位图（深底+蓝色斜纹），要换直接替换 `src-tauri/icons/icon.ico` 后重构建。
- 这是「偶尔打开看全局」的窗口；日常派活仍在飞书里说人话。
