@echo off
rem Double-click: fill missing BGE-M3 vectors, then start the server (settings: start-server.psd1).
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Start-ResearchHarness.ps1" %*
pause
