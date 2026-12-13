param(
    [Parameter(Mandatory=$true)]
    [string]$ProjectDir,
    [string]$Principal = "$env:USERNAME"
)
# Lock RP/models/entity/ and BP/RP manifest.json against un-gated direct writes (modeled on win_lock_world.ps1).
$targets = @(
    (Join-Path $ProjectDir "RP\models\entity"),
    (Join-Path $ProjectDir "BP\manifest.json"),
    (Join-Path $ProjectDir "RP\manifest.json")
)
foreach ($t in $targets) {
    if (Test-Path $t) {
        if ((Get-Item $t).PSIsContainer) {
            icacls $t /deny "${Principal}:(OI)(CI)(W,M,DC)" /T /C | Out-Null
        } else {
            icacls $t /deny "${Principal}:(W,M,DC)" /C | Out-Null
        }
        Write-Host "Locked $t against un-gated direct writes for $Principal."
    }
}
