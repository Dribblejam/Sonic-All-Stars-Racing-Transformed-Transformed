# Reproduce M1: Ghidra headless analysis of the main library + analysis CSVs in analysis/.
# usage (from the repo root):  powershell -File tools\m1_run.ps1 [-SkipImport]
# The Ghidra project and the raw listing export live outside the repo in ..\ghidra_work.
param([switch]$SkipImport)
# Not "Stop": Windows PowerShell 5.1 turns any stderr line of a native program (Ghidra's JDK
# prints a deprecation warning) into a terminating error. Check exit codes instead.
$ErrorActionPreference = "Continue"
function Check($what) { if ($LASTEXITCODE -ne 0) { throw "$what failed with exit code $LASTEXITCODE" } }

$Root   = Split-Path -Parent $PSScriptRoot
# Ghidra rejects project paths containing "..": resolve everything to absolute paths.
$Parent = Split-Path -Parent $Root
$Ghidra = if ($env:GHIDRA_INSTALL_DIR) { $env:GHIDRA_INSTALL_DIR } else {
    Join-Path $Parent "ghidra_12.1.4_PUBLIC_20260921\ghidra_12.1.4_PUBLIC" }
$Work   = Join-Path $Parent "ghidra_work"
$Lib    = Join-Path $Root "original\lib\armeabi-v7a\libASN_App_Android_10_Unity.so"
$Export = Join-Path $Work "export"
$Headless = Join-Path $Ghidra "support\analyzeHeadless.bat"
if (-not $env:GHIDRA_HEADLESS_MAXMEM) { $env:GHIDRA_HEADLESS_MAXMEM = "12G" }
New-Item -ItemType Directory -Force (Join-Path $Work "logs") | Out-Null

if (-not $SkipImport) {
    # Full auto-analysis with Ghidra defaults (~3.5 min on 16 cores).
    & $Headless $Work ASN -import $Lib -overwrite -analysisTimeoutPerFile 7200 2>&1 |
        ForEach-Object { "$_" } | Out-File -Encoding utf8 (Join-Path $Work "logs\import_console.txt")
    Check "Ghidra import"
}
& $Headless $Work ASN -process libASN_App_Android_10_Unity.so -noanalysis -readOnly `
    -scriptPath (Join-Path $Root "tools\ghidra") -postScript ExportListing.java $Export 2>&1 |
    ForEach-Object { "$_" } | Out-File -Encoding utf8 (Join-Path $Work "logs\export_console.txt")
Check "Ghidra export"

Push-Location $Root
try {
    python tools\data_tables.py;              Check "data_tables.py"
    python tools\pcrel_code_addrs.py $Export; Check "pcrel_code_addrs.py"
    python tools\m1_analyze.py $Export;       Check "m1_analyze.py"
} finally { Pop-Location }
