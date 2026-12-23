# Device guard probe for the PC. Prints the same @list/@fact/@info/@alert lines as the others.
# With `patch`, it first updates Defender and runs a quick scan, so any detection is in this report.
param([string]$Mode = '')
$ErrorActionPreference = 'SilentlyContinue'
$ProgressPreference = 'SilentlyContinue'

function Item($list, $value) { "@list $list $value" }
function Fact($name, $value) { "@fact $name $value" }
function Info($name, $value) { "@info $name $value" }
function Alert($text) { "@alert $text" }
function OnOff($value) { if ($value) { 'on' } else { 'off' } }
# The package families registered for a COM class, or the bare class id when any other registration could answer for it.
function ClassOwner($id) {
    $other = @("HKLM:\Software\Classes\CLSID\$id", "HKCU:\Software\Classes\CLSID\$id") | Where-Object { Test-Path $_ }
    $names = @(Get-ChildItem "HKLM:\Software\Classes\PackagedCom\ClassIndex\$id" | ForEach-Object { $_.PSChildName -replace '_.*_', '_' } | Sort-Object -Unique)
    if ($other -or -not $names) { "class $id" } else { "package $($names -join ' ')" }
}

if ($Mode -eq 'patch') {
    Update-MpSignature
    Start-MpScan -ScanType QuickScan
    Info 'patched' (Get-Date -Format s)
}

# Everything that starts with Windows or with a login.
$runKeys = 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Run',
           'HKLM:\Software\Microsoft\Windows\CurrentVersion\RunOnce',
           'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run',
           'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run',
           'HKCU:\Software\Microsoft\Windows\CurrentVersion\RunOnce'
foreach ($key in $runKeys) {
    $props = Get-ItemProperty $key
    if ($props) {
        $props.PSObject.Properties | Where-Object { $_.Name -notlike 'PS*' } |
            ForEach-Object { Item 'run-keys' "$($_.Name) -> $($_.Value)" }
    }
}
foreach ($dir in "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup",
                 "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\StartUp") {
    Get-ChildItem $dir -File | ForEach-Object { Item 'startup-folder' $_.Name }
}
Get-ScheduledTask | Where-Object { $_.TaskPath -notlike '\Microsoft\*' -and $_.State -ne 'Disabled' } |
    ForEach-Object {
        # A SoftLanding task runs a COM class and names no program, so the package that owns the class is named.
        $soft = $_.TaskPath -like '\SoftLanding\*'
        $runs = @($_.Actions | ForEach-Object { if ($soft -and $_.ClassId) { ClassOwner $_.ClassId } else { $_.Execute } }) -join ' '
        Item 'scheduled-tasks' "$($_.TaskPath)$($_.TaskName) -> $runs"
    }
Get-CimInstance Win32_Service | Where-Object { $_.StartMode -eq 'Auto' -and $_.PathName -notmatch '\\Windows\\(System32|SysWOW64)\\' } |
    ForEach-Object { Item 'auto-services' "$($_.Name) -> $($_.PathName)" }

# Who can log in and who is an administrator.
Get-LocalUser | Where-Object { $_.Enabled } | ForEach-Object { Item 'users' $_.Name }
Get-LocalGroupMember -SID 'S-1-5-32-544' | ForEach-Object { Item 'admins' $_.Name }
$keys = @("$env:USERPROFILE\.ssh\authorized_keys", "$env:ProgramData\ssh\administrators_authorized_keys")
foreach ($file in $keys) {
    Get-Content $file | ForEach-Object {
        $parts = $_ -split '\s+'
        for ($i = 0; $i -lt $parts.Count; $i++) {
            if ($parts[$i] -match '^(ssh-|ecdsa-|sk-)' -and $i + 1 -lt $parts.Count) {
                $tail = $parts[$i + 1].Substring([Math]::Max(0, $parts[$i + 1].Length - 12))
                Item 'authorized-keys' "$(Split-Path $file -Leaf): $($parts[$i]) ...$tail $(($parts | Select-Object -Skip ($i + 2)) -join ' ')"
                break
            }
        }
    }
}

# Defender: on, current, what it has found, and what it has been told to skip.
$status = Get-MpComputerStatus
Fact 'defender' (OnOff $status.AntivirusEnabled)
if (-not $status.AntivirusEnabled) { Alert 'Microsoft Defender antivirus is off' }
Fact 'realtime-protection' (OnOff $status.RealTimeProtectionEnabled)
if (-not $status.RealTimeProtectionEnabled) { Alert 'Defender real-time protection is off' }
Fact 'tamper-protection' (OnOff $status.IsTamperProtected)
Info 'signature-age-days' $status.AntivirusSignatureAge
if ($status.AntivirusSignatureAge -gt 3) { Alert "Defender signatures are $($status.AntivirusSignatureAge) days old" }
Info 'quick-scan-age-days' $status.QuickScanAge
$prefs = Get-MpPreference
$prefs.ExclusionPath | Where-Object { $_ } | ForEach-Object { Item 'defender-exclusions' "path $_" }
$prefs.ExclusionProcess | Where-Object { $_ } | ForEach-Object { Item 'defender-exclusions' "process $_" }
$prefs.ExclusionExtension | Where-Object { $_ } | ForEach-Object { Item 'defender-exclusions' "extension $_" }
Get-MpThreatDetection | ForEach-Object {
    $threat = Get-MpThreat -ThreatID $_.ThreatID
    Item 'threats' "$($threat.ThreatName) at $($_.InitialDetectionTime.ToString('s')) in $(($_.Resources | Select-Object -First 1))"
    if (-not $_.ActionSuccess) { Alert "Defender found $($threat.ThreatName) and could not remove it: $(($_.Resources | Select-Object -First 1))" }
}

Get-NetFirewallProfile | ForEach-Object {
    Fact "firewall-$($_.Name.ToLower())" (OnOff $_.Enabled)
    if (-not $_.Enabled) { Alert "Windows Firewall is off on the $($_.Name) profile" }
}
$lua = (Get-ItemProperty 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Policies\System').EnableLUA
Fact 'uac' (OnOff ($lua -eq 1))
if ($lua -ne 1) { Alert 'User Account Control is off' }
$volume = Get-BitLockerVolume -MountPoint $env:SystemDrive
if ($volume) { Fact 'bitlocker' $volume.ProtectionStatus }
$hotfix = Get-HotFix | Where-Object { $_.InstalledOn } | Sort-Object InstalledOn -Descending | Select-Object -First 1
if ($hotfix) {
    $days = [int]((Get-Date) - $hotfix.InstalledOn).TotalDays
    Info 'last-update-days' $days
    if ($days -gt 45) { Alert "Windows has not installed an update in $days days" }
}
Info 'windows' (Get-CimInstance Win32_OperatingSystem).Caption
