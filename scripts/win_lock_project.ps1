param(
    [string]$ProjectDir = "C:\Users\Nkara\forge2_projects",
    [string]$Principal = "$env:USERNAME"
)
if (-not (Test-Path $ProjectDir)) {
    New-Item -ItemType Directory -Path $ProjectDir -Force | Out-Null
}
icacls $ProjectDir /deny "${Principal}:(OI)(CI)(W,M,DC)" /T /C
Write-Host "Locked $ProjectDir against direct writes for $Principal."
