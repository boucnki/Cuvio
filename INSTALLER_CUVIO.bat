@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
title Installation de Cuvio V1.12.0

powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0INSTALLER_CUVIO.ps1"
set "CUVIO_INSTALL_EXIT=%ERRORLEVEL%"

echo.
if not "%CUVIO_INSTALL_EXIT%"=="0" (
    echo Installation echouee. Consultez cuvio-install.log dans ce dossier.
    pause
    exit /b %CUVIO_INSTALL_EXIT%
)

pause
exit /b 0
