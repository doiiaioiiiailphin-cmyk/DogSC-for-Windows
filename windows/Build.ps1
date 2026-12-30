[CmdletBinding()]
param(
    [string]$Python = 'python.exe',
    [string]$Output = 'release',
    [switch]$TestWindow,
    [switch]$Installer,
    [switch]$UseBuiltCapture
)
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    if (!$UseBuiltCapture) {
        & (Join-Path $PSScriptRoot 'capture\build.ps1')
        if ($LASTEXITCODE -ne 0) { throw 'Capture build failed' }
    }
    & $Python -X utf8 tools\catalog.py
    if ($LASTEXITCODE -ne 0) { throw 'MCP catalog generation failed' }
    $scriptPath = if ($Installer) { 'tools\installer.py' } else { 'tools\package.py' }
    $arguments = @('-X', 'utf8', $scriptPath, '--out', $Output)
    if ($TestWindow) { $arguments += '--native' }
    & $Python @arguments
    if ($LASTEXITCODE -ne 0) { throw 'DogSC build or verification failed' }
} finally {
    Pop-Location
}
