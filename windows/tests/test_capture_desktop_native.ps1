$ErrorActionPreference='Stop'
$vswhere=Join-Path ([Environment]::GetFolderPath("ProgramFilesX86")) "Microsoft Visual Studio\Installer\vswhere.exe"
$vs=& $vswhere -products '*' -latest -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
$vc=Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
$buildDirectory=Join-Path $PSScriptRoot '..\capture\.build'
New-Item -ItemType Directory -Force -Path $buildDirectory | Out-Null
Push-Location -LiteralPath $buildDirectory
try {
 $command='call "{0}" >nul && cl.exe /nologo /std:c++20 /utf-8 /EHsc /MT /W4 /permissive- /Zc:__cplusplus /guard:cf /DWIN32_LEAN_AND_MEAN /DNOMINMAX /UNDEBUG /O2 ..\..\tests\test_capture_desktop_native.cpp /link /guard:cf /DYNAMICBASE /NXCOMPAT /out:DesktopFixture.exe windowsapp.lib user32.lib dwmapi.lib comctl32.lib ole32.lib oleaut32.lib uuid.lib' -f $vc
 & "$env:ComSpec" /D /C $command
 if ($LASTEXITCODE -eq 0) { & .\DesktopFixture.exe }
 exit $LASTEXITCODE
} finally { Pop-Location }
