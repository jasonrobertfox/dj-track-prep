<#
Start trackprep at logon on plain Windows (no WSL), from this checkout's .venv (R115).

Run once in an ordinary PowerShell window (no administrator needed):

    powershell -ExecutionPolicy Bypass -File <path to this file>

It registers a Task Scheduler task "TrackPrep" for you that runs scripts\start_windows.ps1
hidden at your logon, restarts it (up to 3 times, a minute apart) if it stops with an error,
and never stops it for running long. Safe to repeat: a second run replaces the first.
Start it now without logging off:  Start-ScheduledTask -TaskName TrackPrep

    -Uninstall   removes the task (a running trackprep keeps running until stopped).

For the WSL install, use register_startup.ps1 instead. Neither opens the firewall.
#>
[CmdletBinding()]
param([switch]$Uninstall)

$ErrorActionPreference = "Stop"
$TaskName = "TrackPrep"
$User = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name

if ($Uninstall) {
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "Removed the scheduled task '$TaskName'."
    } else {
        Write-Host "No scheduled task named '$TaskName'."
    }
    exit 0
}

$script = Join-Path $PSScriptRoot "start_windows.ps1"
if (-not (Test-Path (Join-Path (Split-Path -Parent $PSScriptRoot) ".venv\Scripts\trackprep.exe"))) {
    Write-Host "No .venv\Scripts\trackprep.exe in this checkout. Install it first (py -3.12 -m uv sync)."
    exit 1
}
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $User
$principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -Hidden -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal `
    -Settings $settings -Description "Runs trackprep (intake watcher, processing and review page) at logon." `
    -Force | Out-Null
Write-Host "Registered '$TaskName': runs $script hidden at logon of $User."
Write-Host "Start it now without logging off:  Start-ScheduledTask -TaskName $TaskName"
