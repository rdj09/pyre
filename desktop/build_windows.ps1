<#
.SYNOPSIS
    Build the Freyja desktop app (one-folder PyInstaller build) on Windows.

.DESCRIPTION
    From the repository root it:
      1. creates (or reuses) a virtual environment, .venv-desktop by default;
      2. builds the pyre wheel with the Rust core: maturin build --release;
      3. installs that wheel with the app extras (panel, excel, curve-fitting, desktop);
      4. runs the test suite against the installed wheel (skip with -SkipTests);
      5. runs PyInstaller with desktop\freyja.spec;
      6. with -Install: copies dist\Freyja to -InstallDir (default
         %LOCALAPPDATA%\Programs\Freyja) and puts a "Freyja" shortcut, with the Freyja icon,
         on the Desktop and in the Start menu.
    The result is dist\Freyja\Freyja.exe (copy or zip the whole dist\Freyja folder).

    Needs: Python 3.10+ (the "py" launcher or python.exe) and a Rust toolchain
    (https://rustup.rs, MSVC target). The window needs the Microsoft Edge WebView2
    Runtime, which Windows 10/11 normally already has.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File desktop\build_windows.ps1
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File desktop\build_windows.ps1 -Python "C:\Python312\python.exe" -SkipTests
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File desktop\build_windows.ps1 -Install
#>
[CmdletBinding()]
param(
    # Python used to create the venv: a python.exe path, or "py" (with -PythonVersion).
    [string]$Python = "py",
    [string]$PythonVersion = "3.12",
    [string]$VenvDir = ".venv-desktop",
    [switch]$SkipTests,
    # Copy the app to -InstallDir and add Desktop and Start-menu shortcuts.
    [switch]$Install,
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA "Programs\Freyja")
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

function Invoke-Native {
    # Run a native command; stop the build if it fails (PowerShell does not by itself).
    param([Parameter(Mandatory)][string]$Exe, [string[]]$Arguments = @())
    Write-Host ">> $Exe $($Arguments -join ' ')" -ForegroundColor Cyan
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "'$Exe $($Arguments -join ' ')' failed (exit code $LASTEXITCODE)." }
}

$Root = Split-Path -Parent $PSScriptRoot
Push-Location $Root
try {
    if (-not (Get-Command cargo -ErrorAction SilentlyContinue)) {
        throw "Rust is not installed (cargo not found): install it from https://rustup.rs and reopen the shell."
    }

    # 1. Virtual environment
    if (-not (Test-Path (Join-Path $VenvDir "Scripts\python.exe"))) {
        if ($Python -eq "py") {
            Invoke-Native "py" @("-$PythonVersion", "-m", "venv", $VenvDir)
        } else {
            Invoke-Native $Python @("-m", "venv", $VenvDir)
        }
    }
    $Py = (Resolve-Path (Join-Path $VenvDir "Scripts\python.exe")).Path
    Invoke-Native $Py @("-m", "pip", "install", "--upgrade", "pip")
    Invoke-Native $Py @("-m", "pip", "install", "--upgrade", "maturin>=1.8,<2.0", "pyinstaller>=6", "pytest")

    # 2. The pyre wheel (Rust core pyre._core built in release mode)
    $WheelDir = Join-Path $Root "dist\wheels"
    if (Test-Path $WheelDir) { Remove-Item $WheelDir -Recurse -Force }
    Invoke-Native $Py @("-m", "maturin", "build", "--release", "--out", $WheelDir)
    $Wheel = Get-ChildItem $WheelDir -Filter "pyre-*.whl" | Select-Object -First 1
    if (-not $Wheel) { throw "maturin did not produce a pyre wheel in $WheelDir." }

    # 3. Install it with the app extras (the workbench, Excel export, curve fitting, window)
    Invoke-Native $Py @("-m", "pip", "install", "--force-reinstall", "$($Wheel.FullName)[panel,excel,curve-fitting,desktop]")

    # 4. Tests, against the installed wheel: src\ must not shadow it (as in CI)
    if (-not $SkipTests) {
        Invoke-Native $Py @("-m", "pytest", "-q", "-p", "no:cacheprovider", "--override-ini", "pythonpath=.")
    }

    # 5. The app
    Invoke-Native $Py @("-m", "PyInstaller", "--noconfirm", "--clean", "desktop\freyja.spec")
    $Exe = Join-Path $Root "dist\Freyja\Freyja.exe"
    if (-not (Test-Path $Exe)) { throw "PyInstaller finished but $Exe is missing." }
    Write-Host "Built $Exe" -ForegroundColor Green

    # 6. Install: a copy outside the repository (a rebuild or git clean leaves it alone),
    #    started from Desktop and Start-menu shortcuts that carry the Freyja icon.
    if ($Install) {
        $Running = Get-Process -Name "Freyja" -ErrorAction SilentlyContinue |
            Where-Object { $_.Path -and $_.Path.StartsWith($InstallDir, [StringComparison]::OrdinalIgnoreCase) }
        if ($Running) { throw "Freyja is running from $InstallDir; close it and run the script again." }
        if (Test-Path $InstallDir) { Remove-Item $InstallDir -Recurse -Force }
        New-Item -ItemType Directory -Path (Split-Path $InstallDir -Parent) -Force | Out-Null
        Copy-Item (Join-Path $Root "dist\Freyja") $InstallDir -Recurse
        $Installed = Join-Path $InstallDir "Freyja.exe"
        $Shell = New-Object -ComObject WScript.Shell
        foreach ($Folder in @([Environment]::GetFolderPath("Desktop"),
                              [Environment]::GetFolderPath("Programs"))) {
            $Link = $Shell.CreateShortcut((Join-Path $Folder "Freyja.lnk"))
            $Link.TargetPath = $Installed
            $Link.WorkingDirectory = $InstallDir
            $Link.IconLocation = "$Installed,0"
            $Link.Description = "Freyja Pricing Workbench"
            $Link.Save()
            Write-Host "Shortcut: $(Join-Path $Folder 'Freyja.lnk')" -ForegroundColor Green
        }
        Write-Host "Installed $Installed" -ForegroundColor Green
    }
}
finally {
    Pop-Location
}
