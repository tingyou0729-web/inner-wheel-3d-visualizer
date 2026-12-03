@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
echo === 永續報告書文字擷取工具：安裝 ===
where py >nul 2>nul
if errorlevel 1 (
  echo 找不到 Python。請先到 https://www.python.org/downloads/ 安裝 Python 3.12
  echo （安裝畫面請勾選 "Add python.exe to PATH"），裝好後再執行一次 install.bat。
  pause
  exit /b 1
)
if not exist .venv (
  py -3.12 -m venv .venv 2>nul || py -3 -m venv .venv
)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -e .
if errorlevel 1 (
  echo 安裝失敗，請把上面的錯誤訊息截圖。
  pause
  exit /b 1
)
if not exist config.toml copy config.example.toml config.toml >nul
echo.
set /p CKIP=要一併安裝 CKIP 斷詞嗎？需下載約 1-3GB [y/N]:
if /i "%CKIP%"=="y" pip install -e .[ckip]
echo.
echo 安裝完成！
echo.
echo 第一次使用 Claude 處理難頁前，請先登入你的 Claude 帳號（只需一次）：
echo   1. 雙擊 open_terminal.bat
echo   2. 輸入 python -m esg_extract claude-login
echo.
echo 之後雙擊 run_gui.bat 開啟介面，或用 open_terminal.bat 執行命令列。
pause
