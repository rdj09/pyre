<#
.SYNOPSIS
    Uninstall the Freyja desktop app for the current user.

.DESCRIPTION
    Removes what desktop\install_windows.ps1 installed:
      - the app folder (default %LOCALAPPDATA%\Programs\Freyja);
      - the "Freyja" shortcuts on the Desktop and in the Start menu (only shortcuts that
        point at this install);
      - Freyja's entry in Settings > Apps (HKCU\...\CurrentVersion\Uninstall\Freyja).
    It never removes your projects (Documents\Freyja Projects, or wherever you keep them)
    or the legacy database. With -RemoveSettings it also removes Freyja's settings in
    %USERPROFILE%\.freyja: the recent-projects list, the window storage and the logs.

    Settings > Apps > Freyja > Uninstall runs this script, as does "Uninstall Freyja.cmd" in
    the app folder and desktop\uninstall.cmd in the repository.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File desktop\uninstall_windows.ps1
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File desktop\uninstall_windows.ps1 -DryRun
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File desktop\uninstall_windows.ps1 -Yes -RemoveSettings
#>
[CmdletBinding()]
param(
    # The install folder (default %LOCALAPPDATA%\Programs\Freyja).
    [string]$InstallDir = $(if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA "Programs\Freyja" } else { "" }),
    # Do not ask: uninstall (and close a running Freyja) without questions.
    [switch]$Yes,
    # Also remove the recent-projects list, window storage and logs in %USERPROFILE%\.freyja.
    [switch]$RemoveSettings,
    # Only list what would be removed.
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$OnWindows = $env:OS -eq "Windows_NT"
$UninstallKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Freyja"
$UserHome = if ($env:USERPROFILE) { $env:USERPROFILE } else { $env:HOME }
$SettingsDir = if ($env:FREYJA_HOME) { $env:FREYJA_HOME } else { Join-Path $UserHome ".freyja" }
$Interactive = -not $Yes

function Confirm-Step([string]$Question) {
    if (-not $Interactive) { return $true }
    $answer = Read-Host "$Question [y/N]"
    return ($answer -match '^\s*(y|yes)\s*$')
}

function Exit-Uninstaller([string]$Message, [int]$Code) {
    if ($Code -eq 0) { Write-Host $Message } else { Write-Host $Message -ForegroundColor Red }
    if ($Interactive -and -not $DryRun) { [void](Read-Host "Press Enter to close") }
    exit $Code
}

function Get-FreyjaProcess([string]$Folder) {
    $prefix = $Folder.TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar
    return @(Get-Process -ErrorAction SilentlyContinue | Where-Object {
        $path = $null
        try { $path = $_.Path } catch { $path = $null }
        $path -and $path.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)
    })
}

if (-not $InstallDir) { Exit-Uninstaller "No install folder given (-InstallDir)." 1 }
$InstallDir = [System.IO.Path]::GetFullPath($InstallDir).TrimEnd('\', '/')
$Exe = Join-Path $InstallDir "Freyja.exe"

# What there is to remove. The folder only counts as a Freyja install if it holds
# Freyja.exe or the install marker, so a wrong -InstallDir can never delete another folder.
$DirExists = Test-Path -LiteralPath $InstallDir -PathType Container
if ($DirExists) {
    $Marked = (Test-Path -LiteralPath $Exe -PathType Leaf) -or
              (Test-Path -LiteralPath (Join-Path $InstallDir "freyja-install.json") -PathType Leaf)
    if (-not $Marked) {
        Exit-Uninstaller "$InstallDir does not look like a Freyja install (no Freyja.exe); nothing removed." 1
    }
    if (-not (Split-Path -Parent $InstallDir)) {
        Exit-Uninstaller "Refusing to remove a drive root ($InstallDir); nothing removed." 1
    }
}

$Shortcuts = @()
if ($OnWindows) {
    $Shell = New-Object -ComObject WScript.Shell
    foreach ($folder in @([Environment]::GetFolderPath("Desktop"), [Environment]::GetFolderPath("Programs"))) {
        $link = Join-Path $folder "Freyja.lnk"
        if (Test-Path -LiteralPath $link -PathType Leaf) {
            $target = $Shell.CreateShortcut($link).TargetPath
            if ($target -and ([System.IO.Path]::GetFullPath($target) -ieq $Exe)) {
                $Shortcuts += $link
            } else {
                Write-Host "Keeping $link (it opens $target, not this install)."
            }
        }
    }
}

$HasKey = $false
if ($OnWindows -and (Test-Path -Path $UninstallKey)) {
    $location = $null
    try { $location = Get-ItemPropertyValue -Path $UninstallKey -Name "InstallLocation" } catch { $location = $null }
    if (-not $location -or ([System.IO.Path]::GetFullPath($location).TrimEnd('\', '/') -ieq $InstallDir)) {
        $HasKey = $true
    } else {
        Write-Host "Keeping the Settings > Apps entry (it belongs to the install in $location)."
    }
}

$SettingsItems = @()
if ($RemoveSettings) {
    foreach ($name in @("recent.json", "webview", "logs")) {
        $item = Join-Path $SettingsDir $name
        if (Test-Path -LiteralPath $item) { $SettingsItems += $item }
    }
}

$Plan = @()
if ($DirExists) { $Plan += "the app folder $InstallDir" }
foreach ($link in $Shortcuts) { $Plan += "the shortcut $link" }
if ($HasKey) { $Plan += "Freyja's entry in Settings > Apps" }
foreach ($item in $SettingsItems) { $Plan += "Freyja settings: $item" }

Write-Host "Freyja uninstaller"
if ($Plan.Count -eq 0) {
    Exit-Uninstaller "Freyja is not installed in $InstallDir; nothing to remove." 0
}
Write-Host "This removes:"
foreach ($line in $Plan) { Write-Host "  - $line" }
Write-Host "Your projects are kept (Documents\Freyja Projects, or wherever you saved them)."
if (-not $RemoveSettings) {
    Write-Host "Freyja's settings in $SettingsDir are kept (run with -RemoveSettings to remove them)."
}
if ($DryRun) {
    Write-Host "Dry run: nothing removed."
    exit 0
}
if (-not (Confirm-Step "Uninstall Freyja?")) {
    Exit-Uninstaller "Cancelled; nothing removed." 0
}

$Running = @(Get-FreyjaProcess $InstallDir)  # @(): an empty result comes back as $null
if ($Running.Count -gt 0) {
    if (Confirm-Step "Freyja is running. Close it now? Your edits are already saved.") {
        $Running | Stop-Process -Force
        Start-Sleep -Seconds 2
    } else {
        Exit-Uninstaller "Close Freyja and run the uninstaller again; nothing removed." 1
    }
}

# The app folder first: if a file is locked, stop before touching anything else, so
# running the uninstaller again finishes the job.
Set-Location -LiteralPath ([System.IO.Path]::GetTempPath())
try {
    if ($DirExists) { Remove-Item -LiteralPath $InstallDir -Recurse -Force }
    foreach ($link in $Shortcuts) { Remove-Item -LiteralPath $link -Force }
    if ($HasKey) { Remove-Item -Path $UninstallKey -Recurse -Force }
    foreach ($item in $SettingsItems) { Remove-Item -LiteralPath $item -Recurse -Force }
} catch {
    Exit-Uninstaller ("Could not finish uninstalling: " + $_.Exception.Message + " Close Freyja and run the uninstaller again.") 1
}
Exit-Uninstaller "Freyja has been uninstalled." 0
