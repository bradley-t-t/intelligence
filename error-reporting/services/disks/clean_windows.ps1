# Usage: clean_windows.ps1 [dry] [deep]; prints the same @ lines as clean_mac.sh. Runs as an administrator.
# "deep" also removes superseded Windows updates, which is slow, so disk_upkeep.py passes it once a week.
param([string]$Mode = "", [string]$Deep = "")
$ErrorActionPreference = "SilentlyContinue"
$ProgressPreference = "SilentlyContinue"
$Dry = ($Mode -eq "dry")
$DeepRun = ($Mode -eq "deep" -or $Deep -eq "deep")
$Local = $env:LOCALAPPDATA
$UserHome = $env:USERPROFILE

function Volume {
    $d = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='$($env:SystemDrive)'"
    "{0} {1}" -f [int64]$d.FreeSpace, [int64]$d.Size
}

function SizeOf($Items) {
    $sum = ($Items | Measure-Object -Property Length -Sum).Sum
    if ($sum) { [int64]$sum } else { [int64]0 }
}

function Report($Bytes, $What) {
    if ($Bytes -gt 0) { "@freed {0} {1}" -f [int64]$Bytes, $What }
}

# Files under a folder untouched for the given days. Files in use are skipped by the delete itself.
function DropOld($What, $Dir, $Days) {
    if (-not (Test-Path -LiteralPath $Dir)) { return }
    $cut = (Get-Date).AddDays(-$Days)
    $files = Get-ChildItem -LiteralPath $Dir -Recurse -Force -File | Where-Object { $_.LastWriteTime -lt $cut }
    if (-not $files) { return }
    $gone = [int64]0
    foreach ($f in $files) {
        if ($Dry) { $gone += $f.Length; continue }
        $len = $f.Length
        Remove-Item -LiteralPath $f.FullName -Force
        if (-not (Test-Path -LiteralPath $f.FullName)) { $gone += $len }
    }
    if (-not $Dry) {
        Get-ChildItem -LiteralPath $Dir -Recurse -Force -Directory | Sort-Object { $_.FullName.Length } -Descending |
            Where-Object { $_.LastWriteTime -lt $cut -and -not (Get-ChildItem -LiteralPath $_.FullName -Force) } | Remove-Item -Force
    }
    Report $gone $What
}

# A whole cache once it is bigger than the given megabytes.
function DropOver($What, $Dir, $Mb) {
    if (-not (Test-Path -LiteralPath $Dir)) { return }
    $size = SizeOf (Get-ChildItem -LiteralPath $Dir -Recurse -Force -File)
    if ($size -le $Mb * 1MB) { return }
    if (-not $Dry) { Remove-Item -LiteralPath $Dir -Recurse -Force }
    Report $size $What
}

"@before " + (Volume)

DropOld "temporary files" $env:TEMP 2
DropOld "temporary files" "$env:SystemRoot\Temp" 7
DropOld "old crash dumps" "$Local\CrashDumps" 14
DropOld "old error reports" "$env:ProgramData\Microsoft\Windows\WER\ReportArchive" 14
DropOld "old error reports" "$env:ProgramData\Microsoft\Windows\WER\ReportQueue" 14
DropOld "old error reports" "$Local\Microsoft\Windows\WER" 14
DropOver "npm's download cache" "$Local\npm-cache\_cacache" 1024
DropOld "npm's one-off packages" "$Local\npm-cache\_npx" 30
DropOver "pip's download cache" "$Local\pip\Cache" 300
DropOver "Gradle's cache" "$UserHome\.gradle\caches" 1024
DropOld "Yarn's download cache" "$Local\Yarn\Cache" 30
DropOld "shader caches unused for a month" "$Local\NVIDIA\DXCache" 30
DropOld "shader caches unused for a month" "$Local\NVIDIA\GLCache" 30
DropOld "shader caches unused for a month" "$Local\D3DSCache" 30
DropOld "shader caches unused for a month" "$Local\AMD\DxCache" 30
DropOld "Unreal Engine cache unused for a month" "$Local\UnrealEngine\Common\DerivedDataCache" 30
DropOld "old graphics driver installers" "$env:ProgramData\NVIDIA Corporation\Downloader" 14
DropOld "Windows Update downloads" "$env:SystemRoot\SoftwareDistribution\Download" 14

# Windows' peer-to-peer update cache.
if (Get-Command Delete-DeliveryOptimizationCache) {
    $do = "$env:SystemRoot\ServiceProfiles\NetworkService\AppData\Local\Microsoft\Windows\DeliveryOptimization\Cache"
    $size = SizeOf (Get-ChildItem -LiteralPath $do -Recurse -Force -File)
    if ($size -gt 256MB) {
        if (-not $Dry) { Delete-DeliveryOptimizationCache -Force }
        Report $size "Windows' shared update cache"
    }
}

# Superseded Windows components, weekly.
if ($DeepRun -and -not $Dry) {
    $before = (Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='$($env:SystemDrive)'").FreeSpace
    & dism.exe /Online /Cleanup-Image /StartComponentCleanup /Quiet | Out-Null
    $after = (Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='$($env:SystemDrive)'").FreeSpace
    if ($after -gt $before) { Report ($after - $before) "superseded Windows updates" }
}

# The Recycle Bin empties itself only while Storage Sense is on and set to.
$policy = Get-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\StorageSense\Parameters\StoragePolicy"
if (-not $policy -or $policy."01" -ne 1) {
    "@alert Storage Sense is off, so the Recycle Bin and temporary files no longer clear themselves"
} elseif ($policy."08" -ne 1 -or [int]$policy."256" -eq 0) {
    "@alert The Recycle Bin no longer empties itself, so what goes there stays until someone empties it"
}

$after = Volume
"@after " + $after
$free, $total = $after.Split(" ")
# Where the space went, when it is short. Junctions are skipped, or a folder is counted twice.
function DirSize($Path) {
    $sum = [int64]0
    foreach ($e in (Get-ChildItem -LiteralPath $Path -Force)) {
        if ($e.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
        if ($e.PSIsContainer) { $sum += DirSize $e.FullName } else { $sum += $e.Length }
    }
    $sum
}
if ([int64]$total -gt 0 -and (([int64]$free * 100 / [int64]$total) -lt 5 -or ([int64]$free -lt 15GB -and ([int64]$free * 100 / [int64]$total) -lt 10))) {
    Get-ChildItem -LiteralPath $UserHome -Force -Directory |
        Where-Object { -not ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) } | ForEach-Object {
            [pscustomobject]@{ Size = (DirSize $_.FullName); Path = $_.FullName }
        } | Sort-Object Size -Descending | Select-Object -First 6 | ForEach-Object { "@big {0} {1}" -f $_.Size, $_.Path }
}
