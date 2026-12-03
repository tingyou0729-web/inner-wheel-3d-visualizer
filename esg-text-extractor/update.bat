@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
echo === 永續報告書文字擷取工具：更新 ===
echo 請先關閉瀏覽器介面的黑色視窗（run_gui.bat），否則會繼續執行舊程式。
echo 你的 .venv、esg_work（處理進度與輸出）與 config.toml 不會被更動。
echo.
set "UPD=%TEMP%\esg_update"
if exist "%UPD%" rmdir /s /q "%UPD%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$z = Get-ChildItem -LiteralPath '%~dp0' -Filter 'esg-text-extractor*.zip' | Sort-Object LastWriteTime -Descending | Select-Object -First 1; if (-not $z) { exit 2 }; Write-Host ('ZIP: ' + $z.Name); Expand-Archive -Force -LiteralPath $z.FullName -DestinationPath '%UPD%'"
if errorlevel 2 (
  echo 找不到更新檔。請把新版 zip（檔名開頭 esg-text-extractor）放到這個資料夾後再執行。
  pause
  exit /b 1
)
if not exist "%UPD%\esg-text-extractor\esg_extract" (
  echo 解壓縮失敗，請確認 zip 檔是否完整。
  pause
  exit /b 1
)
robocopy "%UPD%\esg-text-extractor" "%~dp0." /E /XF update.bat /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 (
  echo 複製檔案失敗，請確認沒有其他程式開著這個資料夾裡的檔案。
  pause
  exit /b 1
)
rmdir /s /q "%UPD%"
call .venv\Scripts\activate.bat
pip install -q -e .
echo.
python -m esg_extract --version
echo 更新完成！請重新開啟 run_gui.bat。
pause
