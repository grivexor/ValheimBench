# Builds ValheimBench.exe (PyInstaller) and ValheimBenchSetup-<version>.exe (Inno Setup).
param(
    [string]$Python = 'python',
    [switch]$SkipApp
)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root

if (-not (Test-Path (Join-Path $root 'assets\ValheimBench.ico'))) {
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'make_icon.ps1')
}

if (-not $SkipApp) {
    & $Python -m PyInstaller --noconfirm --clean --onefile --windowed --name ValheimBench `
        --distpath . --workpath build --specpath build --paths . --collect-submodules vb `
        --icon (Join-Path $root 'assets\ValheimBench.ico') `
        --version-file (Join-Path $root 'installer\version_info.txt') ValheimBench.pyw
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }
}

$iscc = @(
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) {
    $cmd = Get-Command iscc -ErrorAction SilentlyContinue
    if ($cmd) { $iscc = $cmd.Source }
}
if (-not $iscc) { throw 'Inno Setup 6 not found (ISCC.exe). Install Inno Setup 6 first.' }

& $iscc (Join-Path $PSScriptRoot 'ValheimBench.iss')
if ($LASTEXITCODE -ne 0) { throw "ISCC failed with exit code $LASTEXITCODE" }

Remove-Item (Join-Path $root 'build') -Recurse -Force -ErrorAction SilentlyContinue
Get-Item (Join-Path $root 'ValheimBenchSetup-1.0.0.exe') | Select-Object FullName, Length, LastWriteTime
