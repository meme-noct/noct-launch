@echo off
rem noct-launch をタスクトレイ常駐で起動する。コンソール窓は非表示にして、この bat はすぐ終了する。
cd /d "%~dp0"
powershell -NoProfile -WindowStyle Hidden -Command "Start-Process -FilePath uv -ArgumentList 'run','noct-launch-tray' -WorkingDirectory '%~dp0' -WindowStyle Hidden"
