<#
Registers the Claude Bypass Guard task on the PC: the watcher that keeps
permissions.defaultMode on bypassPermissions in ~/.claude/settings.json, so every new
Claude session on that box starts in Bypass.

The watcher has to run whether or not anyone is signed in. Headless Claude runs on the PC
over ssh while the console sits at the sign-in screen, and until 3 December 2026 the task
was registered with an interactive token: the restart that morning killed the watcher and
nothing could start it again until someone sat down at the keyboard, so the hourly off-box
check reported it down for six hours running. S4U is the fix. The watcher only reads and
writes one file inside the profile, so it needs no desktop and no stored password.

The five-minute trigger is what makes it mend itself. IgnoreNew keeps a single instance, so
every firing while the watcher is alive does nothing, and the first firing after it dies
brings it back within five minutes - after a restart, a crash or a kill, with nobody there.

Run it on the PC:
  powershell -NoProfile -ExecutionPolicy Bypass -File ClaudeBypassGuardTaskSetup.ps1
#>
$ErrorActionPreference = 'Stop'

$name = 'Claude Bypass Guard'
$user = "$env:COMPUTERNAME\$env:USERNAME"
$python = "$env:LOCALAPPDATA\Programs\Python\Python312\pythonw.exe"
$guard = "$env:USERPROFILE\.claude\tools\bypass-guard.py"

if (-not (Test-Path $python)) { throw "no pythonw.exe at $python" }
if (-not (Test-Path $guard)) { throw "no bypass-guard.py at $guard" }

$action = New-ScheduledTaskAction -Execute $python -Argument "`"$guard`" --watch"
$atLogon = New-ScheduledTaskTrigger -AtLogOn -User $user
$everyFiveMinutes = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)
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
