# Install always-listening wake service: Startup shortcut (user session,
# hidden, no terminal) + desktop shortcut to start it manually.
# Pure ASCII. Run: powershell -ExecutionPolicy Bypass -File install-wake-service.ps1 [-Start]
param([switch]$Start, [switch]$Uninstall)

$ErrorActionPreference = 'Stop'
$AppDir = Split-Path -Parent $PSScriptRoot
if (-not [IO.Path]::IsPathRooted($AppDir)) { throw "AppDir not rooted: $AppDir" }

# Prefer the venv next to the app folder (LOQ layout), else pythonw on PATH.
$Pythonw = Join-Path (Split-Path -Parent $AppDir) 'venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $Pythonw)) {
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if (-not $cmd) { throw 'pythonw.exe not found (no venv, not on PATH).' }
    $Pythonw = $cmd.Source
}
if (-not [IO.Path]::IsPathRooted($Pythonw)) { throw "Pythonw not rooted: $Pythonw" }

$startupDir = [Environment]::GetFolderPath('Startup')
$desktopDir = [Environment]::GetFolderPath('Desktop')
$startupLink = Join-Path $startupDir 'Voice Assistant Wake Service.lnk'
$desktopLink = Join-Path $desktopDir 'Voice Assistant Always On.lnk'

if ($Uninstall) {
    foreach ($link in @($startupLink, $desktopLink)) {
        if (Test-Path -LiteralPath $link) { Remove-Item -LiteralPath $link }
    }
    Unregister-ScheduledTask -TaskName 'Voice Assistant Wake Service' -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host 'Autostart removed. Quit the running service from its tray icon.'
    exit 0
}

$shell = New-Object -ComObject WScript.Shell
foreach ($link in @($startupLink, $desktopLink)) {
    $shortcut = $shell.CreateShortcut($link)
    $shortcut.TargetPath = $Pythonw
    $shortcut.Arguments = '-m voice_assistant.wake_service'
    $shortcut.WorkingDirectory = $AppDir
    $shortcut.WindowStyle = 7
    $iconPath = Join-Path $AppDir 'assets\bta3-el-ai-icon.ico'
    if (Test-Path -LiteralPath $iconPath) { $shortcut.IconLocation = "$iconPath,0" }
    $shortcut.Description = 'Egyptian Voice Assistant - always listening for the wake phrase'
    $shortcut.Save()
    Write-Host "Shortcut: $link"
}
Write-Host "Pythonw: $Pythonw"
Write-Host "AppDir:  $AppDir"

# Scheduled task at logon, in the user session: survives SSH disconnects
# (processes launched over SSH die with the session) and shows the tray
# icon + ambient glow on the real desktop. Single-instance mutex in the
# service prevents a double start with the Startup shortcut.
$taskName = 'Voice Assistant Wake Service'
$action = New-ScheduledTaskAction -Execute $Pythonw `
    -Argument '-m voice_assistant.wake_service' -WorkingDirectory $AppDir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 0)
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger `
    -Settings $settings -Force | Out-Null
Write-Host "Scheduled task: $taskName (at logon, user session)"

if ($Start) {
    Start-ScheduledTask -TaskName $taskName
    Write-Host 'Wake service started hidden. Look for the tray icon.'
}
