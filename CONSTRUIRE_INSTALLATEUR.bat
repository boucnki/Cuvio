@echo off
setlocal
cd /d "%~dp0"
echo Fabrication de Cuvio-Setup.exe (une dizaine de minutes, connexion Internet requise)...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0developpement\installateur\CONSTRUIRE_INSTALLATEUR.ps1" %*
set RC=%ERRORLEVEL%
if %RC%==0 (
    echo.
    echo Termine. L'installateur est dans le dossier build\sortie
    explorer "%~dp0build\sortie"
) else (
    echo.
    echo Echec. Envoyez cuvio-build.log pour le diagnostic.
)
pause
exit /b %RC%
