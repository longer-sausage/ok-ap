[CmdletBinding()]
param(
    [string]$Python,
    [string]$Zig,
    [switch]$Test
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$out = Join-Path $root 'build/lite'
$include = Join-Path $out 'include'
New-Item -ItemType Directory -Force $include | Out-Null
if (!$Python) {
    $localPython = Join-Path $root '.venv/Scripts/python.exe'
    $Python = if (Test-Path $localPython) { $localPython } else { (Get-Command python).Source }
}
& $Python (Join-Path $PSScriptRoot 'generate_templates.py') --output (Join-Path $include 'templates.inc')
if ($LASTEXITCODE) { throw 'Failed to generate templates (Python with Pillow is required).' }

if (!$Zig -and !(Get-Command cl.exe -ErrorAction SilentlyContinue)) {
    $vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio/Installer/vswhere.exe'
    if (Test-Path $vswhere) {
        $install = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
        if ($install) {
            & "$install/Common7/Tools/Launch-VsDevShell.ps1" -Arch amd64 -HostArch amd64 -SkipAutomaticLocation
        }
    }
    if (!(Get-Command cl.exe -ErrorAction SilentlyContinue)) { $Zig = (Get-Command zig).Source }
}

function Build-Target([string]$name, [string[]]$sources, [switch]$Window) {
    $inputs = @($sources | ForEach-Object { Join-Path $PSScriptRoot $_ })
    $binary = Join-Path $out "$name.exe"
    if ($Zig) {
        $flags = @('c++', '-target', 'x86_64-windows-gnu', '-std=c++17', '-Os', '-s', '-static',
                   '-DUNICODE', '-D_UNICODE', "-I$include")
        if ($Window) {
            $flags += @('-municode', '-Wl,--subsystem,windows', '-luser32', '-lgdi32')
        }
        if ($name -eq 'templates_test') { $flags += @('-lgdi32', '-lgdiplus') }
        & $Zig @flags @inputs -o $binary
    } else {
        $flags = @('/nologo', '/std:c++17', '/O2', '/MT', '/EHsc', '/utf-8',
                   '/DUNICODE', '/D_UNICODE', "/I$include", "/Fe:$binary")
        $link = @('/link', '/INCREMENTAL:NO')
        if ($Window) { $link += @('/SUBSYSTEM:WINDOWS', 'user32.lib', 'gdi32.lib') }
        if ($name -eq 'templates_test') { $link += @('gdi32.lib', 'gdiplus.lib') }
        & cl.exe @flags @inputs @link
    }
    if ($LASTEXITCODE) { throw "Build failed: $name" }
    if (!$Window) {
        & $binary
        if ($LASTEXITCODE) { throw "Test failed: $name" }
    }
}

Push-Location $out
try {
    Build-Target 'ok-ap-lite' @('main.cpp', 'capture.cpp', 'dialog.cpp', 'star_link.cpp', 'templates.cpp') -Window
    if ($Test) {
        Build-Target 'templates_test' @('templates.cpp', 'tests/templates_test.cpp')
        Build-Target 'dialog_test' @('dialog.cpp', 'tests/dialog_test.cpp')
        Build-Target 'star_link_test' @('star_link.cpp', 'tests/star_link_test.cpp')
    }
} finally {
    Pop-Location
}
Write-Output (Join-Path $out 'ok-ap-lite.exe')
