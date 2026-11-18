@echo off
rem Uninstall Freyja: removes the app, its Desktop and Start-menu shortcuts and its entry in
rem Settings > Apps. Your projects are never removed. Add -RemoveSettings to also remove
rem Freyja's settings (recent projects, window storage, logs) in %USERPROFILE%\.freyja.
rem One line on purpose: the app folder (with this file in it) is deleted while it runs.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0uninstall_windows.ps1" %* & exit /b
