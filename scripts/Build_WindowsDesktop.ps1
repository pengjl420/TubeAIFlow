param(
    [string]$Python = 'python',
    [string]$ElectronArchive,
    [switch]$Unpacked
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$desktop = Join-Path $root 'desktop'
$runtime = Join-Path $desktop 'runtime'
$embedded = Join-Path $runtime 'python'
$archive = Join-Path $runtime 'python-3.13.17-embed-amd64.zip'
$checksum = '9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38'

function Invoke-Checked([string]$Command, [string[]]$Arguments) {
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Command failed with exit code $LASTEXITCODE." }
}

New-Item -ItemType Directory -Force -Path $runtime | Out-Null
if (-not (Test-Path -LiteralPath $archive)) {
    Invoke-Checked 'curl.exe' @(
        '--fail', '--silent', '--show-error', '--location', '--retry', '2', '--output', "$archive.part",
        'https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip'
    )
    Move-Item -LiteralPath "$archive.part" -Destination $archive
}
if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $checksum) {
    throw "Python archive checksum mismatch. Delete $archive and run the build again."
}
if (Test-Path -LiteralPath $embedded) {
    $resolved = (Resolve-Path -LiteralPath $embedded).ProviderPath
    if ($resolved -ne $embedded) { throw "Unexpected staging directory: $resolved" }
    $directory = Get-Item -LiteralPath $embedded -Force
    if ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Staging directory is a link." }
    Remove-Item -LiteralPath $resolved -Recurse -Force
}
Expand-Archive -LiteralPath $archive -DestinationPath $embedded
$pythonExe = Join-Path $embedded 'python.exe'
$packages = Join-Path $embedded 'Lib\site-packages'
Set-Content -LiteralPath (Join-Path $embedded 'python313._pth') -Encoding ASCII -Value @(
    'python313.zip', '.', '..', 'Lib\site-packages', 'import site'
)
Invoke-Checked $Python @(
    '-m', 'pip', '--python', $pythonExe, 'install', '--only-binary=:all:',
    '--target', $packages, '-r', (Join-Path $root 'backend\requirements-core.txt')
)
Invoke-Checked $pythonExe @('-B', '-c', 'import fastapi, uvicorn, cryptography, numpy, openpyxl, paramiko, PIL')
Invoke-Checked 'npm.cmd' @('--prefix', (Join-Path $root 'frontend'), 'ci')
Invoke-Checked 'npm.cmd' @('--prefix', (Join-Path $root 'frontend'), 'run', 'build', '--', '--mode', 'desktop')
Invoke-Checked 'npm.cmd' @('--prefix', $desktop, 'ci')
$builderArgs = @('--prefix', $desktop, 'run', 'package')
if ($Unpacked -or $ElectronArchive) { $builderArgs += '--' }
if ($Unpacked) { $builderArgs += '--dir' }
if ($ElectronArchive) {
    $electronZip = (Resolve-Path -LiteralPath $ElectronArchive).ProviderPath
    $electronVersion = (Get-Content -Raw -LiteralPath (Join-Path $desktop 'package.json') | ConvertFrom-Json).devDependencies.electron
    $electronChecksums = Get-Content -Raw -LiteralPath (Join-Path $desktop 'node_modules\electron\checksums.json') | ConvertFrom-Json
    $electronHash = $electronChecksums."electron-v${electronVersion}-win32-x64.zip"
    if (-not $electronHash -or (Get-FileHash -LiteralPath $electronZip -Algorithm SHA256).Hash -ne $electronHash) {
        throw "Electron archive checksum mismatch for Electron $electronVersion x64."
    }
    $builderArgs += "--config.electronDist=$electronZip"
}
Invoke-Checked 'npm.cmd' $builderArgs
