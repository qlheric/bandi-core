# 班底桌面快捷方式

- 位置：`%USERPROFILE%\Desktop\班底控制台.lnk`
- 图标：`assets/bandi.ico`（深靛蓝底、暖白「班」、青绿色 agent 轨道）
- 启动器：`scripts/bandi_open.vbs`
- 行为：
  1. 先探测 `http://127.0.0.1:18086/api/health`；
  2. 已在运行 ⇒ 只打开浏览器；
  3. 未运行 ⇒ 用 `.venv\Scripts\pythonw.exe` 后台起 `scripts/console.py --no-open`，最多等 20 秒，再打开控制台；
  4. 起不来 ⇒ 弹窗提示看 `var/console` 日志，不假装成功。

重建快捷方式（PowerShell）：

```powershell
$repo = 'G:\Agentwork_v2'
$desktop = [Environment]::GetFolderPath('Desktop')
$wsh = New-Object -ComObject WScript.Shell
$lnk = $wsh.CreateShortcut((Join-Path $desktop '班底控制台.lnk'))
$lnk.TargetPath = "$env:SystemRoot\System32\wscript.exe"
$lnk.Arguments = '"' + $repo + '\scripts\bandi_open.vbs"'
$lnk.WorkingDirectory = $repo
$lnk.IconLocation = "$repo\assets\bandi.ico,0"
$lnk.Description = '打开班底控制台（已运行则直接打开浏览器）'
$lnk.Save()
```

自检：

```powershell
cscript //nologo G:\Agentwork_v2\scripts\bandi_open.vbs --check
```
