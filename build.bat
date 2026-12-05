@echo off
setlocal enabledelayedexpansion

cd /d "%~dp0"

echo [1/4] Checking virtual environment...
if not exist ".venv\Scripts\python.exe" (
    echo ERROR: .venv\Scripts\python.exe not found.
    exit /b 1
)

echo [2/4] Cleaning previous build artifacts...
if exist "build" rmdir /s /q "build"
if exist "dist" rmdir /s /q "dist"

echo [3/4] Building Relay.exe (--onedir --noconsole)...
".venv\Scripts\pyinstaller.exe" --clean -y "Relay.spec"
if errorlevel 1 (
    echo ERROR: PyInstaller build failed.
    exit /b 1
)

echo [4/4] Packaging dist\Relay-Windows-x64.zip...
powershell -NoProfile -Command "$ProgressPreference = 'SilentlyContinue'; Compress-Archive -Path 'dist\Relay\*' -DestinationPath 'dist\Relay-Windows-x64.zip' -Force"
if errorlevel 1 (
    echo ERROR: Failed to create Relay-Windows-x64.zip.
    exit /b 1
)

echo.
echo Build complete:
echo   Executable: dist\Relay\Relay.exe
echo   Archive:    dist\Relay-Windows-x64.zip
exit /b 0
