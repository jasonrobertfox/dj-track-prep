<#
Runs trackprep (intake watcher, processing, background workers and review page) on plain
Windows from this checkout's .venv, with its output in run-output.log and run-errors.log
beside the database (R67, R115). The logon task from register_startup_windows.ps1 runs this.

The venv's Python must not live under AppData when it was installed from inside the Claude
desktop app: Windows keeps that app's AppData writes private to it, so Task Scheduler cannot
see them (R115).

Does nothing if something already answers on the review page's port, so a second start is
harmless. Waits while the tool runs and passes on its exit code, so Task Scheduler restarts
it if it stops with an error.
#>
$ErrorActionPreference = "Stop"
$Repo = Split-Path -Parent $PSScriptRoot
$Exe = Join-Path $Repo ".venv\Scripts\trackprep.exe"
$Logs = Join-Path $env:USERPROFILE ".trackprep"
$Port = 8765

if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
    Write-Host "Something already answers on port $Port; trackprep is taken to be running."
    exit 0
}
New-Item -ItemType Directory -Force $Logs | Out-Null
$p = Start-Process -FilePath $Exe -ArgumentList "run" `
    -WorkingDirectory $Repo -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $Logs "run-output.log") `
    -RedirectStandardError (Join-Path $Logs "run-errors.log") -PassThru -Wait
exit $p.ExitCode
