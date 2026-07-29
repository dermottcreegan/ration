@echo off
setlocal
cd /d "%~dp0.."
py -3 -m ration_dashboard --claude --watch
