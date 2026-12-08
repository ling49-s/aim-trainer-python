@echo off
setlocal
cd /d "%~dp0"

rem Launch the 3D aim trainer without a console window.
rem Tries pythonw first, then the py launcher, then PATH.

if exist "%LOCALAPPDATA%\Programs\Python\Python314\pythonw.exe" (
    start "" "%LOCALAPPDATA%\Programs\Python\Python314\pythonw.exe" aim_trainer3d.py
    exit /b 0
)
where pyw >nul 2>&1
if not errorlevel 1 (
    start "" pyw -3 aim_trainer3d.py
    exit /b 0
)
where pythonw >nul 2>&1
if not errorlevel 1 (
    start "" pythonw aim_trainer3d.py
    exit /b 0
)

echo Python with pygame is required. Run: pip install -r requirements.txt
timeout /t 6 /nobreak >nul