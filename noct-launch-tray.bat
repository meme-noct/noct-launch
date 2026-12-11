@echo off
rem noct-launch をタスクトレイ常駐で起動する。コンソール窓は非表示にして、この bat はすぐ終了する。
cd /d "%~dp0"

rem Install CPython to avoid path redirection issues in the Microsoft Store version of Python
uv python install

powershell -NoProfile -WindowStyle Hidden -Command "Start-Process -FilePath uv -ArgumentList 'run','noct-launch-tray' -WorkingDirectory '%~dp0' -WindowStyle Hidden"
