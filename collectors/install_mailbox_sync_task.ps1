# Register a per-user scheduled task for the the company collector.
# No administrator rights. The task starts at logon and the Python daemon
# syncs during work hours and whenever the board's Refresh button is clicked.
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $python) {
    $python = (Get-Command py -ErrorAction SilentlyContinue).Source
}
if (-not $python) {
    throw 'Python 3.12 was not found on PATH.'
}
$script = Join-Path $here 'mailbox_sync.py'
$server = if ($env:TRIAGE_URL) { $env:TRIAGE_URL } else { 'http://127.0.0.1:8770' }
$argument = "`"$script`" --daemon --server $server"
$action = New-ScheduledTaskAction -Execute $python -Argument $argument -WorkingDirectory $here
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
Register-ScheduledTask -TaskName 'RequestTriageSync' -Action $action -Trigger $trigger -Settings $settings -User $env:USERNAME -Force | Out-Null
Write-Output "Registered RequestTriageSync for $env:USERNAME"
Write-Output "Python: $python"
Write-Output "Server: $server"
