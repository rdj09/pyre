@echo off
rem Build the Freyja desktop app and install it: a Freyja icon on the Desktop and in the
rem Start menu. Double-click this file. The first build takes several minutes (it compiles
rem the Rust core and installs the app's packages); the steps are logged to
rem dist\build-log.txt. Close Freyja before rebuilding. Needs Python 3.10+ and Rust.
setlocal
cd /d "%~dp0.."
if not exist dist mkdir dist
set "PYEXE=py"
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PYEXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if exist "%ProgramFiles%\Python312\python.exe" set "PYEXE=%ProgramFiles%\Python312\python.exe"
echo Building Freyja with %PYEXE%  (log: dist\build-log.txt)
echo.
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Transcript -Path 'dist\build-log.txt' -Force | Out-Null; $ok = $false; try { & '.\desktop\build_windows.ps1' -Install -SkipTests -Python '%PYEXE%'; $ok = $true } catch { Write-Host ('BUILD FAILED: ' + $_) -ForegroundColor Red } finally { Stop-Transcript | Out-Null }; if ($ok) { exit 0 } else { exit 1 }"
echo.
if errorlevel 1 (echo Build failed - see dist\build-log.txt) else (echo Done: start Freyja from the Freyja icon on your Desktop.)
pause
