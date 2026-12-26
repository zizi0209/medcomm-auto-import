@echo off
cd /d "%~dp0.."

if not exist ".venv\Scripts\python.exe" (
    call "%~dp0..\CaiDat.bat"
    if not exist ".venv\Scripts\python.exe" exit /b 1
)

powershell -NoProfile -Command "try { $r = Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:8000/api/health' -TimeoutSec 2; if ($r.StatusCode -eq 200) { exit 0 } else { exit 1 } } catch { exit 1 }"
if %errorlevel% neq 0 (
    start "MedcommAutoImport Server" /min ".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000
    powershell -NoProfile -Command "for ($i = 0; $i -lt 20; $i++) { Start-Sleep -Milliseconds 500; try { $r = Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:8000/api/health' -TimeoutSec 1; if ($r.StatusCode -eq 200) { break } } catch {} }"
)

start "" chrome "http://localhost:8000" 2>nul
if %errorlevel% neq 0 (
    start "" "http://localhost:8000"
)
