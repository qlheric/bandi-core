@echo off
cd /d G:\Agentwork_v2
"G:\Agentwork_v2\.venv\Scripts\python.exe" "G:\Agentwork_v2\var\ai-briefs\brief.py" >> "G:\Agentwork_v2\var\ai-briefs\run.log" 2>&1
exit /b %ERRORLEVEL%
