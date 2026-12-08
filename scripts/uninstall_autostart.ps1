# Remove the "Mimir" sign-in task that install_autostart.ps1 added. YOU run this yourself; Mimir never runs it.
# It does not stop a server that is already running (use scripts\stop_mimir.bat for that).
#
#   powershell -ExecutionPolicy Bypass -File scripts\uninstall_autostart.ps1

$ErrorActionPreference = "Stop"
$TaskName = "Mimir"

$Task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($null -eq $Task) {
    Write-Host "There is no Mimir sign-in task. Nothing to remove."
    exit 0
}
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Write-Host "Removed. Mimir will no longer start when you sign in."
