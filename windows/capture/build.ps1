[CmdletBinding()]
param([switch]$DebugBuild)
$ErrorActionPreference = "Stop"
$vswhere = Join-Path ([Environment]::GetFolderPath("ProgramFilesX86")) "Microsoft Visual Studio\Installer\vswhere.exe"
$vs = & $vswhere -products '*' -latest -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (!$vs) { throw "Install Visual Studio Build Tools, C++ Desktop and a Windows 11 SDK." }
$vcvars = Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
$build = Join-Path $PSScriptRoot '.build'
$null = New-Item -ItemType Directory -Path $build -Force
$options = if ($DebugBuild) { "/Od /Zi" } else { "/O2 /DNDEBUG" }
Push-Location -LiteralPath $build
try {
    $command = 'call "{0}" >nul && cl.exe /nologo /std:c++20 /utf-8 /EHsc /MT /W4 /permissive- /Zc:__cplusplus /guard:cf /DWIN32_LEAN_AND_MEAN /DNOMINMAX {1} /LD ..\native\*.cpp /link /guard:cf /DYNAMICBASE /NXCOMPAT /out:DogCapture.dll windowsapp.lib user32.lib dwmapi.lib d3d11.lib dxgi.lib ole32.lib mf.lib mfplat.lib mfreadwrite.lib mfuuid.lib propsys.lib uuid.lib mmdevapi.lib' -f $vcvars,$options
    & "$env:ComSpec" /D /C $command
    if ($LASTEXITCODE -ne 0) { throw "DogCapture.dll build failed" }
    Copy-Item -LiteralPath '.\DogCapture.dll' -Destination '..\DogCapture.dll' -Force
    Get-FileHash -LiteralPath '..\DogCapture.dll'
} finally {
    Pop-Location
}
