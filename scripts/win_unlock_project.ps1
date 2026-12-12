param(
    [string]$ProjectDir = "C:\Users\Nkara\forge2_projects",
    [string]$Principal = "$env:USERNAME"
)
if (Test-Path $ProjectDir) {
    icacls $ProjectDir /remove:d $Principal /T /C
    Write-Host "Unlocked $ProjectDir for $Principal."
} else {
    Write-Host "Path not found: $ProjectDir"
}
