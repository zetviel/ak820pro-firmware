param([string]$Prefix)
$ErrorActionPreference = 'Stop'
if (!$Prefix) {
    $Prefix = @("$PSScriptRoot\..\.build-ak820\msys64\ucrt64", 'C:\msys64\ucrt64') |
        Where-Object { Test-Path "$_\bin\python.exe" } | Select-Object -First 1
}
if (!$Prefix) { throw 'MSYS2 UCRT64 not found. See README.md or pass -Prefix.' }
$env:PYTHONUTF8 = '1'
$env:PATH = "$Prefix\bin;$env:PATH"
Push-Location $PSScriptRoot
try {
    & "$Prefix\bin\python.exe" build-all.py
    if ($LASTEXITCODE) { throw 'Build failed' }
    & "$Prefix\bin\python.exe" -m unittest discover -s tests
    if ($LASTEXITCODE) { throw 'Tests failed' }
} finally {
    Pop-Location
}