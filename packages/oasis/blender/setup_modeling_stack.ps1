<#
.SYNOPSIS
    Idempotent bootstrap for the Oasis AI-native 3D modeling toolchain under data/oasis/tools.
#>
param(
    [string]$ToolsDir = "",
    [switch]$WithTerrainStudio = $true,
    [switch]$WithTrellis = $false
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..\..")).Path
if (-not $ToolsDir) {
    $ToolsDir = Join-Path $RepoRoot "data\oasis\tools"
}
New-Item -ItemType Directory -Force -Path $ToolsDir | Out-Null
Write-Host "[oasis-modeling] Using tools directory: $ToolsDir"

function Sync-GitRepo {
    param([string]$Url, [string]$Dest)
    if (Test-Path (Join-Path $Dest ".git")) {
        Write-Host "[oasis-modeling] Updating $Dest..."
        git -C $Dest pull --ff-only
    } else {
        Write-Host "[oasis-modeling] Cloning $Url -> $Dest..."
        git clone --depth 1 $Url $Dest
    }
}

# 1. Blender Lab MCP Server + Addon
$BlenderMcpDir = Join-Path $ToolsDir "blender_mcp"
Sync-GitRepo -Url "https://projects.blender.org/lab/blender_mcp.git" -Dest $BlenderMcpDir

$McpSubdir = Join-Path $BlenderMcpDir "mcp"
if (Get-Command uv -ErrorAction SilentlyContinue) {
    Write-Host "[oasis-modeling] Installing blender_mcp server dependencies via uv..."
    uv --directory $McpSubdir sync
} elseif (Test-Path (Join-Path $RepoRoot ".venv\Scripts\python.exe")) {
    Write-Host "[oasis-modeling] Installing blender_mcp into isolated .venv..."
    $McpVenv = Join-Path $McpSubdir ".venv"
    if (-not (Test-Path $McpVenv)) {
        & (Join-Path $RepoRoot ".venv\Scripts\python.exe") -m venv $McpVenv
    }
    & (Join-Path $McpVenv "Scripts\pip.exe") install -e $McpSubdir
}

# Install sanctuary_oasis_tools + blender_mcp_addon as Blender 5.x user extensions (extensions\user_default)
$BlenderUserScripts = Get-ChildItem (Join-Path $env:APPDATA "Blender Foundation\Blender") -Directory -ErrorAction SilentlyContinue |
    Sort-Object Name -Descending | Select-Object -First 1
if ($BlenderUserScripts) {
    $ExtDir = Join-Path $BlenderUserScripts.FullName "extensions\user_default"
    New-Item -ItemType Directory -Force -Path $ExtDir | Out-Null
    $LegacyAddonsDir = Join-Path $BlenderUserScripts.FullName "scripts\addons"

    $SanctuarySrc = Join-Path $PSScriptRoot "sanctuary_oasis_tools"
    $SanctuaryDst = Join-Path $ExtDir "sanctuary_oasis_tools"
    if (Test-Path $SanctuaryDst) { Remove-Item $SanctuaryDst -Recurse -Force }
    Copy-Item $SanctuarySrc $SanctuaryDst -Recurse -Force
    $LegacySanctuary = Join-Path $LegacyAddonsDir "sanctuary_oasis_tools"
    if (Test-Path $LegacySanctuary) { Remove-Item $LegacySanctuary -Recurse -Force }
    Write-Host "[oasis-modeling] Installed sanctuary_oasis_tools -> $SanctuaryDst"

    $BlenderMcpAddonSrc = Join-Path $BlenderMcpDir "addon\blender_mcp_addon"
    if (Test-Path $BlenderMcpAddonSrc) {
        $BlenderMcpAddonDst = Join-Path $ExtDir "mcp"
        if (Test-Path $BlenderMcpAddonDst) { Remove-Item $BlenderMcpAddonDst -Recurse -Force }
        Copy-Item $BlenderMcpAddonSrc $BlenderMcpAddonDst -Recurse -Force
        $LegacyMcp = Join-Path $LegacyAddonsDir "blender_mcp_addon"
        if (Test-Path $LegacyMcp) { Remove-Item $LegacyMcp -Recurse -Force }
        Write-Host "[oasis-modeling] Installed blender_mcp extension (id=mcp) -> $BlenderMcpAddonDst"
    }
}

# 2. snowzurfer/blender-tools (TRELLIS)
$BlenderToolsDir = Join-Path $ToolsDir "blender-tools"
Sync-GitRepo -Url "https://github.com/snowzurfer/blender-tools.git" -Dest $BlenderToolsDir
if ($WithTrellis) {
    $TrellisVenv = Join-Path $BlenderToolsDir ".venv"
    if (-not (Test-Path $TrellisVenv)) {
        & (Join-Path $RepoRoot ".venv\Scripts\python.exe") -m venv $TrellisVenv
    }
    $ReqFile = Join-Path $BlenderToolsDir "requirements.txt"
    if (Test-Path $ReqFile) {
        & (Join-Path $TrellisVenv "Scripts\pip.exe") install -r $ReqFile
    }
}

# 3. Terrain Studio (ZyFou/ProceduralTerrains) - fully offline
if ($WithTerrainStudio) {
    $TerrainDir = Join-Path $ToolsDir "terrain-studio"
    Sync-GitRepo -Url "https://github.com/ZyFou/ProceduralTerrains.git" -Dest $TerrainDir
    if (Get-Command npm.cmd -ErrorAction SilentlyContinue) {
        Push-Location $TerrainDir
        try {
            npm.cmd install
        } finally {
            Pop-Location
        }
    }
}

# 4. 3D New Era AI check
$NewEraDir = Join-Path $ToolsDir "3d-new-era-ai"
New-Item -ItemType Directory -Force -Path $NewEraDir | Out-Null
$NewEraExe = Get-ChildItem $NewEraDir -Filter "*.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $NewEraExe) {
    Write-Host "[oasis-modeling] 3D New Era AI not found in $NewEraDir."
    Write-Host "[oasis-modeling] Download Windows binary from https://github.com/leandrodaf/3d-new-era-ai/releases and place it in $NewEraDir"
} else {
    Write-Host "[oasis-modeling] Found 3D New Era AI: $($NewEraExe.FullName)"
}

Write-Host "[oasis-modeling] Setup complete."
