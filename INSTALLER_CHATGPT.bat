@echo off
setlocal
cd /d "%~dp0"
set "CUVIO_PYTHON="
if exist "cuvio-runtime.txt" set /p CUVIO_PYTHONW=<"cuvio-runtime.txt"
if defined CUVIO_PYTHONW set "CUVIO_PYTHON=%CUVIO_PYTHONW:pythonw.exe=python.exe%"
if defined CUVIO_PYTHON if not exist "%CUVIO_PYTHON%" set "CUVIO_PYTHON="
if not defined CUVIO_PYTHON if exist ".venv\Scripts\python.exe" set "CUVIO_PYTHON=%~dp0.venv\Scripts\python.exe"
if not defined CUVIO_PYTHON (
    echo Cuvio n'est pas encore installe. Lancez d'abord INSTALLER_CUVIO.bat.
    pause
    exit /b 1
)
chcp 65001 >nul
"%CUVIO_PYTHON%" "src\cuvio\claude_connector\brancher.py" chatgpt
echo.
pause
