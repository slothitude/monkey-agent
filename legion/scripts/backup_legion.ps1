# LEGION — back up the node's data dir into backups\legion-backup-<stamp>.zip.
#
# Safety contract: this script only READS the data dir and only ever
# deletes inside backups\. Nothing outside backups\ is touched.
# Tip: stop the node first for a perfectly consistent snapshot; a live
# node's open files may fail the zip honestly.
param(
    [string]$DataDir = (Join-Path (Split-Path -Parent $PSScriptRoot) 'legion-node')
)
$ErrorActionPreference = 'Stop'

$LegionRoot = Split-Path -Parent $PSScriptRoot
$BackupDir  = Join-Path $LegionRoot 'backups'
$KeepCount  = 10

if (-not (Test-Path $DataDir)) {
    Write-Error "data dir not found: $DataDir"
    exit 1
}
New-Item -ItemType Directory -Path $BackupDir -Force | Out-Null

$entries = @(Get-ChildItem -Path (Join-Path $DataDir '*') -Force)
if ($entries.Count -eq 0) {
    Write-Warning "data dir is empty - nothing to back up: $DataDir"
    exit 1
}

$stamp   = Get-Date -Format 'yyyyMMdd-HHmmss'
$zipPath = Join-Path $BackupDir "legion-backup-$stamp.zip"
Compress-Archive -Path (Join-Path $DataDir '*') -DestinationPath $ZipPath -Force

# retention: the newest 10 survive; deletion is scoped to backups\ only
$old = @(Get-ChildItem -Path $BackupDir -Filter 'legion-backup-*.zip' |
    Sort-Object LastWriteTime -Descending |
    Select-Object -Skip $KeepCount)
foreach ($f in $old) {
    Remove-Item $f.FullName -Force
    Write-Host "pruned old backup: $($f.Name)"
}

$zip = Get-Item $zipPath
Write-Host ("backed up '{0}' -> '{1}' ({2:N1} KB, {3} file(s))" -f `
    $DataDir, $zip.FullName, ($zip.Length / 1KB), $entries.Count)
Write-Host "backups kept in ${BackupDir}: $((Get-ChildItem $BackupDir -Filter 'legion-backup-*.zip').Count)"
