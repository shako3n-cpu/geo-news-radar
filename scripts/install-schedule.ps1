<#
Runs "radar run" every day at 09:00, 14:00 and 19:00 with Windows Task Scheduler.
No administrator rights are needed: the task belongs to you and runs only while you are signed in.
It has no keys in it. The program reads them from .env, as always.

Show the plan and change nothing:  .\scripts\install-schedule.ps1 -WhatIf
#>
[CmdletBinding(SupportsShouldProcess)]
param()
$ErrorActionPreference = 'Stop'

$taskName = 'Geo News Radar'
$times = '09:00', '14:00', '19:00'
$folder = Split-Path $PSScriptRoot -Parent
$program = Join-Path $folder '.venv\Scripts\radar-scheduled.exe'

if (-not (Test-Path -LiteralPath $program)) {
    throw "The program is not installed yet. Run 'uv sync' in the project folder first."
}
if (-not (Test-Path -LiteralPath (Join-Path $folder '.env'))) {
    throw 'There is no .env file with your keys yet. The README explains how to make it.'
}

$action = New-ScheduledTaskAction -Execute $program -WorkingDirectory $folder

$triggers = foreach ($time in $times) {
    $start = [datetime]::ParseExact($time, 'HH:mm', [cultureinfo]::InvariantCulture)
    # A time that has already passed today starts tomorrow, so installing never starts a run.
    if ($start -le (Get-Date)) { $start = $start.AddDays(1) }
    New-ScheduledTaskTrigger -Daily -At $start
}

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -RunOnlyIfNetworkAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30) `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries

# "Interactive" stores no password, and "Limited" means no administrator rights.
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

if ($PSCmdlet.ShouldProcess($taskName, "Schedule 'radar run' at $($times -join ', ')")) {
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $triggers `
        -Settings $settings -Principal $principal -Force `
        -Description 'Collects Georgian news and sends a digest to Telegram.' | Out-Null
    Write-Output "Installed. 'radar run' starts every day at $($times -join ', ')."
    Write-Output 'The output goes to data\radar.log. To stop it: scripts\remove-schedule.ps1'
}
