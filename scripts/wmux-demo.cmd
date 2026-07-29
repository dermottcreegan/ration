@echo off
setlocal
cd /d "%~dp0.."
py -3 -m ration_dashboard --fixture example-quota.json --watch
