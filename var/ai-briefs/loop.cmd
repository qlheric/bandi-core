@echo off
rem AIHOT daily brief loop (08:30 Asia/Shanghai) - start at logon via bandi-ai-brief.vbs
cd /d G:\Agentwork_v2
"C:\Program Files\PowerShell\7\pwsh.exe" -NoProfile -File "G:\Agentwork_v2\var\ai-briefs\loop.ps1"
