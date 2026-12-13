param(
    [string]$BlenderExtDir = "$env:APPDATA\Blender Foundation\Blender\5.3\extensions\user_default"
)

$src = Join-Path $PSScriptRoot "sanctuary_oasis_tools"
$dst = Join-Path $BlenderExtDir "sanctuary_oasis_tools"

New-Item -ItemType Directory -Force -Path $BlenderExtDir | Out-Null
if (Test-Path $dst) {
    Remove-Item -Recurse -Force $dst
}
Copy-Item -Recurse -Force $src $dst

Write-Host "Installed sanctuary_oasis_tools to: $dst"

$presetSrc = Join-Path $PSScriptRoot "presets\Sanctuary_Native.py"
$presetDir = "$env:APPDATA\Blender Foundation\Blender\5.3\scripts\presets\keyconfig"
if (Test-Path $presetSrc) {
    New-Item -ItemType Directory -Force -Path $presetDir | Out-Null
    Copy-Item -Force $presetSrc (Join-Path $presetDir "Sanctuary_Native.py")
    Write-Host "Installed keyconfig preset: $(Join-Path $presetDir 'Sanctuary_Native.py')"
}

$themeSrc = Join-Path $PSScriptRoot "presets\Sanctuary.xml"
$themeDir = "$env:APPDATA\Blender Foundation\Blender\5.3\scripts\presets\interface_theme"
if (Test-Path $themeSrc) {
    New-Item -ItemType Directory -Force -Path $themeDir | Out-Null
    Copy-Item -Force $themeSrc (Join-Path $themeDir "Sanctuary.xml")
    Write-Host "Installed interface theme: $(Join-Path $themeDir 'Sanctuary.xml')"
}

Write-Host "In Blender 5.3: Edit -> Preferences -> Add-ons -> enable 'Sanctuary Oasis Tools', then press [N] in 3D Viewport -> Sanctuary tab."
