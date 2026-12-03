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
mkdir -p "$HOME" "$XDG_CACHE_HOME" "$TMPDIR"

device=(--cpu)
export CUDA_VISIBLE_DEVICES=""
if [[ "${1:-}" == "--dedicated-gpu" ]]; then
    : "${NARRATION_GPU_UUID:?Set the UUID of a GPU reserved for narration}"
    if [[ "$(nvidia-smi --query-gpu=uuid --format=csv,noheader | wc -l)" -lt 2 ]]; then
        printf 'GPU launch requires a separate GPU on this server.\n' >&2
        exit 1
    fi
    nvidia-smi --query-gpu=uuid --format=csv,noheader | grep -Fx -- "$NARRATION_GPU_UUID" >/dev/null
    export CUDA_VISIBLE_DEVICES="$NARRATION_GPU_UUID"
    device=()
elif [[ $# -ne 0 ]]; then
    printf 'Usage: bash launch.sh [--dedicated-gpu]\n' >&2
    exit 2
fi

exec "$root/env/comfy/bin/python" "$root/comfy/main.py" \
    --base-directory "$root/state" --listen 127.0.0.1 --port 8191 \
    --disable-all-custom-nodes --whitelist-custom-nodes TubeAiFolwNarration \
    --disable-api-nodes "${device[@]}"
