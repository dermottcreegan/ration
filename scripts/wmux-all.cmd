@echo off
setlocal
cd /d "%~dp0.."
if not exist providers.local.json copy /y providers.example.json providers.local.json >nul
py -3 -m ration_dashboard --providers-config providers.local.json --watch %*
