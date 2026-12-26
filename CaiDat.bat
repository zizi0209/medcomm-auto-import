@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ==================================================
echo   Cai dat MedcommAutoImport tren Windows
echo ==================================================

python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [LOI] May chua cai Python!
    echo Vui long tai Python 3.11+ tai: https://www.python.org/downloads/
    echo Luu y tick chon "Add python.exe to PATH" khi cai dat.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Dang tao moi truong ao .venv...
    python -m venv .venv
    if %errorlevel% neq 0 (
        echo [LOI] Khong tao duoc .venv.
        pause
        exit /b 1
    )
)

echo [2/3] Dang cai dat cac thu vien can thiet...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if %errorlevel% neq 0 (
    echo [LOI] Cai dat thu vien that bai. Vui long kiem tra ket noi mang.
    pause
    exit /b 1
)

echo [3/3] Dang tao shortcut tren Desktop...
powershell -NoProfile -Command "$ws = New-Object -ComObject WScript.Shell; $desktop = [Environment]::GetFolderPath('Desktop'); $root = (Get-Location).Path; $vbs = 'M' + [char]0x1EDF + ' Tool Nh' + [char]0x1EAD + 'p Thu' + [char]0x1ED1 + 'c.vbs'; $sc = $ws.CreateShortcut((Join-Path $desktop 'Mo Tool Nhap Thuoc.lnk')); $sc.TargetPath = (Join-Path $root $vbs); $sc.WorkingDirectory = $root; $sc.IconLocation = 'shell32.dll,21'; $sc.Save()"
if %errorlevel% neq 0 (
    echo [LOI] Khong tao duoc shortcut tren Desktop.
    pause
    exit /b 1
)

echo.
echo [HOAN TAT] Da cai dat xong! Ban co the mo "Mo Tool Nhap Thuoc" tren Desktop.
pause
