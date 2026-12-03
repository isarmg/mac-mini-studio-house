param(
    [string]$InputManifest,
    [string]$Report,
    [string]$ModelId,
    [string]$RhinoSystem = 'C:\Program Files\Rhino 8\System',
    [switch]$CompileOnly
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
if ($PSVersionTable.PSEdition -ne 'Desktop' -or -not [Environment]::Is64BitProcess) {
    throw 'Run this bridge using 64-bit Windows PowerShell 5.1.'
}
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
if (-not $InputManifest) { $InputManifest = Join-Path $repoRoot '.tmp/printing-build/rhino-input.json' }
if (-not $Report) { $Report = Join-Path $repoRoot '.tmp/printing-build/rhino-report.json' }
$rhinoAssembly = Join-Path $RhinoSystem 'RhinoCommon.dll'
$env:PATH = $RhinoSystem + ';' + $env:PATH
Add-Type -Path $rhinoAssembly
Add-Type -Path (Join-Path $PSScriptRoot 'PrintRhino.cs') -ReferencedAssemblies @(
    $rhinoAssembly, 'System.Core', 'System.Drawing', 'System.Web.Extensions'
)
if ($CompileOnly) {
    Write-Output 'Rhino bridge compiled. RhinoCore has not been started.'
    return
}
[PrintRhino]::Run($RhinoSystem, $InputManifest, $Report, $ModelId)
