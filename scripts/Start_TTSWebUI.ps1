param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("index_tts", "moss_tts", "cosyvoice", "qwen3_tts")]
    [string]$Engine
)

$ErrorActionPreference = "Stop"
$project = Split-Path -Parent $PSScriptRoot
$models = Join-Path $project "models"
$runtimeName = @{
    index_tts = 'index-tts'
    moss_tts = 'moss-tts'
    cosyvoice = 'cosyvoice'
    qwen3_tts = 'qwen3-tts'
}[$Engine]
$runtime = Join-Path $project "runtimes\$runtimeName"
$localRoot = Join-Path $runtime 'engine'
$localPython = Join-Path $runtime 'python\python.exe'
$hasLocalRuntime = (Test-Path -LiteralPath $localRoot -PathType Container) -and
    (Test-Path -LiteralPath $localPython -PathType Leaf)
if ($hasLocalRuntime) {
    $env:PYTHONHOME = $null
    $env:PYTHONPATH = $null
    $env:PYTHONNOUSERSITE = '1'
    $localLibraryBin = Join-Path $runtime 'python\Library\bin'
    if (Test-Path -LiteralPath $localLibraryBin -PathType Container) {
        $env:PATH = "$localLibraryBin;$env:PATH"
    }
}
switch ($Engine) {
    "index_tts" {
        $root = "D:\index-tts"; $python = Join-Path $root "python310\python.exe"; $url = "http://127.0.0.1:7861"
        if ($hasLocalRuntime) { $root = $localRoot; $python = $localPython }
        $model = Join-Path $models "IndexTTS"
        $arguments = @("-s", (Join-Path $root "webui.py"), "--host", "127.0.0.1", "--port", "7861", "--model_dir", $model)
    }
    "moss_tts" {
        $root = "D:\MOSS-TTS"; $python = Join-Path $root ".venv\Scripts\python.exe"; $url = "http://127.0.0.1:7860"
        if ($hasLocalRuntime) { $root = $localRoot; $python = $localPython }
        $model = Join-Path $models "MOSS-TTS-Local-Transformer-v1.5"
        $codec = Join-Path $models "MOSS-Audio-Tokenizer-v2"
        if (-not (Test-Path -LiteralPath $codec -PathType Container)) { throw "TTS tokenizer directory was not found: $codec" }
        $arguments = @((Join-Path $root "clis\moss_tts_local_v1.5_app.py"), "--model-dir", $model, "--codec-dir", $codec, "--device", "cuda", "--tts-device", "cuda:0", "--codec-device", "cuda:0", "--dtype", "bfloat16", "--attn-implementation", "sdpa", "--codec-weight-dtype", "bf16", "--codec-compute-dtype", "bf16", "--host", "127.0.0.1", "--port", "7860")
        $env:HF_MODULES_CACHE = Join-Path $models ".cache\moss_tts\modules"
        $env:HF_HUB_OFFLINE = "1"; $env:HF_HUB_DISABLE_XET = "1"
    }
    "cosyvoice" {
        $root = "D:\CosyVoice"; $python = Join-Path $root ".venv\Scripts\python.exe"; $url = "http://127.0.0.1:50000"
        if ($hasLocalRuntime) { $root = $localRoot; $python = $localPython }
        $model = Join-Path $models "Cosyvoice2-Yue-ZoengJyutGaai"
        $env:PYTHONPATH = "$root;$root\third_party\Matcha-TTS;" + (Join-Path $project "backend")
        $env:MODELSCOPE_CACHE = Join-Path $models "CosyVoice-cache\modelscope"
        $env:HF_HOME = Join-Path $models "CosyVoice-cache\huggingface"
        $env:NUMBA_CACHE_DIR = Join-Path $models ".cache\cosyvoice\numba"
        $launch = @'
import os, runpy, sys; from pathlib import Path; from app.integrations.tts.cosyvoice_runner import use_cached_wetext; use_cached_wetext(Path(os.environ['MODELSCOPE_CACHE'])); sys.argv.pop(0); runpy.run_path(sys.argv[0], run_name='__main__')
'@
        $arguments = @("-c", $launch, (Join-Path $root "webui.py"), "--host", "127.0.0.1", "--port", "50000", "--model_dir", $model)
    }
    "qwen3_tts" {
        $root = "D:\Qwen3-TTS"; $python = Join-Path $project "backend\.venv\Scripts\python.exe"; $url = "http://127.0.0.1:7862"
        if ($hasLocalRuntime) { $root = $localRoot; $python = $localPython }
        $model = Join-Path $models "Qwen3-TTS-12Hz-1.7B-Base"
        $env:PYTHONPATH = $root; $env:HF_HUB_OFFLINE = "1"
        $arguments = @("-m", "qwen_tts.cli.demo", "--checkpoint", $model, "--ip", "127.0.0.1", "--port", "7862", "--no-flash-attn")
    }
}
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw "TTS Python runtime was not found: $python" }
if (-not (Test-Path -LiteralPath $model -PathType Container)) { throw "TTS model directory was not found: $model" }
Write-Host "Starting $Engine WebUI at $url"
Start-Process $url
& $python @arguments
