@echo off
setlocal
cd /d "%~dp0"
echo ============================================================
echo   CutDeck V0.4.5.32.9 - Validation Windows
echo ============================================================
set "PYTHONUTF8=1"
set "PYTHONPATH=%CD%\src"
if exist "%LOCALAPPDATA%\CutDeck\Runtime\PythonEnv\Scripts\python.exe" (
  set "PY=%LOCALAPPDATA%\CutDeck\Runtime\PythonEnv\Scripts\python.exe"
) else (
  where py >nul 2>nul && set "PY=py -3.12"
)
if not defined PY (
  echo Python CutDeck introuvable. Lancez d'abord INSTALLER_CUTDECK.bat.
  pause
  exit /b 1
)

call :run "[1/2] Selection stable + crash Qt + exports" dev\validate_v329_stable_selection.py --report VALIDATION_V32_9_WINDOWS_RESULT.json || exit /b %ERRORLEVEL%
call :run "[2/2] Cadenceur + paint-ack sans perte" dev\validate_v325_frame_pacer.py --report VALIDATION_V32_9_PACER_WINDOWS_RESULT.json || exit /b %ERRORLEVEL%

echo.
echo Validation automatique V32.9 terminee avec succes.
echo Rapports VALIDATION_V32_9_*_WINDOWS_RESULT.json crees.
echo Mesurez ensuite le delai du premier Play sur le projet reel.
pause
exit /b 0

:run
echo.
echo %~1
shift
%PY% %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
  echo.
  echo ECHEC: %~1
  pause
  exit /b %RC%
)
exit /b 0
