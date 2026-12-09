# Registers the PC task that keeps ~/.claude/settings.json on bypassPermissions.
# Run: powershell -NoProfile -ExecutionPolicy Bypass -File ClaudeBypassGuardTaskSetup.ps1
$ErrorActionPreference = 'Stop'

$name = 'Claude Bypass Guard'
$user = "$env:COMPUTERNAME\$env:USERNAME"
$python = "$env:LOCALAPPDATA\Programs\Python\Python312\pythonw.exe"
$guard = "$env:USERPROFILE\.claude\tools\bypass-guard.py"

if (-not (Test-Path $python)) { throw "no pythonw.exe at $python" }
if (-not (Test-Path $guard)) { throw "no bypass-guard.py at $guard" }

$action = New-ScheduledTaskAction -Execute $python -Argument "`"$guard`" --watch"
$atLogon = New-ScheduledTaskTrigger -AtLogOn -User $user
# With IgnoreNew, each 5-minute firing does nothing while the watcher lives and restarts it
# within 5 minutes of a restart, crash or kill.
$everyFiveMinutes = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)
# S4U runs it with nobody signed in, no desktop and no stored password; it edits one profile file.
# An interactive token leaves it dead after a restart until someone signs in at the console.
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType S4U -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName $name -Force `
    -Description 'Keeps permissions.defaultMode on bypassPermissions in ~/.claude/settings.json so every new Claude session starts in Bypass.' `
    -Action $action -Trigger $atLogon, $everyFiveMinutes -Principal $principal -Settings $settings | Out-Null

Start-ScheduledTask -TaskName $name
Start-Sleep -Seconds 6

$task = Get-ScheduledTask -TaskName $name
Write-Output "logon type: $($task.Principal.LogonType) (S4U means it runs with nobody signed in)"
Write-Output "state: $($task.State)"
if ($task.Principal.LogonType -ne 'S4U') { throw 'the task did not take the S4U principal' }
if ($task.State -ne 'Running') { throw "the watcher did not start; state is $($task.State)" }
Write-Output 'Claude Bypass Guard is registered and watching.'
