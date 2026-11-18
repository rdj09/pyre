<#
.SYNOPSIS
    Install a built Freyja app (dist\Freyja) for the current user.

.DESCRIPTION
    No administrator rights are needed. It:
      1. copies dist\Freyja to -InstallDir (default %LOCALAPPDATA%\Programs\Freyja),
         replacing an earlier Freyja install there;
      2. adds the uninstaller to that folder (uninstall_windows.ps1, "Uninstall Freyja.cmd");
      3. puts a "Freyja" shortcut, with the Freyja icon, on the Desktop and in the Start menu;
      4. registers Freyja in Settings > Apps, so it can be uninstalled from there;
      5. checks the uninstaller finds everything (a dry run that removes nothing).
    Projects and settings are never touched. desktop\build_windows.ps1 -Install builds the
    app and then runs this script; desktop\install.cmd runs it on an existing build.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File desktop\install_windows.ps1
#>
[CmdletBinding()]
param(
    # The built app (one-folder PyInstaller output).
    [string]$SourceDir = (Join-Path (Split-Path -Parent $PSScriptRoot) "dist\Freyja"),
    # Where to install it.
    [string]$InstallDir = $(if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA "Programs\Freyja" } else { "" })
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$OnWindows = $env:OS -eq "Windows_NT"
$UninstallKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Freyja"
$Root = Split-Path -Parent $PSScriptRoot

if (-not $InstallDir) { throw "No install folder given (-InstallDir)." }
$SourceDir = [System.IO.Path]::GetFullPath($SourceDir).TrimEnd('\', '/')
$InstallDir = [System.IO.Path]::GetFullPath($InstallDir).TrimEnd('\', '/')
if (-not (Test-Path -LiteralPath (Join-Path $SourceDir "Freyja.exe") -PathType Leaf)) {
    throw "No built app in $SourceDir (Freyja.exe is missing): run desktop\build_windows.ps1 first."
}
if (-not (Split-Path -Parent $InstallDir)) { throw "Refusing to install into a drive root ($InstallDir)." }

# The version shown in Settings > Apps: the package version of the source tree.
# pyre's version is set once, in the Cargo workspace ([workspace.package]
# version), and maturin passes it on to the Python package.
$Version = "0.0.0"
$CargoToml = Join-Path $Root "Cargo.toml"
if (Test-Path -LiteralPath $CargoToml) {
    $match = Select-String -LiteralPath $CargoToml -Pattern '^\s*version\s*=\s*"([^"]+)"' | Select-Object -First 1
    if ($match) { $Version = $match.Matches[0].Groups[1].Value }
}

# 1. Copy the app, replacing an earlier Freyja install (never another folder).
$Running = @(Get-Process -ErrorAction SilentlyContinue | Where-Object {
    $path = $null
    try { $path = $_.Path } catch { $path = $null }
    $path -and $path.StartsWith($InstallDir + [System.IO.Path]::DirectorySeparatorChar,
                                [StringComparison]::OrdinalIgnoreCase)
})
if ($Running.Count -gt 0) { throw "Freyja is running from $InstallDir; close it and install again." }
if (Test-Path -LiteralPath $InstallDir) {
    $IsFreyja = (Test-Path -LiteralPath (Join-Path $InstallDir "Freyja.exe")) -or
                (Test-Path -LiteralPath (Join-Path $InstallDir "freyja-install.json"))
    $IsEmpty = -not (Get-ChildItem -LiteralPath $InstallDir -Force | Select-Object -First 1)
    if (-not ($IsFreyja -or $IsEmpty)) {
        throw "$InstallDir already exists and is not a Freyja install; choose another -InstallDir."
    }
    Remove-Item -LiteralPath $InstallDir -Recurse -Force
}
New-Item -ItemType Directory -Path (Split-Path -Parent $InstallDir) -Force | Out-Null
Copy-Item -LiteralPath $SourceDir -Destination $InstallDir -Recurse
$Installed = Join-Path $InstallDir "Freyja.exe"

# 2. The uninstaller, beside the app, and the marker it recognises the folder by.
$Uninstaller = Join-Path $InstallDir "uninstall_windows.ps1"
Copy-Item -LiteralPath (Join-Path $PSScriptRoot "uninstall_windows.ps1") -Destination $Uninstaller
Copy-Item -LiteralPath (Join-Path $PSScriptRoot "uninstall.cmd") -Destination (Join-Path $InstallDir "Uninstall Freyja.cmd")
[ordered]@{
    name = "Freyja Pricing Workbench"
    version = $Version
    installed_at = (Get-Date).ToString("s")
    installed_from = $SourceDir
} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $InstallDir "freyja-install.json") -Encoding UTF8

if ($OnWindows) {
    # 3. Shortcuts with the Freyja icon.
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

    # 4. Settings > Apps (per user, so no administrator rights are needed).
    $PowerShellExe = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
    $Uninstall = "`"$PowerShellExe`" -NoProfile -ExecutionPolicy Bypass -File `"$Uninstaller`""
    $Bytes = (Get-ChildItem -LiteralPath $InstallDir -Recurse -File | Measure-Object -Property Length -Sum).Sum
    New-Item -Path $UninstallKey -Force | Out-Null
    $Strings = [ordered]@{
        DisplayName = "Freyja Pricing Workbench"
        DisplayVersion = $Version
        Publisher = "Freyja Consulting"
        DisplayIcon = "$Installed,0"
        InstallLocation = $InstallDir
        InstallDate = (Get-Date -Format "yyyyMMdd")
        UninstallString = $Uninstall
        QuietUninstallString = "$Uninstall -Yes"
    }
    foreach ($Name in $Strings.Keys) {
        New-ItemProperty -Path $UninstallKey -Name $Name -Value $Strings[$Name] -PropertyType String -Force | Out-Null
    }
    $Numbers = [ordered]@{ NoModify = 1; NoRepair = 1; EstimatedSize = [int][math]::Ceiling($Bytes / 1KB) }
    foreach ($Name in $Numbers.Keys) {
        New-ItemProperty -Path $UninstallKey -Name $Name -Value $Numbers[$Name] -PropertyType DWord -Force | Out-Null
    }
    Write-Host "Registered in Settings > Apps as 'Freyja Pricing Workbench' $Version." -ForegroundColor Green
}

# 5. The uninstaller finds everything this install made (removes nothing).
& $Uninstaller -InstallDir $InstallDir -DryRun -Yes
if ($LASTEXITCODE -ne 0) { throw "The uninstaller check failed (exit code $LASTEXITCODE)." }

Write-Host "Installed $Installed" -ForegroundColor Green
Write-Host "To uninstall: Settings > Apps > Freyja Pricing Workbench > Uninstall, or run '$InstallDir\Uninstall Freyja.cmd'."
