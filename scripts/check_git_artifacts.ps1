param(
    [int64]$MaximumBytes = 10MB
)

$ErrorActionPreference = "Stop"
# Project artifact directories are root-relative. Keep environment/build
# directories forbidden at any depth, but do not confuse source packages such
# as backend/app/models with downloaded model artifacts in /models.
$forbiddenPath = '(?i)(^(backend/workspace|workspace|runtimes?|data|models|reports|\.downloads|desktop-tauri/src-tauri/(target|gen|engine|\.engine-[^/]+))(/|$)|(^|/)(\.venv(?:-mac)?|venv|node_modules|dist)(/|$))'
$forbiddenName = '(?i)(^|/)\.env(?:\..+)?$'
$forbiddenExtension = '(?i)\.(db|sqlite|sqlite3|safetensors|ckpt|pt|pth|onnx|wav|mp3|flac|m4a|mp4|mov|mkv|avi)$'
$errors = [System.Collections.Generic.List[string]]::new()

# Disable Git's C-style path quoting so non-ASCII names are passed back as
# their real filesystem/index paths (for example, "设计调整").
$files = @(& git -c core.quotepath=false diff --cached --name-only --diff-filter=ACMR)
foreach ($file in $files) {
    $normalized = $file -replace '\\', '/'
    if ($normalized -match $forbiddenPath -or $normalized -match $forbiddenName -or $normalized -match $forbiddenExtension) {
        $errors.Add("Forbidden generated, secret, model, or media file: $file")
        continue
    }

    $objectSize = & git cat-file -s ":$file" 2>$null
    if ($LASTEXITCODE -eq 0 -and [int64]$objectSize -gt $MaximumBytes) {
        $errors.Add("File exceeds $MaximumBytes bytes: $file ($objectSize bytes)")
    }
}

if ($errors.Count -gt 0) {
    Write-Error ("Commit blocked:`n" + ($errors -join "`n"))
    exit 1
}

Write-Host "Git artifact check passed ($($files.Count) staged files)."
