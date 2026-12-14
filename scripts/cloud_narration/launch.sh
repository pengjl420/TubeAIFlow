#!/usr/bin/env bash
set -euo pipefail

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$root"
export HOME="$root/home"
export XDG_CACHE_HOME="$root/cache"
export HF_HOME="$root/cache/huggingface"
export MODELSCOPE_CACHE="$root/cache/modelscope"
export TORCH_HOME="$root/cache/torch"
export TMPDIR="$root/tmp"
export PYTHONNOUSERSITE=1
export HF_HUB_OFFLINE=1
export NARRATION_ENV_ROOT="${NARRATION_ENV_ROOT:-$root/env}"
mkdir -p "$HOME" "$XDG_CACHE_HOME" "$TMPDIR"

device=(--cpu)
export CUDA_VISIBLE_DEVICES=""
unset NARRATION_MANAGED_GPU_UUID NARRATION_DEDICATED_GPU
if [[ $# -eq 1 && ( "$1" == "--dedicated-gpu" || "$1" == "--managed-gpu" ) ]]; then
    : "${NARRATION_GPU_UUID:?Set the UUID of a GPU reserved for narration}"
    gpus="$(nvidia-smi --query-gpu=uuid --format=csv,noheader)"
    if [[ "$1" == "--managed-gpu" ]]; then
        if [[ "$gpus" != "$NARRATION_GPU_UUID" ]]; then
            printf 'Managed GPU mode requires exactly one physical GPU with the configured UUID.\n' >&2
            exit 1
        fi
        export NARRATION_MANAGED_GPU_UUID="$NARRATION_GPU_UUID"
    elif [[ "$(wc -l <<< "$gpus")" -lt 2 ]]; then
        printf 'GPU launch requires a separate GPU on this server.\n' >&2
        exit 1
    else
        export NARRATION_DEDICATED_GPU=1
    fi
    grep -Fx -- "$NARRATION_GPU_UUID" <<< "$gpus" >/dev/null
    export CUDA_VISIBLE_DEVICES="$NARRATION_GPU_UUID"
    device=()
elif [[ $# -ne 0 ]]; then
    printf 'Usage: bash launch.sh [--dedicated-gpu|--managed-gpu]\n' >&2
    exit 2
fi

exec "$NARRATION_ENV_ROOT/comfy/bin/python" "$root/comfy/main.py" \
    --base-directory "$root/state" --listen 127.0.0.1 --port "${NARRATION_PORT:-8191}" \
    --disable-all-custom-nodes --whitelist-custom-nodes TubeAiFolwNarration \
    --disable-api-nodes "${device[@]}"
