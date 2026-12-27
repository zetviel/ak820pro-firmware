param([Parameter(Mandatory=$true)][string]$OutputPath)
$ErrorActionPreference = 'Stop'
$csc = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$sdk = "${env:ProgramFiles(x86)}\Windows Kits\10\UnionMetadata"
$metadata = Get-ChildItem $sdk -Filter Windows.winmd -Recurse |
    Where-Object { $_.Directory.Name -match '^10\.' } |
    Sort-Object { [version]$_.Directory.Name } -Descending | Select-Object -First 1
if (!$metadata) { throw 'Install the Windows 10 or 11 SDK (Windows.winmd).' }
& $csc /nologo /r:System.Runtime.dll /optimize+ /target:winexe "/out:$OutputPath" /codepage:65001 /r:System.Drawing.dll /r:System.Windows.Forms.dll /r:System.Web.Extensions.dll "/r:$($metadata.FullName)" "$PSScriptRoot\Desktop.cs" "$PSScriptRoot\Sensors.cs"
if ($LASTEXITCODE) { throw 'Compilation failed' }