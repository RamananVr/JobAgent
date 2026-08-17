<#
.SYNOPSIS
    Register a Windows Task Scheduler job that runs job-agent's unattended
    auto-apply on a daily schedule.

.DESCRIPTION
    Creates a scheduled task that runs, once a day:

        python -m job_agent search        (refresh data/last_search.json)
        python -m job_agent auto ...       (fill + decide + submit/queue)

    SAFETY: by default the task is created in DRY-RUN mode (no --submit /
    --yes-i-understand-unattended), so it fills and logs what it WOULD do but
    sends nothing. Run it a few times, inspect data/applications.json and the
    dashboard's queued list, and ONLY THEN re-run this script with -Live to
    enable real unattended submission.

    The task is registered DISABLED. Enable it yourself in Task Scheduler (or
    with Enable-ScheduledTask) once you have reviewed dry-run output — the
    scheduler is the last thing you turn on, on purpose.

.PARAMETER Live
    Enable REAL submission (adds both opt-in flags). Omit for dry-run (default).

.PARAMETER Time
    Daily start time, HH:mm 24h. Default 08:07 (deliberately off the :00 mark).

.PARAMETER Limit
    Max applications per run (hard cap). Default 10.

.EXAMPLE
    # Dry-run daily at 08:07, created disabled:
    .\scripts\schedule_auto.ps1

.EXAMPLE
    # Real unattended submit, max 5/day, at 07:45:
    .\scripts\schedule_auto.ps1 -Live -Limit 5 -Time 07:45
#>
param(
    [switch]$Live,
    [string]$Time = "08:07",
    [int]$Limit = 10
)

$ErrorActionPreference = "Stop"

# Resolve repo root (this script lives in <root>\scripts) and the venv python.
$repo = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repo ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "venv python not found at $python — create the venv and pip install -e . first."
}

$flags = "--limit $Limit"
if ($Live) {
    $flags += " --submit --yes-i-understand-unattended"
    Write-Host "MODE: LIVE — real applications will be submitted unattended." -ForegroundColor Red
} else {
    Write-Host "MODE: DRY-RUN — nothing will be submitted (re-run with -Live to enable)." -ForegroundColor Yellow
}

# One run = refresh search, then auto-apply. cmd /c chains them.
$inner = "`"$python`" -m job_agent search && `"$python`" -m job_agent auto $flags"
$action  = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c $inner" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 2 `
    -RestartInterval (New-TimeSpan -Minutes 10) -ExecutionTimeLimit (New-TimeSpan -Hours 2)

Register-ScheduledTask -TaskName "job-agent-auto-apply" -Action $action -Trigger $trigger `
    -Settings $settings -Description "job-agent unattended auto-apply" -Force | Out-Null

# Created disabled — you enable it after reviewing dry-run output.
Disable-ScheduledTask -TaskName "job-agent-auto-apply" | Out-Null

Write-Host ""
Write-Host "Registered scheduled task 'job-agent-auto-apply' (DISABLED, daily at $Time)." -ForegroundColor Green
Write-Host "Review dry-run output first, then enable it:" -ForegroundColor Cyan
Write-Host "    Enable-ScheduledTask -TaskName job-agent-auto-apply"
Write-Host "Run it once now to test:" -ForegroundColor Cyan
Write-Host "    Start-ScheduledTask  -TaskName job-agent-auto-apply"
Write-Host "Remove it:" -ForegroundColor Cyan
Write-Host "    Unregister-ScheduledTask -TaskName job-agent-auto-apply -Confirm:`$false"
