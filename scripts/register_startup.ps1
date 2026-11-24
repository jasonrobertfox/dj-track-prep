<#
Start trackprep at logon and let a phone on home wifi reach its review page.

Run once in PowerShell opened as administrator, after scripts/install_wsl.sh:

    powershell -ExecutionPolicy Bypass -File <path to this file> [-Distro Ubuntu-24.04]

What it does (each is safe to repeat; the second run replaces the first):
  1. A Task Scheduler task "TrackPrep" that runs at your logon, hidden:
       wsl.exe -d <Distro> -- bash -lc "trackprep run"
     restarted (up to 3 times, a minute apart) if it stops with an error.
  2. Windows Firewall rules allowing inbound TCP 8765 on private networks only.
  3. networkingMode=mirrored under [wsl2] in %UserProfile%\.wslconfig (Windows 11 22H2 or
     later), so devices on the home network can reach WSL. Needs `wsl --shutdown` once.

    -Uninstall   removes the task and the firewall rules; leaves .wslconfig alone.
#>
[CmdletBinding()]
param(
    [string]$Distro = "Ubuntu-24.04",
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"

$TaskName = "TrackPrep"
$Port = 8765
$RuleName = "TrackPrep review page"
$HyperVRuleName = "TrackPrep-review-page"
# The Hyper-V firewall's ID for WSL, from Microsoft's WSL networking documentation.
$WslCreatorId = "{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}"
$MirroredMinBuild = 22621  # Windows 11 22H2
$User = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "Run this in PowerShell opened as administrator (right-click Start, Terminal (Admin))."
    exit 1
}

function Remove-TrackPrepFirewallRules {
    if (Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue) {
        Remove-NetFirewallRule -DisplayName $RuleName
        Write-Host "Removed the Windows Firewall rule '$RuleName'."
    }
    if ((Get-Command Get-NetFirewallHyperVRule -ErrorAction SilentlyContinue) -and
        (Get-NetFirewallHyperVRule -Name $HyperVRuleName -ErrorAction SilentlyContinue)) {
        Remove-NetFirewallHyperVRule -Name $HyperVRuleName
        Write-Host "Removed the Hyper-V firewall rule '$HyperVRuleName'."
    }
}

# -- Uninstall ----------------------------------------------------------------------------------
if ($Uninstall) {
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "Removed the scheduled task '$TaskName'."
    } else {
        Write-Host "No scheduled task named '$TaskName'."
    }
    Remove-TrackPrepFirewallRules
    Write-Host "Left $env:USERPROFILE\.wslconfig as it is."
    exit 0
}

# -- Check the WSL distribution exists ------------------------------------------------------------
# wsl.exe writes its list in UTF-16, which arrives here with NUL characters between letters.
$distros = (wsl.exe --list --quiet) | ForEach-Object { ($_ -replace "`0", "").Trim() } | Where-Object { $_ }
if ($distros -notcontains $Distro) {
    Write-Host "No WSL distribution named '$Distro'. Installed: $($distros -join ', ')"
    Write-Host "Run this again with -Distro <one of those names>."
    exit 1
}

# -- 1. Scheduled task -------------------------------------------------------------------------------
# wsl.exe is started from a hidden PowerShell window, so no console window stays open on the
# desktop (closing such a window would stop the tool). The exit code is passed on, so Task
# Scheduler sees a failure and restarts the task.
$command = "wsl.exe -d $Distro -- bash -lc 'trackprep run'; exit `$LASTEXITCODE"
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -Command `"$command`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $User
$taskPrincipal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -Hidden -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew -StartWhenAvailable
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $taskPrincipal `
    -Settings $settings -Description "Runs trackprep (Inbox watcher and review page) in WSL at logon." `
    -Force | Out-Null
Write-Host "Registered the scheduled task '$TaskName': at logon of $User, runs wsl.exe -d $Distro -- bash -lc `"trackprep run`"."

# -- 2. Firewall: TCP 8765, private networks only ------------------------------------------------------
Remove-TrackPrepFirewallRules
New-NetFirewallRule -DisplayName $RuleName -Direction Inbound -Protocol TCP -LocalPort $Port `
    -Action Allow -Profile Private | Out-Null
Write-Host "Added Windows Firewall rule '$RuleName': inbound TCP $Port, private networks only."

# In mirrored mode WSL traffic passes the Hyper-V firewall, which has its own rules.
$build = [int](Get-CimInstance Win32_OperatingSystem).BuildNumber
$mirrored = $build -ge $MirroredMinBuild
$newHyperVRule = Get-Command New-NetFirewallHyperVRule -ErrorAction SilentlyContinue
if ($mirrored -and $newHyperVRule) {
    $profileParam = @("Profiles", "Profile") | Where-Object { $newHyperVRule.Parameters.ContainsKey($_) } |
        Select-Object -First 1
    if ($profileParam) {
        $ruleArgs = @{
            Name = $HyperVRuleName; DisplayName = $RuleName; Direction = "Inbound"
            VMCreatorId = $WslCreatorId; Protocol = "TCP"; LocalPorts = $Port
        }
        $ruleArgs[$profileParam] = "Private"
        if ($newHyperVRule.Parameters.ContainsKey("Action")) { $ruleArgs["Action"] = "Allow" }
        New-NetFirewallHyperVRule @ruleArgs | Out-Null
        Write-Host "Added Hyper-V firewall rule '$HyperVRuleName' for WSL: inbound TCP $Port, private networks only."
    } else {
        Write-Host "This Windows cannot limit a Hyper-V firewall rule to private networks, so none was added."
        Write-Host "If the phone cannot reach the review page, see laptop checklist item 17."
    }
}

# -- 3. Mirrored networking -----------------------------------------------------------------------------
if (-not $mirrored) {
    Write-Host "Windows build $build is older than Windows 11 22H2, so mirrored networking is not available."
    Write-Host "The review page will work on this laptop (http://localhost:$Port) but not from a phone."
} else {
    $path = Join-Path $env:USERPROFILE ".wslconfig"
    $lines = [System.Collections.Generic.List[string]]::new()
    if (Test-Path $path) {
        foreach ($line in [System.IO.File]::ReadAllLines($path)) { $lines.Add($line) }
        if (-not (Test-Path "$path.before-trackprep")) {
            Copy-Item $path "$path.before-trackprep"
            Write-Host "Saved a copy of your .wslconfig as $path.before-trackprep."
        }
    }
    # Find the [wsl2] section and any networkingMode line inside it.
    $section = -1
    $existing = -1
    for ($i = 0; $i -lt $lines.Count; $i++) {
        $trimmed = $lines[$i].Trim()
        if ($trimmed -match '^\[.*\]$') {
            if ($section -ge 0) { break }
            if ($trimmed -ieq "[wsl2]") { $section = $i }
        } elseif ($section -ge 0 -and $trimmed -match '^networkingMode\s*=') {
            $existing = $i
        }
    }
    $wanted = "networkingMode=mirrored"
    if ($existing -ge 0 -and $lines[$existing].Trim() -replace '\s', '' -ieq $wanted) {
        Write-Host "$path already has $wanted."
    } else {
        if ($existing -ge 0) {
            $lines[$existing] = $wanted
        } elseif ($section -ge 0) {
            $lines.Insert($section + 1, $wanted)
        } else {
            if ($lines.Count -gt 0) { $lines.Add("") }
            $lines.Add("[wsl2]")
            $lines.Add($wanted)
        }
        # WriteAllLines writes UTF-8 without a byte-order mark, which WSL reads cleanly.
        [System.IO.File]::WriteAllLines($path, $lines)
        Write-Host "Set $wanted under [wsl2] in $path."
        Write-Host "WSL must restart for this to take effect: run  wsl --shutdown  then open Ubuntu again (or restart the laptop)."
    }
}

Write-Host ""
Write-Host "Done. trackprep starts at your next logon. To start it now without logging off:"
Write-Host "  Start-ScheduledTask -TaskName $TaskName"
