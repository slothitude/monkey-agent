# LEGION — build the release binary and package dist\legion-windows.zip.
#
# Zip contents (relative layout preserved, so deploy\run-legion.bat finds
# ..\target\release\legion-core.exe after extraction):
#   target\release\legion-core.exe
#   ui\index.html
#   assets\app.ico
#   deploy\run-legion.bat
#   README.md
#
# Runs from anywhere: paths are resolved from this script's location
# (deploy\) — the legion project root is one level up.
$ErrorActionPreference = 'Stop'

$LegionRoot = Split-Path -Parent $PSScriptRoot
$DistDir    = Join-Path $LegionRoot 'dist'
$StageDir   = Join-Path $DistDir 'stage-legion-windows'
$ZipPath    = Join-Path $DistDir 'legion-windows.zip'

# 1. build (--offline: the crates.io cache is already populated on this box)
Push-Location $LegionRoot
try {
    cargo build --release --offline
    if ($LASTEXITCODE -ne 0) { throw "cargo build --release --offline failed (exit $LASTEXITCODE)" }
}
finally {
    Pop-Location
}

# 2. stage the shipping files
$files = @(
    'target\release\legion-core.exe',
    'ui\index.html',
    'assets\app.ico',
    'deploy\run-legion.bat'
)
foreach ($f in $files) {
    if (-not (Test-Path (Join-Path $LegionRoot $f))) {
        throw "missing build input: $(Join-Path $LegionRoot $f)"
    }
}
$readmePath = Join-Path $LegionRoot 'README.md'
$haveReadme = Test-Path $readmePath
if (-not $haveReadme) { Write-Warning 'README.md not found - packaging without it' }

if (Test-Path $StageDir) { Remove-Item $StageDir -Recurse -Force }
New-Item -ItemType Directory -Path $StageDir -Force | Out-Null
foreach ($f in $files) {
    $dst = Join-Path $StageDir $f
    New-Item -ItemType Directory -Path (Split-Path -Parent $dst) -Force | Out-Null
    Copy-Item (Join-Path $LegionRoot $f) $dst -Force
}
if ($haveReadme) { Copy-Item $readmePath (Join-Path $StageDir 'README.md') -Force }

# 3. zip it
if (Test-Path $ZipPath) { Remove-Item $ZipPath -Force }
Compress-Archive -Path (Join-Path $StageDir '*') -DestinationPath $ZipPath -Force
Remove-Item $StageDir -Recurse -Force

$zip = Get-Item $ZipPath
Write-Host "Packaged: $($zip.FullName)"
Write-Host ("Size:     {0:N1} KB" -f ($zip.Length / 1KB))
