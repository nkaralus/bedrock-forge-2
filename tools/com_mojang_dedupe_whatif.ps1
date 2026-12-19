<#
.SYNOPSIS
    Dry-run (-WhatIf) script to archive/quarantine stale duplicate-UUID Bedrock packs
    across the 3 local com.mojang roots while preserving the newest version of each UUID.

.DESCRIPTION
    Scans behavior_packs, resource_packs, development_behavior_packs, and
    development_resource_packs across:
      - %LOCALAPPDATA%\Packages\Microsoft.MinecraftUWP_8wekyb3d8bbwe\LocalState\games\com.mojang
      - %APPDATA%\Minecraft Bedrock\Users\Shared\games\com.mojang
      - %APPDATA%\Minecraft Bedrock\Users\*\games\com.mojang

    Groups matching packs by header UUID, identifies the highest semantic version
    for each UUID, and proposes moving strictly older (stale) copies into a
    quarantine folder via Move-Item -WhatIf. Same-version duplicates across roots
    are reported as KEEP/REVIEW and are NOT moved automatically.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\tools\com_mojang_dedupe_whatif.ps1 -WhatIf
#>
[CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = 'High')]
param(
    [string]$QuarantineRoot = (Join-Path $env:TEMP ("com_mojang_quarantine_" + (Get-Date -Format 'yyyyMMdd_HHmmss'))),
    [string[]]$TargetUUIDs = @(
        'e8ad577e-3011-4106-a4cf-48fb0e1a066c', # airship_bp
        '62ffeb1d-4e02-4f50-af67-c58b4eb442f5', # airship_rp
        '74bc1048-b730-544b-a069-3f536732e5ee', # forge_sentinel_bp
        '9f9eaa70-b933-593b-b417-8a4cf8599b84', # forge_sentinel_rp
        '52871f12-107c-4001-8865-9eba995844c9', # master_block_bp
        'c60fb905-fb4b-422a-ac8d-6a10ad4fe18a', # master_block_rp
        '4f6efe8d-a598-448c-9ea0-50e1132ddff5', # tech_crafting_bp
        '9a92c710-24fc-460b-9a87-36fea5483991'  # tech_crafting_rp
    )
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Safety default: force -WhatIf if the caller did not explicitly pass -WhatIf:$false.
if (-not $PSBoundParameters.ContainsKey('WhatIf')) {
    $WhatIfPreference = $true
}

function ConvertTo-PackVersion {
    param([object[]]$VersionArray)
    if (-not $VersionArray -or $VersionArray.Count -eq 0) {
        return [version]'0.0.0'
    }
    $parts = @($VersionArray | ForEach-Object { [int]$_ })
    while ($parts.Count -lt 3) { $parts += 0 }
    if ($parts.Count -gt 4) { $parts = $parts[0..3] }
    return [version]($parts -join '.')
}

function Get-ComMojangRootLabel {
    param([string]$FullPath)
    if ($FullPath -match 'Microsoft\.MinecraftUWP_') { return 'UWP' }
    if ($FullPath -match 'Users\\Shared\\games\\com\.mojang') { return 'Shared' }
    if ($FullPath -match 'Users\\([^\\]+)\\games\\com\.mojang') { return "User_$($Matches[1])" }
    return 'Unknown'
}

$roots = @(
    "$env:LOCALAPPDATA\Packages\Microsoft.MinecraftUWP_8wekyb3d8bbwe\LocalState\games\com.mojang",
    "$env:APPDATA\Minecraft Bedrock\Users\Shared\games\com.mojang",
    "$env:APPDATA\Minecraft Bedrock\Users\*\games\com.mojang"
) | ForEach-Object { Get-Item $_ -ErrorAction SilentlyContinue } | Select-Object -ExpandProperty FullName -Unique

$subfolders = @(
    'behavior_packs',
    'resource_packs',
    'development_behavior_packs',
    'development_resource_packs'
)

$found = New-Object System.Collections.Generic.List[object]

foreach ($root in $roots) {
    foreach ($sub in $subfolders) {
        $dir = Join-Path $root $sub
        if (-not (Test-Path -LiteralPath $dir)) { continue }
        Get-ChildItem -LiteralPath $dir -Directory -ErrorAction SilentlyContinue | ForEach-Object {
            $manifestPath = Join-Path $_.FullName 'manifest.json'
            if (-not (Test-Path -LiteralPath $manifestPath)) { return }
            try {
                $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
                $uuid = [string]$manifest.header.uuid
                if ($TargetUUIDs -contains $uuid) {
                    $verObj = ConvertTo-PackVersion -VersionArray $manifest.header.version
                    $found.Add([PSCustomObject]@{
                        UUID       = $uuid
                        Name       = [string]$manifest.header.name
                        FolderName = $_.Name
                        RootLabel  = Get-ComMojangRootLabel -FullPath $_.FullName
                        Subfolder  = $sub
                        Version    = $verObj
                        VersionStr = $verObj.ToString()
                        Path       = $_.FullName
                    })
                }
            } catch {
                Write-Warning "Skipping unreadable manifest: $manifestPath ($($_.Exception.Message))"
            }
        }
    }
}

if ($found.Count -eq 0) {
    Write-Output 'No matching duplicate-UUID packs found.'
    exit 0
}

Write-Output "Quarantine target root: $QuarantineRoot"
Write-Output "Dry-run mode (WhatIfPreference): $WhatIfPreference"
Write-Output ''

$grouped = $found | Group-Object -Property UUID | Sort-Object -Property Name
foreach ($group in $grouped) {
    $maxVer = ($group.Group | Measure-Object -Property Version -Maximum).Maximum
    Write-Output "=== UUID $($group.Name) (newest: $maxVer) ==="
    foreach ($entry in ($group.Group | Sort-Object Version, RootLabel, Subfolder, FolderName)) {
        if ($entry.Version -lt $maxVer) {
            $destDir = Join-Path (Join-Path $QuarantineRoot $entry.RootLabel) (Join-Path $entry.Subfolder ($entry.FolderName + "_v" + $entry.VersionStr))
            Write-Output "  [STALE]  v$($entry.VersionStr)  $($entry.Path)"
            if ($PSCmdlet.ShouldProcess($entry.Path, "Move stale pack to $destDir")) {
                $parent = Split-Path -Path $destDir -Parent
                if (-not (Test-Path -LiteralPath $parent)) {
                    New-Item -ItemType Directory -Path $parent -Force | Out-Null
                }
                Move-Item -LiteralPath $entry.Path -Destination $destDir
            }
        } else {
            Write-Output "  [KEEP]   v$($entry.VersionStr)  $($entry.Path)"
        }
    }
    Write-Output ''
}
