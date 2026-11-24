#!/bin/bash
# Finder opens .command files in Terminal, whose PATH may omit Homebrew.
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
cd "$(dirname "$0")" || exit 1
for candidate in python3.12 python3.13 python3; do
    if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then
        "$candidate" scripts/launch_mac.py "$@"
        result=$?
        if [ "$result" -ne 0 ]; then
            printf '\n启动失败，请查看上方提示。按回车关闭窗口。'
            read -r _
        fi
        exit "$result"
    fi
done
printf '需要 Python 3.12 或更新版本。可执行 brew install python@3.12 后重试。\n按回车关闭窗口。'
read -r _
exit 1
