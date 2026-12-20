@echo off
title Akasha
"%~dp0python\python.exe" "%~dp0app\launch.py" %*
if errorlevel 1 pause
