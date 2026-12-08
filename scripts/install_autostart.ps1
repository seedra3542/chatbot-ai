# Optional: start Mimir automatically when you sign in to Windows.
#
# YOU run this yourself; Mimir never runs it. It adds one Task Scheduler task named "Mimir" for your own Windows
# account (no administrator rights needed, nothing else on the system is changed). The task opens
# scripts\start_mimir.bat in a minimized window 30 seconds after you sign in.
#
#   Install:   powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1
#   Remove:    powershell -ExecutionPolicy Bypass -File scripts\uninstall_autostart.ps1
#
# The task runs only while you are signed in, and Mimir can only answer while the PC is awake (scripts\README.md,
# "Sleep and power").

$ErrorActionPreference = "Stop"
$TaskName = "Mimir"
$Root = Split-Path -Parent $PSScriptRoot
$Bat = Join-Path $PSScriptRoot "start_mimir.bat"

if (-not (Test-Path $Bat)) {
    Write-Host "start_mimir.bat was not found next to this script ($Bat)."
    exit 1
}

$User = "$env:USERDOMAIN\$env:USERNAME"
$Action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c start `"Mimir server`" /min `"$Bat`"" `
    -WorkingDirectory $Root
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $User
$Trigger.Delay = "PT30S"
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -MultipleInstances IgnoreNew
$Principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited

try {
    Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings `
        -Principal $Principal -Description "Starts the Mimir server when you sign in (scripts\start_mimir.bat)." `
        -Force | Out-Null
} catch {
    Write-Host "Windows did not allow the task to be added: $($_.Exception.Message)"
    Write-Host "Instead, put a shortcut to $Bat in your Startup folder (Win+R, type shell:startup, press Enter)."
    exit 1
}
Write-Host "Done. Mimir will start 30 seconds after you sign in. Remove it with scripts\uninstall_autostart.ps1."
