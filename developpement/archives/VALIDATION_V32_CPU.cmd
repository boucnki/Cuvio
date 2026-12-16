@echo off
setlocal
cd /d "%~dp0"
set "CUTDECK_TRANSITION_GPU=cpu"
echo ============================================================
echo   CutDeck V0.4.5.32.9 - Validation CPU force
echo ============================================================
call VALIDATION_V32_WINDOWS.cmd
