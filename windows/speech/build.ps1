[CmdletBinding()]
param([string]$Python = "python.exe")
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$build = Join-Path $root '.build'
$dist = Join-Path $build 'speech'
$target = Join-Path $dist 'DogSCSpeech'
$work = Join-Path $build 'speech-work'
$cache = Join-Path $build 'speech-cache'
$spec = Join-Path $PSScriptRoot 'DogSCSpeech.spec'
# PyInstaller only replaces its dedicated generated directory. Never place
# models or recordings under the build output.
foreach ($path in @($build,$dist,$target,$work,$cache)) {
    if ((Test-Path -LiteralPath $path) -and
        ((Get-Item -LiteralPath $path).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Build output must be a local folder: $path"
    }
}
if (Test-Path -LiteralPath $target) {
    $other = Get-ChildItem -Force -LiteralPath $target |
        Where-Object { $_.Name -notin @('DogSCSpeech.exe','_internal') }
    if ($other) { throw "Move non-build files out of $target first." }
}
$previous = @{}
$isolated = @{
    HF_HOME = (Join-Path $cache 'hf')
    PYINSTALLER_CONFIG_DIR = $cache
    PYTHONDONTWRITEBYTECODE = '1'
    HF_HUB_DISABLE_XET = '1'
    HF_HUB_OFFLINE = '1'
    TRANSFORMERS_OFFLINE = '1'
}
try {
    foreach ($key in $isolated.Keys) {
        $previous[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
        [Environment]::SetEnvironmentVariable($key, $isolated[$key], 'Process')
    }
    & $Python -B -X utf8 -m PyInstaller --noconfirm --distpath $dist --workpath $work $spec
    if ($LASTEXITCODE -ne 0) { throw 'DogSCSpeech build failed.' }
    Get-FileHash -LiteralPath (Join-Path $target 'DogSCSpeech.exe')
} finally {
    foreach ($key in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($key, $previous[$key], 'Process')
    }
}
