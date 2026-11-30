$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$installed = Join-Path $env:LOCALAPPDATA 'Programs\TubeAiFolw\TubeAiFolw.exe'
if (Test-Path -LiteralPath $installed) {
    Start-Process -FilePath $installed
    exit 0
}

function Invoke-Checked([string]$Command, [string[]]$Arguments) {
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Command failed with exit code $LASTEXITCODE." }
}

$backend = Join-Path $root 'backend'
$python = Join-Path $backend '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    if (Get-Command py.exe -ErrorAction SilentlyContinue) {
        Invoke-Checked 'py.exe' @('-3.12', '-m', 'venv', (Join-Path $backend '.venv'))
    } else {
        Invoke-Checked 'python.exe' @('-m', 'venv', (Join-Path $backend '.venv'))
    }
}
$requirements = Join-Path $backend 'requirements-core.txt'
$backendHash = ((Get-FileHash -LiteralPath $requirements).Hash, (Get-FileHash -LiteralPath (Join-Path $backend '.venv\pyvenv.cfg')).Hash) -join ':'
$backendStamp = Join-Path $backend '.venv\tubeaifolw-desktop-dependencies.hash'
if (-not (Test-Path -LiteralPath $backendStamp) -or (Get-Content -Raw -LiteralPath $backendStamp).Trim() -ne $backendHash) {
    Invoke-Checked $python @('-m', 'pip', 'install', '-r', $requirements)
    Set-Content -LiteralPath $backendStamp -Value $backendHash -Encoding ASCII
}
foreach ($project in @('frontend', 'desktop')) {
    $folder = Join-Path $root $project
    $stamp = Join-Path $folder 'node_modules\.tubeaifolw-desktop-dependencies.hash'
    $hash = (Get-FileHash -LiteralPath (Join-Path $folder 'package-lock.json')).Hash
    if (-not (Test-Path -LiteralPath $stamp) -or (Get-Content -Raw -LiteralPath $stamp).Trim() -ne $hash) {
        Invoke-Checked 'npm.cmd' @('--prefix', $folder, 'ci')
        Set-Content -LiteralPath $stamp -Value $hash -Encoding ASCII
    }
}
Invoke-Checked 'npm.cmd' @('--prefix', (Join-Path $root 'desktop'), 'start')
