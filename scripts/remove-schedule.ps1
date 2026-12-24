<#
Removes the task that install-schedule.ps1 made. Your news, keys and log file stay.

Show the plan and change nothing:  .\scripts\remove-schedule.ps1 -WhatIf
#>
[CmdletBinding(SupportsShouldProcess)]
param()
$ErrorActionPreference = 'Stop'

$taskName = 'Geo News Radar'

if (-not (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue)) {
    Write-Output 'There is no schedule to remove.'
} elseif ($PSCmdlet.ShouldProcess($taskName, 'Remove the schedule')) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    Write-Output 'Removed. The program no longer starts by itself.'
}
