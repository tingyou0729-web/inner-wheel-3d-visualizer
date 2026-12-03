@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
cmd /k ".venv\Scripts\activate.bat && echo 已進入工具環境。輸入 python -m esg_extract --help 查看指令。"
