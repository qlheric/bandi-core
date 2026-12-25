# 班底桌面快捷方式

本仓库提供三枚桌面快捷方式（均共用 `assets/bandi.ico`：深靛蓝底、暖白「班」、青绿色 agent 轨道）：

| 快捷方式 | 启动器 | 端口 / 路径 | 用途 |
| --- | --- | --- | --- |
| `%USERPROFILE%\Desktop\班底FDE工作台.lnk` | `scripts/bandi_fde_open.vbs` | `http://127.0.0.1:18086/fde/` | 内部 FDE 交付工作台（探测 `/healthz`，未运行则无窗拉起零旧依赖的 `scripts/fde_server.py --no-open`） |
| `%USERPROFILE%\Desktop\班底客户验收Portal.lnk` | `scripts/bandi_portal_open.vbs` | `http://127.0.0.1:18087/portal/` | 客户外部验收门户（探测 `/portal/healthz`，未运行则无窗拉起 `scripts/fde_server.py --portal-only --port 18087 --no-open`，与内部台物理双监听隔离） |
| `%USERPROFILE%\Desktop\班底控制台.lnk` | `scripts/bandi_open.vbs` | `http://127.0.0.1:18086/` | 传统班底控制台入口（保留兼容旧飞书/M1 面板） |

- 共同行为：
  1. 先探测对应健康检查端点；
  2. 已在运行 ⇒ 直接打开浏览器；
  3. 未运行 ⇒ 用 `.venv\Scripts\pythonw.exe` 无窗后台拉起对应监听，最多等 20 秒，再打开页面；
  4. 起不来 ⇒ 弹窗提示查看 `var/console` 日志，不假装成功。

重建三枚快捷方式（PowerShell）：

```powershell
$repo = 'G:\Agentwork_v2'
$desktop = [Environment]::GetFolderPath('Desktop')
$wsh = New-Object -ComObject WScript.Shell
$items = @(
  @{ Name = '班底FDE工作台.lnk'; Script = 'bandi_fde_open.vbs'; Desc = '打开班底 FDE 内部工作台（127.0.0.1:18086/fde/）' },
  @{ Name = '班底客户验收Portal.lnk'; Script = 'bandi_portal_open.vbs'; Desc = '打开班底客户验收 Portal（--portal-only 127.0.0.1:18087/portal/）' },
  @{ Name = '班底控制台.lnk'; Script = 'bandi_open.vbs'; Desc = '打开班底控制台（已运行则直接打开浏览器）' }
)
foreach ($item in $items) {
  $lnk = $wsh.CreateShortcut((Join-Path $desktop $item.Name))
  $lnk.TargetPath = "$env:SystemRoot\System32\wscript.exe"
  $lnk.Arguments = '"' + $repo + '\scripts\' + $item.Script + '"'
  $lnk.WorkingDirectory = $repo
  $lnk.IconLocation = "$repo\assets\bandi.ico,0"
  $lnk.Description = $item.Desc
  $lnk.Save()
}
```

自检（全部返回退出码 `0` 表示就绪）：

```powershell
cscript //nologo G:\Agentwork_v2\scripts\bandi_fde_open.vbs --check
cscript //nologo G:\Agentwork_v2\scripts\bandi_portal_open.vbs --check
cscript //nologo G:\Agentwork_v2\scripts\bandi_open.vbs --check
```
