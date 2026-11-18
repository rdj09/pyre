@echo off
rem Install the already-built Freyja app (dist\Freyja) for the current user: the app folder,
rem Desktop and Start-menu shortcuts, the uninstaller and an entry in Settings > Apps.
rem build_and_install.cmd builds the app first; this one only installs. Close Freyja first.
rem The steps are logged to dist\install-log.txt.
setlocal
cd /d "%~dp0.."
if not exist dist mkdir dist
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Transcript -Path 'dist\install-log.txt' -Force | Out-Null; $ok = $false; try { & '.\desktop\install_windows.ps1'; $ok = $true } catch { Write-Host ('INSTALL FAILED: ' + $_) -ForegroundColor Red } finally { Stop-Transcript | Out-Null }; if ($ok) { exit 0 } else { exit 1 }"
echo.
if errorlevel 1 (echo Install failed - see dist\install-log.txt) else (echo Done: start Freyja from the Freyja icon on your Desktop.)
pause
