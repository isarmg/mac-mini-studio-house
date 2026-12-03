[CmdletBinding()]
param(
    [string]$Manifest,
    [string]$Report,
    [string]$SolidWorksDirectory = 'C:/Program Files/SOLIDWORKS Corp/SOLIDWORKS',
    [switch]$CompileOnly
)

$ErrorActionPreference = 'Stop'
$workspace = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../..'))
$build = Join-Path $workspace '.tmp/printing-build/sw-bridge'
if (-not $Manifest) { $Manifest = Join-Path $workspace '.tmp/printing-build/sw-input.json' }
if (-not $Report) { $Report = Join-Path $workspace '.tmp/printing-build/sw-report.json' }
$Manifest = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Manifest)
$Report = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Report)

$interop = Join-Path $SolidWorksDirectory 'api/redist'
$framework = Join-Path $env:WINDIR 'Microsoft.NET/Framework64/v4.0.30319'
$references = @(
    (Join-Path $interop 'SolidWorks.Interop.sldworks.dll'),
    (Join-Path $interop 'SolidWorks.Interop.swconst.dll'),
    (Join-Path $framework 'System.Core.dll'),
    (Join-Path $framework 'System.Web.Extensions.dll')
)
$sources = @('SwSession.cs', 'ExportParts.cs', 'NativeSectionArea.cs') | ForEach-Object { Join-Path $PSScriptRoot $_ }
$executable = Join-Path $build 'ExportParts.exe'
$app = Join-Path $SolidWorksDirectory 'SLDWORKS.exe'

foreach ($path in @($app, (Join-Path $framework 'csc.exe')) + $references) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing SolidWorks or .NET SDK file: $path" }
}
if (-not $CompileOnly -and -not (Test-Path -LiteralPath $Manifest -PathType Leaf)) {
    throw "Missing validated STEP export manifest: $Manifest"
}

New-Item -ItemType Directory -Path $build -Force | Out-Null
$compilerArgs = @('/nologo', '/target:exe', '/platform:x64', '/optimize+', ('/out:' + $executable))
$compilerArgs += @($references | ForEach-Object { '/reference:' + $_ })
$compilerArgs += $sources
& (Join-Path $framework 'csc.exe') @compilerArgs
if ($LASTEXITCODE -ne 0) { throw 'SolidWorks export bridge compilation failed.' }
foreach ($library in $references | Select-Object -First 2) {
    Copy-Item -LiteralPath $library -Destination $build -Force
}

if ($CompileOnly) { Write-Output "Compiled without starting CAD: $executable"; return }
& $executable $Manifest $Report $workspace $app
if ($LASTEXITCODE -eq 3) { Write-Output "Native files reopened. Verify the supplemental STEP checks listed in $Report before publishing."; return }
if ($LASTEXITCODE -ne 0) { throw "SolidWorks export returned $LASTEXITCODE. Check $Report and the process log." }
