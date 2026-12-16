@echo off
setlocal
cd /d "%~dp0"
set "CUVIO_PYTHONW="
if exist "cuvio-runtime.txt" set /p CUVIO_PYTHONW=<"cuvio-runtime.txt"
if defined CUVIO_PYTHONW if exist "%CUVIO_PYTHONW%" goto launch
set "CUVIO_PYTHONW="
if exist ".venv\Scripts\pythonw.exe" set "CUVIO_PYTHONW=%~dp0.venv\Scripts\pythonw.exe"
if not defined CUVIO_PYTHONW (
    echo Cuvio n'est pas encore installe.
    echo Lancez d'abord INSTALLER_CUVIO.bat.
    pause
    exit /b 1
)
:launch
start "Cuvio" "%CUVIO_PYTHONW%" "run_cuvio.py"
