@echo off
REM Installe ou met a jour Pnakotus : Python, bibliotheques, outils et modeles (telechargements).
REM Relancer reprend la ou l'installation s'etait arretee.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install.ps1" %*
echo.
pause
