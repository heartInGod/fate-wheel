# fate-wheel system scheduler installer (Windows Task Scheduler).
# Reads setup/scheduler/jobs.json and (re)registers every job under the \fate-wheel\ task folder.
#
#   powershell -ExecutionPolicy Bypass -File setup\scheduler\install.ps1            install / update all jobs
#   powershell -ExecutionPolicy Bypass -File setup\scheduler\install.ps1 -List      show registered jobs + next run
#   powershell -ExecutionPolicy Bypass -File setup\scheduler\install.ps1 -Uninstall remove all fate-wheel jobs
#
# Each task runs:  conhost.exe --headless wsl.exe -e <WSL ~/.local/bin/fw> sched run <job>
#   * conhost --headless : no console window pops up every 10 minutes.
#     Side effect: the exit code is swallowed, so Task Scheduler "Last Run Result" is always 0.
#     The real result is in cache/sched/yyyyMMdd.json  (fw sched status).
#   * Interactive logon : WSL needs the user session; jobs run only while the user is logged on.
#   * WakeToRun + StartWhenAvailable : wake the PC for a run, and run a missed one when it comes back.
# This file is ASCII-only on purpose: Windows PowerShell 5.1 reads BOM-less scripts as ANSI.
param(
    [switch]$Uninstall,
    [switch]$List,
    [string]$JobsFile = (Join-Path $PSScriptRoot 'jobs.json')
)
$ErrorActionPreference = 'Stop'

$cfg = Get-Content -Raw -Encoding UTF8 $JobsFile | ConvertFrom-Json
$folder = $cfg.task_folder

function Show-Jobs {
    $tasks = Get-ScheduledTask -TaskPath $folder -ErrorAction SilentlyContinue
    if (-not $tasks) { Write-Output "No tasks under $folder"; return }
    foreach ($t in $tasks) {
        $i = Get-ScheduledTaskInfo -TaskPath $folder -TaskName $t.TaskName
        Write-Output ("{0,-22} {1,-9} next={2}  last={3}" -f $t.TaskName, $t.State, $i.NextRunTime, $i.LastRunTime)
    }
}

if ($List) { Show-Jobs; exit 0 }

if ($Uninstall) {
    $tasks = Get-ScheduledTask -TaskPath $folder -ErrorAction SilentlyContinue
    foreach ($t in $tasks) {
        Unregister-ScheduledTask -TaskPath $folder -TaskName $t.TaskName -Confirm:$false
        Write-Output "removed $folder$($t.TaskName)"
    }
    exit 0
}

# Locate fw inside WSL without hard-coding the Linux home directory.
# wsl.exe prints harmless notices (localhost / "Failed to translate") on stderr; under 'Stop'
# Windows PowerShell 5.1 turns any native stderr line into a terminating error, so relax it here.
$ErrorActionPreference = 'Continue'
$wslHome = (& wsl.exe -e sh -c 'printf %s $HOME' 2>$null)
& wsl.exe -e test -x "$wslHome/.local/bin/fw" 2>$null
$fwOk = ($LASTEXITCODE -eq 0)
$ErrorActionPreference = 'Stop'
if (-not $wslHome) { throw 'Cannot read $HOME from WSL (is WSL installed and running?)' }
$fw = "$wslHome/.local/bin/fw"
if (-not $fwOk) { throw "$fw not found in WSL. Run ./setup.sh inside WSL first (it installs fw)." }

$weekdays = 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday'
$user = "$env:USERDOMAIN\$env:USERNAME"
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

foreach ($j in $cfg.jobs) {
    $at = [datetime]::ParseExact($j.at, 'HH:mm', $null)
    if ($j.days -eq 'daily') {
        $trigger = New-ScheduledTaskTrigger -Daily -At $at
    } else {
        $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $weekdays -At $at
    }
    if ($j.every_min) {
        $until = [datetime]::ParseExact($j.until, 'HH:mm', $null)
        # +1 minute so the instance exactly at "until" is still inside the repetition window
        $dur = New-TimeSpan -Minutes ([int](($until - $at).TotalMinutes) + 1)
        $rep = New-ScheduledTaskTrigger -Once -At $at -RepetitionInterval (New-TimeSpan -Minutes $j.every_min) -RepetitionDuration $dur
        $trigger.Repetition = $rep.Repetition
    }
    $action = New-ScheduledTaskAction -Execute 'conhost.exe' -Argument "--headless wsl.exe -e $fw sched run $($j.job)"
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -MultipleInstances IgnoreNew `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Minutes $j.limit_min)
    Register-ScheduledTask -TaskPath $folder -TaskName $j.name -Action $action -Trigger $trigger `
        -Settings $settings -Principal $principal -Description $j.desc -Force | Out-Null
    Write-Output "registered $folder$($j.name)  ($($j.at)$(if ($j.every_min) { " every $($j.every_min)min until $($j.until)" }))"
}

# Remove tasks that are no longer defined in jobs.json
$names = @($cfg.jobs | ForEach-Object { $_.name })
foreach ($t in (Get-ScheduledTask -TaskPath $folder -ErrorAction SilentlyContinue)) {
    if ($names -notcontains $t.TaskName) {
        Unregister-ScheduledTask -TaskPath $folder -TaskName $t.TaskName -Confirm:$false
        Write-Output "removed stale $folder$($t.TaskName)"
    }
}
Write-Output ''
Show-Jobs
