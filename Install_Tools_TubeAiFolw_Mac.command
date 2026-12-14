#!/bin/bash
set -eu
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
cd "$(dirname "$0")"
if ! command -v brew >/dev/null; then
    echo '未检测到 Homebrew。请先从 https://brew.sh 安装，或在系统设置中手动指定工具路径。'
    printf '\n按回车关闭窗口。'
    read -r _
    exit 1
fi
missing=()
for tool in ffmpeg ffprobe yt-dlp deno; do
    if ! command -v "$tool" >/dev/null; then
        case "$tool" in
            ffmpeg) missing+=(ffmpeg) ;;
            ffprobe) if command -v ffmpeg >/dev/null; then missing+=(ffmpeg); fi ;;
            *) missing+=("$tool") ;;
        esac
    fi
done
if (( ${#missing[@]} )); then
    echo "将通过 Homebrew 安装 ${missing[*]} 及其依赖，按 Control+C 取消。"
    if ! brew install "${missing[@]}"; then
        printf '\n工具安装失败，请查看上方提示。按回车关闭窗口。'
        read -r _
        exit 1
    fi
fi
exec ./Check_TubeAiFolw_Mac.command
